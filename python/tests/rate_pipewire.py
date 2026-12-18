# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the native clock transport on the isolated lot 1A server."""
from contextlib import ExitStack
from dataclasses import replace
import json
import re
import time

from audio_writer import AudioWriter
from banc import Probe, RT, call, env, launch, wait_socket
from mixer_pipewire import client_id, refuse
from rate_preferences import RatePlan
from test_write_safety import state


def configure_wp():
    conf = RT / "config/wireplumber/wireplumber.conf.d"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "99-test.conf").write_text(
        "wireplumber.profiles = { main = { metadata.default = required monitor.alsa = disabled "
        "monitor.bluez = disabled monitor.v4l2 = disabled monitor.libcamera = disabled } }\n")


def metadata_ids(name):
    listing = call("pw-metadata", "-l").stdout
    return tuple(map(int, re.findall(rf'^Found "{name}" metadata (\d+)$', listing, re.M)))


def wait_metadata(name, count=1):
    for _ in range(80):
        ids = metadata_ids(name)
        if len(ids) == count:
            return ids
        time.sleep(.05)
    raise RuntimeError((name, count, ids))


def set_default(name, *, subject=0):
    call("pw-metadata", "-n", "default", str(subject), "default.audio.sink",
         json.dumps({"name": name}), "Spa:String:JSON")


def target_for(writer, probe):
    node, serial = probe.create("node", "rate-node")
    device, device_serial = probe.create("device", "rate-device")
    snapshot = state(generation=writer.begin_observation(env))
    route = replace(snapshot.session.playback_route, node_id=node, serial=serial,
                    device_id=device, device_serial=device_serial)
    return replace(snapshot, session=replace(snapshot.session, playback_route=route)).playback_target()


def verify_zxr_persistence():
    """Real isolated Cores and clock transport, synthetic PCI/ALSA and route."""
    import os
    from unittest.mock import patch
    import audio
    import rate_preferences as rates
    from test_rate_preferences import zxr

    writer = AudioWriter()
    previous = None
    pref = rates.Preference(192000, 128, True)
    try:
        for index in range(3):
            with ExitStack() as stack, patch.dict(os.environ, XDG_CONFIG_HOME=env["XDG_CONFIG_HOME"]):
                launch(stack, "pipewire", f"persistent-{index}")
                wait_socket("pipewire-0")
                launch(stack, "wireplumber", f"persistent-wp-{index}")
                wait_metadata("default")
                target = target_for(writer, Probe(stack, f"persistent-hub-{index}"))
                set_default("rate-node")
                if previous:
                    assert target.generation != previous.generation
                    refuse(lambda: writer.read_clock(previous))
                previous = target
                base = zxr("Direct", generation=target.generation)
                route = replace(target.route, name=base.session.playback_route.name)
                key = audio.rate_card_key(base.card)

                def observe():
                    objects = json.loads(call("pw-dump").stdout)
                    settings, = [obj for obj in objects if obj["type"].endswith(":Metadata")
                                 and obj["props"].get("metadata.name") == "settings"]
                    values = {row["key"]: row["value"] for row in settings["metadata"] if row["subject"] == 0}
                    clock = rates.graph_clock(values)
                    assert clock, values
                    observation = writer.read_clock(target)
                    assert observation[1] == RatePlan(clock.forced_rate, clock.forced_quantum)
                    return replace(base, session=replace(base.session, playback_route=route, graph_clock=clock),
                                   clock_observation=observation, clock_owner=writer.clock_owner,
                                   core_generation=writer.core_generation, rate_policy=rates.policy_for(key))

                def apply(sample, choice, restoring=False):
                    with patch.object(audio, "observe", side_effect=observe):
                        fresh, message = writer.run(audio.change_playback_rate, sample.playback_target(), choice,
                                                    approved_plan=audio.rate_consent(sample, choice),
                                                    restoring=restoring)
                    print(index, message, fresh.session.graph_clock)
                    return fresh

                initial = observe()
                print("Core", target.generation, initial.session.graph_clock)
                assert initial.clock_observation[1] == RatePlan(0, 0)
                if index == 0:
                    original = initial.session.graph_clock.allowed_rates
                    saved = apply(initial, pref)
                    assert saved.rate_policy.owned and saved.rate_policy.preference == pref
                elif index == 1:
                    assert initial.session.graph_clock.allowed_rates == rates.ZXR_DIRECT
                    assert audio.startup_rate_plan(initial, pref) == RatePlan(192000, 128)
                    restored = apply(initial, pref, restoring=True)
                    assert restored.clock_observation[1] == RatePlan(192000, 128)
                    released = apply(restored, rates.Preference())
                    assert released.clock_observation[1] == RatePlan(0, 0)
                    assert not released.rate_policy.owned
                    for quantum in (512, 256, 128):
                        call("pw-metadata", "-n", "settings", "0", "clock.force-quantum", "1024")
                        start = observe()
                        choice = rates.Preference(0 if quantum == 512 else 192000, quantum, True)
                        consent = audio.rate_consent(start, choice)
                        assert consent.replace_forcing and consent.plan == RatePlan(choice.rate, quantum)
                        with patch.object(audio, "observe", side_effect=observe):
                            refused, _ = writer.run(audio.change_playback_rate, start.playback_target(),
                                                    choice, approved_plan=consent)
                            assert refused.clock_observation == start.clock_observation
                            confirmed, message = writer.run(
                                audio.change_playback_rate, start.playback_target(), choice,
                                approved_plan=consent, replace_forcing=True)
                        assert confirmed.clock_observation[1] == consent.plan, message
                        assert confirmed.rate_policy == start.rate_policy and writer.clock_owner is None
                    print("ZxR : 1024 → 512, 256 et 128 relus avec autorisation ponctuelle, sans nouvel accord persistant.")
                else:
                    assert initial.session.graph_clock.allowed_rates == original
                    assert audio.startup_rate_plan(initial, pref) is None
                    print("ZxR : persistance, restauration et révocation confirmées après deux redémarrages.")
    finally:
        writer.close()


def main():
    configure_wp()
    verify_zxr_persistence()
    writer = AudioWriter()

    def write(target, expected, key, value, *, validate=lambda: None):
        return writer.write_clock(target, expected, key, value, validate=validate)

    try:
        with ExitStack() as stack:
            launch(stack, "pipewire", "rate-pipewire")
            wait_socket("pipewire-0")
            launch(stack, "wireplumber", "rate-wp")
            wait_metadata("default")
            hub = Probe(stack, "rate-hub")
            target = target_for(writer, hub)
            set_default("rate-node")
            initial = writer.read_clock(target)
            assert initial[1] == RatePlan(0, 0), initial
            quantum = write(target, initial, "quantum", 1024)
            assert quantum == (initial[0] + 1, RatePlan(0, 1024)), quantum
            high = write(target, quantum, "rate", 192000)
            assert high == (quantum[0] + 1, RatePlan(192000, 1024)), high
            down = write(target, high, "rate", 96000)
            assert down == (high[0] + 1, RatePlan(96000, 1024)), down
            print("Forçages de fréquence et de quantum, confirmés par la métadonnée liée.")

            route = target.route
            with writer.bound(target.generation, route.node_id, route.serial,
                              route.device_id, route.device_serial) as connection:
                revision = writer.watch_mixer(connection, on_route=True, watch_links=False)
                sent = []

                def switch():
                    writer.write_alsa_bound(connection, revision, target.generation, True,
                                            sent.append, "Direct", expected_clock=down)

                switch()
                call("pw-metadata", "-n", "settings", "0", "clock.force-quantum", "512")
                refuse(switch)
                assert sent == ["Direct"]
                print("Horloge modifiée avant bascule ALSA : seule la commande témoin a été admise.")
            refuse(lambda: write(target, down, "rate", 192000))
            external = writer.read_clock(target)
            assert external[1] == RatePlan(96000, 512), external
            print("Modification externe entre deux écritures préservée.")

            def change_profile():
                call("pw-cli", "set-param", str(target.route.device_id), "Profile", "{ index: 4 }")

            refuse(lambda: write(target, external, "rate", 192000, validate=change_profile))
            assert writer.read_clock(target) == external
            print("Profil modifié sur le même Device lié : aucune écriture de fréquence.")

            hub.send("drop", "rate-node")
            decoy, serial = hub.create("node", "rate-decoy")
            assert decoy == target.route.node_id and serial != target.route.serial
            refuse(lambda: write(target, external, "rate", 192000))
            assert writer.read_clock(target) == external
            print("Nœud disparu et identifiant recyclé : aucune écriture de fréquence.")

            route = replace(target.route, node_id=decoy, serial=serial)
            permission_target = replace(target, route=route)
            set_default("rate-decoy")
            settings_id = next(line.split()[-1] for line in call("pw-metadata", "-n", "settings", "0").stdout.splitlines()
                               if line.startswith('Found "settings" metadata'))
            call("pw-cli", "permissions", str(client_id()), settings_id, "r-x")
            refuse(lambda: write(permission_target, external, "rate", 192000))
            settings = call("pw-metadata", "-n", "settings", "0").stdout
            assert "'clock.force-rate' value:'96000'" in settings, settings
            print("Retrait du droit d’écriture du client sur settings : horloge préservée.")

        with ExitStack() as stack:
            launch(stack, "pipewire", "rate-reconnection")
            wait_socket("pipewire-0")
            launch(stack, "wireplumber", "rate-wp-reconnected")
            wait_metadata("default")
            reconnected = target_for(writer, Probe(stack, "rate-reconnection-hub"))
            assert reconnected.generation != target.generation
            refuse(lambda: write(target, external, "rate", 192000))
            restored = writer.read_clock(reconnected)
            assert restored[1] == RatePlan(0, 0)
            set_default("rate-node")
            writer.stop_admission()
            refuse(lambda: write(reconnected, restored, "rate", 192000))
            print("Ancienne génération et fermeture : aucune écriture de fréquence.")
    finally:
        writer.close()


if __name__ == "__main__":
    main()
