# SPDX-License-Identifier: GPL-2.0-only
"""Application-local GTK scheme and the matching Cairo and SVG colours."""
from functools import lru_cache
from pathlib import Path

from gi.repository import GLib, Gtk  # pyright: ignore[reportAttributeAccessIssue]


DATA = Path(__file__).resolve().parents[1] / "data"
THEMES = {"system": "Système", "light": "Clair", "dark": "Sombre"}
Scheme = Gtk.InterfaceColorScheme


def scheme_for(choice, settings):
    if choice == "dark":
        return Scheme.DARK
    if choice == "light":
        return Scheme.LIGHT
    scheme = settings.props.gtk_interface_color_scheme
    if scheme in (Scheme.DARK, Scheme.LIGHT):
        return scheme
    # Some X11 desktops only publish the GTK theme name.
    name = settings.props.gtk_theme_name.lower()
    if settings.props.gtk_application_prefer_dark_theme or "dark" in name.split("-"):
        return Scheme.DARK
    return Scheme.LIGHT


def read_colors(widget):
    # Resolve GTK's named colours once per change, never during a meter tick.
    context = widget.get_style_context()
    colors = {}
    for key in ("panel", "control", "text", "muted", "line", "blue", "accent", "green", "red",
                "rail", "activity", "meter_high", "route1", "route2", "route3", "pulse"):
        found, color = context.lookup_color("ob_" + key)
        if not found:
            raise ValueError(f"Couleur GTK manquante : ob_{key}")
        colors[key] = (color.red, color.green, color.blue)
    return colors


class Appearance:
    def __init__(self, window, choice):
        self.settings = window.get_settings()
        self.provider = Gtk.CssProvider()
        self.choice = choice
        self.provider.load_from_path(str(DATA / "style.css"))
        self.handlers = []
        window.connect("realize", self.attach)
        window.connect("unrealize", self.detach)

    def attach(self, window):
        self.provider.props.prefers_color_scheme = scheme_for(self.choice, self.settings)
        Gtk.StyleContext.add_provider_for_display(
            window.get_display(), self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window.colors = read_colors(window)
        self.handlers = [
            self.settings.connect("notify::" + name, self.system_changed, window)
            for name in ("gtk-interface-color-scheme", "gtk-theme-name", "gtk-application-prefer-dark-theme")
        ]

    def detach(self, window):
        for handler in self.handlers:
            self.settings.disconnect(handler)
        self.handlers.clear()
        Gtk.StyleContext.remove_provider_for_display(window.get_display(), self.provider)

    def system_changed(self, settings, prop, window):
        if self.choice == "system":
            self.apply(window, self.choice)

    def apply(self, window, choice):
        self.choice = choice
        if not window.get_realized():
            return
        scheme = scheme_for(choice, self.settings)
        if self.provider.props.prefers_color_scheme != scheme:
            self.provider.props.prefers_color_scheme = scheme
            window.colors = read_colors(window)
            repaint(window)


def repaint(widget):
    # Keep focus, popovers, live audio widgets and animation clocks intact.
    if isinstance(widget, Gtk.DrawingArea):
        widget.queue_draw()
    elif getattr(widget, "ob_svg", None):
        refresh_svg(widget)
    child = widget.get_first_child()
    while child:
        repaint(child)
        child = child.get_next_sibling()


def set_svg(widget, name, active=False):
    if not hasattr(widget, "ob_svg"):
        widget.connect("map", refresh_svg)
    widget.ob_svg = (name, active)
    if widget.get_mapped():
        refresh_svg(widget)


def refresh_svg(widget):
    if not widget.ob_svg:
        return
    name, active = widget.ob_svg
    colors = widget.get_root().colors

    def hex_color(key):
        return "#" + "".join(f"{round(c * 255):02x}" for c in colors[key])

    accent = "red" if name == "scout-v19.5" else "green" if active else "accent"
    icon = svg(name, hex_color(accent), hex_color("text"),
               hex_color("panel"), hex_color("control"), hex_color("muted"), hex_color("line"))
    if isinstance(widget, Gtk.Picture):
        widget.set_paintable(icon)
    else:
        widget.set_from_paintable(icon)


@lru_cache(maxsize=32)
def svg(name, accent, text, panel, control, muted, line):
    source = (DATA / "playback-icons" / f"{name}.svg").read_text()
    # The animated rings are drawn separately by Cairo.
    source = source.replace('class="tm-scout-pulse', 'fill="none" stroke="none" class="tm-scout-pulse')
    source = source.replace('class="tm-scout-accent"', f'stroke="{accent}"')
    for original, color in (("#285fac", accent), ("#1153a4", accent), ("currentColor", text),
                            ("#253248", text), ("#ffffff", panel), ("#526176", muted),
                            ("#dce7f6", line), ("#f9fafc", control), ("#e1e7ee", panel),
                            ("#f8fbff", panel)):
        source = source.replace(original, color)
    return Gtk.Svg.new_from_bytes(GLib.Bytes.new(source.encode()))
