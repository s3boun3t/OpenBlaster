# SPDX-License-Identifier: GPL-2.0-only
"""Native mixer integration on the private lot 1A/1B fixture."""
from contextlib import ExitStack
import json
import os
import subprocess
import time

from audio_writer import AudioWriter, Operation, WriteRefused
from banc import Probe, RT, call, env, launch, obj, param, wait_socket


def refuse(action):
    try:
        action()
    except WriteRefused:
        return
    raise AssertionError("Une écriture périmée a été admise.")


def props(identity):
    return next(row for row in param(identity[0], "Props") if "mute" in row)


def assert_level(identity, gains, mute):
    values = props(identity)
    assert values["channelVolumes"] == list(gains) and values["mute"] is mute, values


def send(writer, generation, node, *, gains=None, muted=None, device=(0, 0), route=None):
    with writer.bound(generation, *node, *device) as connection:
        revision = writer.watch_mixer(connection, on_route=route is not None, watch_links=not device[1])
        writer.enqueue_mixer(connection, revision, route if route is not None else 0, 3,
                             gains=gains, muted=muted)
        writer.finish(connection)


def client_id():
    rows = json.loads(call("pw-dump").stdout)
    return next(row["id"] for row in rows if row["type"].endswith(":Client")
                and str(row["info"]["props"].get("application.process.id")) == str(os.getpid()))


def wait_destination(stream, name):
    for _ in range(60):
        rows = json.loads(call("pw-dump").stdout)
        destination = next((row["id"] for row in rows
                            if row.get("info", {}).get("props", {}).get("node.name") == name), None)
        active = {info["input-node-id"] for row in rows if row["type"].endswith(":Link")
                  for info in (row["info"],) if info["output-node-id"] == stream and info["state"] == "active"}
        if destination is not None and active == {destination}:
            return
        time.sleep(.025)
    raise AssertionError(f"Destination non confirmée : {name}")


def play_stream(stack, name, sink):
    process = subprocess.Popen(
        ["paplay", "--raw", "--channels=2", "--format=s16le", f"--device={sink}", f"--client-name={name}",
         f"--stream-name={name}", "/dev/zero"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    stack.callback(process.wait, 3)
    stack.callback(process.terminate)
    for _ in range(60):
        rows = json.loads(call("pw-dump").stdout)
        for row in rows:
            info = row.get("info", {})
            props_ = info.get("props", {})
            if (props_.get("media.name") == name and props_.get("media.class") == "Stream/Output/Audio"
                    and info.get("state") == "running"):
                return row["id"], props_["object.serial"]
        time.sleep(.025)
    raise AssertionError(f"Flux non connecté : {name}")


def check_software_mute(writer, generation, hub):
    # A real software sink and a synthetic ACP Device in the private graph.
    sink = next(row for row in json.loads(call("pw-dump").stdout)
                if row.get("info", {}).get("props", {}).get("node.name") == "mixer_dummy")
    identity = sink["id"], sink["info"]["props"]["object.serial"]
    device = hub.create("device", "soft-mute-device")
    call("pw-metadata", "-n", "default", "0", "default.audio.sink",
         json.dumps({"name": "mixer_dummy"}), "Spa:String:JSON")
    send(writer, generation, identity, gains=(.512, .125))
    call("pw-cli", "set-param", str(identity[0]), "Props", "{ softVolumes: [ 0.512 0.125 ] }")
    initial = param(device[0], "Route")
    for mute in (True, False):
        with writer.bound(generation, *identity, *device) as connection:
            revision = writer.watch_route(connection, Operation.SOFT_MUTE)
            writer.enqueue(connection, revision, Operation.SOFT_MUTE, 0, 3, float(mute), 0.)
            writer.finish(connection)
        values = props(identity)
        assert values["softMute"] is mute and values["mute"] is False
        assert values["softVolumes"] == values["channelVolumes"] == [.512, .125]
        assert param(device[0], "Route") == initial
        print("RCA simulation", mute, values["softVolumes"], "route intacte")
    with writer.bound(generation, *identity, *device) as connection:
        revision = writer.watch_route(connection, Operation.SOFT_MUTE)
        call("pw-cli", "set-param", str(identity[0]), "Props", "{ softVolumes: [ 0.512 0.25 ] }")
        refuse(lambda: writer.enqueue(connection, revision, Operation.SOFT_MUTE, 0, 3, 1., 0.))
        assert props(identity)["softMute"] is False
        assert props(identity)["softVolumes"] == [.512, .25]
    with writer.bound(generation, *identity, *device) as connection:
        revision = writer.watch_route(connection, Operation.SOFT_MUTE)
        call("pw-cli", "set-param", str(device[0]), "Route", "{ index: 7, device: 3 }")
        assert param(device[0], "Route")[0]["index"] == 7
        refuse(lambda: writer.enqueue(connection, revision, Operation.SOFT_MUTE, 0, 3, 1., 0.))
        assert props(identity)["softMute"] is False
    print("RCA : gain concurrent et changement de route préservés.")


def check_monitor(destination):
    import gi
    gi.require_version("Gtk", "4.0")
    from recording_meter import PlaybackMonitor, meter_arguments

    target = PlaybackMonitor("fixture", destination[1], "optical_out", 6)
    with subprocess.Popen(meter_arguments(target), env=env, stdout=subprocess.DEVNULL) as process:
        try:
            for _ in range(60):
                rows = json.loads(call("pw-dump").stdout)
                meters = {r["id"] for r in rows if r["type"].endswith(":Node")
                          and str(r["info"]["props"].get("openblaster.meter")).lower() == "true"}
                sources = [r["info"]["output-node-id"] for r in rows if r["type"].endswith(":Link")
                           and r["info"]["input-node-id"] in meters and r["info"]["state"] == "active"]
                if len(meters) == 1 and sources == [destination[0]] * 2:
                    print("Moniteur S/PDIF simulé : deux liens actifs depuis la seule sortie hors défaut.")
                    return
                time.sleep(.025)
            raise AssertionError((meters, sources))
        finally:
            process.terminate()


def check_surround_monitor():
    """Verify six named channels through PipeWire, including a reordered sink."""
    import math
    import struct
    from unittest.mock import patch

    import gi
    gi.require_version("Gtk", "4.0")
    from recording_meter import GLib, PlaybackMonitor, RecordingMeter

    layout = ("FL", "FR", "FC", "LFE", "RL", "RR")
    amplitudes = (16000, 8000, 4000, 2000, 1000, 500)
    name = "ae9_surround_fixture"
    call("pw-cli", "create-node", "adapter",
         "{ factory.name=support.null-audio-sink media.class=Audio/Sink "
         f"node.name={name} audio.position=[ FL FR RL RR FC LFE ] object.linger=true }}")

    def wait_for(predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            rows = json.loads(call("pw-dump").stdout)
            result = predicate(rows)
            if result:
                return result
            time.sleep(.025)
        raise AssertionError("Surround monitor qualification timed out")

    sink = wait_for(lambda rows: next((row for row in rows
        if row.get("info", {}).get("props", {}).get("node.name") == name), None))
    serial = sink["info"]["props"]["object.serial"]
    target = PlaybackMonitor("fixture", serial, name, 6, channels=layout)
    meter = RecordingMeter(lambda: None)
    # A generated test tone lives only in the private sandbox's temporary
    # filesystem and never comes from a user's audio source.
    tone = RT / "surround-tone.raw"
    period = b"".join(struct.pack("<6h", *(round(a * math.sin(math.tau * i / 48))
                                             for a in amplitudes)) for i in range(48))
    tone.write_bytes(period * 8000)
    playback = None
    try:
        playback = subprocess.Popen(["pw-play", "--raw", "--target", str(serial),
            "--rate", "48000", "--channels", "6", "--channel-map", ",".join(layout),
            "--format", "s16", "-P", "{ stream.dont-remix=true node.dont-fallback=true }", str(tone)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda rows: any(row["id"] == sink["id"] and row["info"]["state"] == "running"
                                  for row in rows))
        with patch.dict(os.environ, env):
            meter.follow(target)
        assert meter.process

        def reader_links(rows):
            readers = [row for row in rows if row["type"].endswith(":Node")
                       and row["info"]["props"].get("openblaster.meter")]
            if len(readers) != 1:
                return None
            reader = readers[0]
            formats = reader["info"].get("params", {}).get("Format", [])
            if not formats:
                return None
            ports = {row["id"]: row["info"]["props"].get("audio.channel")
                     for row in rows if row["type"].endswith(":Port")}
            links = [(row["info"]["output-node-id"], ports.get(row["info"]["output-port-id"]),
                      ports.get(row["info"]["input-port-id"]))
                     for row in rows if row["type"].endswith(":Link")
                     and row["info"]["input-node-id"] == reader["id"] and row["info"]["state"] == "active"]
            if len(links) != 6:
                return None
            assert formats[0]["position"] == list(layout), formats
            assert set(links) == {(sink["id"], channel, channel) for channel in layout}, links
            return links

        links = wait_for(reader_links)
        levels = wait_for(lambda _: meter.levels if meter.levels and all(map(math.isfinite, meter.levels)) else None)
        assert len(levels) == 6
        for amplitude, level in zip(amplitudes, levels):
            assert abs((level - levels[0]) - 20 * math.log10(amplitude / amplitudes[0])) < 1., levels
        print("Moniteur 5.1 privé :", links, "crêtes dBFS", tuple(round(level, 2) for level in levels), flush=True)
    finally:
        meter.stop()
        if playback is not None and playback.poll() is None:
            playback.terminate()
            playback.wait(timeout=3)
        tone.unlink()
        call("pw-cli", "destroy", str(sink["id"]))
    wait_for(lambda rows: not any(row["type"].endswith(":Node")
                                  and row["info"]["props"].get("openblaster.meter") for row in rows))
    assert not meter.process and not meter.watchdog and not meter.retry_timer
    print("Moniteur 5.1 privé : lecteur et temporisateurs retirés.", flush=True)


def check_ae9_capture_monitor():
    import gi
    from unittest.mock import patch

    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib
    from recording_meter import CaptureTarget, RecordingMeter, meter_arguments

    def wait_for(predicate):
        deadline = time.monotonic() + 4
        context = GLib.MainContext.default()
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            rows = json.loads(call("pw-dump").stdout)
            if result := predicate(rows):
                return result
            time.sleep(.025)
        raise AssertionError("État du lecteur AE-9 non confirmé")

    def named(rows, name):
        return next((row for row in rows
                     if row.get("info", {}).get("props", {}).get("node.name") == name), None)

    def readers(rows, token):
        return {r["id"] for r in rows if r["type"].endswith(":Node")
                and r["info"]["props"].get("openblaster.capture.token") == token}

    def links(rows, token):
        ids = readers(rows, token)
        return [r["info"] for r in rows if r["type"].endswith(":Link")
                and r["info"]["input-node-id"] in ids]

    def linked(rows, token):
        ports = {r["id"]: r["info"]["props"] for r in rows if r["type"].endswith(":Port")}
        active = links(rows, token)
        pair = {(ports[link["output-port-id"]]["audio.channel"],
                 ports[link["input-port-id"]]["audio.channel"]) for link in active}
        return (len(active) == 2 and pair == {("FL", "FL"), ("FR", "FR")}
                and all(link["output-node-id"] == ident and link["state"] == "active" for link in active))

    def default_source():
        return call("pactl", "get-default-source").stdout.strip()

    name, other = "ae9_capture_fixture", "ae9_other_source"
    with ExitStack() as stack:
        for node in (name, other):
            call("pw-cli", "create-node", "adapter",
                 "{ factory.name=support.null-audio-sink media.class=Audio/Source/Virtual "
                 f"node.name={node} audio.position=[ FL FR ] object.linger=true }}")
            row = wait_for(lambda rows: named(rows, node))
            stack.callback(call, "pw-cli", "destroy", str(row["id"]))
        saved = default_source()
        if saved:
            stack.callback(call, "pactl", "set-default-source", saved)
        call("pactl", "set-default-source", other)
        assert default_source() == other
        source = wait_for(lambda rows: named(rows, name) if named(rows, name)["info"]["state"] == "suspended" else None)
        ident, serial = source["id"], source["info"]["props"]["object.serial"]
        target = CaptureTarget("fixture", "fixture", "mic", ident, serial, model="ae9")
        meter = RecordingMeter(lambda: None)
        with patch.dict(os.environ, env):
            meter.start(target)
        token = meter.capture_token
        try:
            assert meter.process and token
            wait_for(lambda rows: linked(rows, token))
            wait_for(lambda rows: named(rows, name)["info"]["state"] == "running")
            assert meter.levels is None
            meter.confirm_capture(True)
            assert wait_for(lambda _: meter.levels) == (float("-inf"),) * 2
            assert default_source() == other
        finally:
            meter.stop()
            wait_for(lambda rows: not meter.retiring and (not token or not readers(rows, token)))
        assert not meter.trace
        wait_for(lambda rows: named(rows, name)["info"]["state"] in ("idle", "suspended"))

        with subprocess.Popen(("pw-record", "--target", str(serial), "--raw", "-"),
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as other_client:
            try:
                wait_for(lambda rows: named(rows, name)["info"]["state"] == "running")
                with subprocess.Popen(meter_arguments(target, "acm-test"), env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as reader:
                    try:
                        wait_for(lambda rows: linked(rows, "acm-test"))
                    finally:
                        reader.terminate()
                        reader.wait(timeout=3)
                wait_for(lambda rows: not readers(rows, "acm-test"))
                assert named(json.loads(call("pw-dump").stdout), name)["info"]["state"] == "running"
                assert other_client.poll() is None
            finally:
                other_client.terminate()
                other_client.wait(timeout=3)

        missing = CaptureTarget("fixture", "fixture", "mic", ident, serial + 1_000_000, model="ae9")
        with subprocess.Popen(meter_arguments(missing, "acm-missing"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as reader:
            try:
                deadline = time.monotonic() + .6
                while reader.poll() is None and time.monotonic() < deadline:
                    assert not links(json.loads(call("pw-dump").stdout), "acm-missing")
                    time.sleep(.025)
            finally:
                if reader.poll() is None:
                    reader.terminate()
                reader.wait(timeout=3)
        wait_for(lambda rows: not readers(rows, "acm-missing"))
        assert default_source() == other
    print("Capture AE-9 virtuelle : source suspendue réveillée, FL/FR et silence, "
          "défaut et client tiers conservés, aucun repli sur série absente, lecteur retiré.")


def measure_optical_gain(writer, generation, device):
    """Feed a stereo tone into a virtual sink and measure downstream of its software volume."""
    import math
    import struct

    def start(stack, *args):
        process = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.callback(process.wait, 3)
        stack.callback(process.terminate)

    with ExitStack() as stack:
        start(stack, "pw-loopback", "-i", "media.class=Audio/Sink node.name=test_optical",
              "-P", "mixer_other", "-c", "2")
        for _ in range(60):
            rows = json.loads(call("pw-dump").stdout)
            node = next((r for r in rows if r.get("info", {}).get("props", {}).get("node.name") == "test_optical"), None)
            if node:
                break
            time.sleep(.025)
        assert node
        dest = node["id"], node["info"]["props"]["object.serial"]
        tone = RT / "tone.raw"
        period = (round(8000 * math.sin(math.tau * i / 48)) for i in range(48))
        tone.write_bytes(b"".join(struct.pack("<hh", sample, sample) for sample in period) * 30000)
        start(stack, "paplay", "--raw", "--channels=2", "--format=s16le", "--rate=48000",
              "--device=test_optical", str(tone))
        time.sleep(.4)

        def measure(label, expected):
            time.sleep(.15)
            data = subprocess.run(["timeout", ".45", "parec", "--device=mixer_other.monitor", "--raw",
                                   "--rate=48000", "--format=s16le", "--channels=2", "--latency-msec=20"],
                                  env=env, capture_output=True, timeout=3).stdout
            assert len(data) >= 19200, len(data)
            frames = list(struct.iter_unpack("<hh", data[-19200:]))
            peak = tuple(max(abs(v) for v in channel) for channel in zip(*frames))
            values = props(dest)
            pulse = call("pactl", "get-sink-volume", "test_optical").stdout.splitlines()[0]
            wp = call("wpctl", "get-volume", str(dest[0])).stdout.strip()
            print(label, values["channelVolumes"], values["softVolumes"], pulse, wp, peak, flush=True)
            advertised = math.cbrt(max(values["channelVolumes"]))
            assert f"{round(100 * advertised)}%" in pulse and f"{advertised:.2f}" in wp
            assert all(abs(v - round(8000 * g)) <= 2 for v, g in zip(peak, expected)), (peak, expected)
            return values

        def sync(left, right):
            with writer.bound(generation, *dest, *device) as connection:
                revision = writer.watch_route(connection, Operation.OPTICAL_GAIN)
                writer.enqueue(connection, revision, Operation.OPTICAL_GAIN, "mixer_dummy", "test_optical", left, right)
                writer.finish(connection)

        sync(1., 1.)
        measure("unity", (1., 1.))
        call("pw-cli", "set-param", str(dest[0]), "Props", "{ softVolumes: [ 0.94118 0.94118 ] }")
        divergent = measure("ZxR", (.94118, .94118))
        assert divergent["channelVolumes"] == [1., 1.] and divergent["softVolumes"] == [.94118, .94118]
        sync(.94118, .94118)
        equal = measure("writer-same", (.94118, .94118))
        assert equal["channelVolumes"] == equal["softVolumes"] == [.94118, .94118]
        # Same published values as above, but this time channelVolumes changed last.
        call("pw-cli", "set-param", str(dest[0]), "Props", "{ channelVolumes: [ 1.0 1.0 ] }")
        reverse = measure("ZxR-reverse", (1., 1.))
        assert all(reverse[k] == divergent[k] for k in ("channelVolumes", "softVolumes", "mute", "softMute"))
        sync(1., 1.)
        call("pw-cli", "set-param", str(dest[0]), "Props", "{ softVolumes: [ 0.5 0.25 ] }")
        measure("soft-only", (.5, .25))
        sync(.5, .25)
        measure("writer-asym", (.5, .25))
        sync(.25, .125)
        measure("writer-half", (.25, .125))
        sync(.512, .125)
        equal = measure("writer", (.512, .125))
        assert equal["channelVolumes"] == equal["softVolumes"] == [.512, .125]
        with writer.bound(generation, *dest, *device) as connection:
            revision = writer.watch_route(connection, Operation.OPTICAL_GAIN)
            call("pw-cli", "set-param", str(dest[0]), "Props", "{ channelVolumes: [ 1.0 1.0 ] }")
            refuse(lambda: writer.enqueue(connection, revision, Operation.OPTICAL_GAIN,
                                          "mixer_dummy", "test_optical", .25, .25))
        changed = measure("channel-only", (1., 1.))
        assert changed["channelVolumes"] == [1., 1.] and changed["softVolumes"] == [.512, .125]
        sync(.5, .25)
        initial = props(dest)

        def mute(value):
            with writer.bound(generation, *dest, *device) as connection:
                revision = writer.watch_route(connection, Operation.OPTICAL_MUTE)
                writer.enqueue(connection, revision, Operation.OPTICAL_MUTE,
                               "mixer_dummy", "test_optical", float(value), 0.)
                writer.finish(connection)

        for value, signal in ((True, (0., 0.)), (False, (.5, .25))):
            mute(value)
            relu = measure(f"optical-mute-{value}", signal)
            assert relu["mute"] is relu["softMute"] is value
            assert all(relu[key] == initial[key] for key in ("channelVolumes", "softVolumes"))
        with writer.bound(generation, *dest, *device) as connection:
            revision = writer.watch_route(connection, Operation.OPTICAL_MUTE)
            call("pw-cli", "set-param", str(dest[0]), "Props", "{ softVolumes: [ 0.25 0.125 ] }")
            refuse(lambda: writer.enqueue(connection, revision, Operation.OPTICAL_MUTE,
                                          "mixer_dummy", "test_optical", 1., 0.))
            assert props(dest)["mute"] is False
            assert props(dest)["softVolumes"] == [.25, .125]


def check_optical(writer, generation, hub):
    device = hub.create("device", "optical-acp")
    names = ("mixer_dummy", "mixer_other")
    rows = json.loads(call("pw-dump").stdout)
    nodes = {p["node.name"]: (row["id"], p["object.serial"]) for row in rows
             if (p := row.get("info", {}).get("props", {})).get("node.name") in names}
    for old, new in (names, names[::-1]):
        dest = nodes[new]
        before = props(dest)
        with writer.bound(generation, *dest, *device) as connection:
            revision = writer.watch_route(connection, Operation.SET_DEFAULT)
            writer.enqueue(connection, revision, Operation.SET_DEFAULT, old, new)
            writer.finish(connection)
        for _ in range(50):
            if call("pactl", "get-default-sink").stdout.strip() == new:
                break
            time.sleep(.025)
        else:
            raise AssertionError(call("pw-metadata", "-n", "default").stdout)
        assert before == props(dest)
    dest = nodes[names[1]]
    check_monitor(dest)
    measure_optical_gain(writer, generation, device)
    with writer.bound(generation, *dest, *device) as connection:
        revision = writer.watch_route(connection, Operation.OPTICAL_GAIN)
        writer.enqueue(connection, revision, Operation.OPTICAL_GAIN, *names, .512, .125)
        writer.finish(connection)
    assert props(dest)["softVolumes"] == props(dest)["channelVolumes"] == [.512, .125]
    with writer.bound(generation, *dest, *device) as connection:
        revision = writer.watch_route(connection, Operation.OPTICAL_GAIN)
        call("pw-cli", "set-param", str(dest[0]), "Props", "{ softVolumes: [ 0.512 0.25 ] }")
        refuse(lambda: writer.enqueue(connection, revision, Operation.OPTICAL_GAIN, *names, .125, .125))
        assert props(dest)["softVolumes"] == [.512, .25]
    print("S/PDIF simulation : défaut aller-retour sans gain transféré et volume du second nœud confirmés.")


def main():
    conf = RT / "config/wireplumber/wireplumber.conf.d"
    conf.mkdir(parents=True)
    (conf / "99-private.conf").write_text(
        "wireplumber.profiles = { main = { monitor.alsa = disabled monitor.bluez = disabled "
        "monitor.v4l2 = disabled monitor.libcamera = disabled } }\n")
    writer = AudioWriter()
    drain = AudioWriter()
    try:
        with ExitStack() as stack:
            launch(stack, "pipewire", "pipewire")
            wait_socket("pipewire-0")
            wireplumber = launch(stack, "wireplumber", "wireplumber")
            launch(stack, "pipewire-pulse", "pulse")
            wait_socket("pulse/native")
            hub = Probe(stack, "hub")
            call("pactl", "load-module", "module-null-sink", "sink_name=mixer_dummy")
            a = play_stream(stack, "test-2c-a", "mixer_dummy")
            b = play_stream(stack, "test-2c-b", "mixer_dummy")
            generation = writer.begin_observation(env)
            assert generation

            check_software_mute(writer, generation, hub)

            send(writer, generation, a, gains=(.125, .0625))
            send(writer, generation, b, muted=True)
            assert_level(a, (.125, .0625), False)
            assert_level(b, (1., 1.), True)
            print("Deux flux PulseAudio distincts : volumes, balance et sourdines isolés.")

            # Use the same PulseAudio path as an external desktop mixer.
            with writer.bound(generation, *a) as connection:
                revision = writer.watch_mixer(connection, on_route=False, watch_links=True)
                call("pactl", "set-sink-input-mute", str(a[1]), "1")
                assert_level(a, (.125, .0625), True)
                refuse(lambda: writer.enqueue_mixer(connection, revision, 0, 0, gains=(.25, .125), muted=None))
            assert_level(a, (.125, .0625), True)
            print("Modification PulseAudio concurrente préservée avant l’envoi.")

            call("pactl", "load-module", "module-null-sink", "sink_name=mixer_other")
            with writer.bound(generation, *a) as connection:
                revision = writer.watch_mixer(connection, on_route=False, watch_links=True)
                call("pactl", "move-sink-input", str(a[1]), "mixer_other")
                wait_destination(a[0], "mixer_other")
                refuse(lambda: writer.enqueue_mixer(connection, revision, 0, 0, gains=None, muted=False))
            assert_level(a, (.125, .0625), True)
            print("Changement de destination du même flux : écriture refusée.")

            check_optical(writer, generation, hub)
            check_ae9_capture_monitor()
            check_surround_monitor()
            # Bind a synthetic Device and the real null sink. The stand-in
            # ioctl must not run when an incoming stream leaves that sink.
            rows = json.loads(call("pw-dump").stdout)
            sink = next(row for row in rows
                        if row.get("info", {}).get("props", {}).get("node.name") == "mixer_dummy")
            sink_identity = sink["id"], sink["info"]["props"]["object.serial"]
            playback_device = hub.create("device", "mixer-playback-device")
            emissions = []
            with writer.bound(generation, *sink_identity, *playback_device) as connection:
                revision = writer.watch_mixer(connection, on_route=True, watch_links=True)
                # Switch identity after binding. Only a stand-in ioctl is available.
                writer.check_card_identity(("ae9", "AE9", 2, "fixture", None, None, None))
                refuse(lambda: writer.write_alsa_bound(
                    connection, revision, generation, False, emissions.append, "AE9"))
                assert not emissions
                print("AE-9 après liaison privée, zéro émission.")
                writer.invalidate_card()
            generation = writer.generation
            with writer.bound(generation, *sink_identity, *playback_device) as connection:
                revision = writer.watch_mixer(connection, on_route=True, watch_links=True)
                writer.write_alsa_bound(connection, revision, generation, False, emissions.append, "nominal")
                call("pactl", "move-sink-input", str(b[1]), "mixer_other")
                wait_destination(b[0], "mixer_other")
                refuse(lambda: writer.write_alsa_bound(
                    connection, revision, generation, False, emissions.append, "périmé"))
            assert emissions == ["nominal"]
            print("Lien entrant retiré de la sortie liée : aucun envoi ALSA périmé.")

            with writer.bound(generation, *b) as connection:
                revision = writer.watch_mixer(connection, on_route=False, watch_links=True)
                call("pw-cli", "permissions", str(client_id()), str(b[0]), "r-x")
                refuse(lambda: writer.enqueue_mixer(connection, revision, 0, 0, gains=None, muted=False))
            assert_level(b, (1., 1.), True)
            print("Permissions retirées sur le client lié : écriture refusée.")

            watched = hub.create("node", "mixer-watched")
            with writer.bound(generation, *watched) as connection:
                revision = writer.watch_mixer(connection, on_route=False, watch_links=True)
                hub.send("drop", "mixer-watched")
                decoy = hub.create("node", "mixer-decoy")
                assert decoy[0] == watched[0] and decoy[1] != watched[1], (watched, decoy)
                level = props(decoy)
                refuse(lambda: writer.enqueue_mixer(connection, revision, 0, 0, gains=None, muted=True))
            refuse(lambda: send(writer, generation, watched, muted=True))
            assert props(decoy) == level
            print("Cible supprimée et identifiant recyclé avant/après liaison : leurre intact.")

            before_close = drain.begin_observation(env)
            with drain.bound(before_close, *a) as connection:
                revision = drain.watch_mixer(connection, on_route=False, watch_links=True)
                drain.stop_admission()
                refuse(lambda: drain.enqueue_mixer(connection, revision, 0, 0, gains=None, muted=False))
            assert_level(a, (.125, .0625), True)
            print("Fermeture entre observation et écriture : aucun envoi.")

            # The synthetic Device has no ACP mixer or corresponding sink. Isolate
            # the native Route POD from session policy reselecting its fake route.
            wireplumber.terminate()
            wireplumber.wait(timeout=3)
            route_generation = writer.begin_observation(env)
            assert route_generation and route_generation != generation
            device = hub.create("device", "mixer-route")
            node = hub.create("node", "mixer-route-node")
            refuse(lambda: send(writer, generation, node, gains=(.125, .0625), device=device, route=0))
            send(writer, route_generation, node, gains=(.125, .0625), device=device, route=0)
            gains = (.125, .0625, .03125, .015625, .0078125, .00390625)
            send(writer, route_generation, node, gains=gains, device=device, route=0)
            send(writer, route_generation, node, muted=True, device=device, route=0)
            route_props = param(device[0], "Route")[0]["props"]
            # pw-dump serializes float values to six decimal places.
            observed = route_props["channelVolumes"]
            assert len(observed) == len(gains) and all(abs(a - b) <= 0.00000051
                                                       for a, b in zip(observed, gains)), route_props
            assert route_props["mute"] is True, route_props
            print("Six volumes distincts et sourdine ACP confirmés sur le Device lié.")

        with ExitStack() as stack:
            launch(stack, "pipewire", "pipewire-restart")
            wait_socket("pipewire-0")
            hub = Probe(stack, "restart")
            new_generation = writer.begin_observation(env)
            assert new_generation and new_generation != generation
            node = hub.create("node", "mixer-new")
            assert obj(node[0])["info"]["props"]["object.serial"] == node[1]
            refuse(lambda: send(writer, generation, node, muted=True))
            print("Redémarrage PipeWire : génération précédente refusée.")
    finally:
        drain.close()
        writer.close()


if __name__ == "__main__":
    main()
