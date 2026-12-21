# SPDX-License-Identifier: GPL-2.0-only
"""GTK resize and meter regressions on the private Xvfb display."""
from contextlib import ExitStack, contextmanager
import ctypes
from dataclasses import replace
from itertools import count
import math
import os
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import audio
import i18n
from overview import Gdk, Gio, GLib, Gtk, Overview, RESIZE_QUIET_US, scout_dial
from recording_meter import MeterDisplay, dbfs, fraction
import test_zxr
from test_widget_lifetime import descendants


PRIVATE_X11 = os.environ.get("OPENBLASTER_TEST_XVFB") == "1"
CINNAMON_X11 = os.environ.get("OPENBLASTER_TEST_CINNAMON") == "1"
APPLICATION_IDS = count()


def pump_until(condition, timeout=3):
    deadline = time.monotonic() + timeout
    context = GLib.MainContext.default()
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("GTK did not reach the requested state")
        if not context.iteration(False):
            time.sleep(.001)


@contextmanager
def x11_resizer(window):
    from gi.repository import GdkX11

    assert isinstance(window.get_surface(), GdkX11.X11Surface)
    xid = window.get_surface().get_xid()
    lib = ctypes.CDLL("libX11.so.6")
    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XResizeWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_uint]
    lib.XFlush.argtypes = lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = lib.XOpenDisplay(None)
    assert display

    def resize(width, height):
        lib.XResizeWindow(display, xid, width, height)
        lib.XFlush(display)

    try:
        yield resize
    finally:
        lib.XCloseDisplay(display)


@contextmanager
def simulated_window(optical=False):
    # Match the historical bench. No observation worker, no audio client.
    fixture = test_zxr.ZxrObservationTest()
    with ExitStack() as cleanup:
        cleanup.callback(fixture.doCleanups)
        fixture.setUp()
        if optical:
            fixture.optical_stream()
        else:
            fixture.configured()
            fixture.mint_route(False)
            fixture.active_plex_192()
            fixture.pcm(0, "p", "format: S32_LE\nchannels: 2\nrate: 48000\n",
                        state="RUNNING\ntrigger_time: 12.30")
        app = Gtk.Application(application_id=f"org.openblaster.TestResize.Run{next(APPLICATION_IDS)}",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        assert app.register()
        provider = Gtk.CssProvider()
        provider.load_from_path("data/style.css")
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        cleanup.callback(Gtk.StyleContext.remove_provider_for_display, display, provider)
        window = Overview(app, True, (1460, 900))
        cleanup.callback(window.close)
        meters = window.playback_meter, window.meter, window.optical_meter
        starts = [cleanup.enter_context(patch.object(
            meter, "start", side_effect=lambda target, m=meter: setattr(m, "target", target)))
            for meter in meters]
        if CINNAMON_X11:
            from gi.repository import GdkX11

            window.realize()
            # X11 timestamp 0 explicitly requests mapping without activation.
            surface = window.get_surface()
            assert isinstance(surface, GdkX11.X11Surface)
            surface.set_user_time(0)
            window.set_visible(True)
        else:
            window.present()
        for _ in range(2):
            snapshot = fixture.observed()
            monitor = snapshot.session.monitor
            if monitor:
                # The fixture calls observe_audio directly. Reproduce the generation
                # stamp supplied by the normal observation worker.
                snapshot = replace(snapshot, session=replace(
                    snapshot.session, monitor=replace(monitor, generation=snapshot.generation)))
            window.render(snapshot)
        pump_until(lambda: window.get_width() > 0)
        yield window, meters, starts
        fixture.handle.set.assert_not_called()
        audio.CURRENT.get().enqueue.assert_not_called()


def meter_displays(window):
    displays = [m for m, _ in window.playback_widgets] + [m for _, m, _ in window.capture_summaries]
    if window.meter_widgets:
        displays.append(window.meter_widgets[4])
    if window.optical_display:
        displays.append(window.optical_display)
    return tuple(displays)


def push_levels(window, levels, peaks=None, *, status="Mesure en cours"):
    for meter, changed in (
        (window.playback_meter, window.playback_meter_changed),
        (window.meter, window.meter_changed),
        (window.optical_meter, window.optical_meter_changed),
    ):
        if meter.target:
            meter.levels, meter.peaks, meter.peak = levels, peaks, max(peaks) if peaks else None
            meter.message = status
            changed()


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class MeterDisplayTest(unittest.TestCase):
    def test_rail_pixels_match_individual_segments(self):
        import cairo

        colors = dict(rail=(.2, .2, .2), green=(0, 1, 0), meter_high=(1, .6, 0),
                      red=(1, 0, 0), text=(1, 1, 1))
        area = SimpleNamespace(get_root=lambda: SimpleNamespace(colors=colors))
        for w, h, count in ((593, 18, 32), (19, 201, 22), (24, 261, 26)):
            vertical = h > w
            for scale in (1, 2):
                for value, peak in ((None, None), (-42.6, -12), (-12, -3), (-3, 0), (0, None)):
                    with self.subTest(w=w, scale=scale, value=value):
                        expected, actual = (cairo.ImageSurface(cairo.FORMAT_ARGB32, w * scale, h * scale)
                                            for _ in range(2))
                        for surface in (expected, actual):
                            surface.set_device_scale(scale, scale)
                        cr = cairo.Context(expected)
                        length, thickness = (h, w) if vertical else (w, h)
                        if vertical:
                            cr.translate(0, h)
                            cr.rotate(-math.pi / 2)
                        for i in range(count):
                            x = i * length / count
                            size = length / count - 2
                            cr.set_source_rgb(*colors["rail"])
                            cr.rectangle(x, 0, size, thickness)
                            cr.fill()
                            lit = min(size, fraction(value) * length - x)
                            if lit > 0:
                                key = "red" if i / count >= .95 else "meter_high" if i / count >= .8 else "green"
                                cr.set_source_rgb(*colors[key])
                                cr.rectangle(x, 0, lit, thickness)
                                cr.fill()
                        if peak is not None:
                            cr.set_source_rgb(*colors["text"])
                            cr.rectangle(min(length - 2, fraction(peak) * length), 0, 2, thickness)
                            cr.fill()
                        MeterDisplay.draw_rail(area, cairo.Context(actual), w, h, ([(value, peak)], 0, vertical))
                        self.assertTrue(actual.get_data() == expected.get_data())

    def test_level_peak_and_unavailable_state(self):
        display = MeterDisplay(("FL", "FR"), drawing=True)
        display.set_levels((-12., -20.), (-4., -8.))
        with patch.object(display.rails[0], "queue_draw") as draw:
            # A change in the peak alone must remain visible.
            display.set_levels((-12., -20.), (-2., -8.))
            draw.assert_called()
        self.assertEqual(display.values, [(-12., -2.), (-20., -8.)])
        self.assertEqual([text.get_label() for text in display.readouts], [dbfs(-12.), dbfs(-20.)])
        display.set_levels((float("-inf"), -34.), (-2., -8.))
        self.assertEqual(display.readouts[0].get_label(), dbfs(float("-inf")))
        display.set_levels(None)
        self.assertEqual(display.values, [(None, None), (None, None)])
        self.assertEqual([text.get_label() for text in display.readouts], [dbfs(None), dbfs(None)])
        with patch.object(display.rails[0], "queue_draw") as draw:
            display.set_levels((-14., -24.), (-4., -8.))
            draw.assert_called_once()
        self.assertEqual(display.readouts[0].get_label(), dbfs(-14.))

    def test_identical_level_and_peak_do_not_repaint_or_reset_label(self):
        display = MeterDisplay(("FL", "FR"), drawing=True)
        levels, peaks = (-12., -20.), (-4., -8.)
        display.set_levels(levels, peaks)
        with ExitStack() as stack:
            calls = [stack.enter_context(patch.object(w, name))
                     for widgets, name in ((display.rails, "queue_draw"), (display.readouts, "set_label"))
                     for w in widgets]
            for _ in range(100):
                display.set_levels(levels, peaks)
        self.assertEqual([call.call_count for call in calls], [0, 0, 0, 0])

    def test_cairo_rail_and_rounded_readout_update_independently(self):
        display = MeterDisplay(("FL",), drawing=True)
        display.set_levels((-12.2,), (-4.,))
        with (patch.object(display.rails[0], "queue_draw") as draw,
              patch.object(display.readouts[0], "set_label") as label):
            display.set_levels((-12.1,), (-4.,))
            draw.assert_called_once()
            label.assert_not_called()
        display.set_levels((-80.,), (-75.,))
        with patch.object(display.rails[0], "queue_draw") as draw:
            display.set_levels((-70.,), (-65.,))
            draw.assert_not_called()
        self.assertEqual(display.values, [(-70., -65.)])
        self.assertEqual(display.readouts[0].get_label(), dbfs(-70.))

    def test_vertical_level_bar_updates_only_changed_segments_and_tooltip(self):
        display = MeterDisplay(("FL",), drawing=False, vertical=True)
        rail = display.rails[0]
        self.assertEqual(rail.get_tooltip_text(), dbfs(None))
        display.set_levels((-12.15,), (-4.,))
        self.assertEqual(rail.get_value(), 26)
        self.assertEqual(rail.get_tooltip_text(), dbfs(-12.15))
        with (patch.object(rail, "set_value") as set_value,
              patch.object(rail, "set_tooltip_text") as set_tooltip):
            display.set_levels((-12.1,), (-2.,))
            set_value.assert_not_called()
            set_tooltip.assert_not_called()
        display.set_levels((-20.,), (-2.,))
        self.assertEqual(rail.get_value(), 21)
        self.assertEqual(rail.get_tooltip_text(), dbfs(-20.))


@unittest.skipUnless(PRIVATE_X11 and Gdk.Display.get_default(), "Affichage X11 privé requis")
class MeterResizeTest(unittest.TestCase):
    def test_playback_sources_filter_roles_without_losing_signal(self):
        with simulated_window() as (window, _, _):
            window.show_page("playback")
            base = window.snapshot
            session = base.session
            diagram = window.path_diagram
            panels = window.panels
            stage = diagram.stages[0]
            plex = stage.get_tooltip_text()
            self.assertIn("Plex", plex)
            sound = audio.PlaybackApplication(
                "Muffin", "ZxR", 44100, None, serial=777,
                sink_nodes=(session.analog_node,), running=True)
            for role in ("Notification", "event"):
                event = replace(sound, media_role=role)
                for entries, shown in (((*session.applications, event), plex),
                                       ((event,), i18n.gettext_text("No stream identified")),
                                       ((replace(sound, media_role="Music"),), "Muffin"),
                                       ((event,), i18n.gettext_text("No stream identified"))):
                    sample = replace(base, session=replace(
                        session, applications=entries,
                        streams=tuple((item.title, item.destination) for item in entries)))
                    window.render(sample)
                    self.assertIs(window.snapshot, sample)
                    self.assertIs(window.panels, panels)
                    self.assertIs(window.path_diagram, diagram)
                    if shown == "Muffin":
                        self.assertIn(shown, stage.get_tooltip_text())
                    else:
                        self.assertEqual(stage.get_tooltip_text(), shown)
                    self.assertIn("44", window.path_status.get_next_sibling().get_label())
                window.render(base)
                self.assertEqual(stage.get_tooltip_text(), plex)

    def test_system_sound_does_not_replace_overview_or_mixer_widgets(self):
        with simulated_window() as (window, _, _), x11_resizer(window) as resize:
            resize(1720, 1367)
            pump_until(lambda: window.get_width() == 1720 and not window.resize_animations_paused)
            base = window.snapshot
            session = base.session
            target = audio.StreamTarget(79, 777, session.playback_route.serial,
                                        base.generation, model="zxr")
            for page in ("overview", "mixer"):
                window.show_page(page)
                panels = window.panels
                displays = meter_displays(window)
                controls = tuple(w for w, _ in window.capture_widgets)
                for role in ("Notification", "event"):
                    with self.subTest(page=page, role=role):
                        sound = audio.PlaybackApplication(
                            "Muffin", "ZxR", 48000, target, (1., 1.), False,
                            serial=777, sink_nodes=(session.analog_node,), running=True, media_role=role)
                        active = replace(base, session=replace(
                            session, applications=(*session.applications, sound),
                            streams=(*session.streams, (sound.title, sound.destination)),
                            zxr_linked_streams=(*session.zxr_linked_streams, 777)))
                        for sample in (active, base):
                            window.render(sample)
                            self.assertIs(window.snapshot, sample)
                            self.assertIs(window.panels, panels)
                            self.assertEqual(meter_displays(window), displays)
                            self.assertEqual(tuple(w for w, _ in window.capture_widgets), controls)
                        # The legacy list must not reintroduce a filtered entry.
                        only_sound = replace(active, session=replace(
                            active.session, applications=(sound,), streams=((sound.title, sound.destination),)))
                        window.render(only_sound)
                        names = {w.get_name() for w in descendants(window.grid)}
                        self.assertFalse(any(name.startswith("audio-control-flux-") for name in names))
                        self.assertFalse(any(grid.has_css_class("mixer-app-row")
                                             for grid, *_ in window.detail_grids))
                        window.render(base, force=True)
                        panels = window.panels
                        displays = meter_displays(window)
                        controls = tuple(w for w, _ in window.capture_widgets)

    def test_brief_application_does_not_reflow_overview_at_stable_size(self):
        with simulated_window() as (window, meters, starts), x11_resizer(window) as resize:
            resize(1720, 1367)
            pump_until(lambda: window.get_width() == 1720 and not window.resize_animations_paused)
            base = window.snapshot
            session = base.session
            effect = audio.PlaybackApplication("Firefox", "Test", 48000, None, serial=777,
                                               sink_nodes=(session.analog_node,), running=True)
            active = replace(base, session=replace(
                session, applications=(*session.applications, effect),
                streams=(*session.streams, (effect.title, effect.destination)),
                zxr_linked_streams=(*session.zxr_linked_streams, 777)))
            bindings = len(window.live_updates), len(window.capture_widgets), len(window.detail_grids)
            panels = window.panels[:3]
            displays = meter_displays(window)
            monitors = tuple((m.target, s.call_count) for m, s in zip(meters, starts))
            window.scale.grab_focus()
            focus = window.get_focus()
            clock = window.get_frame_clock()
            frames = []

            def painted(_clock):
                rows = tuple(grid.get_layout_manager().get_layout_child(items[-1]).get_row()
                             for grid, items, _, _ in window.detail_grids)
                frames.append((window.panels[0].get_height(), rows))

            handler = clock.connect("after-paint", painted)
            try:
                for snap in (active, base, active, base):
                    frames.clear()
                    window.render(snap)
                    pump_until(lambda: len(frames) >= 3)
                    with self.subTest(streams=len(snap.session.applications)):
                        self.assertEqual(frames[0], frames[-1])
                        self.assertEqual(window.panels[:3], panels)
                        self.assertEqual(meter_displays(window), displays)
                        self.assertEqual(window.get_focus(), focus)
                        self.assertEqual(sum(g.has_css_class("mixer-app-row")
                                             for g, *_ in window.detail_grids),
                                         len(snap.session.applications))
                        self.assertEqual(tuple((m.target, s.call_count) for m, s in zip(meters, starts)),
                                         monitors)
                self.assertEqual((len(window.live_updates), len(window.capture_widgets),
                                  len(window.detail_grids)), bindings)
                # A changed observation generation must take the normal rebuild path.
                window.render(replace(base, generation=(base.generation or 0) + 1))
                self.assertIsNot(window.panels[0], panels[0])
            finally:
                clock.disconnect(handler)

    def test_snap_paints_final_typography_and_detail_rows_immediately(self):
        with simulated_window() as (window, _, _), x11_resizer(window) as resize:
            clock = window.get_frame_clock()
            observations = []
            grid, items, _, _ = window.detail_grids[0]
            last = grid.get_layout_manager().get_layout_child(items[-1])

            def painted(_clock):
                observations.append((window.get_width(), window.navigation.get_width(),
                                     window.panels[0].get_height(), window.footer.get_height(),
                                     last.get_row()))

            handler = clock.connect("after-paint", painted)
            try:
                # The actual snap width on a 3440 px screen, then a restore across
                # both typography thresholds and the compact footer breakpoint.
                for width in (1720, 3340, 1360, 998, 1720):
                    with self.subTest(width=width):
                        observations.clear()
                        resize(width, 877)
                        pump_until(lambda: sum(o[0] == width for o in observations) >= 4)
                        first = next(o for o in observations if o[0] == width)
                        self.assertEqual(first, observations[-1])
                        self.assertLessEqual(window.shell.get_width(), width)
            finally:
                clock.disconnect(handler)

    def test_restore_recording_reflows_path_before_first_paint(self):
        with simulated_window() as (window, _, _), x11_resizer(window) as resize:
            window.show_page("recording")
            diagram = window.path_diagram
            resize(3340, 1310)
            pump_until(lambda: window.get_width() == 3340 and not diagram.horizontal)
            frames = []

            def painted(_clock):
                if window.get_width() == 1360:
                    frames.append((window.shell.get_width(), diagram.horizontal))

            clock = window.get_frame_clock()
            handler = clock.connect("after-paint", painted)
            try:
                resize(1360, 877)
                pump_until(lambda: len(frames) >= 3)
                self.assertEqual(frames[0], (1360, False))
                self.assertEqual(frames[0], frames[-1])
            finally:
                clock.disconnect(handler)

    def test_first_paint_uses_new_window_layout(self):
        from overview import Layout

        with simulated_window() as (window, _, _), x11_resizer(window) as resize:
            clock = window.get_frame_clock()
            frames = []

            def painted(_clock):
                frames.append((window.get_width(), window.get_height(), window.layout,
                               window.grid.get_width(), window.connector_art.get_height()))

            handler = clock.connect("after-paint", painted)
            try:
                for size in ((1000, 780), (1460, 900), (1460, 1080), (1920, 1080)):
                    with self.subTest(size=size):
                        frames.clear()
                        resize(*size)
                        pump_until(lambda: sum(f[:2] == size for f in frames) >= 3)
                        first = next(f for f in frames if f[:2] == size)
                        self.assertEqual(first[2], Layout.for_window(size[0]))
                        self.assertEqual(first[3:], frames[-1][3:])
            finally:
                clock.disconnect(handler)

    def test_playback_signal_path_fits_viewport_in_french_and_english(self):
        self.addCleanup(i18n.configure)
        for language in ("fr", "en"):
            with self.subTest(language=language), patch.dict(os.environ, {"LANGUAGE": language}):
                with simulated_window() as (window, _, _), x11_resizer(window) as resize:
                    window.show_page("playback")
                    diagram = window.path_diagram

                    def fits():
                        valid, bounds = diagram.compute_bounds(window.scroll)
                        return (valid and bounds.get_x() >= 0
                                and bounds.get_x() + bounds.get_width() <= window.scroll.get_width())

                    for width, height, horizontal in ((1920, 1080, False), (700, 960, False),
                                                      (1000, 780, False), (1460, 900, False)):
                        with self.subTest(width=width, height=height):
                            resize(width, height)
                            pump_until(lambda: (window.get_width(), window.get_height()) == (width, height)
                                       and diagram.horizontal == horizontal and fits())
                            self.assertIs(window.path_diagram, diagram)

    def test_vertical_signal_path_resizes_without_resetting_phase(self):
        import cairo

        with simulated_window() as (window, _, _), x11_resizer(window) as resize:
            window.show_page("playback")
            diagram = window.path_diagram
            stages = diagram.stages
            selector = window.path_buttons["analog"]
            self.assertTrue(selector.grab_focus())
            draw = cairo.Context(cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None))
            tick = diagram.tick

            def settle(width, height):
                resize(width, height)
                pump_until(lambda: window.get_width() == width and window.get_height() == height
                           and not diagram.horizontal and not window.resize_animations_paused)
                diagram.draw_track(diagram.track, draw, diagram.get_width(), diagram.get_height())

            diagram.set_active(False)
            with patch.object(diagram, "tick", return_value=GLib.SOURCE_CONTINUE):
                settle(1460, 900)
                pump_until(diagram.track_visible)
                diagram.set_active(True)
                clock = SimpleNamespace(get_frame_time=lambda: 1_000_000)
                tick(diagram.pulse, clock)
                clock.get_frame_time = lambda: 2_000_000
                tick(diagram.pulse, clock)
                self.assertEqual(diagram.phase, .25)
                previous_span = None
                for width, height in ((1920, 1080), (1920, 1440), (3440, 1440), (960, 1040),
                                      (700, 780), (1460, 900)):
                    with self.subTest(width=width, height=height):
                        settle(width, height)
                        self.assertIs(window.path_diagram, diagram)
                        self.assertIs(window.path_panel.get_parent(), window.identity)
                        self.assertEqual(diagram.stages, stages)
                        self.assertIs(window.get_focus(), selector)
                        self.assertEqual(bool(diagram.tick_id), diagram.track_visible())
                        self.assertEqual(diagram.phase, .25)
                        _, nodes = diagram.nodes
                        self.assertEqual(len(nodes), 4)
                        self.assertEqual(len({x for x, _ in nodes}), 2)
                        self.assertEqual(nodes[0][0], nodes[2][0])
                        self.assertEqual(nodes[1][0], nodes[3][0])
                        self.assertEqual(sorted(y for _, y in nodes), [y for _, y in nodes])
                        if window.layout.columns == 2:
                            ok, identity = window.identity.compute_bounds(window.workspace)
                            allocated, grid = window.grid.compute_bounds(window.workspace)
                            self.assertTrue(ok and allocated)
                            self.assertAlmostEqual(identity.get_height(), grid.get_height(), delta=1)
                        if (width, height) == (1920, 1080):
                            previous_span = nodes[-1][1] - nodes[0][1]
                        elif (width, height) == (1920, 1440):
                            self.assertGreater(nodes[-1][1] - nodes[0][1], previous_span)
                with patch.object(diagram.track, "queue_draw") as redraw:
                    window.on_frame()
                    redraw.assert_not_called()

            window.show_page("recording")
            diagram = window.path_diagram
            settle(1460, 900)
            self.assertIs(window.path_panel.get_parent(), window.identity)
            self.assertFalse(diagram.horizontal)

    def test_equal_levels_are_redrawn_after_theme_change_and_resize(self):
        samples = []
        draw_rail = MeterDisplay.draw_rail
        rail = None

        def capture_draw(area, cr, width, height, data):
            if area is rail:
                values, index, _ = data
                samples.append((area.get_root().colors["rail"], width, height, values[index]))
            draw_rail(area, cr, width, height, data)

        with (patch.object(MeterDisplay, "draw_rail", staticmethod(capture_draw)),
              simulated_window() as (window, _, _), x11_resizer(window) as resize):
            meter, _ = window.playback_widgets[0]
            rail = meter.rails[0]
            levels, peaks = (-12., -20.), (-4., -8.)
            expected = (levels[0], peaks[0])
            window.appearance.apply(window, "light")
            push_levels(window, levels, peaks)
            pump_until(lambda: samples and samples[-1][3] == expected)
            light = samples[-1][0]
            window.appearance.apply(window, "dark")
            pump_until(lambda: samples[-1][0] != light)
            dark, width, height, values = samples[-1]
            self.assertEqual(values, expected)
            with patch.object(GLib, "get_monotonic_time", return_value=100_000) as now:
                resize(1000, 780)
                pump_until(lambda: samples[-1][1:3] != (width, height))
                self.assertTrue(window.resize_animations_paused)
                push_levels(window, (-23., -34.), peaks)
                self.assertEqual(samples[-1][0], dark)
                self.assertEqual(samples[-1][3], expected)
                self.assertEqual(meter.values[0], expected)
                now.return_value += RESIZE_QUIET_US
                pump_until(lambda: samples[-1][3] == (-23., peaks[0]))
            self.assertIs(window.playback_widgets[0][0].rails[0], rail)

    def test_presents_only_latest_sample_at_first_frame_after_each_pause(self):
        for optical, pages in ((False, ("overview", "recording")), (True, ("overview",))):
            with simulated_window(optical) as (window, meters, starts):
                for page in pages:
                    with self.subTest(page=page, optical=optical):
                        window.show_page(page)
                        window.unwatch_resize_animations()
                        window.watch_resize_animations()
                        width, height = window.resize_geometry
                        display = window.optical_display if optical else (
                            window.meter_widgets[4] if page == "recording" else window.playback_widgets[0][0])
                        target = meters[2] if optical else meters[1] if page == "recording" else meters[0]
                        self.assertIsNotNone(target.target)
                        panels, targets = tuple(window.panels), tuple(m.target for m in meters)
                        for start in starts:
                            start.reset_mock()
                        push_levels(window, (-38., -60.), (-6., -8.))
                        cached = list(display.values)
                        surface = window.get_surface()
                        with (patch.object(GLib, "get_monotonic_time") as time_us,
                              patch.object(display, "set_levels", wraps=display.set_levels) as present):
                            time_us.return_value = 100_000
                            window.observe_resize_geometry(surface, width - 1, height)
                            push_levels(window, (-27., -60.), (-5., -8.))
                            self.assertTrue(window.resize_animations_paused)
                            time_us.return_value += RESIZE_QUIET_US - 1
                            window.observe_resize_geometry(surface, width - 2, height)
                            push_levels(window, (-22., -60.), (-4., -8.))
                            window.on_frame()
                            present.assert_not_called()
                            self.assertEqual(display.values, cached)
                            self.assertEqual(target.levels[0], -22.)
                            if page == "recording":
                                self.assertEqual(window.last_capture[target.target.source][1], -22.)

                            time_us.return_value += RESIZE_QUIET_US - 1
                            # A new allocation notification at the same size is not motion.
                            window.observe_resize_geometry(surface, width - 2, height)
                            window.on_frame()
                            present.assert_not_called()
                            time_us.return_value += 1
                            window.on_frame()
                            present.assert_called_once()
                            self.assertEqual(display.values[0], (-22., -4.))
                            self.assertFalse(window.resize_animations_paused)

                            present.reset_mock()
                            window.observe_resize_geometry(surface, width - 2, height + 1)
                            push_levels(window, (-18., -60.), (-3., -8.))
                            self.assertTrue(window.resize_animations_paused)
                            present.assert_not_called()
                            self.assertEqual(display.values[0], (-22., -4.))
                            time_us.return_value += RESIZE_QUIET_US
                            window.on_frame()
                            present.assert_called_once()
                            self.assertEqual(display.values[0], (-18., -3.))
                            self.assertEqual(tuple(window.panels), panels)
                            self.assertEqual(tuple(m.target for m in meters), targets)
                        for start in starts:
                            start.assert_not_called()

    def test_close_cancels_pending_meter_presentation(self):
        with simulated_window() as (window, _, _):
            window.unwatch_resize_animations()
            window.watch_resize_animations()
            width, height = window.resize_geometry
            display, _ = window.playback_widgets[0]
            with patch.object(display, "set_levels") as project:
                window.observe_resize_geometry(window.resize_surface, width, height + 1)
                push_levels(window, (-18., -60.))
                self.assertIn("playback", window.pending_meter_presentations)
                window.close()
                window.resume_resize_animations()
                project.assert_not_called()
            self.assertIsNone(window.resize_surface)
            self.assertFalse(window.pending_meter_presentations)

    def test_recording_history_keeps_its_picture_during_a_geometry_repaint(self):
        import cairo

        with simulated_window() as (window, _, _):
            window.show_page("recording")
            window.unwatch_resize_animations()
            window.watch_resize_animations()
            width, height = window.resize_geometry
            meter = window.meter
            meter.select_history_target(meter.target)
            chart = window.meter_widgets[5]
            canvas = cairo.ImageSurface(cairo.FORMAT_ARGB32, 180, 90)
            context = cairo.Context(canvas)
            with patch.object(GLib, "get_monotonic_time", return_value=100_000) as now:
                meter.trace.append((90_000, -38., 10_000, True))
                window.draw_history(chart, context, 120, 60)
                previous = window.capture_history_paths
                self.assertEqual(len(previous[0]), 1)
                window.observe_resize_geometry(window.resize_surface, width, height + 1)
                meter.trace.append((100_000, -27., 10_000, False))
                window.draw_history(chart, context, 180, 90)
                self.assertIs(window.capture_history_paths, previous)
                self.assertEqual(len(meter.trace), 2)
                now.return_value += RESIZE_QUIET_US
                window.on_frame()
                window.draw_history(chart, context, 180, 90)
                self.assertEqual([db for _, db in window.capture_history_paths[0]], [-38., -27.])

    def test_scout_and_signal_path_pause_and_respect_reduced_motion(self):
        with simulated_window() as (window, _, _):
            window.show_page("playback")
            diagram = window.path_diagram
            diagram.set_active(True)
            pump_until(lambda: diagram.gap.get_height() > 0)
            scroll = window.scroll.get_vadjustment()
            scroll.set_value(scroll.get_upper())
            pump_until(lambda: diagram.get_mapped() and diagram.tick_id and not window.resize_animations_paused)
            diagram.origin = diagram.next_frame = diagram.last_frame = 0
            clock = SimpleNamespace(get_frame_time=lambda: 1_000_000)
            diagram.tick(diagram.pulse, clock)
            with (patch.object(Gtk.DrawingArea, "add_tick_callback") as add_tick,
                  patch.object(GLib, "timeout_add", return_value=123) as timer,
                  patch.object(GLib, "source_remove") as remove):
                dial = scout_dial(True)
                ripple = dial.get_last_child()
                timer.assert_not_called()
                ripple.sync_radar(ripple, True)
                ripple.sync_radar(ripple, True)
                timer.assert_called_once()
                self.assertEqual(timer.call_args.args[0], 33)
                scout_tick = timer.call_args.args[1]
                add_tick.assert_not_called()
                ripple.sync_radar(ripple, False)
                ripple.sync_radar(ripple, False)
                remove.assert_called_once_with(123)
            with (patch.object(ripple, "get_root", return_value=window),
                  patch.object(ripple, "queue_draw") as draw,
                  patch.object(diagram.pulse, "queue_draw") as pulse_draw,
                  patch.object(GLib, "get_monotonic_time", return_value=1_000_000) as now):
                scout_tick(ripple)
                draw.assert_called_once()
                draw.reset_mock()
                width, height = window.resize_geometry
                window.observe_resize_geometry(window.resize_surface, width + 1, height)
                clock.get_frame_time = lambda: 1_020_000
                phase = diagram.phase
                scout_tick(ripple)
                diagram.tick(diagram.pulse, clock)
                self.assertEqual(diagram.phase, phase)
                draw.assert_not_called()
                pulse_draw.assert_not_called()
                diagram.set_active(False)
                self.assertTrue(diagram.tick_id)
                diagram.set_active(True)
                now.return_value += RESIZE_QUIET_US
                window.on_frame()
                clock.get_frame_time = lambda: 1_040_000
                scout_tick(ripple)
                diagram.tick(diagram.pulse, clock)
                draw.assert_called_once()
                pulse_draw.assert_called_once()
                self.assertGreater(diagram.phase, phase)
                settings = window.get_settings()
                previous = settings.get_property("gtk-enable-animations")
                try:
                    settings.set_property("gtk-enable-animations", False)
                    self.assertFalse(diagram.tick_id)
                    draw.reset_mock()
                    scout_tick(ripple)
                    draw.assert_not_called()
                finally:
                    settings.set_property("gtk-enable-animations", previous)

    def test_path_stops_outside_view_and_layout_tick_retires(self):
        with simulated_window() as (window, _, _), x11_resizer(window) as resize:
            window.show_page("playback")
            diagram = window.path_diagram
            # Force an offscreen interval independently of font metrics and the
            # shorter Playback page.
            spacer = Gtk.Box()
            spacer.set_size_request(-1, 1500)
            window.panels[0].append(spacer)
            resize(960, 620)
            diagram.set_active(True)
            pump_until(lambda: window.get_width() == 960 and not window.layout_tick)
            scroll = window.scroll.get_vadjustment()
            valid, bounds = diagram.compute_bounds(window.workspace)
            self.assertTrue(valid)
            pump_until(lambda: scroll.get_upper() - scroll.get_page_size() > bounds.get_y() + bounds.get_height() + 14)
            scroll.set_value(bounds.get_y())
            pump_until(lambda: diagram.tick_id and diagram.phase > 0)
            scroll.set_value(scroll.get_upper())
            pump_until(lambda: not diagram.tick_id and not window.layout_tick)
            self.assertTrue(diagram.active)
            scroll.set_value(bounds.get_y())
            pump_until(lambda: diagram.tick_id)

    def test_minimize_defers_visual_work_and_coalesces_restore(self):
        with simulated_window() as (window, meters, starts):
            previous = tuple(m.target for m in meters)
            surface = SimpleNamespace(get_state=lambda: Gdk.ToplevelState.MINIMIZED)
            window.window_state_changed(surface)
            window.request_layout_frame()
            self.assertFalse(window.layout_tick)
            self.assertTrue(window.defer_meter_presentation("playback", False))
            self.assertTrue(window.defer_meter_presentation("playback", True))
            self.assertEqual(window.pending_meter_presentations, {"playback"})
            surface.get_state = lambda: Gdk.ToplevelState(0)
            window.window_state_changed(surface)
            pump_until(lambda: not window.layout_tick and not window.pending_meter_presentations)
            self.assertEqual(previous, tuple(m.target for m in meters))

    def test_stable_window_keeps_checking_child_allocations_without_rebuilding_layout(self):
        with simulated_window() as (window, _, _):
            window.on_frame()
            with (patch.object(window, "set_typography") as typography,
                  patch.object(window, "apply_layout") as layout,
                  patch.object(window, "place_detail_grids") as grids):
                window.on_frame()
                typography.assert_not_called()
                layout.assert_not_called()
                grids.assert_called_once()

    def test_preserves_widgets_focus_and_monitor_targets_through_breakpoints(self):
        for optical, pages in ((False, ("overview", "recording")), (True, ("overview",))):
            with simulated_window(optical) as (window, meters, starts), x11_resizer(window) as resize:
                for page in pages:
                    with self.subTest(page=page, optical=optical):
                        window.show_page(page)
                        layout = (lambda: window.layout.record_columns) if page == "recording" else (
                            lambda: window.layout.columns)
                        resize(1460, 900)
                        pump_until(lambda: window.get_width() == 1460 and layout() >= 2)
                        old_columns = layout()
                        self.assertTrue(window.scale.grab_focus())
                        focus = window.get_focus()
                        panels, displays = tuple(window.panels), meter_displays(window)
                        targets = tuple((m.target, m.requested) for m in meters)
                        active = meters[2] if optical else meters[0] if page == "overview" else meters[1]
                        self.assertIsNotNone(active.target)
                        self.assertTrue(displays)
                        if optical:
                            status = window.optical_caption
                        elif page == "overview":
                            _, status = window.playback_widgets[0]
                        else:
                            status = window.meter_widgets[2]
                        for start in starts:
                            start.reset_mock()
                        with patch.object(window, "render", wraps=window.render) as render:
                            for width, height, level in ((1380, 880, -12.), (1000, 780, -24.), (1460, 900, -36.)):
                                message = f"Mesure de test {level}"
                                push_levels(window, (level, level - 4), (level + 1, level), status=message)
                                resize(width, height)
                                pump_until(lambda: window.get_width() == width and (
                                    layout() < old_columns if width == 1000 else layout() == old_columns))
                                pump_until(lambda: any(d.values[0][0] == level for d in displays))
                                self.assertEqual(tuple(window.panels), panels)
                                self.assertEqual(meter_displays(window), displays)
                                self.assertTrue(any(d.values[0][0] == level for d in displays))
                                self.assertEqual(status.get_label(), message)
                                self.assertIs(window.get_focus(), focus)
                            render.assert_not_called()
                        self.assertEqual(tuple((m.target, m.requested) for m in meters), targets)
                        for start in starts:
                            start.assert_not_called()
