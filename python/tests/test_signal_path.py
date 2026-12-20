# SPDX-License-Identifier: GPL-2.0-only
"""Audio path dynamics on GTK with simulated nodes and samples."""
from dataclasses import replace
import gc
import math
import unittest
from unittest.mock import patch

from expected_text import localized
import audio
from overview import DRAWING_AVAILABLE, ROOT, Gdk, Gio, Gtk, Overview
from test_gtk_resize import pump_until
from test_widget_lifetime import descendants
from test_write_safety import state


@unittest.skipUnless(DRAWING_AVAILABLE and Gdk.Display.get_default(), "GTK et Cairo requis")
class SignalPathTest(unittest.TestCase):
    def test_playback_distinguishes_requested_processing_and_reported_direct(self):
        app = Gtk.Application(application_id="org.openblaster.TestSignalProcessing",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        base = state()
        card = replace(base.card, key="zxr", processing=None)
        window.show_page("playback")
        diagram = window.path_diagram
        for selected, master, expected in (("Direct Stereo", False, localized("Direct demandé", "Direct requested")),
                                           ("Speakers", False, localized("DSP demandé", "DSP requested")),
                                           ("Speakers", True, localized("SBX demandé", "SBX requested"))):
            with self.subTest(selected=selected, master=master):
                settings = card.settings | {"output": audio.Setting(selected, (), True),
                                            "sbx_master": audio.Setting(master, (), True)}
                window.render(replace(base, card=replace(card, settings=settings), simulated=True))
                self.assertIs(window.path_diagram, diagram)
                self.assertEqual(diagram.titles[-1].get_label(), expected)
                self.assertIn(localized("chemin effectif non confirmé", "effective path unconfirmed"), diagram.stages[-1].get_tooltip_text())
        window.render(replace(base, card=replace(card, processing="Direct"), simulated=True))
        self.assertEqual(diagram.titles[-1].get_label(), "Direct")
        window.path_buttons["optical"].emit("clicked")
        self.assertEqual(diagram.titles[-1].get_label(), localized("Carte et sortie", "Card and output"))

    def test_capture_path_tracks_the_selected_source_and_qualified_activity(self):
        app = Gtk.Application(application_id="org.openblaster.TestCaptureSignalPath",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        self.enterContext(patch.object(window.meter, "start"))
        base = state()
        mic_target = audio.CaptureTarget("ZxR", base.card.pci, "mic", 31, 1000, base.generation,
                                        audio.CaptureBinding(86, 18, 3, 5, 6, "analog-input"), "zxr")
        mix_target = replace(mic_target, source="what_u_hear", node_id=32, serial=1001)
        mic = audio.CaptureSource(mic_target, "ZxR Stéréo", "running", (1., 1.), False,
                                  node_format=(48000, 2, "S32LE"))
        mix = replace(mic, target=mix_target, title="ZxR What U Hear")
        card = replace(base.card, key="zxr", alsa=mic_target.alsa, capture_formats={
            "mic": ((48000, 2), "S32_LE"), "line": (None, None),
            "optical": (None, None), "what_u_hear": ((48000, 2), "S32_LE"),
        })
        snapshot = replace(base, card=card, session=replace(
            base.session, inputs={"mic": mic, "what_u_hear": mix}, capture_client_nodes=(32,)))
        window.render(snapshot)
        window.show_page("recording")
        diagram = window.path_diagram
        self.assertEqual([title.get_label() for title in diagram.titles],
                         ["Microphone", "ALSA · PCM", "PipeWire", "Destination"])
        self.assertIn("PCM 0 · 48 kHz", self.labels(diagram))
        self.assertFalse(diagram.active)
        window.meter.target = mic_target
        window.meter.levels = (-20., -math.inf)
        window.meter_changed()
        self.assertTrue(diagram.active)
        self.assertIn(localized("Vumètre Open Blaster", "Open Blaster level meter"), self.labels(diagram))
        window.meter.levels = (-math.inf, -math.inf)
        window.meter_changed()
        self.assertFalse(diagram.active)
        self.assertEqual(window.path_status.get_label(), localized("Silence mesuré", "Silence measured"))

        for key, title, pcm_label in (("line", localized("Entrée ligne RCA", "RCA line input"), "PCM 6"),
                                     ("optical", localized("Entrée optique", "Optical input"), "PCM 3"),
                                     ("what_u_hear", "What U Hear", "PCM 2 · 48 kHz")):
            window.capture_source_buttons[key].emit("clicked")
            self.assertIs(window.path_diagram, diagram)
            self.assertEqual(diagram.titles[0].get_label(), title)
            self.assertIn(pcm_label, self.labels(diagram))
            self.assertEqual(diagram.active, key == "what_u_hear")
        self.assertIn(localized("Application reliée", "Connected application"), self.labels(diagram))
        self.assertEqual(window.path_status.get_label(), localized("Capture active · signal non mesuré", "Capture active · signal not measured"))
        window.render(replace(snapshot, session=replace(snapshot.session, capture_client_nodes=())))
        self.assertFalse(diagram.active)
        self.assertIn(localized("Aucune liaison", "No link"), self.labels(diagram))

        line = replace(mic, target=replace(mic_target, source="line", node_id=33, serial=1002))
        muted_card = replace(card, capture_formats=card.capture_formats | {"line": ((48000, 2), "S32_LE")},
                             capture_settings=card.capture_settings | {"line_mute": audio.Setting(True, (), True)})
        window.render(replace(snapshot, card=muted_card, session=replace(
            snapshot.session, inputs=snapshot.session.inputs | {"line": line}, capture_client_nodes=(33,))))
        window.capture_source_buttons["line"].emit("clicked")
        self.assertFalse(diagram.active)
        self.assertEqual(window.path_status.get_label(), localized("Son coupé", "Muted"))
        diagram.reflow(600)
        self.assertFalse(diagram.horizontal)
        window.show_page("overview")
        self.assertIsNone(window.path_diagram)
        self.assertFalse(diagram.tick_id)

    def test_path_updates_in_place_and_animates_the_observed_output_only(self):
        app = Gtk.Application(application_id="org.openblaster.TestSignalPath", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        settings = Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-enable-animations",
                        settings.get_property("gtk-enable-animations"))
        display = Gdk.Display.get_default()
        style = Gtk.CssProvider()
        style.load_from_path(str(ROOT / "data/style.css"))
        Gtk.StyleContext.add_provider_for_display(display, style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display, display, style)

        def wait_for_path(window, diagram, size, horizontal, *, animated=False):
            def ready():
                if animated and diagram.get_height() and not diagram.track_visible():
                    scroll = window.scroll.get_vadjustment()
                    valid, bounds = diagram.compute_bounds(window.workspace)
                    if valid:
                        scroll.set_value(bounds.get_y())
                return (diagram.get_mapped()
                        and (window.get_width(), window.get_height()) == size
                        and diagram.get_width() > 0 and diagram.get_height() > 0
                        and diagram.horizontal is horizontal
                        and diagram.nodes and diagram.nodes[0] is horizontal
                        and len(diagram.nodes[1]) == 4
                        and not window.resize_animations_paused
                        and (not animated or (diagram.tick_id and diagram.phase > 0)))

            try:
                # The first allocation, reflow and paint can land in different frames.
                pump_until(ready, timeout=8)
            except AssertionError as error:
                raise AssertionError(
                    f"Signal path at {size}, horizontal={horizontal}, animated={animated} did not settle. "
                    f"Window={window.get_width()}x{window.get_height()}, mapped={diagram.get_mapped()}, "
                    f"diagram={diagram.get_width()}x{diagram.get_height()}, horizontal={diagram.horizontal}, "
                    f"painted nodes={diagram.nodes}, paused={window.resize_animations_paused}, "
                    f"tick={diagram.tick_id}, phase={diagram.phase}"
                ) from error

        for model in ("ae7", "zxr"):
            with self.subTest(model=model):
                window = Overview(app, True, (1920, 1080))
                self.addCleanup(window.close)
                base = state()
                monitor = audio.PlaybackMonitor(base.card.pci, 85, "fixture", 1)
                stream = audio.PlaybackApplication("Plex", "Analogique", 192000, None, sink_nodes=(21,), running=True)
                card = replace(base.card, key=model, pcm=(192000, 2), pcm_endpoint="pcm0p", pcm_format="S32_LE")
                session = replace(base.session, analog_node=21, optical_node=25, analog_sink="Analogique",
                                  optical_sink="Sortie optique", playback_active=True, optical_running=True,
                                  applications=(stream,), monitor=monitor)
                playing = replace(base, card=card, session=session, simulated=True)
                resting = replace(playing, card=replace(card, pcm=None, pcm_format=None),
                                  session=replace(session, applications=(), playback_active=False))
                window.render(resting)
                window.show_page("playback")
                window.present()
                settings.set_property("gtk-enable-animations", True)
                diagram = window.path_diagram
                wait_for_path(window, diagram, (1920, 1080), False)
                self.assertFalse(diagram.horizontal)
                bounds = diagram.get_width(), diagram.get_height()
                nodes = diagram.nodes
                window.render(playing)
                wait_for_path(window, diagram, (1920, 1080), False, animated=True)
                self.assertIs(window.path_diagram, diagram)
                self.assertEqual((diagram.get_width(), diagram.get_height()), bounds)
                self.assertEqual(diagram.nodes, nodes)
                first, second, third, last = diagram.nodes[1]
                self.assertAlmostEqual(first[0], third[0], delta=1)
                self.assertAlmostEqual(second[0], last[0], delta=1)
                self.assertGreater(second[0] - first[0], 20)
                self.assertLess(first[1], second[1])
                self.assertLess(second[1], third[1])
                self.assertLess(third[1], last[1])
                # The pulse samples the flattened path, including the curves.
                self.assertGreater(len(diagram.points), 4)
                self.assertGreater(diagram.distances[-1], last[1] - first[1])
                self.assertEqual(diagram.stages[-1].get_width(), diagram.stages[0].get_width())
                self.assertTrue(diagram.tick_id)
                self.assertGreater(diagram.phase, 0)
                self.assertGreater(diagram.distances[-1], 0)
                self.assertEqual(len(diagram.marker_distances), 4)
                self.assertEqual(diagram.marker_distances[-1], diagram.distances[-1])
                self.assertIn("Plex · 192 kHz", self.labels(diagram))
                self.assertIn("PCM 0 · 192 kHz", self.labels(diagram))
                self.assertIn(localized("Stéréo · S32_LE", "Stereo · S32_LE"), self.labels(diagram))
                self.assertNotIn(card.name.removeprefix("Sound Blaster "), self.labels(window.footer))

                window.playback_meter.target = monitor
                window.playback_meter.levels = (-math.inf, -math.inf)
                window.playback_meter_changed()
                self.assertFalse(diagram.tick_id)
                self.assertEqual(window.path_status.get_label(), localized("Silence mesuré", "Silence measured"))
                window.playback_meter.levels = (-24., -math.inf)
                window.playback_meter_changed()
                self.assertTrue(diagram.tick_id)

                new_stream = replace(stream, title="Firefox", rate=None, running=False)
                paused = replace(playing, session=replace(session, applications=(new_stream,), zxr_linked_streams=(999,)))
                panels = window.panels
                window.render(paused)
                self.assertIs(window.panels, panels)
                del panels
                self.assertFalse(diagram.tick_id)
                self.assertIn(localized("Firefox · Fréquence inconnue", "Firefox · Unknown sample rate"), self.labels(diagram))

                new_stream = replace(new_stream, sink_nodes=(25,), running=True)
                window.render(replace(playing, session=replace(session, applications=(new_stream,))))
                self.assertFalse(diagram.tick_id)
                window.path_buttons["optical"].emit("clicked")
                self.assertTrue(diagram.tick_id)
                self.assertIn(localized("Format PCM non relevé", "PCM format not observed"), self.labels(diagram))
                self.assertEqual(window.path_status.get_label(), localized("Flux actif · signal non mesuré", "Stream active · signal not measured"))

                moved = replace(playing, session=replace(session, optical_node=26, optical_silent=True,
                                applications=(replace(new_stream, sink_nodes=(26,)),)))
                window.render(moved)
                self.assertIs(window.path_diagram, diagram)
                self.assertFalse(diagram.tick_id)
                self.assertEqual(window.path_status.get_label(), localized("Son coupé", "Muted"))
                window.render(replace(moved, session=replace(moved.session, optical_silent=False)))
                settings.set_property("gtk-enable-animations", False)
                self.assertFalse(diagram.tick_id)
                settings.set_property("gtk-enable-animations", True)
                window.set_default_size(700, 960)
                wait_for_path(window, diagram, (700, 960), False, animated=True)
                self.assertFalse(diagram.horizontal)
                self.assertTrue(diagram.tick_id)
                window.show_page("overview")
                self.assertFalse(diagram.tick_id)
                self.assertFalse(diagram.settings_handler)
                retained = [widget.weak_ref() for widget in (diagram, diagram.track, diagram.pulse)]
                del diagram
                def released():
                    gc.collect()
                    return all(reference() is None for reference in retained)
                pump_until(released)
                window.close()

    @staticmethod
    def labels(diagram):
        return [widget.get_label() for widget in descendants(diagram) if isinstance(widget, Gtk.Label)]
