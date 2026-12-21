# SPDX-License-Identifier: GPL-2.0-only
"""GTK event-loop adapter for the pw-record meter in SbAe9-SBC 0.27.0."""
from collections import deque
from functools import lru_cache
from pathlib import Path
import logging
import math
import struct
from uuid import uuid4

# PyGObject loads these namespaces dynamically from the installed typelibs.
from gi.repository import Gio, GLib, Gtk, Pango  # pyright: ignore[reportAttributeAccessIssue]

from audio import CaptureTarget, PlaybackMonitor, session_environment
from i18n import gettext_text as tr

LOG = logging.getLogger("open_blaster.meter")
HISTORY_US = 12_000_000


def block_peaks(block, size, *prior):
    """Reduce complete interleaved frames, including the magnitude of -32768."""
    if not size:
        return prior
    samples = struct.unpack_from(f"<{size // 2}h", block)
    count = len(prior)
    return tuple(max(peak, max(samples[index::count]), -min(samples[index::count]))
                 for index, peak in enumerate(prior))


def load_reducer(path):
    """Use the bundled reducer only after checking its stereo ABI."""
    import ctypes

    try:
        reduce = ctypes.CDLL(str(path)).ob_peaks_s16le_v1
        reduce.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint64)
        reduce.restype = ctypes.c_uint64

        def peaks(block, size, left, right):
            if size > len(block) or size < 0 or size % 4:
                raise ValueError("Invalid stereo block size")
            try:
                packed = reduce(block, size, left | right << 32)
            except ctypes.ArgumentError as error:
                raise ValueError("Invalid stereo reducer ABI") from error
            a, b = packed & 0xffffffff, packed >> 32
            if not (left <= a <= 32768 and right <= b <= 32768):
                raise ValueError("Invalid stereo peaks")
            return a, b

        probe = struct.pack("<hhhh", -32768, 0, 123, -200)
        if peaks(probe, 8, 1, 300) == (32768, 300) and peaks(probe, 8, 0, 0) == (32768, 200):
            return peaks
    except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
        pass
    return None


def load_surround_reducer(path):
    import ctypes as c

    try:
        reduce = c.CDLL(str(path)).ob_peaks_s16le_51_v1
        array = c.c_uint32 * 6
        reduce.argtypes = (c.c_char_p, c.c_size_t, array)
        reduce.restype = None

        def peaks(block, size, *prior):
            if len(prior) != 6 or not 0 <= size <= len(block) or size % 12:
                raise ValueError("Invalid six-channel block")
            values = array(*prior)
            reduce(block, size, values)
            if not all(old <= current <= 32768 for old, current in zip(prior, values)):
                raise ValueError("Invalid six-channel peaks")
            return tuple(values)

        probe = struct.pack("<6h", -32768, 0, 123, -200, 1, -3)
        if peaks(probe, 12, 0, 22, 0, 0, 0, 0) == (32768, 22, 123, 200, 1, 3):
            return peaks
    except (OSError, AttributeError, ValueError, c.ArgumentError):
        pass
    return None


def meter_arguments(target, capture_token=None):
    # Measuring an output must not by itself keep its playback path running.
    monitor = ("stream.capture.sink=true stream.dont-remix=true node.passive=true "
               if isinstance(target, PlaybackMonitor) else "")
    if capture_token:
        monitor = f"stream.dont-remix=true openblaster.capture.token={capture_token} "
    channels = target.channels
    rate = target.rate if isinstance(target, PlaybackMonitor) else 48000
    return [
        "pw-record", "--target", str(target.serial), "--raw", "--rate", str(rate),
        "--channels", str(len(channels)), "--channel-map", ",".join(channels), "--format", "s16",
        "-P", '{ node.description="Open Blaster · Vumètre" node.dont-fallback=true '
              'node.dont-reconnect=true node.dont-move=true openblaster.meter=true ' + monitor + '}', "-",
    ]


class RecordingMeter:
    def __init__(self, changed):
        self.changed = changed
        self.reducer = load_reducer(Path(__file__).with_name("pipewire_writer.so"))
        self.surround_reducer = load_surround_reducer(Path(__file__).with_name("pipewire_writer.so"))
        self.process = None
        self.retiring = None
        self.capture_token = None
        self.capture_verified = False
        self.target = None
        self.trace = deque(maxlen=120)
        self.trace_target = None
        self.new_trace_segment = True
        self.levels = None
        self.peak = None
        self.peaks = None
        self.saturated = False
        self.message = tr("Measurement stopped")
        self.buffer = b""
        self.window = [0, 0]
        self.sample_interval = 125_000
        self.sample_time = 0
        self.last_data = 0
        self.watchdog = 0
        self.requested = None
        self.retry_timer = 0
        self.retry_delay = 1

    def stop(self, message=None):
        if isinstance(self.trace_target, PlaybackMonitor):
            self.select_history_target(None)
        self.requested = None
        if self.retry_timer:
            GLib.source_remove(self.retry_timer)
            self.retry_timer = 0
        self.retry_delay = 1
        self.stop_process(tr("Measurement stopped") if message is None else message)

    def follow(self, target):
        """Keep observing a qualified playback target until it changes or pauses."""
        if target != self.requested:
            self.stop()
            self.requested = target
            if target:
                self.start(target)

    def interrupted(self, message):
        self.stop_process(message)
        if self.requested and not self.retry_timer:
            delay = self.retry_delay
            self.retry_delay = min(delay * 2, 15)
            LOG.debug("Mesure de sortie interrompue · nouvelle tentative dans %s s.", delay)
            self.retry_timer = GLib.timeout_add(delay * 1000, self.retry)

    def retry(self):
        self.retry_timer = 0
        if self.requested and not self.process:
            self.start(self.requested)
        return GLib.SOURCE_REMOVE

    def stop_process(self, message):
        process, self.process = self.process, None
        capture_token, self.capture_token = self.capture_token, None
        self.capture_verified = False
        if capture_token:
            self.select_history_target(None)
        self.target = None
        if self.watchdog:
            GLib.source_remove(self.watchdog)
            self.watchdog = 0
        if process:
            process.force_exit()
            if capture_token:
                self.retiring = process
                process.wait_async(None, self.capture_reaped)
            else:
                process.wait_async(None, None)
        self.levels = None
        self.new_trace_segment = True
        self.buffer = b""
        self.window = [0, 0]
        self.peak = None
        self.peaks = None
        self.saturated = False
        self.message = message
        self.changed()

    def capture_reaped(self, process, result):
        process.wait_finish(result)
        if self.retiring is process:
            self.retiring = None

    def confirm_capture(self, state):
        if state is True:
            self.capture_verified = True
        elif state is False or self.capture_verified:
            self.interrupted(tr("Measurement interrupted or input busy"))

    def clear_peak(self):
        self.peak = None
        self.peaks = None
        self.saturated = False
        self.changed()

    def start(self, target):
        if self.process:
            self.stop_process(tr("Measurement stopped"))
        if self.retiring:
            return
        self.select_history_target(target)
        if isinstance(target, CaptureTarget) and target.model == "ae9":
            self.capture_token = uuid4().hex
        try:
            launcher = Gio.SubprocessLauncher.new(
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE,
            )
            runtime = session_environment().get("XDG_RUNTIME_DIR")
            if runtime:
                launcher.setenv("XDG_RUNTIME_DIR", runtime, True)
            self.process = launcher.spawnv(meter_arguments(target, self.capture_token))
        except GLib.Error:
            self.interrupted(tr("Measurement unavailable"))
            return
        self.target = target
        self.buffer = b""
        self.window = [0] * len(target.channels)
        self.sample_time = self.last_data = GLib.get_monotonic_time()
        self.watchdog = GLib.timeout_add(500, self.check_samples)
        self.message = tr("Waiting for signal")
        self.changed()
        self.read(self.process)

    def check_samples(self):
        if GLib.get_monotonic_time() - self.last_data < 3_000_000:
            return GLib.SOURCE_CONTINUE
        self.watchdog = 0
        unconfirmed = tr("Stereo link unconfirmed") if len(self.window) == 2 else tr("Not confirmed")
        self.interrupted(unconfirmed if self.capture_token and not self.capture_verified
                         else tr("Measurement unavailable · no samples received"))
        return GLib.SOURCE_REMOVE

    def read(self, process):
        process.get_stdout_pipe().read_bytes_async(
            16384, GLib.PRIORITY_DEFAULT, None, self.received, process,
        )

    def received(self, stream, result, process):
        if process is not self.process:
            return
        try:
            data = stream.read_bytes_finish(result).get_data()
        except GLib.Error:
            data = b""
        if not data:
            self.interrupted(tr("Measurement interrupted or input busy"))
            return
        if self.capture_token and not self.capture_verified:
            self.read(process)
            return
        block = self.buffer + data
        frame_size = 2 * len(self.window)
        size = len(block) - len(block) % frame_size
        self.buffer = block[size:]
        if not size:
            self.read(process)
            return
        now = self.last_data = GLib.get_monotonic_time()
        self.retry_delay = 1
        reducer = self.reducer if len(self.window) == 2 else self.surround_reducer
        try:
            self.window[:] = (reducer or block_peaks)(block, size, *self.window)
        except (OSError, ValueError, TypeError):
            if len(self.window) == 2:
                self.reducer = None
            else:
                self.surround_reducer = None
            self.window[:] = block_peaks(block, size, *self.window)
        if (self.capture_token and self.levels is None
                or now - self.sample_time >= self.sample_interval):
            self.levels = tuple(20 * math.log10(value / 32768) if value else -math.inf
                                for value in self.window)
            level = max(self.levels)
            self.peaks = (self.levels if self.peaks is None else
                          tuple(max(a, b) for a, b in zip(self.peaks, self.levels)))
            self.peak = max(self.peaks)
            self.saturated = self.saturated or max(self.window) >= 32767
            self.trace.append((now, level, self.sample_interval, self.new_trace_segment))
            self.new_trace_segment = False
            self.window = [0] * len(self.window)
            self.sample_time = now
            self.message = tr("Silence measured") if level == -math.inf else tr("Live measurement")
            self.changed()
        self.read(process)

    def select_history_target(self, target):
        if target != self.trace_target:
            self.trace_target = target
            self.trace.clear()
            self.new_trace_segment = True

    def history_paths(self, now):
        """Return continuous runs in the last 12 seconds on a normalized time axis."""
        cutoff = now - HISTORY_US
        while self.trace and self.trace[0][0] < cutoff:
            self.trace.popleft()
        paths = []
        previous = None
        for timestamp, level, interval, restart in self.trace:
            if timestamp > now:
                break
            if previous is None or restart or timestamp - previous[0] >= 2 * max(previous[1], interval):
                paths.append([])
            paths[-1].append(((timestamp - cutoff) / HISTORY_US, level))
            previous = timestamp, interval
        return paths


def fraction(db):
    return min(1.0, max(0.0, (db + 60) / 60)) if db is not None else 0.0


def dbfs(value):
    if value is None:
        return "—"
    return "−∞ dBFS" if value == -math.inf else f"{value:.0f} dBFS".replace("-", "−")


@lru_cache(maxsize=128)
def _segment_path(width, height, segments, first, stop, scale):
    """Cache only geometry. Cairo quantizes path coordinates in device space."""
    import cairo

    surface = cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None)
    surface.set_device_scale(*scale)
    context = cairo.Context(surface)
    length = max(0, width / segments - 2)
    for segment in range(first, stop):
        context.rectangle(segment * width / segments, 0, length, height)
    return context.copy_path()


class MeterDisplay(Gtk.Grid):
    """The V19.5 horizontal instrument: 32 segments, dBFS scale and peak."""
    def __init__(self, names, drawing, vertical=False):
        super().__init__(column_spacing=8, row_spacing=6)
        self.drawing = drawing
        self.vertical = vertical
        self.names = None
        self.set_channel_names(names)

    def set_channel_names(self, names):
        names = tuple(names)
        if names == self.names:
            return
        self.names = names
        while child := self.get_first_child():
            self.remove(child)
        self.rails = []
        self.readouts = []
        self.values = [(None, None)] * len(names)
        drawing, vertical = self.drawing, self.vertical
        for index, name in enumerate(names):
            caption = Gtk.Label(label=name, xalign=0)
            caption.add_css_class("ob-subtle")
            if drawing:
                rail = (Gtk.DrawingArea(content_width=12, content_height=104, halign=Gtk.Align.CENTER)
                        if vertical else Gtk.DrawingArea(content_height=18, hexpand=True))
                # The rail owns its draw callback. Pass data, so the callback
                # does not retain the MeterDisplay that owns the rail.
                rail.set_draw_func(MeterDisplay.draw_rail, (self.values, index, vertical))
            else:
                rail = Gtk.LevelBar.new_for_interval(0, 32)
                rail.set_mode(Gtk.LevelBarMode.DISCRETE)
                rail.set_hexpand(not vertical)
                if vertical:
                    rail.set_orientation(Gtk.Orientation.VERTICAL)
                    rail.set_inverted(True)
                    rail.set_size_request(12, 104)
                rail.add_css_class("meter-segments")
            # Keep the instrument's cell width independent of the dBFS text.
            reading = Gtk.Label(label="—", xalign=1, width_chars=9, max_width_chars=9,
                                single_line_mode=True, ellipsize=Pango.EllipsizeMode.END)
            reading.add_css_class("meter-reading")
            if vertical:
                rail.set_tooltip_text(reading.get_label())
                self.attach(rail, index, 0, 1, 1)
                caption.set_xalign(.5)
                self.attach(caption, index, 1, 1, 1)
                reading.set_visible(False)
            else:
                self.attach(caption, 0, index, 1, 1)
                self.attach(rail, 1, index, 1, 1)
                self.attach(reading, 2, index, 1, 1)
            self.rails.append(rail)
            self.readouts.append(reading)
        if vertical:
            scale = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, homogeneous=True)
            for db in ("0", "−20", "−40", "−60"):
                tick = Gtk.Label(label=db)
                tick.add_css_class("meter-tick")
                scale.append(tick)
            self.attach(scale, len(names), 0, 1, 1)
            return
        if drawing:
            ticks = Gtk.DrawingArea(content_height=17, hexpand=True)
            ticks.set_draw_func(self.draw_ticks)
        else:
            ticks = Gtk.Label(label="−60   −40   −20   −10   0", xalign=0, wrap=True)
            ticks.add_css_class("meter-tick")
        unit = Gtk.Label(label="dBFS", xalign=1)
        unit.add_css_class("meter-tick")
        self.attach(ticks, 1, len(names), 1, 1)
        self.attach(unit, 2, len(names), 1, 1)

    def set_levels(self, levels, peaks=None):
        for index, (rail, text) in enumerate(zip(self.rails, self.readouts)):
            value = levels[index] if levels and len(levels) == len(self.rails) else None
            peak = peaks[index] if peaks and len(peaks) == len(self.rails) else None
            previous_value, previous_peak = self.values[index]
            if (value, peak) == (previous_value, previous_peak):
                continue
            # Keep the latest sample for draws triggered by size or theme changes.
            self.values[index] = value, peak
            if value != previous_value:
                reading = dbfs(value)
                if reading != text.get_label():
                    text.set_label(reading)
                    if self.vertical:
                        rail.set_tooltip_text(reading)
            if self.drawing:
                if (fraction(value), fraction(peak)) != (fraction(previous_value), fraction(previous_peak)):
                    rail.queue_draw()
            elif value != previous_value:
                segments = round(32 * fraction(value))
                if segments != rail.get_value():
                    rail.set_value(segments)

    def size_rails(self, width, *, height=None):
        if self.vertical:
            return
        if height is None:
            height = min(26, max(18, round(width * .016)))
        for rail in self.rails:
            if self.drawing and rail.get_content_height() != height:
                rail.set_content_height(height)

    def size_vertical(self, length, width):
        for rail in self.rails:
            if self.drawing:
                if rail.get_content_height() != length:
                    rail.set_content_height(length)
                if rail.get_content_width() != width:
                    rail.set_content_width(width)
            elif rail.get_size_request() != (width, length):
                rail.set_size_request(width, length)

    @staticmethod
    def draw_rail(_area, cr, width, height, data):
        values, index, vertical = data
        segments = (26 if width >= 22 else 22) if vertical else 32
        if vertical:
            cr.translate(0, height)
            cr.rotate(-math.pi / 2)
            width, height = height, width
        colors = _area.get_root().colors
        value, peak = values[index]
        edge = fraction(value) * width
        full = min(segments, int(edge * segments / width)) if width else 0
        start = full * width / segments
        partial = max(0, min(width / segments - 2, edge - start))
        high, red = math.ceil(.8 * segments), math.ceil(.95 * segments)
        scale = cr.get_target().get_device_scale()

        # Disjoint rectangles can share one fill. Keep the fractional edge
        # and the peak out of the cache so neither is rounded to a segment.
        cr.append_path(_segment_path(width, height, segments, 0, segments, scale))
        cr.set_source_rgb(*colors["rail"])
        cr.fill()
        for first, last, key in ((0, high, "green"), (high, red, "meter_high"),
                                 (red, segments, "red")):
            if first > full or (first == full and not partial):
                break
            if first < full:
                cr.append_path(_segment_path(width, height, segments, first, min(full, last), scale))
            if full < last and partial:
                cr.rectangle(start, 0, partial, height)
            cr.set_source_rgb(*colors[key])
            cr.fill()
        peak_edge = fraction(peak) * width
        if peak_edge:
            cr.set_source_rgb(*colors["text"])
            cr.rectangle(min(width - 2, peak_edge), 0, 2, height)
            cr.fill()

    @staticmethod
    def draw_ticks(area, cr, width, height):
        cr.set_source_rgb(*area.get_root().colors["muted"])
        cr.set_font_size(11)
        for part, text in ((0, "-60"), (1 / 3, "-40"), (2 / 3, "-20"), (5 / 6, "-10"), (1, "0")):
            if (width < 112 and part in (1 / 3, 5 / 6)) or (width < 66 and part == 2 / 3):
                continue
            extent = cr.text_extents(text).width
            x = max(0, min(width - extent, width * part - extent / 2))
            cr.move_to(x, min(12, height))
            cr.show_text(text)
