# SPDX-License-Identifier: GPL-2.0-only
"""GTK layout and Cairo drawing for the four stages of an audio path."""
from bisect import bisect_right
from math import hypot, tau
from weakref import ref

import gi

gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene, Gtk, Pango  # pyright: ignore[reportAttributeAccessIssue]


PERIOD = 4_000_000  # The four-second cycle in outputs/lecture.gif.
FRAME_INTERVAL = 1_000_000 // 24
FULL_TRACK_HEIGHT = 100
# The scroll viewport excludes the permanent controls and window chrome.
FULL_TRACK_VIEWPORT_HEIGHT = 850


class SignalPulse(Gtk.Widget):
    def do_snapshot(self, snapshot):
        self.get_parent().draw_pulse(snapshot)


class SignalPathDiagram(Gtk.Overlay):
    def __init__(self, stages, titles, lines, drawing, *, compact_track_height=FULL_TRACK_HEIGHT, vertical=False):
        super().__init__()
        self.stages = stages
        self.vertical = vertical
        self.compact_track_height = compact_track_height
        self.track_height = -1
        self.titles = titles
        self.lines = lines
        self.grid = Gtk.Grid(column_homogeneous=True, column_spacing=10, row_spacing=6)
        self.set_child(self.grid)
        self.gap = Gtk.Box(can_target=False)
        self.grid.attach(self.gap, 0, 0, 1, 1)
        for stage in stages:
            self.grid.attach(stage, 0, 0, 1, 1)
        self.horizontal = None
        self.bounded_cards = None
        self.layout_width = None
        self.track = self.pulse = None
        self.active = False
        self.tick_id = self.settings_handler = 0
        self.origin = self.next_frame = self.last_frame = 0
        self.phase = 0.
        self.points = self.distances = ()
        self.nodes = ()
        self.geometry = None
        self.marker_distances = ()
        if drawing:
            owner = ref(self)

            def draw(widget, cr, width, height):
                diagram = owner()
                if diagram is not None:
                    diagram.draw_track(widget, cr, width, height)

            self.track = Gtk.DrawingArea(can_target=False)
            self.track.set_draw_func(draw)
            self.add_overlay(self.track)
            self.pulse = SignalPulse(can_target=False)
            self.add_overlay(self.pulse)
            self.connect("map", SignalPathDiagram.mapped)
            self.connect("unmap", SignalPathDiagram.unmapped)
        if vertical:
            self.grid.set_column_homogeneous(False)
            self.grid.set_column_spacing(4)
            self.grid.set_row_spacing(24)
            self.grid.set_row_homogeneous(True)

        self.reflow(0)

    def set_stage_title(self, index, title):
        heading = self.titles[index]
        if heading.get_label() != title:
            heading.set_label(title)

    def set_stage_reading(self, index, text, tooltip=None):
        for value, part in zip(self.lines[index], (*text.split("\n"), " ")):
            if value.get_label() != part:
                value.set_label(part)
        stage = self.stages[index]
        tooltip = tooltip or text
        if stage.get_tooltip_text() != tooltip:
            stage.set_tooltip_text(tooltip)

    def reflow(self, width, *, viewport_height=0):
        if self.vertical:
            self.reflow_vertical(width)
            return
        horizontal = width >= 880
        bounded_cards = width >= 535
        track_height = -1
        if horizontal:
            track_height = (FULL_TRACK_HEIGHT if viewport_height >= FULL_TRACK_VIEWPORT_HEIGHT
                            else self.compact_track_height)
        height_changed = track_height != self.track_height
        if height_changed:
            self.track_height = track_height
            self.gap.set_size_request(-1, track_height)
        same_layout = horizontal == self.horizontal and bounded_cards == self.bounded_cards
        if (horizontal and width != self.layout_width) or not same_layout:
            for index, stage in enumerate(self.stages):
                chars = 17 if index == 3 else 18
                if horizontal:
                    style = stage.get_style_context()
                    padding, border = style.get_padding(), style.get_border()
                    icon_width = stage.get_first_child().get_pixel_size()
                    chrome = padding.left + padding.right + border.left + border.right + icon_width + stage.get_spacing()
                    slot = (width - 3 * self.grid.get_column_spacing()) // 4
                for value in (self.titles[index], *self.lines[index]):
                    label_width = chars if bounded_cards else -1
                    if horizontal:
                        context = value.get_pango_context()
                        metrics = context.get_metrics(None, None)
                        em = max(metrics.get_approximate_char_width(), metrics.get_approximate_digit_width())
                        limit = max(1, (slot - chrome) * Pango.SCALE // em)
                        label_width = min(chars, limit)
                    if value.get_width_chars() != label_width:
                        value.set_width_chars(label_width)
                    maximum = label_width if horizontal else chars
                    if value.get_max_width_chars() != maximum:
                        value.set_max_width_chars(maximum)
        self.layout_width = width
        if same_layout:
            if height_changed:
                self.invalidate_geometry()
            return
        self.horizontal = horizontal
        self.bounded_cards = bounded_cards
        manager = self.grid.get_layout_manager()

        def place(widget, column, row, span, rows):
            cell = manager.get_layout_child(widget)
            cell.set_column(column)
            cell.set_row(row)
            cell.set_column_span(span)
            cell.set_row_span(rows)

        if horizontal:
            place(self.gap, 0, 1, 4, 1)
        else:
            place(self.gap, 3, 0, 1, 4)
        for index, stage in enumerate(self.stages):
            if horizontal:
                place(stage, index, 2 * (index % 2), 1, 1)
                stage.set_valign(Gtk.Align.START if index % 2 else Gtk.Align.END)
                stage.set_halign(Gtk.Align.CENTER)
            else:
                place(stage, 4 * (index % 2), index, 3, 1)
                stage.set_valign(Gtk.Align.FILL)
                stage.set_halign((Gtk.Align.START if index % 2 else Gtk.Align.END)
                                 if bounded_cards else Gtk.Align.FILL)
        self.invalidate_geometry()

    def reflow_vertical(self, width):
        # Stagger the cards across the whole column. The route crosses in
        # the inter-card spaces, leaving the full readings clear of the track.
        compact = width < 220
        if self.horizontal is False and width == self.layout_width:
            return
        self.horizontal = False
        self.bounded_cards = compact
        self.layout_width = width
        manager = self.grid.get_layout_manager()
        cell = manager.get_layout_child(self.gap)
        cell.set_column(0)
        cell.set_row(0)
        cell.set_row_span(len(self.stages))
        self.gap.set_hexpand(True)
        self.gap.set_size_request(-1, -1)
        for index, stage in enumerate(self.stages):
            cell = manager.get_layout_child(stage)
            cell.set_column(0)
            cell.set_row(index)
            stage.set_margin_start(24 if index % 2 == 0 else 0)
            stage.set_margin_end(24 if index % 2 else 0)
            stage.set_hexpand(True)
            stage.set_halign(Gtk.Align.FILL)
            stage.set_vexpand(True)
            stage.set_valign(Gtk.Align.START if index == 0 else
                             Gtk.Align.END if index == len(self.stages) - 1 else Gtk.Align.CENTER)
            stage.set_orientation(Gtk.Orientation.VERTICAL if compact else Gtk.Orientation.HORIZONTAL)
            stage.set_spacing(4)
            stage.get_first_child().set_pixel_size(22)
            style = stage.get_style_context()
            padding, border = style.get_padding(), style.get_border()
            chrome = 24 + padding.left + padding.right + border.left + border.right
            if not compact:
                chrome += 26
            for value in (self.titles[index], *self.lines[index]):
                metrics = value.get_pango_context().get_metrics(None, None)
                em = max(metrics.get_approximate_char_width(), metrics.get_approximate_digit_width())
                chars = max(1, min(22, (width - chrome) * Pango.SCALE // em))
                if value.get_width_chars() != chars:
                    value.set_width_chars(chars)
                if value.get_max_width_chars() != chars:
                    value.set_max_width_chars(chars)
                value.set_wrap(False)
                value.set_ellipsize(Pango.EllipsizeMode.END)
        self.invalidate_geometry()

    def invalidate_geometry(self):
        if self.track is not None:
            self.track.queue_draw()

    def mapped(self, *_):
        self.settings_handler = self.get_settings().connect("notify::gtk-enable-animations", self.sync_animation)
        self.sync_animation()

    def unmapped(self, *_):
        self.get_settings().disconnect(self.settings_handler)
        self.settings_handler = 0
        self.stop_animation()

    def set_active(self, active):
        if active != self.active:
            self.active = active
            self.sync_animation()

    def track_visible(self):
        root = self.get_root()
        viewport = getattr(root, "scroll", None)
        if not viewport or not self.gap.get_height():
            return True
        valid, bounds = self.gap.compute_bounds(viewport)
        # Include the halo around the path, even at the edge of a scroll.
        return not valid or (-14 - bounds.get_height() < bounds.get_y() < viewport.get_height() + 14)

    def sync_animation(self, *_):
        if (self.pulse is None or not self.get_mapped()
                or getattr(self.get_root(), "presentation_suspended", False)
                or not self.get_settings().get_property("gtk-enable-animations")):
            self.stop_animation()
        elif not getattr(self.get_root(), "resize_animations_paused", False):
            if not self.active or not self.track_visible():
                self.stop_animation()
            elif not self.tick_id:
                self.origin = self.next_frame = self.last_frame = 0
                # The animation has its own 24 Hz cadence. A permanent GTK
                # tick also wakes the compositor on every unused display frame.
                self.tick_id = GLib.timeout_add(round(FRAME_INTERVAL / 1000), self.tick, self.pulse, None)

    def stop_animation(self):
        if self.tick_id:
            GLib.source_remove(self.tick_id)
            self.tick_id = 0
            self.pulse.queue_draw()

    def tick(self, widget, clock):
        now = clock.get_frame_time() if clock else GLib.get_monotonic_time()
        previous, self.last_frame = self.last_frame, now
        if getattr(self.get_root(), "resize_animations_paused", False):
            if self.origin and previous:
                self.origin += now - previous
            self.next_frame = 0
            return GLib.SOURCE_CONTINUE
        if not self.origin:
            self.origin = now - round(self.phase * PERIOD)
        if now >= self.next_frame:
            elapsed = now - self.origin
            self.next_frame = now + FRAME_INTERVAL - elapsed % FRAME_INTERVAL
            self.phase = elapsed % PERIOD / PERIOD
            widget.queue_draw()
        return GLib.SOURCE_CONTINUE

    def draw_track(self, _widget, cr, _width, _height):
        allocated, corridor = self.gap.compute_bounds(self)
        if not allocated:
            return
        nodes, stems, rectangles = [], [], []
        for index, stage in enumerate(self.stages):
            allocated, rect = stage.compute_bounds(self)
            if not allocated:
                return
            rectangles.append(rect)
            first_side = index % 2 == 0
            if self.horizontal:
                x = rect.get_x() + rect.get_width() / 2
                y = corridor.get_y() + (12 if first_side else corridor.get_height() - 12)
                edge = rect.get_y() + rect.get_height() if first_side else rect.get_y()
                nodes.append((x, y))
                stems.append((x, edge))
            elif self.vertical:
                edge = rect.get_x() if first_side else rect.get_x() + rect.get_width()
                x = edge + (-12 if first_side else 12)
                y = rect.get_y() + rect.get_height() / 2
                nodes.append((x, y))
                stems.append((edge, y))
            else:
                x = corridor.get_x() + corridor.get_width() * (.23 if first_side else .77)
                y = rect.get_y() + rect.get_height() / 2
                edge = rect.get_x() + rect.get_width() if first_side else rect.get_x()
                nodes.append((x, y))
                stems.append((edge, y))
        node_key = self.horizontal, tuple(nodes)
        # Every vertical card has the same row height; a resize can still
        # move the inter-card gaps without moving a marker.
        if self.vertical:
            node_key += (tuple((rect.get_y(), rect.get_height()) for rect in rectangles),)
        rebuild = self.geometry != node_key
        samples, marker_indexes = [], [0]
        colors = self.get_root().colors
        for index, (start, end) in enumerate(zip(nodes, nodes[1:])):
            if self.vertical:
                # The two tangents enter and leave the gap vertically.
                # Draw and flatten the very same Cairo path for the pulse.
                cr.move_to(*start)
                top = rectangles[index].get_y() + rectangles[index].get_height()
                bottom = rectangles[index + 1].get_y()
                mid = (top + bottom) / 2
                cr.line_to(start[0], top)
                cr.curve_to(start[0], mid, end[0], mid, end[0], bottom)
                cr.line_to(*end)
                self.stroke_segment(cr, colors["pulse"], samples if rebuild else None)
            else:
                self.draw_segment(cr, start, end, colors["pulse"], samples if rebuild else None)
            if rebuild:
                marker_indexes.append(len(samples) - 1)
        if rebuild:
            self.nodes = self.horizontal, tuple(nodes)
            self.geometry = node_key
            self.points, self.distances = tuple(samples), self.arc_lengths(samples)
            self.marker_distances = tuple(self.distances[index] for index in marker_indexes)
        for (x, y), (sx, sy) in zip(nodes, stems):
            cr.set_source_rgba(*colors["pulse"], .35)
            cr.set_line_width(1)
            cr.move_to(sx, sy)
            cr.line_to(x, y)
            cr.stroke()
            cr.arc(x, y, 7, 0, tau)
            cr.set_source_rgb(*colors["panel"])
            cr.fill_preserve()
            cr.set_source_rgb(*colors["pulse"])
            cr.set_line_width(2.5)
            cr.stroke()

    def draw_segment(self, cr, start, end, color, samples):
        # Work along the main axis, then exchange axes for a compact window.
        def xy(u, v):
            return (u, v) if self.horizontal else (v, u)

        a, b = xy(*start)
        d, e = xy(*end)
        elbow = a + .63 * (d - a)
        mid = (elbow + d) / 2
        cr.move_to(*start)
        cr.line_to(*xy(elbow, b))
        cr.curve_to(*xy(mid, b), *xy(mid, e), *end)
        self.stroke_segment(cr, color, samples)

        # At the midpoint of the cubic the tangent follows this direction.
        x, y = xy((elbow + 6 * mid + d) / 8, (b + e) / 2)
        dx, dy = xy((d - elbow) / 2, e - b)
        length = hypot(dx, dy)
        if not length:
            return
        dx, dy = dx / length, dy / length
        cr.move_to(x + 8 * dx, y + 8 * dy)
        cr.line_to(x - 6 * dx - 5 * dy, y - 6 * dy + 5 * dx)
        cr.line_to(x - 6 * dx + 5 * dy, y - 6 * dy - 5 * dx)
        cr.close_path()
        cr.fill()

    def stroke_segment(self, cr, color, samples):
        if samples is not None:
            flat = list(cr.copy_path_flat())
            if samples:
                flat = flat[1:]  # The segments share their endpoints.
            samples.extend(point for _, point in flat)
        cr.set_source_rgba(*self.get_root().colors["pulse"], .40)
        cr.set_line_width(6)
        cr.stroke_preserve()
        cr.set_source_rgb(*color)
        cr.set_line_width(3.5)
        cr.stroke()


    @staticmethod
    def arc_lengths(points):
        distances = [0.]
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            distances.append(distances[-1] + hypot(x2 - x1, y2 - y1))
        return tuple(distances)

    def draw_pulse(self, snapshot):
        if not self.tick_id or not self.distances or not self.distances[-1]:
            return
        colors = self.get_root().colors
        total = self.distances[-1]
        head = self.phase * total
        segment = min(bisect_right(self.distances, head), len(self.points) - 1)
        start, end = self.distances[segment - 1:segment + 1]
        fraction = (head - start) / (end - start) if end > start else 0
        x1, y1 = self.points[segment - 1]
        x2, y2 = self.points[segment]
        center = x1 + fraction * (x2 - x1), y1 + fraction * (y2 - y1)

        glows = []
        for (x, y), distance in zip(self.nodes[1], self.marker_distances):
            proximity = 1 - abs(head - distance) / (.045 * total)
            if proximity > 0:
                glows.append((x, y, proximity * proximity))
        # Restrict the animated Cairo node to the moving point and the nearby halo.
        xs, ys = zip(center, *((x, y) for x, y, _ in glows))
        left, top = min(xs) - 14, min(ys) - 14
        bounds = Graphene.Rect().init(left, top, max(xs) + 14 - left, max(ys) + 14 - top)
        cr = snapshot.append_cairo(bounds)

        # A marker peaks when the head reaches it and fades on either side.
        for x, y, glow in glows:
            cr.set_source_rgba(*colors["pulse"], .32 * glow)
            cr.arc(x, y, 9.5 + 2.5 * glow, 0, tau)
            cr.fill()
            cr.set_source_rgb(*colors["panel"])
            cr.arc(x, y, 7 + 3 * glow, 0, tau)
            cr.fill_preserve()
            cr.set_source_rgb(*colors["pulse"])
            cr.set_line_width(2.5)
            cr.stroke()
        cr.set_source_rgba(*colors["pulse"], .30)
        cr.arc(*center, 8, 0, tau)
        cr.fill()
        cr.set_source_rgb(*colors["pulse"])
        cr.arc(*center, 4.8, 0, tau)
        cr.fill()
        cr.set_source_rgba(*colors["panel"], .60)
        cr.arc(*center, 2.2, 0, tau)
        cr.fill()
