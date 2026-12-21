# SPDX-License-Identifier: GPL-2.0-only
"""Exercise consent and metadata topology on an isolated PipeWire server."""
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import audio
from audio_writer import AudioWriter, WriteRefused
from audio_observer import GraphMonitor
from banc import Probe, call, env, launch, wait_socket
from mixer_pipewire import refuse
from rate_pipewire import configure_wp, set_default, target_for, wait_metadata
from rate_preferences import ClockOwnership, RatePlan
from test_rate_preferences import ae7


def set_clock(key, value):
    call("pw-metadata", "-n", "settings", "0", f"clock.force-{key}", str(value))


def snapshot(writer, target):
    _, plan = writer.read_clock(target)
    sample = ae7(forced_rate=plan.rate, forced_quantum=plan.quantum)
    return replace(sample, generation=target.generation,
                   session=replace(sample.session, playback_route=target.route))


def verify_partial(writer, target):
    before = writer.read_clock(target)
    initial = snapshot(writer, target)
    real_write = writer.write_clock

    def interrupt(*args, **kwargs):
        state = real_write(*args, **kwargs)
        writer.stop_admission()
        return state

    with (patch.object(audio, "observe", side_effect=lambda: snapshot(writer, target)),
          patch.object(writer, "write_clock", side_effect=interrupt)):
        refuse(lambda: writer.run(audio.apply_rate_plan, target, initial, before,
                                  RatePlan(192000, 1024), mode="Direct"))
    assert writer.clock_owner.observation[1] == RatePlan(0, 1024)
    writer.close()

    fresh = AudioWriter()
    try:
        target = replace(target, generation=fresh.begin_observation(env))
        recovered = snapshot(fresh, target)
        assert fresh.clock_owner is None
        refuse(lambda: fresh.run(audio.admit_rate_change, target, recovered))
        assert fresh.read_clock(target)[1] == RatePlan(0, 1024)
        print("Fermeture entre les clés puis relance : couple 0/1024 préservé et signalé comme externe.")
    finally:
        fresh.close()


def exported(stack, executable, name):
    process = subprocess.Popen([executable, name], env=env, stderr=subprocess.DEVNULL)

    def stop():
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)

    stack.callback(stop)
    return process


def verify_duplicate_and_settings(stack, writer, target, executable):
    original = wait_metadata("settings")[0]
    with ExitStack() as duplicate:
        exported(duplicate, executable, "default")
        wait_metadata("default", 2)
        generation = writer.begin_observation(env)
        assert generation != target.generation
        target = replace(target, generation=generation)
        expected = writer.read_clock(target)
        refuse(lambda: writer.write_clock(target, expected, "rate", 192000, validate=lambda: None))
        assert writer.begin_observation(env) == generation
    wait_metadata("default")
    target = replace(target, generation=writer.begin_observation(env))
    assert target.generation != generation
    print("Deux objets default simultanés : refus stable. Retrait du doublon : nouvelle génération.")

    exported(stack, executable, "settings")
    _, replacement = wait_metadata("settings", 2)
    duplicate_generation = writer.begin_observation(env)
    refuse(lambda: writer.read_clock(replace(target, generation=duplicate_generation)))
    assert writer.begin_observation(env) == duplicate_generation
    call("pw-cli", "destroy", str(original))
    assert wait_metadata("settings") == (replacement,)
    new_generation = writer.begin_observation(env)
    assert new_generation not in (target.generation, duplicate_generation)
    renewed = replace(target, generation=new_generation)
    expected = writer.read_clock(renewed)
    assert expected[1] == RatePlan(0, 0)
    result = writer.write_clock(renewed, expected, "rate", 96000, validate=lambda: None)
    if result[1] != RatePlan(96000, 0):
        # This replacement is exported by another client, which echoes
        # the property after the server has handled the send barrier.
        for _ in range(40):
            time.sleep(.025)
            result = writer.read_clock(renewed)
            if result[1] == RatePlan(96000, 0):
                break
    assert result[1] == RatePlan(96000, 0), result
    print("Remplacement de settings seul, même Core : refus de l’ambiguïté puis écriture sur la nouvelle génération.")

    set_clock("rate", 0)
    for _ in range(40):
        if writer.read_clock(renewed)[1] == RatePlan(0, 0):
            break
        time.sleep(.025)
    assert writer.read_clock(renewed)[1] == RatePlan(0, 0)
    return renewed


def verify_close_while_opening():
    writer = AudioWriter()
    initial = writer.begin_observation(env)
    assert initial
    writer.close()
    native_open = writer.lib.ob_pw_open

    def interrupt(fd):
        connection = native_open(fd)
        assert connection
        writer.stop_admission()
        return connection

    with patch.object(writer.lib, "ob_pw_open", side_effect=interrupt):
        assert writer.begin_observation(env) is None
    assert writer.connection is None and writer.generation is None
    print("Fermeture pendant la reconstruction : nouvelle connexion libérée, aucune génération publiée.")


def verify_observer_monitor():
    """Real monitor deltas, removals and reconnection on a private Core."""
    monitor = GraphMonitor()

    def until(predicate):
        start = time.monotonic()
        for _ in range(60):
            objects = monitor.poll(env, time.monotonic())
            if objects is not None and predicate(objects):
                return (time.monotonic() - start) * 1000
            time.sleep(.025)
        raise AssertionError("Monitor did not converge")

    def has_node(objects, name):
        return any((obj.get("info") or {}).get("props", {}).get("node.name") == name for obj in objects)

    def clock(objects, value):
        return any(entry.get("key") == "clock.force-rate" and entry.get("value") == value
                   for obj in objects if obj.get("props", {}).get("metadata.name") == "settings"
                   for entry in obj.get("metadata", []))

    try:
        for iteration in range(2):
            with ExitStack() as stack:
                launch(stack, "pipewire", f"observer-core-{iteration}")
                wait_socket("pipewire-0")
                launch(stack, "wireplumber", f"observer-wp-{iteration}")
                wait_metadata("default")
                probe = Probe(stack, f"observer-probe-{iteration}")
                name = f"observer-{iteration}"
                probe.create("node", name)
                added = until(lambda objects: has_node(objects, name))
                process = monitor.process
                set_clock("rate", 48000)
                changed = until(lambda objects: clock(objects, 48000))
                assert monitor.process is process, "Explicit metadata delta restarted monitor"
                for rate in (0, 48000, 0, 96000, 0):
                    set_clock("rate", rate)
                burst = until(lambda objects: clock(objects, 0))
                probe.send("drop", name)
                removed = until(lambda objects: not has_node(objects, name))
                print(f"Monitor {iteration}: ajout {added:.1f} ms, horloge {changed:.1f} ms, "
                      f"rafale {burst:.1f} ms, retrait {removed:.1f} ms.")
            assert monitor.poll(env, time.monotonic()) is None
            assert process.poll() is not None and process.stdout.closed
        print("Monitor: deux Cores successifs, aucune ancienne entrée ni fuite de processus.")
    finally:
        monitor.close()


def main(executable=None):
    configure_wp()
    with ExitStack() as stack:
        launch(stack, "pipewire", "metadata-core")
        wait_socket("pipewire-0")
        wp = launch(stack, "wireplumber", "metadata-wp")
        wait_metadata("default")
        writer = AudioWriter()
        stack.callback(writer.close)
        target = target_for(writer, Probe(stack, "metadata-probe"))
        initial = writer.read_clock(target)
        assert initial[1] == RatePlan(0, 0)
        set_default("elsewhere")
        set_default("rate-node", subject=target.route.node_id)
        refused_before = False
        try:
            writer.write_clock(target, initial, "rate", 96000, validate=lambda: None)
        except WriteRefused:
            refused_before = True
        print("Défaut initial Core incompatible et entrée locale compatible, refus", refused_before)
        # Keep going so the reference run also checks the recovery defect.
        now = writer.read_clock(target)
        if now[1].rate:
            call("pw-metadata", "-n", "settings", "0", "clock.force-rate", "0")
        for malformed in (r'{"name\u0000suffix":"rate-node"}', r'{"name":"rate-node\u0000suffix"}',
                          '{"name":"rate-node","name":"ailleurs"}'):
            call("pw-metadata", "-n", "default", "0", "default.audio.sink", malformed, "Spa:String:JSON")
            observation = writer.read_clock(target)
            refuse(lambda: writer.write_clock(target, observation, "rate", 96000, validate=lambda: None))
            assert writer.read_clock(target) == observation
        set_default("rate-node")
        current = writer.read_clock(target)
        changed = writer.write_clock(target, current, "rate", 48000, validate=lambda: None)
        assert changed[1] == RatePlan(48000, 0)
        for value in (512, 0):
            set_clock("quantum", value)
        aba = writer.read_clock(target)
        assert aba[1] == changed[1] and aba[0] > changed[0]
        refuse(lambda: writer.write_clock(target, changed, "rate", 96000, validate=lambda: None))
        print(f"Changement puis retour à la valeur de départ : révision {changed[0]} → {aba[0]}, écriture refusée.")
        changed = aba
        refuse(lambda: writer.write_clock(target, changed, "rate", 96000,
                                         validate=lambda: set_default("elsewhere")))
        assert writer.read_clock(target) == changed
        set_default("rate-node")
        writer.clock_owner = ClockOwnership(target, changed)
        wp.terminate()
        wp.wait(timeout=5)
        wait_metadata("default", 0)
        absent_generation = writer.begin_observation(env)
        launch(stack, "wireplumber", "metadata-wp-new")
        wait_metadata("default")
        set_default("rate-node")
        renewed = writer.begin_observation(env)
        print("Après retrait puis retour de default", target.generation, absent_generation, renewed)
        assert len({target.generation, absent_generation, renewed}) == 3
        assert refused_before, "La garde native accepte un défaut initial incompatible."
        refuse(lambda: writer.write_clock(target, changed, "rate", 96000, validate=lambda: None))
        candidate = replace(target, generation=renewed)
        observation = writer.read_clock(candidate)
        assert observation[1] == RatePlan(48000, 0) and writer.clock_owner is None
        call("pw-metadata", "-n", "settings", "0", "clock.force-rate", "0")
        observed = writer.read_clock(candidate)
        assert writer.write_clock(candidate, observed, "rate", 96000,
                                  validate=lambda: None)[1] == RatePlan(96000, 0)
        print("Ancienne demande refusée et forçage préservé. Nouvelle écriture confirmée.")

        set_clock("rate", 0)
        verify_partial(writer, candidate)
        if executable:
            recovered = AudioWriter()
            stack.callback(recovered.close)
            candidate = replace(candidate, generation=recovered.begin_observation(env))
            verify_duplicate_and_settings(stack, recovered, candidate, executable)
        verify_close_while_opening()
    verify_observer_monitor()


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) == 2 else None)
