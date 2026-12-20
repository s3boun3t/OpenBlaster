# SPDX-License-Identifier: GPL-2.0-only
"""Route/Profile admission against the private lot 1A device and two clients."""
from contextlib import ExitStack
import ctypes
import os
import sys

from audio_writer import AudioWriter, Operation, WriteRefused
from banc import Probe, RT, call, env, event, launch, param, wait_socket
from rate_pipewire import configure_wp, set_default, wait_metadata


def main():
    before_fix = "--a0" in sys.argv
    configure_wp()
    writer = AudioWriter()
    try:
        with ExitStack() as stack:
            launch(stack, "pipewire", "pipewire")
            wait_socket("pipewire-0")
            assert str(RT).startswith("/tmp/open-blaster-lot1a.") and not os.path.exists("/dev/snd")
            launch(stack, "wireplumber", "wp")
            wait_metadata("default")
            hub = Probe(stack, "hub")
            node = hub.create("node", "route-sink")
            device = hub.create("device", "route-device")
            set_default("route-sink")
            generation = writer.begin_observation(env)
            assert generation is not None
            trace = getattr(writer.lib, "ob_test_route_revision", None)
            if trace:
                trace.restype, trace.argtypes = ctypes.c_uint64, [ctypes.c_void_p]

            def deliveries():
                return (RT / "hub.log").read_text().count("fixture route-device ")

            def mutate(what, index):
                call("pw-cli", "set-param", str(device[0]), what, f"{{ index: {index}, device: 3 }}")
                assert param(device[0], what)[0]["index"] == index

            def enqueue(connection, revision, operation, index, values):
                if before_fix:
                    writer.enqueue(connection, operation, index, 3, *values)
                else:
                    writer.enqueue(connection, revision, operation, index, 3, *values)
                writer.finish(connection)

            for operation, index, values, concurrent, alternate in (
                (Operation.ROUTE, 2, (0., 0.), "Route", 7),
                (Operation.PROFILE, 6, (0., 0.), "Profile", 0),
                (Operation.VOLUME, 0, (.125, .216), "Profile", 6),
                (Operation.MUTE, 0, (1., 0.), "Route", 7),
            ):
                with writer.bound(generation, *node, *device) as connection:
                    revision = None if before_fix else writer.watch_route(connection, operation)
                    # Frequent updates to the sink's own level are unrelated to ACP Route.
                    call("pw-cli", "set-param", str(node[0]), "Props", "{ mute: true }")
                    call("pw-cli", "set-param", str(node[0]), "Props", "{ mute: false }")
                    count = deliveries()
                    enqueue(connection, revision, operation, index, values)
                    assert deliveries() == count + 1
                    event("temoin", operation=operation.name, emissions=1)
                with writer.bound(generation, *node, *device) as connection:
                    revision = None if before_fix else writer.watch_route(connection, operation)
                    mutate(concurrent, alternate)
                    assert writer.lib.ob_pw_check(connection) == 0
                    if trace:
                        assert trace(connection) != revision
                    count = deliveries()
                    try:
                        enqueue(connection, revision, operation, index, values)
                    except WriteRefused:
                        assert not before_fix
                    else:
                        assert before_fix, f"{operation.name} périmée admise"
                    delta = deliveries() - count
                    assert delta == int(before_fix)
                    if not before_fix:
                        assert param(device[0], concurrent)[0]["index"] == alternate
                    event("concurrent", operation=operation.name, emissions=delta,
                          revision_initiale=revision, revision_recue=trace(connection) if trace else None)
            if not before_fix:
                # This Device is a private fake. Its analog node need not be
                # the default when setting one of its ACP port parameters.
                other = hub.create("node", "other-sink")
                set_default("other-sink")
                writer.check_card_identity(("ae9", "AE9", 1, "0000:07:00.0", None, None, None,
                                            "1102:0010", "1102:0071"))
                for operation, index, changed in (
                        (Operation.AE9_ROUTE, 2, "Route"), (Operation.AE9_PROFILE, 6, "Profile")):
                    with writer.bound(generation, *node, *device, ae9_scope="output") as connection:
                        revision = writer.watch_route(connection, operation)
                        count = deliveries()
                        enqueue(connection, revision, operation, index, (0., 0.))
                        assert writer.wait_route_event(connection, revision) > revision
                        assert deliveries() == count + 1 and param(device[0], changed)[0]["index"] == index
                        assert param(other[0], "Props")
                        event("ae9", operation=operation.name, emissions=1)
                    with writer.bound(generation, *node, *device, ae9_scope="output") as connection:
                        revision = writer.watch_route(connection, operation)
                        mutate(changed, 7)
                        count = deliveries()
                        try:
                            enqueue(connection, revision, operation, index, (0., 0.))
                        except WriteRefused:
                            assert deliveries() == count
                            event("ae9-externe", operation=operation.name, emissions=0)
                        else:
                            raise AssertionError(f"{operation.name} périmée admise")
                with writer.bound(generation, *node, *device, ae9_scope="output") as connection:
                    revision = writer.watch_route(connection, Operation.AE9_ROUTE)
                    call("pw-metadata", "-n", "default", "0", "default.audio.source",
                         '{"name":"other-source"}', "Spa:String:JSON")
                    assert writer.lib.ob_pw_check(connection) == 0
                    count = deliveries()
                    try:
                        enqueue(connection, revision, Operation.AE9_ROUTE, 2, (0., 0.))
                    except WriteRefused:
                        assert deliveries() == count
                        event("ae9-default-source", emissions=0)
                    else:
                        raise AssertionError("Changement de source par défaut ignoré")
    finally:
        writer.close()


if __name__ == "__main__":
    main()
