# SPDX-License-Identifier: GPL-2.0-only
"""Open Blaster GTK4 audio workspace."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import json
import logging
import math
from pathlib import Path
import shutil
import signal
import sys
import weakref
from threading import Event
from tempfile import NamedTemporaryFile

from launcher import APP_VERSION

import gi
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
try:
    gi.require_foreign("cairo")
except ImportError:
    DRAWING_AVAILABLE = False
else:
    DRAWING_AVAILABLE = True
# PyGObject loads these namespaces dynamically from the installed typelibs.
from gi.repository import Gdk, Gio, GLib, GLibUnix, Gtk, Pango  # pyright: ignore[reportAttributeAccessIssue]

import audio
from appearance import Appearance, THEMES, set_svg
from audio_writer import AudioWriter
from cards import ae9 as ae9_card
import help_text
import i18n
from i18n import gettext_text as tr, ngettext_text as _n, pgettext_text as _p
import rate_preferences as rates
import sbx_profiles
import peq
from recording_meter import MeterDisplay, RecordingMeter, dbfs
from signal_path import SignalPathDiagram


LOG = logging.getLogger("open_blaster")
ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets/runtime"
ZXR_CONNECTOR_ART = ROOT / "assets/connectique-v18/zxr-fixation.webp"
AE9_CONNECTOR_ART = ROOT / "assets/connectique-v18/ae9-fixation.png"
AE7_CONNECTOR_ART = ROOT / "assets/connectique-v18/ae7-fixation.png"
H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL
RATE_SAVE_ERROR = "Enregistrement de la préférence de fréquence impossible."
SPEAKER_NAMES = {"FL": "Avant gauche", "FC": "Centre", "FR": "Avant droite",
                 "RR": "Arrière droite", "RL": "Arrière gauche", "LFE": "Caisson"}
SPEAKER_POSITIONS = {"FL": (.19, .41), "FC": (.5, .31), "FR": (.81, .41),
                     "RR": (.81, .85), "RL": (.19, .85), "LFE": (.84, .14)}
CAPTURE_LABELS = {"mic": "Microphone", "what_u_hear": "What U Hear",
                  "line": "Entrée ligne RCA", "optical": "Entrée optique"}
SCOUT_MODIFIERS = {
    "Ctrl + Alt": Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK,
    "Alt + Maj": Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SHIFT_MASK,
    "Ctrl + Maj": Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK,
}
SCOUT_KEYS = tuple("SJLM1234")
NAV_PAGES = {"Vue d’ensemble": "overview", "Lecture": "playback",
             "Enregistrement": "recording", "Mélangeur": "mixer", "Effets SBX": "sbx",
             "Égaliseur": "equalizer", "Scout Mode": "scout", "Encodeur": "encoder",
             "Diagnostic": "diagnostic", "Paramètres": "settings", "Aide": "help"}
METER_INTERVALS = {"fluid": 125_000, "balanced": 250_000, "eco": 500_000}
FADER_INTERVAL_MS = 60
# Cinnamon can deliver successive allocations a little more than 33 ms apart
# during a continuous drag. Resume on the first frame after this quiet period.
RESIZE_QUIET_US = 40_000
# V19.5 crop boxes and jack centres checked on the actual native WebPs.
# Each port records its centre, outer rim half-width in sheet pixels.
CONNECTOR_MAPS = {
    # Measured in the neutral master, from the V19.5 connectivity layout.
    "ae9": (("Carte · arrière", (210, 0, 260, 801), (
        ("acm_link", "Liaison ACM", 350, 136, 27),
        ("front_l", "RCA G", 350, 223, 26),
        ("front_r", "RCA D", 351, 305, 26),
        ("rear", "Arrière", 351, 386, 26),
        ("center", "Centre / sub", 351, 465, 26),
        ("optical_out", "TOSLINK sortie", 351, 545, 29),
        ("optical_in", "TOSLINK entrée", 351, 629, 29),
    )), ("ACM · avant et arrière", (465, 0, 1295, 801), (
        ("acm_combo", "XLR / TRS", 671, 285, 43),
        ("acm_mic", "Micro 3,5 mm", 862, 337, 25),
        ("acm_hp35", "Casque 3,5 mm", 979, 337, 25),
        ("acm_hp63", "Casque 6,35 mm", 1113, 336, 31),
        ("line_l", "Entrée G", 1435, 649, 28),
        ("line_r", "Entrée D", 1544, 649, 28),
    ))),
    "ae7": (("Carte · arrière", (0, 0, 724, 2172), (
        ("mic", "Micro / ligne", 362, 423, 77),
        ("phones", "Casque", 363, 640, 77),
        ("front", "Avant G/D", 361, 855, 77),
        ("rear", "Arrière G/D", 362, 1072, 77),
        ("center", "Centre / caisson", 362, 1290, 77),
        ("optical_out", "S/PDIF", 363, 1508, 70),
    )),),
    "zxr": (("Carte principale", (288, 0, 370, 1024), (
        ("mic", "Micro", 455, 200, 57),
        ("phones", "Casque", 455, 333, 57),
        ("front_l", "RCA G", 455, 459, 48),
        ("front_r", "RCA D", 455, 570, 48),
        ("rear", "Arrière", 455, 674, 37),
        ("center", "Centre / sub", 455, 767, 37),
    )), ("DBpro", (899, 0, 370, 1024), (
        ("line_l", "Entrée G", 1058, 205, 51),
        ("line_r", "Entrée D", 1058, 327, 51),
        ("optical_out", "TOSLINK sortie", 1058, 450, 49),
        ("optical_in", "TOSLINK entrée", 1058, 564, 49),
    ))),
}
CONNECTOR_INPUTS = frozenset(("mic", "optical_in", "line_l", "line_r", "acm_mic", "acm_combo"))
JACK_PRESENCE_TEXT = {True: "Fiche détectée", False: "Fiche absente", None: "Branchement inconnu"}
# Only a translucent seam separates the two ACM views in the source sheet.
AE9_ACM_FRONT_HEIGHT = 510
AE9_ACM_LABEL_BAND = 46
AE9_CONNECTORS_WIDE = 632  # Two columns of 310 px and their 12 px gap.
LIVE_SETTINGS = frozenset(("filter", "gain", "eq_preset", "sbx_smart_mode", "acm_auto", "acm_display"))
LIVE_CAPTURE_SETTINGS = frozenset(("mic_gain", "capture_bits", "mic_eq", "morph",
                                   "voice", "echo", "noise", "smart"))
SPEAKER_LAYOUTS = {"2.0": ("FL", "FR"), "2.1": ("FL", "FR", "LFE"),
                   "4.0": ("FL", "FR", "RR", "RL"), "4.1": ("FL", "FR", "RR", "RL", "LFE"),
                   "5.1": tuple(SPEAKER_NAMES)}


def display_text(text):
    # Technical route values remain untouched until they reach a widget.
    translations = {
        "Casque": tr("Headphones"), "Enceintes": tr("Speakers"),
        "Carte · arrière": tr("Card · rear"),
        "ACM · avant et arrière": tr("ACM · front and rear"),
        "Liaison ACM": tr("ACM link"),
        "Micro 3,5 mm": tr("3.5 mm microphone"),
        "Casque 3,5 mm": tr("3.5 mm headphones"),
        "Casque 6,35 mm": tr("6.35 mm headphones"),
        "analogique": tr("analog"), "optique": tr("optical"),
        "Le pilote est en cours de rechargement.": tr("The driver is reloading."),
        "Plusieurs cartes Creative compatibles détectées.": tr("Multiple compatible Creative cards detected."),
        "Aucune AE-7, AE-9 ou ZxR active avec le pilote Creative.": tr(
            "No active AE-7, AE-9 or ZxR with the Creative driver."),
        "Identité de la carte Creative non confirmée.": tr("Creative card identity unconfirmed."),
        "La carte audio a changé. Nouvelle détection au prochain relevé.": tr(
            "The sound card changed. Detection will run again on the next observation."),
        "Carte détectée": tr("Card detected"),
        audio.CARD_LOST: tr("Sound card lost. A new observation is required."),
        audio.RATE_PREVIEW_CHANGED: tr("The suggestion changed. Review the new preview before authorizing it."),
        audio.RATE_AWAITING_PCM: tr("Clock set · hardware rate to be confirmed on the next playback."),
        RATE_SAVE_ERROR: tr("Could not save the sample rate preference."),
        "Carte · arrière": tr("Card · rear"),
        "Carte principale": tr("Main card"),
        "Micro / ligne": tr("Mic / line"),
        "Micro": tr("Mic"),
        "Avant G/D": tr("Front L/R"),
        "Arrière G/D": tr("Rear L/R"),
        "Centre / caisson": tr("Center / subwoofer"),
        "Centre / sub": tr("Center / sub"),
        "Arrière": tr("Rear"),
        "RCA G": tr("RCA L"),
        "RCA D": tr("RCA R"),
        "Entrée G": tr("Input L"),
        "Entrée D": tr("Input R"),
        "TOSLINK sortie": tr("TOSLINK out"),
        "TOSLINK entrée": tr("TOSLINK in"),
        "Opt. sortie": tr("Opt. out"),
        "Opt. entrée": tr("Opt. in"),
        "Avant gauche": tr("Front left"),
        "Avant droite": tr("Front right"),
        "Arrière gauche": tr("Rear left"),
        "Arrière droite": tr("Rear right"),
        "Centre": tr("Center speaker"),
        "Caisson": tr("Subwoofer"),
        "Entrée ligne RCA": tr("RCA line input"),
        "Entrée optique": tr("Optical input"),
        "Fiche détectée": tr("Plug detected"),
        "Fiche absente": tr("No plug detected"),
        "Branchement inconnu": tr("Connection unknown"),
        "Alt + Maj": tr("Alt + Shift"),
        "Ctrl + Maj": tr("Ctrl + Shift"),
        "Non remonté": tr("Not reported"),
        "Vue d’ensemble": tr("Overview"), "Lecture": tr("Playback"),
        "Enregistrement": tr("Recording"), "Mélangeur": tr("Mixer"),
        "Égaliseur": tr("Equalizer"), "Effets SBX": tr("SBX effects"),
        "Encodeur": tr("Encoder"), "Diagnostic": tr("Diagnostics"),
        "Paramètres": tr("Settings"), "Aide": tr("Help"),
        "TRAITEMENT": tr("PROCESSING"), "SYSTÈME": tr("SYSTEM"),
        "Lecture analogique": tr("Analog playback"), "Connectique": tr("Connections"),
        "Applications en lecture": tr("Playing applications"),
        "Sortie analogique": tr("Analog output"), "Chemin du signal": tr("Signal path"),
        "Format audio": tr("Audio format"), "Format de capture": tr("Capture format"),
        "Source d’enregistrement": tr("Recording source"),
        "Apparence et accessibilité": tr("Appearance and accessibility"),
        "Ouverture de session": tr("Startup"), "Carte et routage": tr("Card and routing"),
        "Sauvegarde et entretien": tr("Storage and maintenance"),
        "Apparence": tr("Appearance"), "Police de l’interface": tr("Interface font"),
        "Police du système": tr("System font"), "Animations": tr("Animations"),
        "Suivre le système": tr("Follow system"), "Réduire les animations": tr("Reduce animations"),
        "Actualisation des vumètres": tr("Meter refresh rate"),
        "Page à l’ouverture": tr("Startup page"), "Dernier onglet audio": tr("Last audio page"),
        "Clair": tr("Light"), "Sombre": tr("Dark"),
        "Configuration": tr("Configuration"), "Traitement": tr("Processing"),
        "Format et fréquence": tr("Format and rate"), "Réglages de lecture": tr("Playback settings"),
        "Réglages d’enregistrement": tr("Recording settings"),
        "Démarrage automatique indisponible.": tr("Automatic startup unavailable."),
        "Encodage temps réel": tr("Real-time encoding"),
        "Conditions de sortie": tr("Output conditions"),
        "Chemin du signal envisagé": tr("Intended signal path"),
        "Prise en charge": tr("Support"),
        "Profils d’écoute par modèle": tr("Listening profiles by model"),
        "Préréglages et sortie": tr("Presets and output"),
        "Réglages SBX": tr("SBX settings"),
        "Profils de jeux": tr("Game profiles"),
        "Raccourci clavier": tr("Keyboard shortcut"),
        "Traitements de lecture": tr("Playback processing"),
        "Disponibilité": tr("Availability"),
        "Guide d’Open Blaster": tr("Open Blaster guide"),
        "Canaux analogiques": tr("Analog channels"),
        "Retour d’écoute": tr("Monitoring"),
        "Sortie numérique S/PDIF": tr("Digital S/PDIF output"),
        "Fichier local": tr("Local file"),
        "Sortie système par défaut": tr("Default system output"),
        "Fréquence de référence PipeWire": tr("PipeWire reference rate"),
        "Non identifiée": tr("Not identified"),
        "Non confirmée": tr("Not confirmed"),
        "Non relevé": tr("Not observed"),
        "Indisponible": tr("Unavailable"),
        "Source": tr("Source"),
        "Format": tr("Format"),
        "Destination": tr("Destination"),
        "Carte": tr("Card"),
        "Port demandé": tr("Requested port"),
        "Système": tr("System"),
        "Stéréo": tr("Stereo"),
        "Son coupé": tr("Muted"),
        "Bascule en cours": tr("Switch in progress"),
        "PCM 1 · sortie non confirmée": tr("PCM 1 · output unconfirmed"),
        "Fluide · 8/s": tr("Smooth · 8/s"),
        "Standard · 4/s": tr("Standard · 4/s"),
        "Économie · 2/s": tr("Economy · 2/s"),
    }
    if not isinstance(text, str):
        return text
    if text.startswith(audio.RATE_PCM_INCOMPLETE):
        return tr("Transition incomplete: clock set, ALSA PCM") + text[len(audio.RATE_PCM_INCOMPLETE):]
    route = text.removesuffix(" · consigne ALSA")
    if route != text and route in ("Casque", "Enceintes"):
        return tr("{output} · ALSA setting").format(output=display_text(route))
    return translations.get(text, text)


def label(text="", *classes):
    widget = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    for css in classes:
        widget.add_css_class(css)
    return widget


def box(orientation=V, spacing=8, *classes):
    widget = Gtk.Box(orientation=orientation, spacing=spacing)
    for css in classes:
        widget.add_css_class(css)
    return widget


def panel(title):
    widget = box(V, 10, "ob-card", "overview-panel")
    widget.append(label(display_text(title), "ob-heading"))
    return widget


def column_flow(count):
    return Gtk.FlowBox(min_children_per_line=1, max_children_per_line=count,
                       homogeneous=True, column_spacing=8, row_spacing=8,
                       selection_mode=Gtk.SelectionMode.NONE)


def select_face(text):
    face = box(H, 8)
    value = label(text)
    value.set_hexpand(True)
    face.append(value)
    face.append(Gtk.Image.new_from_icon_name("pan-down-symbolic"))
    return face


def playback_heading(title, detail, css):
    row = box(H, 8)
    name = label(title, "ob-value")
    name.set_hexpand(True)
    row.append(name)
    row.append(label(detail, css))
    return row


def playback_icon(name, size):
    icon = Gtk.Image(pixel_size=size)
    set_svg(icon, name)
    return icon


def scout_dial(active):
    dial = Gtk.Overlay()
    frame = Gtk.Box()
    frame.set_size_request(144, 205)
    dial.set_child(frame)
    picture = Gtk.Picture(content_fit=Gtk.ContentFit.SCALE_DOWN)
    set_svg(picture, "scout-v19.5", active)
    dial.add_overlay(picture)
    if DRAWING_AVAILABLE:
        ripple = Gtk.DrawingArea(can_target=False, visible=active)
        last_frame = elapsed = 0

        def tick(widget):
            nonlocal last_frame, elapsed
            now = GLib.get_monotonic_time()
            if (not getattr(widget.get_root(), "presentation_suspended", False)
                    and not getattr(widget.get_root(), "resize_animations_paused", False)
                    and widget.get_settings().get_property("gtk-enable-animations")):
                if last_frame:
                    elapsed += (now - last_frame) / 1_000_000
                widget.queue_draw()
            last_frame = now
            return GLib.SOURCE_CONTINUE

        def draw(widget, cr, width, height):
            if not widget.get_settings().get_property("gtk-enable-animations"):
                return
            size = min(width, height, 200)
            cr.set_line_width(size * 2.6 / 200)
            for delay in (0, 1.25):
                if elapsed < delay:
                    continue
                phase = (elapsed - delay) % 2.5 / 2.5
                progress = min(1, phase / .75)
                ease = 1 - (1 - progress) ** 2
                cr.set_source_rgba(*widget.get_root().colors["red"], .86 * (1 - ease))
                cr.arc(width / 2, height / 2, size * .3 * (.48 + .88 * ease), 0, math.tau)
                cr.stroke()

        ripple.set_draw_func(draw)
        tick_id = 0

        def sync(widget, visible):
            nonlocal tick_id, last_frame
            visible = visible and widget.get_visible() and widget.get_settings().get_property("gtk-enable-animations")
            if visible and not tick_id:
                tick_id = GLib.timeout_add(33, tick, widget)
            elif not visible and tick_id:
                GLib.source_remove(tick_id)
                tick_id = last_frame = 0

        def mapped(widget):
            window = widget.get_root()
            widget.motion_handler = widget.get_settings().connect(
                "notify::gtk-enable-animations", window.sync_path_visibility)
            window.sync_path_visibility()

        def unmapped(widget):
            widget.get_settings().disconnect(widget.motion_handler)
            sync(widget, False)

        ripple.sync_radar = sync
        ripple.connect("unmap", unmapped)
        ripple.connect("map", mapped)
        dial.add_overlay(ripple)

    def update(active):
        set_svg(picture, "scout-v19.5", active)
        if DRAWING_AVAILABLE:
            ripple.set_visible(active)

    dial.set_active = update
    return dial


class ChannelPlan(Gtk.Box):
    def __init__(self, names, configuration, headphones, select, start, stop):
        super().__init__(orientation=V, spacing=8, valign=Gtk.Align.START)
        self.names = {channel: display_text(name) for channel, name in names.items()}
        self.headphones = headphones
        self.configuration = configuration
        self.append(playback_heading(tr("Headphone test") if headphones else tr("Speaker layout"),
                                     display_text(configuration), "playback-badge"))
        frame = box(V, 4, "playback-diagram")
        frame.set_vexpand(True)
        diagram = Gtk.Overlay(vexpand=True)
        self.backdrop = Gtk.Box()
        self.backdrop.set_size_request(-1, 98 if headphones else 270)
        diagram.set_child(self.backdrop)
        self.buttons = {}
        listener = self.marker("listener", tr("Listening position"), 31)
        for channel, title in self.names.items():
            kind = "headphone" if headphones else ("sub" if channel == "LFE" else "speaker")
            icon = self.marker(kind, title, 27, True)
            button = Gtk.Button(child=icon)
            button.add_css_class("playback-channel")
            button.connect("clicked", select, channel)
            self.buttons[channel] = button
        markers = {**self.buttons, "listener": listener}
        if headphones:
            positions = {"FL": (.21, .5), "listener": (.5, .5), "FR": (.79, .5)}
        else:
            diagram.add_css_class("playback-speakers")
            guides = Gtk.Picture(content_fit=Gtk.ContentFit.FILL, can_target=False)
            set_svg(guides, "guides")
            diagram.add_overlay(guides)
            markers["screen"] = self.marker("screen", tr("Screen"), 24)
            positions = {**SPEAKER_POSITIONS, "listener": (.5, .67), "screen": (.5, .09)}
        plane = Gtk.Fixed()
        for widget in markers.values():
            plane.put(widget, 0, 0)
        # Overlay the nodes without making the panel minimum size follow their positions.
        area = Gtk.DrawingArea(can_target=False)
        diagram.add_overlay(area)

        interactive_channels = frozenset(self.buttons)

        def place(_area, width, height):
            button_width = min(105, max(65, round(width * .26)), max(1, width // 3))
            for channel, widget in markers.items():
                x, y = positions[channel]
                if channel in interactive_channels:
                    w, h = button_width, 72
                    widget.set_size_request(w, h)
                else:
                    w = widget.measure(H, -1)[1]
                    h = widget.measure(V, w)[1]
                plane.move(widget, max(0, width * x - w / 2), max(0, height * y - h / 2))

        area.connect("resize", place)
        diagram.add_overlay(plane)
        diagram.set_clip_overlay(plane, True)
        frame.append(diagram)
        actions = box(H, 8)
        actions.set_margin_start(8)
        actions.set_margin_bottom(8)
        self.start = Gtk.Button(icon_name="media-playback-start-symbolic")
        self.start.set_tooltip_text(tr("Test available channels"))
        self.start.update_property([Gtk.AccessibleProperty.LABEL], [tr("Test available channels")])
        self.start.set_name("audio-control-test-channels")
        self.stop = Gtk.Button(child=label(tr("Stop")))
        for button, callback in ((self.start, start), (self.stop, stop)):
            button.add_css_class("playback-button")
            button.connect("clicked", callback)
            actions.append(button)
        frame.append(actions)
        self.append(frame)
        status = box(H, 6)
        self.status_dot = box(H, 0, "playback-test-dot")
        self.status_dot.set_valign(Gtk.Align.CENTER)
        self.status = label("", "ob-subtle", "playback-test-status")
        status.append(self.status_dot)
        status.append(self.status)
        self.append(status)

    @staticmethod
    def marker(kind, title, size, bordered=False):
        marker = box(V, 3, "playback-marker")
        icon = playback_icon(kind, size)
        if bordered:
            icon.add_css_class("playback-channel-icon")
        icon.set_halign(Gtk.Align.CENTER)
        marker.append(icon)
        name = label(title)
        name.set_wrap(bordered)
        name.set_justify(Gtk.Justification.CENTER)
        name.set_halign(Gtk.Align.CENTER)
        marker.append(name)
        return marker

    def sync(self, selected, active, available, running, message):
        for channel, button in self.buttons.items():
            for css, enabled in (("selected", channel == selected), ("testing", channel == active)):
                (button.add_css_class if enabled else button.remove_css_class)(css)
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if channel == selected else Gtk.AccessibleTristate.FALSE),
            ])
            button.set_tooltip_text(None if channel in available else tr("Test unavailable for this channel"))
            button.set_sensitive(not running)
        self.start.set_sensitive(bool(available) and not running)
        focused = self.stop.has_focus()
        self.stop.set_visible(running)
        if focused and not running and available:
            self.start.grab_focus()
        (self.status_dot.add_css_class if active else self.status_dot.remove_css_class)("testing")
        self.status.set_label(message)


@lru_cache(maxsize=16)
def texture(name, width, height, crop=None):
    with Image.open(ASSETS / name) as original:
        rgba = (original.crop(crop) if crop else original).convert("RGBA")
    rgba.thumbnail((width, height), Image.Resampling.LANCZOS)
    stride = rgba.width * 4
    return Gdk.MemoryTexture.new(
        rgba.width, rgba.height, Gdk.MemoryFormat.R8G8B8A8,
        GLib.Bytes.new(rgba.tobytes()), stride,
    )


@lru_cache(maxsize=32)
def installed_application_icon(desktop_id, title):
    desktop = desktop_id.removesuffix(".desktop") + ".desktop" if desktop_id else None
    applications = Gio.AppInfo.get_all()
    matches = ([app for app in applications if app.get_id() == desktop] if desktop else
               [app for app in applications if app.get_display_name().casefold() == title.casefold()])
    if len(matches) == 1:
        return matches[0].get_icon()


def usable_application_icon(icon, theme):
    if isinstance(icon, Gio.ThemedIcon):
        return any(theme.has_icon(name) for name in icon.get_names())
    if not isinstance(icon, Gio.FileIcon) or not (filename := icon.get_file().get_path()):
        return False
    path = Path(filename)
    if not path.is_absolute() or ".." in path.parts:
        return False
    for data in (GLib.get_user_data_dir(), *GLib.get_system_data_dirs()):
        for directory in ("icons", "pixmaps"):
            root = Path(data) / directory
            if not path.is_relative_to(root):
                continue
            try:
                resolved = path.resolve(strict=True)
                return resolved.is_relative_to(root.resolve(strict=True)) and resolved.is_file()
            except (OSError, RuntimeError):
                return False
    return False


def displayed_playback_applications(session):
    if session is None:
        return ()
    if session.applications:
        return tuple(entry for entry in session.applications if not entry.system_sound)
    return tuple(audio.PlaybackApplication(title, route, None, None) for title, route in session.streams)


def application_image(entry, size):
    image = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
    theme = Gtk.IconTheme.get_for_display(image.get_display())
    if entry.icon_name and "/" not in entry.icon_name and theme.has_icon(entry.icon_name):
        image.set_from_icon_name(entry.icon_name)
    else:
        icon = installed_application_icon(entry.desktop_id, entry.title)
        if usable_application_icon(icon, theme):
            image.set_from_gicon(icon)
    image.set_pixel_size(size)
    image.set_valign(Gtk.Align.CENTER)
    return image


def picture(name, width, height, crop=None):
    try:
        artwork = texture(name, width, height, crop)
    except OSError as error:
        print(f"Illustration indisponible ({name}): {error}", file=sys.stderr)
        return label(tr("Illustration unavailable"), "ob-subtle")
    widget = Gtk.Picture.new_for_paintable(artwork)
    widget.set_content_fit(Gtk.ContentFit.CONTAIN)
    widget.set_size_request(min(width, 188), height)
    return widget


NAV_COMPACT_BELOW = 1000
NAV_COMPACT_WIDTH = 64


@dataclass(frozen=True)
class Layout:
    sidebar: int
    padding: int
    gap: int
    inset: int
    identity: int
    columns: int
    mixer_wide: bool
    record_columns: int
    sbx_wide: bool
    bar_columns: int
    bar_output_width: int
    bar_height: int
    artwork_width: int
    connection_height: int

    @classmethod
    def for_window(cls, width):
        # The identity column stays on the left. Only the audio panels reflow.
        sidebar, padding = (250, 32) if width >= 2560 else (
            (230, 28) if width >= 1600 else ((210, 24) if width >= NAV_COMPACT_BELOW else (NAV_COMPACT_WIDTH, 10))
        )
        gap = max(16, min(round(width / 100), 24))
        available = max(1, width - sidebar - 2 * padding)
        workspace = min(available, 2720)
        identity = min(max(248, min(round(workspace * .13), 330)), max(128, workspace // 4))
        # Reserve the conventional scrollbar width before choosing a pair
        # in a scrollable window at the minimum two-column width.
        panel_width = workspace - identity - gap
        columns = 2 if panel_width >= 2 * 384 + gap + 15 else 1
        record_columns = 3 if panel_width >= 1045 else (2 if panel_width >= 635 else 1)
        bar_width = workspace - 38
        bar_columns = 3 if bar_width >= 960 else (2 if bar_width >= 480 else 1)
        # Match the kit’s 340 px cap for the output buttons.
        bar_output_width = min(340, (bar_width - 24) // 3) if bar_columns == 3 else 0
        art_width = min(identity - (28 if identity < 180 else 44), 270)
        return cls(
            sidebar, padding, gap, (available - workspace) // 2, identity, columns,
            panel_width >= 1120, record_columns, workspace >= 1500,
            bar_columns, bar_output_width,
            (72 if workspace == 2720 else 76) if sidebar >= 230 else -1,
            art_width, 275 if width >= 2560 else (216 if width >= 1600 else 184),
        )


def capped_width(child, limit, *, center=False):
    """Apply the width cap during allocation, without feeding old margins into the next frame."""
    def position(container, _child, allocation):
        width = container.get_width()
        allocation.width = min(width, limit)
        allocation.x = (width - allocation.width) // 2 if center else 0
        allocation.y = 0
        allocation.height = container.get_height()
        return True

    frame = Gtk.Overlay()
    frame.add_overlay(child)
    frame.set_measure_overlay(child, True)
    frame.connect("get-child-position", position)
    return frame


def artwork(name, width, height, crop=None):
    # The illustration is contained by its allocation. Its intrinsic size
    # must not determine a column's width or cause horizontal scrolling.
    frame = Gtk.Overlay()
    frame.set_child(Gtk.Box())
    art = picture(name, width, height, crop)
    art.set_size_request(-1, -1)
    frame.add_overlay(art)
    return frame


def ae9_acm_bounds(width, height, art_width, art_height):
    free_height = max(0, height - 2 * AE9_ACM_LABEL_BAND)
    scale = min(width / art_width, free_height / art_height)
    w, h = round(art_width * scale), round(art_height * scale)
    front = round(AE9_ACM_FRONT_HEIGHT * scale)
    left, top = (width - w) // 2, (free_height - h) // 2
    return ((left, top, w, front),
            (left, top + front + AE9_ACM_LABEL_BAND, w, h - front))


def ae9_acm_artwork(name, crop):
    x, y, width, height = crop
    frame = Gtk.Overlay()
    frame.set_child(Gtk.Box())
    frame.set_size_request(-1, 248)
    pieces = []
    for start, end in ((0, AE9_ACM_FRONT_HEIGHT), (AE9_ACM_FRONT_HEIGHT, height)):
        art = picture(name, width, end - start, (x, y + start, x + width, y + end))
        art.set_size_request(-1, -1)
        if isinstance(art, Gtk.Picture):
            art.set_content_fit(Gtk.ContentFit.FILL)  # Both crops use the same scale, rounded to pixels.
        frame.add_overlay(art)
        pieces.append(art)

    def position(container, child, allocation):
        if child not in pieces:
            return False
        bounds = ae9_acm_bounds(container.get_width(), container.get_height(), width, height)
        allocation.x, allocation.y, allocation.width, allocation.height = bounds[pieces.index(child)]
        return True

    frame.connect("get-child-position", position)
    return frame


def ae9_acm_labels(cr, width, anchors, titles):
    """Keep the text boxes in jack order, spreading close neighbors without crossing their guides."""
    def caption(lines):
        return tuple(lines), 12 + max(cr.text_extents(line).x_advance for line in lines)

    captions = []
    compact = []
    for title in titles:
        words = title.replace(" mm", "\u00a0mm").split(" ")
        lines = [words[0]]
        for word in words[1:]:
            combined = f"{lines[-1]} {word}"
            if cr.text_extents(combined).x_advance <= 65:
                lines[-1] = combined
            else:
                lines.append(word)
        regular = caption(lines)
        captions.append(regular)
        compact.append(min(
            (regular, *(caption((" ".join(words[:i]), " ".join(words[i:])))
                        for i in range(1, len(words)))),
            key=lambda item: item[1]))
    if sum(size for _, size in captions) + len(captions) - 1 > width - 4:
        captions = compact
    content = sum(size for _, size in captions)
    gap = min(6, max(0, (width - 4 - content) / (len(captions) - 1)))
    remaining = content + gap * (len(captions) - 1)
    left = 2
    placed = []
    for anchor, (lines, size) in zip(anchors, captions):
        # Reserve the space of the following captions before clamping to the anchor.
        left = max(left, min(anchor - size / 2, width - 2 - remaining))
        placed.append((left, size, lines))
        left += size + gap
        remaining -= size + gap
    offset = sum(anchor - (x + size / 2) for anchor, (x, size, _) in zip(anchors, placed)) / len(placed)
    # Use any remaining space to shorten the guides as a group.
    offset = max(2 - placed[0][0], min(offset, width - 2 - (left - gap)))
    return tuple((x + offset, size, lines) for x, size, lines in placed)


def stat(title, value, *, translate_title=True):
    item = box(V, 4)
    item.append(label(display_text(title) if translate_title else title, "ob-subtle"))
    item.append(label(value, "ob-value"))
    return item


def decimal_text(value):
    return f"{value:g}".replace(".", _p("decimal separator", "."))


def rate_text(rate):
    return tr("{} kHz").format(decimal_text(rate / 1000))


def pcm_text(pcm):
    if pcm is None:
        return tr("No PCM format observed")
    rate, channels = pcm
    count = _n("{count} channel", "{count} channels", channels).format(count=channels)
    return f"{rate_text(rate)} · {count}"


@dataclass(frozen=True)
class ProcessingView:
    reported: str | None
    requested: str | None
    zxr: bool
    ae9: bool = False

    @classmethod
    def from_card(cls, card):
        return cls(audio.processing_mode(card),
                   audio.ae9_processing_selection(card) if card and card.key == "ae9" else audio.requested_processing(card),
                   bool(card and card.key == "zxr"), bool(card and card.key == "ae9"))

    def shows_effect_mode(self, mode):
        # Suspend effect controls even while the PCM is reopening.
        return self.reported == mode or ((self.zxr or self.ae9) and self.requested == mode)

    def selectable(self, supported):
        return tuple(mode for mode in supported if mode != self.reported or mode != self.requested)


def selected_output(snapshot):
    card, session = snapshot.card, snapshot.session
    if audio.rca_direct(snapshot):
        return audio.RCA_DIRECT
    if not card:
        return "Non confirmée"
    if card.key == "ae9":
        if snapshot.simulated and card.output in ("Casque", "Enceintes") and snapshot.ae9_playback_pcm():
            return card.output
        route = session.ae9_analog_route if session else None
        if route and snapshot.ae9_observation_ready():
            return route.output if route.output == card.requested_output else "Bascule en cours"
        return "Non confirmée"
    if card.key == "zxr":
        if audio.uses_pcm1(snapshot):
            return "PCM 1 · sortie non confirmée"
        route = session.playback_route if session else None
        if route and route.profile_name and audio.zxr_processed_output(card):
            return route.output if route.output == card.requested_output else "Bascule en cours"
        return f"{card.requested_output} · consigne ALSA" if card.requested_output else "Non confirmée"
    if card.key == "ae7" and session and session.playback_route:
        if card.output and card.output != session.playback_route.output:
            return "Bascule en cours"
    return card.output or "Non confirmée"


def zxr_acm_jack_presence(card):
    if not card or card.key != "zxr" or not card.pci:
        return None
    jack = card.settings.get("jack_headphones")
    # Un faux peut encore provenir du cache initial du pilote.
    return True if jack and jack.value is True and not jack.writable else None


def audio_configuration(snapshot):
    if audio.rca_direct(snapshot):
        return tr("Stereo 2.0 · PCM 1")
    card, session = snapshot.card, snapshot.session
    channels = card.pcm[1] if card and card.pcm else (session.channels if session else None)
    stream = tr("Stereo") if channels == 2 else (_n("{count} channel", "{count} channels", channels).format(count=channels) if channels else None)
    if card and selected_output(snapshot) == "Enceintes" and (card.processing or "").startswith("DSP"):
        speakers = card.settings.get("speakers")
        if speakers:
            return tr("Speakers {layout} · {stream}").format(layout=speakers.value, stream=stream) if stream else tr("Speakers {layout}").format(layout=speakers.value)
    return stream or tr("Not confirmed")


def playback_format(card):
    if not card:
        return pcm_text(None)
    pcm = pcm_text(card.pcm)
    return f"{pcm} · {card.pcm_format}" if card.pcm_format else pcm


def watch_x11_configure(surface, prepare):
    """Prepare responsive styles before GTK's style pass on X11.

    GDK publishes the new surface width in the layout phase, after GTK has
    already resolved CSS for that frame. Observe ConfigureNotify only for
    our toplevel. Never consume an event or retain its borrowed pointer.
    """
    display = surface.get_display()
    if display.__gtype__.name != "GdkX11Display":
        return 0
    import ctypes as c
    try:
        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11
    except (ImportError, ValueError):
        return 0

    if not isinstance(surface, GdkX11.X11Surface):
        return 0

    class Configure(c.Structure):
        # Xlib.h XConfigureEvent through height, using the native ABI.
        _fields_ = [
            ("type", c.c_int), ("serial", c.c_ulong), ("send_event", c.c_int),
            ("display", c.c_void_p), ("event", c.c_ulong), ("window", c.c_ulong),
            ("x", c.c_int), ("y", c.c_int), ("width", c.c_int), ("height", c.c_int),
        ]

    xid = surface.get_xid()
    last_size = surface.get_width(), surface.get_height()

    def xevent(_display, pointer):
        nonlocal last_size
        if pointer and c.c_int.from_address(pointer).value == 22:  # ConfigureNotify
            event = Configure.from_address(pointer)
            if event.window == xid and event.width > 0 and event.height > 0:
                scale = surface.get_scale_factor()
                size = event.width // scale, event.height // scale
                # Several configurations can arrive before a single GTK layout,
                # including a return to the original size. Ignore moves only.
                if min(size) > 0 and size != last_size:
                    last_size = size
                    prepare(*size)
        return False

    return display.connect("xevent", xevent)


def nav_tooltip(button, text):
    button.set_tooltip_text(text)
    if not DRAWING_AVAILABLE or button.get_display().__gtype__.name != "GdkX11Display":
        return
    import cairo

    caption = Gtk.Label(label=text)

    def input_region(label, visible):
        native = label.get_native()
        surface = native.get_surface() if native else None
        if surface is not None and isinstance(surface, Gdk.Popup):
            # On X11 an input region can otherwise cover adjacent navigation buttons.
            surface.set_input_region(cairo.Region(cairo.RectangleInt(0, 0, 0, 0)) if visible else None)

    def query(_button, _x, _y, _keyboard, tooltip):
        tooltip.set_custom(caption)
        return True

    caption.connect("map", input_region, True)
    caption.connect("unmap", input_region, False)
    button.connect("query-tooltip", query)


def sidebar(navigate, nav_buttons, captions):
    navigation = box(V, 5, "ob-sidebar", "overview-sidebar")
    brand = box(H, 9, "ob-brand")
    brand.append(picture(ROOT / "assets/icons/open-blaster-128.png", 50, 50))
    name = label("OPEN BLASTER", "ob-brand-name")
    name.set_wrap(False)
    brand.append(name)
    captions.append(name)
    navigation.append(brand)
    groups = (
        ("AUDIO", (("Vue d’ensemble", "view-grid-symbolic"), ("Lecture", "audio-headphones-symbolic"),
                   ("Enregistrement", "audio-input-microphone-symbolic"), ("Mélangeur", "multimedia-volume-control-symbolic"))),
        ("TRAITEMENT", (("Égaliseur", "view-list-symbolic"), ("Effets SBX", "audio-x-generic-symbolic"),
                        ("Scout Mode", "find-location-symbolic"), ("Encodeur", "utilities-terminal-symbolic"))),
        ("SYSTÈME", (("Diagnostic", "utilities-system-monitor-symbolic"), ("Paramètres", "preferences-system-symbolic"),
                     ("Aide", "help-browser-symbolic"))),
    )
    for heading, names in groups:
        title = label(display_text(heading), "ob-nav-heading")
        navigation.append(title)
        captions.append(title)
        for name, icon in names:
            row = box(H, 8)
            if icon == "utilities-system-monitor-symbolic" and not Gtk.IconTheme.get_for_display(
                    navigation.get_display()).has_icon(icon):
                icon = "applications-system-symbolic"
            row.append(Gtk.Image.new_from_icon_name(icon))
            caption = label(display_text(name))
            caption.set_wrap(False)
            row.append(caption)
            captions.append(caption)
            button = Gtk.Button(child=row)
            button.update_property([Gtk.AccessibleProperty.LABEL], [display_text(name)])
            nav_tooltip(button, display_text(name))
            button.add_css_class("ob-nav-button")
            if name in NAV_PAGES:
                page = NAV_PAGES[name]
                nav_buttons[page] = button
                button.connect("clicked", lambda _button, page=page: navigate(page))
            else:
                button.set_sensitive(False)
            navigation.append(button)
    return navigation


class Overview(Gtk.ApplicationWindow):
    def __init__(self, app, demonstrated, size):
        super().__init__(application=app, title="Open Blaster")
        self.set_default_size(*size)
        self.snapshot = None
        self.logged_audio_state = None
        self.logged_capture_state = None
        self.page = "overview"
        self.help_entries = {}
        self.help_search = self.help_filter = None
        self.nav_buttons = {}
        self.nav_captions = []
        self.preferences_file = Path(GLib.get_user_config_dir()) / "open-blaster" / "preferences.json"
        self.demonstrated = demonstrated
        self.preferences = {} if demonstrated else self.load_preferences()
        self.preferences_writable = not demonstrated
        self.sbx_profile_choice = None
        i18n.configure(self.preferences.get("language", "system"))
        self.appearance = Appearance(self, self.preferences.get("theme", "system"))
        self.rate_startup_pending = not demonstrated
        self.rate_core = self.rate_draft = None
        self.rate_preview = None
        self.rate_control_target = None
        self.rate_authorization = None
        self.system_animations = Gtk.Settings.get_default().get_property("gtk-enable-animations")
        self.setting_widgets = []
        self.capture_key = "mic"
        self.zxr_capture_expanded = False
        self.capture_widgets = []
        self.capture_source_buttons = {}
        self.path_buttons = {}
        self.detail_grids = []
        self.overview_details_pending = False
        self.mixer_strips = ()
        self.mixer_instruments = []
        self.level_timers = {}
        self.level_observations = {}
        self.level_intents = {}
        self.active_level = self.request_level = None
        self.level_event_snapshot = self.level_readback = None
        self.volume_observation = None
        self.master_mixer_scale = None
        self.level_drag = None
        self.deferred_snapshot = None
        self.command_focus = None
        self.follow_capture = True
        self.capture_preference_card = None
        self.selected_mix_card = None
        self.live_updates = []
        self.last_capture = {}
        self.capture_history_paths = None
        self.meter_widgets = None
        self.optical_display = self.optical_caption = None
        self.playback_widgets = []
        self.capture_summaries = []
        self.update_connectors = None
        self.connector_panel = self.connector_art = self.connector_model = None
        self.acm_connector_controls = {}
        self.acm_panel = None
        self.context_panels = ()
        self.scout_keycode = None
        self.capture_monitor_target = None
        self.capture_retry_at = 0
        self.resize_surface = None
        self.configure_handler = 0
        self.resize_layout_handler = 0
        self.resize_geometry = None
        self.resize_animation_at = None
        self.pending_meter_presentations = set()
        self.meter = RecordingMeter(self.meter_changed)
        self.optical_meter = RecordingMeter(self.optical_meter_changed)
        self.sample_optical = self.ready_optical = None
        self.playback_meter = RecordingMeter(self.playback_meter_changed)
        self.apply_preferences()
        self.path_view = "analog"
        self.path_panel = self.path_diagram = self.path_update = self.path_status = None
        self.identity_state = None
        self.identity_art_model = None
        self.analog_parts = None
        self.channel_plan = None
        self.channel_selection = "FL"
        self.test_notice = None
        self.test_active = None
        self.test_cancel = None
        self.listen_cancel = None
        self.listen_mode = None
        self.test_timer = 0
        self.balance = {}
        self.balance_controls = None
        self.eq_chart = None
        self.eq_scales = []
        self.layout = None
        self.layout_size = None
        self.frame_layout_geometry = None
        self.observation_date_widgets = None
        self.audio_writer = AudioWriter()
        self.worker = ThreadPoolExecutor(max_workers=1) if not demonstrated else None
        self.pending = None
        self.refresh_id = 0
        self.sample_target = self.ready_target = None
        self.target_observation = None
        self.dragging = False
        self.drag_target = self.volume_target = None
        self.volume_timer = 0
        self.volume_sent = None
        self.request = None
        self.writing = False
        self.switching = False
        self.processing_request = None
        self.processing_feedback = None
        self.write_message = None
        self.syncing_volume = False

        root = box(V, 0, "ob-shell", "overview-shell")
        # A wide layout's requisition must not block the resize that reflows it.
        frame = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                   vscrollbar_policy=Gtk.PolicyType.NEVER)
        frame.set_child(root)
        self.set_child(frame)
        self.shell = root
        self.set_typography(size[0])

        body = Gtk.Grid()
        body.set_vexpand(True)
        root.append(body)
        self.navigation = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.navigation.add_css_class("overview-sidebar-scroll")
        self.navigation.set_child(sidebar(self.show_page, self.nav_buttons, self.nav_captions))
        self.navigation.get_vadjustment().connect("changed", self.navigation_bounds_changed)
        self.sync_navigation()
        body.attach(self.navigation, 0, 0, 1, 1)
        self.main_area = box(V, 12, "overview-content")
        self.main_area.set_hexpand(True)
        body.attach(self.main_area, 1, 0, 1, 1)
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scroll.set_vexpand(True)
        self.main_area.append(self.scroll)
        self.workspace = Gtk.Grid(row_spacing=16, column_spacing=16)
        self.scroll.set_child(self.workspace)
        self.identity = box(V, 12, "ob-card", "overview-identity")
        self.identity.set_valign(Gtk.Align.START)
        self.identity.set_hexpand(False)
        self.identity_column = box(V, 16)
        self.identity_column.set_valign(Gtk.Align.START)
        self.identity_column.set_hexpand(False)
        self.identity_column.append(self.identity)
        self.workspace.attach(self.identity_column, 0, 0, 1, 1)
        self.grid = Gtk.Grid(column_homogeneous=True, column_spacing=16, row_spacing=16)
        self.grid.set_hexpand(True)
        self.grid.set_valign(Gtk.Align.START)
        self.workspace.attach(self.grid, 1, 0, 1, 1)
        self.session_status = label("", "ob-subtle", "overview-status")
        self.session_status.set_wrap(False)
        self.session_status.set_ellipsize(Pango.EllipsizeMode.END)
        self.main_area.append(self.session_status)
        self.footer = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=8)
        self.footer.add_css_class("ob-card")
        self.footer.add_css_class("overview-footer")
        self.footer.set_vexpand(False)
        self.main_area.append(self.footer)
        self.build_footer()

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.cancel_key)
        keys.connect("key-pressed", self.scout_key_pressed)
        keys.connect("key-pressed", self.help_key_pressed)
        keys.connect("key-released", self.scout_key_released)
        self.add_controller(keys)
        self.connect("notify::is-active", self.scout_focus_changed)
        self.connect("close-request", self.close_overview)
        self.connect("map", self.watch_resize_animations)
        self.connect("unmap", self.unwatch_resize_animations)
        self.layout_tick = 0
        self.radar = None
        self.presentation_suspended = False
        self.scroll.get_vadjustment().connect("value-changed", self.sync_path_visibility)
        if demonstrated:
            self.render(audio.demo())
        else:
            self.render(audio.Snapshot(None, tr("Looking for a Creative sound card…")))
            self.refresh()
            self.refresh_id = GLib.timeout_add(200, self.refresh)
            action = Gio.SimpleAction.new("refresh", None)
            action.connect("activate", lambda *_: self.refresh(force=True))
            self.add_action(action)
        self.apply_layout(Layout.for_window(size[0]))
        if self.preferences.get("startup") == "last":
            last = self.preferences.get("last_page")
            if last in self.nav_buttons and last != "settings":
                self.show_page(last)

    def close_overview(self, *_):
        self.stop_listen()
        self.audio_writer.stop_admission()
        self.clear_help()
        self.cancel_rate_preview()
        self.discard_volume()
        self.discard_balance()
        self.request = self.request_level = self.active_level = None
        self.level_event_snapshot = self.level_readback = None
        self.level_intents.clear()
        self.cancel_capture()
        self.level_drag = self.deferred_snapshot = None
        self.meter.stop()
        self.optical_meter.stop()
        self.playback_meter.stop()
        self.stop_channel_test()
        if self.refresh_id:
            GLib.source_remove(self.refresh_id)
            self.refresh_id = 0
        worker, self.worker = self.worker, None
        if worker:
            if self.pending:
                self.pending.cancel()
            application = self.get_application()
            if application:
                application.hold()
            drained = worker.submit(self.audio_writer.close)
            if application:
                def finished(_future):
                    application.release()
                    return GLib.SOURCE_REMOVE
                drained.add_done_callback(lambda future: GLib.idle_add(finished, future))
            worker.shutdown(wait=False)
        return False

    def start_worker(self, operation, *args, **kwargs):
        worker = self.worker
        if worker is None:
            return
        writer, writing = self.audio_writer, self.writing

        def execute():
            try:
                if writing:
                    # The serial worker can spend time waiting for a command.
                    # Release the observer's ALSA descriptor and old graph
                    # before entering the independent guarded write path.
                    writer.observer.close()
                    writer.ae9_output_sample = None
                    writer.ae9_follow_pending = False
                result = writer.run(operation, *args, **kwargs)
            except Exception:
                if writing:
                    LOG.exception(tr("Audio result unknown after the command was interrupted."))
                raise
            if writing:
                _, message = result
                if message:
                    LOG.warning("%s", message)
                else:
                    LOG.info(tr("Command complete."))
            return result

        self.pending = worker.submit(execute)
        self.pending.add_done_callback(self.dispatch_result)

    def dispatch_result(self, future):
        if not self.audio_writer.closing.is_set():
            GLib.idle_add(self.refreshed, future)

    def refresh(self, *, force=False):
        if self.worker and self.pending is None:
            self.start_worker(audio.refresh_ae9_output, follow=not (
                self.request or self.dragging or self.level_drag or self.level_intents),
                incremental=not force)
        return GLib.SOURCE_CONTINUE

    def report_playback(self, snapshot):
        if not self.audio_writer.closing.is_set():
            GLib.idle_add(self.playback_progress, snapshot)

    def playback_progress(self, snapshot):
        if (self.worker and self.writing and self.switching
                and snapshot.card is not None and snapshot.session is not None):
            self.render(snapshot, intermediate=True)
        return GLib.SOURCE_REMOVE

    def refreshed(self, future):
        if not self.worker or future.cancelled():
            return GLib.SOURCE_REMOVE
        self.pending = None
        processing, self.processing_request = self.processing_request, None
        finished_write = self.writing
        active_level, self.active_level = self.active_level, None
        finished_test = self.test_cancel if finished_write else None
        self.writing = False
        if self.request is None:
            self.switching = False
        try:
            result = future.result()
            if finished_write:
                snapshot, self.write_message = result
            else:
                snapshot = result
        except Exception:
            # A failed worker cannot confirm any previous target. Render the
            # unavailable state so queued gestures cannot survive this failure.
            LOG.exception(tr("Could not read the audio state."))
            snapshot = audio.Snapshot(None, tr("Audio state temporarily unavailable."))
            if finished_write:
                self.write_message = snapshot.status
        if finished_write and snapshot.status == audio.CARD_LOST:
            self.write_message = tr("Sound card lost during the command. Result unconfirmed.")
        if self.rate_authorization:
            if (self.rate_authorization == snapshot.playback_target()
                    and (self.write_message in (None, audio.RATE_AWAITING_PCM)
                         or self.write_message.startswith(audio.RATE_PCM_INCOMPLETE))):
                self.rate_control_target = self.rate_authorization
            self.rate_authorization = None
        if finished_write and self.listen_cancel is not None:
            self.listen_cancel = self.listen_mode = None
        if finished_test is not None:
            cancelled = finished_test.is_set()
            self.test_cancel = None
            self.test_active = None
            if self.page == "playback":
                self.test_notice = (self.write_message or (
                    tr("Test stopped.") if cancelled else tr("Test complete.")
                ))
        if processing and self.write_message and snapshot.card:
            self.processing_feedback = self.processing_context(snapshot)
        if active_level and not self.write_message:
            target, key = active_level
            coupled = ("volume", "balance") if key in ("volume", "balance") else (key,)
            # Only an outstanding gesture can still own the old observation.
            basis = weakref.ref(self.deferred_snapshot or self.snapshot)
            readings = {other: audio.level_readback(snapshot, target, other) for other in coupled}
            self.level_readback = basis, target, readings
            for other in coupled:
                if (intent := self.level_intents.get((target, other))) is not None:
                    self.level_intents[target, other] = intent[0], readings[other]
        if self.volume_target or self.level_timers or self.level_drag is not None:
            if (snapshot.playback_target() != self.snapshot.playback_target()
                    or audio.optical_target(snapshot) != audio.optical_target(self.snapshot)):
                self.discard_volume()
                self.cancel_capture()
                self.deferred_snapshot = None
        # A second distinct observation is still required to confirm a target.
        # Once confirmed, an identical background sample needs no GTK updates.
        if (not finished_write and snapshot == self.snapshot
                and (snapshot is self.snapshot or self.ready_target == self.sample_target
                     and self.ready_optical == self.sample_optical)
                and not (self.request or self.dragging or self.level_drag or self.level_intents
                         or self.deferred_snapshot or self.rate_startup_pending)):
            snapshot = self.snapshot
        else:
            self.render(snapshot)
        if snapshot.card and snapshot.card.key == "zxr":
            self.restore_zxr_rate(snapshot)
        elif (self.rate_startup_pending and self.snapshot is snapshot and self.ready_target
                and self.ready_target == snapshot.playback_target()
                and snapshot.session and snapshot.session.graph_clock):
            self.rate_startup_pending = False
            plan = audio.startup_rate_plan(snapshot, self.rate_preference(snapshot))
            if plan:
                self.show_rate_plan(snapshot, plan, tr("Saved startup rate"))
        if self.request is None:
            focus, self.command_focus = self.command_focus, None
            if focus and focus[0] == self.page and not self.get_focus():
                controls = [widget for widget, _ in (*self.capture_widgets, *self.setting_widgets)]
                for widget in (*controls, *self.mode_buttons.values(), self.scale, self.mute):
                    if widget.is_sensitive() and widget.get_name() == focus[1]:
                        widget.grab_focus()
                        break
        self.start_request()
        return GLib.SOURCE_REMOVE

    def build_footer(self):
        output = Gtk.Box(orientation=H, spacing=4, homogeneous=True, hexpand=True,
                         valign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.GROUP)
        output.update_property([Gtk.AccessibleProperty.LABEL], [tr("Analog output")])
        self.output_buttons = {}
        for port, icon in (("Casque", "audio-headphones-symbolic"),
                           ("Enceintes", "audio-speakers-symbolic")):
            content = box(H, 6)
            # Share the spare width instead of measuring a centered box with
            # the previous row height when the footer changes its padding.
            content.append(Gtk.Image(icon_name=icon, hexpand=True, halign=Gtk.Align.END))
            title = label(display_text(port))
            title.set_hexpand(True)
            title.set_wrap(False)
            content.append(title)
            button = Gtk.Button(child=content)
            button.add_css_class("output-choice")
            button.update_property([Gtk.AccessibleProperty.LABEL], [display_text(port)])
            button.connect("clicked", self.request_output, port)
            self.output_buttons[port] = button
            output.append(button)
        self.footer_output = output

        level = box(H, 8, "overview-volume")
        level.set_valign(Gtk.Align.CENTER)
        self.mute = self.mute_button(self.toggle_mute, "sortie")
        self.mute.set_name("audio-control-barre-sourdine")
        level.append(self.mute)
        self.scale = Gtk.Scale.new_with_range(H, 0, 100, 1)
        self.scale.set_draw_value(False)
        self.scale.set_name("audio-control-barre-volume")
        self.scale.set_hexpand(True)
        self.scale.set_valign(Gtk.Align.CENTER)
        self.scale.add_css_class("ob-volume-fader")
        self.scale.update_property([Gtk.AccessibleProperty.LABEL], [tr("Analog volume")])
        self.scale.connect("value-changed", self.volume_changed)
        level.append(self.scale)
        self.percent = label("", "ob-volume-value")
        self.percent.set_wrap(False)
        self.percent.set_xalign(1)
        self.percent.set_width_chars(6)
        level.append(self.percent)

        pointer = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        pointer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pointer.connect("drag-begin", self.volume_drag_begin)
        pointer.connect("drag-update", self.volume_drag_update)
        pointer.connect("drag-end", self.volume_drag_end)
        pointer.connect("cancel", self.volume_drag_cancel)
        self.scale.add_controller(pointer)

        signal_slot = box(H, 0)
        signal = box(V, 8)
        signal.set_hexpand(True)
        signal.set_valign(Gtk.Align.CENTER)
        signal_slot.append(signal)
        self.footer_signal = signal
        process = box(V, 2)
        process.set_valign(Gtk.Align.CENTER)
        modes = Gtk.Box(orientation=H, spacing=4, homogeneous=True)
        self.mode_buttons = {}
        for mode in audio.PROCESSING_MODES:
            button = Gtk.Button(label=mode)
            button.add_css_class("output-choice")
            button.set_name(f"audio-control-mode-{mode}")
            help_text.attach_help(button, "quick",
                                  tr("Direct suspends SBX, Equalizer and Scout.") if mode == "Direct" else
                                  tr("DSP with the SBX master enabled.") if mode == "SBX" else
                                  tr("DSP with the SBX master disabled."))
            button.connect("clicked", lambda _, value=mode: self.request_processing(value))
            self.mode_buttons[mode] = button
            modes.append(button)
        process.append(label(" ", "ob-subtle"))
        process.append(modes)
        self.footer_requested = label("", "ob-subtle")
        self.footer_requested.set_wrap(False)
        self.footer_requested.set_xalign(.5)
        process.append(self.footer_requested)
        signal.append(process)
        optical = self.treatment_status("S/PDIF", False)
        optical.add_css_class("footer-optical")
        optical.set_margin_start(12)
        optical.get_last_child().set_wrap(False)
        optical.set_valign(Gtk.Align.CENTER)
        optical.set_halign(Gtk.Align.CENTER)
        self.footer_optical = optical
        signal.append(optical)
        self.footer_zones = (output, level, signal_slot)
        self.place_footer()

    def mute_button(self, action, scope):
        button = Gtk.Button(child=Gtk.Image(), valign=Gtk.Align.CENTER)
        button.add_css_class("mute-icon-button")
        button.connect("clicked", action)
        self.set_mute_icon(button, None, scope)
        return button

    @staticmethod
    def set_mute_icon(button, muted, scope):
        state = muted, scope
        if getattr(button, "_mute_state", None) == state:
            return
        button._mute_state = state
        capture = scope == "entrée"
        icon = ("microphone-sensitivity-muted-symbolic" if muted else "audio-input-microphone-symbolic") if capture else (
            "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic")
        button.get_child().set_from_icon_name(icon)
        (button.add_css_class if muted else button.remove_css_class)("capture-muted")
        scope = tr("input") if capture else tr("output") if scope == "sortie" else scope
        text = tr("Unmute ({scope})").format(scope=scope) if muted else tr("Mute ({scope})").format(scope=scope)
        if muted is None:
            text = tr("Mute unavailable ({scope})").format(scope=scope)
        button.set_tooltip_text(text)
        button.update_property([Gtk.AccessibleProperty.LABEL], [text])
        button.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if muted else Gtk.AccessibleTristate.FALSE),
        ])

    @staticmethod
    def processing_context(snapshot):
        card = snapshot.card
        return (audio.processing_mode(card), audio.requested_processing(card),
                card.pcm if card else None, snapshot.playback_target())

    def command_busy(self):
        """Level writes are serialized without locking unrelated controls."""
        return bool((self.request and self.request_level is None)
                    or (self.writing and self.active_level is None))

    def available_processing(self, snapshot):
        if self.command_busy():
            return ()
        if self.optical_default():
            return ("Direct",) if self.ready_optical and self.ready_optical == audio.optical_rca_target(snapshot) else ()
        if not self.ready_target:
            return ()
        return ProcessingView.from_card(snapshot.card).selectable(audio.processing_choices(snapshot))

    def request_processing(self, mode):
        available = self.available_processing(self.snapshot)
        if mode in available:
            if self.ready_target and self.ready_target.model == "ae9":
                self.confirm_mint_output("processing", mode)
                return
            if audio.rca_direct(self.snapshot):
                self.confirm_mint_output("processed_mode", mode)
                return
            if mode == "Direct" and (self.optical_default() or audio.zxr_speaker_direct(self.snapshot.card)):
                self.request_output(None, audio.RCA_DIRECT)
                return
            self.discard_volume()
            preference = self.rate_preference(self.snapshot) if self.ready_target == self.rate_control_target else None
            self.queue_request(self.ready_target, processing=mode, preference=preference)
        else:
            LOG.debug("Demande %s ignorée · cible confirmée=%s · écriture=%s · modes disponibles=%s.",
                      mode, self.ready_target is not None, self.writing, available)

    def optical_default(self):
        snap = self.snapshot
        return bool(snap and snap.card and snap.card.key == "zxr" and snap.session
                    and snap.session.default_output == "optique")

    @staticmethod
    def optical_gain_hint(snapshot):
        levels = snapshot.session.optical_levels if snapshot.session else None
        if levels and levels.software != levels.advertised:
            return (tr("S/PDIF software volume differs from the system volume. Adjusting it synchronizes both while preserving software balance."))
        return tr("S/PDIF software volume")

    def footer_volume_target(self):
        if self.optical_default():
            return self.ready_optical if audio.optical_level(self.snapshot) else None
        if self.ready_target and self.ready_target.model == "ae9" and (
                not self.snapshot.session or self.snapshot.session.default_output != "analogique"):
            return None
        return self.ready_target

    def sync_controls(self):
        snapshot = self.snapshot
        if snapshot is None:
            return
        card, session = snapshot.card, snapshot.session
        busy = self.command_busy()
        target = None if busy else self.ready_target
        volume = audio.optical_level(snapshot) if self.optical_default() else audio.playback_level(snapshot)
        if card and card.key == "ae9" and (not session or session.default_output != "analogique"):
            volume = None
        active_output = (card.requested_output if card and card.key == "zxr" and not audio.uses_pcm1(snapshot)
                         else selected_output(snapshot))
        output_choices = audio.choices_for(snapshot, "output") if target else ()
        if self.optical_default():
            active_output = None
            output_choices = audio.optical_return_ports(snapshot) if self.ready_optical and not busy else ()
            if "Direct" in self.available_processing(snapshot):
                output_choices += (audio.RCA_DIRECT,)
        for port, button in self.output_buttons.items():
            active = port == active_output
            if active:
                button.add_css_class("selected")
            else:
                button.remove_css_class("selected")
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE),
            ])
            button.set_sensitive(port in output_choices)
            self.output_hint(button, port, output_choices)
        processing = card.processing if card else None
        view = ProcessingView.from_card(card)
        mode, requested_mode = view.reported, view.requested
        rca = audio.rca_direct(snapshot)
        selected_mode = requested_mode if view.zxr or view.ae9 and mode is None else mode
        if (selected_mode == "Direct" and view.zxr
                and card.requested_output != "Casque" and not rca):
            # Output Select alone does not confirm the dedicated Mint sink.
            selected_mode = None
        supported_modes = (self.available_processing(snapshot) if self.optical_default()
                           else audio.processing_choices(snapshot) if target else ())
        choices = view.selectable(supported_modes)
        treatment = (tr("Direct suspends SBX, Equalizer and Scout.") if mode == "Direct" else
                     tr("DSP · SBX off") if mode == "DSP" else processing or tr("Processing unconfirmed"))
        display = audio.treatment_display(card)
        if view.zxr or view.ae9:
            treatment = display
        elif card and mode == "Direct" and display != processing:
            treatment = display + tr(" · SBX and equalizer suspended")
        if card and "eq_switch" in card.settings and mode != "Direct" and requested_mode != "Direct":
            eq_status, eq_active, scout_eq = self.equalizer_status(card)
            if eq_active or scout_eq or card.settings["eq_switch"].value is None:
                treatment += f" · EQ {eq_status[0].lower()}{eq_status[1:]}"
        if self.optical_default():
            selected_mode = None
            treatment = tr("Analog setting only · {processing}").format(processing=treatment)
        requested_only = requested_mode and (requested_mode != mode or
                                             view.zxr and selected_mode is None or
                                             card.key == "ae7" and not audio.ae7_reported_path(card))
        self.footer_requested.set_label(tr("Analog · {mode}").format(mode=requested_mode) if self.optical_default() and requested_mode else
                                        tr("{mode} requested").format(mode=requested_mode) if requested_only else "\u00a0")
        self.footer_requested.set_opacity(1 if requested_only else 0)
        for name, button in self.mode_buttons.items():
            selected = name == selected_mode
            # The current mode needs no repeat command, but remains a valid choice.
            current = selected and (name in supported_modes or rca)
            (button.add_css_class if current else button.remove_css_class)("current-mode")
            (button.add_css_class if selected else button.remove_css_class)("selected")
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
            ])
            button.set_sensitive(name in choices)
            description = button.help_tooltip
            if name in ("DSP", "SBX") and rca:
                description += "\n" + (audio.processed_mode_block(snapshot)
                                         or tr("Return to Speakers on PCM 0, then select {mode}.").format(mode=name))
            elif name in ("DSP", "SBX") and not self.optical_default():
                if reason := audio.zxr_processing_clock_block(snapshot):
                    description += "\n" + reason
            if name == "Direct" and (self.optical_default() or audio.zxr_speaker_direct(card)) and not rca:
                description += (tr("\nSelect Mint’s RCA Direct stereo profile · PCM 1.")
                                if audio.RCA_DIRECT in output_choices else
                                tr("\nRCA Direct unavailable: PCM 1 profile or port unconfirmed."))
            if selected or selected_mode is None:
                description += "\n" + treatment
            if button.get_tooltip_text() != description:
                button.set_tooltip_text(description)
                button.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
        optical_available = bool(session and session.optical_sink)
        optical_hint = tr("Optical output available") if optical_available else tr("Optical output unavailable")
        used = (audio.optical_active(session) if view.zxr else
                bool(snapshot.ae9_playback_pcm(optical=True)) if card and card.key == "ae9" else
                bool(session and session.optical_running))
        if used:
            optical_hint = tr("Optical output playing")
        if session and session.default_output == "optique":
            optical_hint += tr(" · default")
        if self.footer_optical.get_tooltip_text() != optical_hint:
            dot = self.footer_optical.get_first_child()
            (dot.add_css_class if used else dot.remove_css_class)("active")
            self.footer_optical.set_tooltip_text(optical_hint)
            self.footer_optical.update_property([Gtk.AccessibleProperty.DESCRIPTION], [optical_hint])
        keep_volume = self.volume_target is not None or (self.footer_volume_target(), "volume") in self.level_intents
        if not keep_volume and not (self.request or self.writing):
            self.syncing_volume = True
            self.scale.set_value(min(volume[0], 100) if volume and volume[0] is not None else 0)
            self.syncing_volume = False
        self.set_mute_icon(self.mute, volume[1] if volume else None, "sortie")
        if not keep_volume and not (self.request or self.writing):
            self.percent.set_label(f"{volume[0]}\u00a0%" if volume and volume[0] is not None else "—")
        self.percent.set_tooltip_text(self.optical_gain_hint(snapshot) if self.optical_default() and volume else
                                      tr("S/PDIF volume unavailable") if self.optical_default() else
                                      tr("RCA Direct software volume") if rca
                                      else tr("ALSA volume for the requested output") if (
                                          card and card.key == "ae9" and volume and not audio.ae9_session_level(snapshot))
                                      else tr("ALSA master scale") if view.zxr
                                      else None if volume else tr("Volume unavailable"))
        live_target = None if self.switching else self.ready_target
        volume_target = self.drag_target if self.dragging else None if self.switching else self.footer_volume_target()
        self.scale.set_sensitive(bool(isinstance(volume_target, audio.OpticalPath)
                                      or volume_target and volume_target.volume and audio.route_binding(volume_target)))
        self.mute.set_sensitive(self.optical_mute_available(snapshot) if self.optical_default() else
                                bool(target and self.footer_volume_target() == target
                                     and target.mute and audio.route_binding(target)))
        for widget, key in self.setting_widgets:
            if isinstance(key, tuple):
                name, value = key
                if name == "output":
                    selected = value == active_output
                    if value == audio.RCA_DIRECT:
                        (widget.add_css_class if selected else widget.remove_css_class)("current-mode")
                    (widget.add_css_class if selected else widget.remove_css_class)("selected")
                    widget.update_state([Gtk.AccessibleState.PRESSED], [
                        int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
                    ])
                    widget.set_sensitive(value in output_choices)
                    self.output_hint(widget, value, output_choices)
                else:
                    widget.set_sensitive(bool(target and value in audio.choices_for(snapshot, name)))
            else:
                confirmed = live_target if isinstance(widget, (Gtk.Scale, Gtk.Entry)) else target
                widget.set_sensitive(bool(confirmed and audio.choices_for(snapshot, key)))
        for widget, allowed in self.capture_widgets:
            enabled = allowed(snapshot) if callable(allowed) else allowed
            level_edit = isinstance(widget, Gtk.Scale) and not self.switching
            cancel_listen = widget.get_name() == "audio-control-mic-monitoring" and self.listen_cancel is not None
            widget.set_sensitive(bool(enabled) and (level_edit or cancel_listen or not busy))
        self.sync_acm_connector_controls()
        self.sync_balance(live_target)
        self.sync_channel_plan()
        pending_mode = self.processing_request or (self.request[1].get("processing") if self.request else None)
        if self.write_message:
            status = display_text(self.write_message)
        elif pending_mode:
            status = tr("Switching to {mode}…").format(mode=pending_mode)
        elif busy:
            status = tr("Switching…") if self.switching else tr("Verifying the setting…")
        elif snapshot.simulated:
            status = "Simulation"
        elif rca:
            status = "RCA Direct · PCM 1"
        elif card and card.key == "ae7" and snapshot.generation is None:
            status = tr("Writes unavailable · PipeWire connection unconfirmed")
        elif target and not audio.route_binding(target):
            status = tr("Writes unavailable · route or profile unconfirmed")
        elif card and card.key == "ae7" and not target:
            route = session.playback_route if session else None
            if route and card.mixer_readable:
                status = tr("Switch in progress") if route.output != card.output else tr("Verifying AE-7 output…")
                if snapshot.playback_target() is None and route.output == card.output:
                    status = tr("AE-7 controls unavailable")
            else:
                status = tr("AE-7 controls unavailable")
        elif card and card.key == "ae9" and active_output == "Bascule en cours":
            status = tr("ACP port and ALSA request differ")
        elif card and card.key == "ae9" and session and session.ae9_route_levels and not audio.ae9_levels_agree(snapshot):
            status = tr("ACP and ALSA levels differ")
        else:
            status = "" if session else tr("Audio connection unavailable")
        rate_hint = ""
        if target:
            plan = audio.pending_dsp_rate_plan(snapshot, self.rate_preference(snapshot))
            if plan:
                rate_hint = tr("Compatible {rate} setting in Playback.").format(rate=rate_text(plan.rate))
            elif not self.write_message and audio.dsp_waiting_rate(card):
                rate_hint = tr("DSP is waiting for a compatible PCM.")
        status = " · ".join(filter(None, (status, rate_hint)))
        (self.session_status.add_css_class if self.write_message else
         self.session_status.remove_css_class)("ob-error")
        self.session_status.set_label(status or "\u00a0")
        self.session_status.set_opacity(1 if status else 0)

    def discard_volume(self):
        if self.volume_timer:
            GLib.source_remove(self.volume_timer)
            self.volume_timer = 0
        self.drag_target = self.volume_target = None
        self.volume_observation = None
        self.dragging = False
        self.volume_sent = None

    def volume_drag_begin(self, gesture, x, _y):
        self.discard_volume()
        self.dragging = True
        self.drag_target = self.footer_volume_target()
        gesture.get_widget().grab_focus()
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.preview_volume(x)

    def volume_drag_update(self, gesture, offset, _y):
        started, x, _ = gesture.get_start_point()
        if started and self.drag_target:
            self.preview_volume(x + offset)

    def preview_volume(self, x):
        rect = self.scale.get_range_rect()
        if self.drag_target and rect.width > 0:
            fraction = (x - rect.x) / rect.width
            self.scale.set_value(round(100 * min(1, max(0, fraction))))

    def volume_drag_end(self, *_):
        if not self.dragging:
            return
        self.dragging = False
        self.drag_target = None
        GLib.idle_add(self.finish_drag_volume, True)

    def finish_drag_volume(self, commit):
        latest, self.deferred_snapshot = self.deferred_snapshot, None
        if latest is not None and self.worker:
            self.render(latest)
        if commit and self.volume_target and not self.volume_timer:
            self.volume_timer = GLib.timeout_add(FADER_INTERVAL_MS, self.finish_volume)
        return GLib.SOURCE_REMOVE

    def volume_drag_cancel(self, *_):
        self.dragging = False
        self.discard_volume()
        GLib.idle_add(self.finish_drag_volume, False)
        self.sync_controls()

    def cancel_key(self, _controller, key, *_):
        if key == Gdk.KEY_Escape and (
            self.dragging or self.volume_target or self.level_drag is not None or self.level_timers
            or self.request or self.test_cancel or self.test_timer or self.listen_cancel
        ):
            self.discard_volume()
            self.cancel_capture()
            self.discard_balance()
            self.stop_channel_test()
            self.stop_listen()
            self.request = self.request_level = None
            self.level_intents.clear()
            self.sync_controls()
            return True
        return False

    def volume_changed(self, *_):
        if self.syncing_volume or self.switching:
            return
        target = self.drag_target if self.dragging else self.footer_volume_target()
        if (not target or target != self.footer_volume_target()
                or not isinstance(target, audio.OpticalPath) and not target.volume):
            self.sync_controls()
            return
        self.volume_target = target
        self.volume_observation = self.deferred_snapshot or self.snapshot
        self.cancel_level_timer(self.master_mixer_scale)
        self.percent.set_label(f"{round(self.scale.get_value())} %")
        if not self.volume_timer:
            self.volume_timer = GLib.timeout_add(FADER_INTERVAL_MS, self.finish_volume)

    def finish_volume(self):
        self.volume_timer = 0
        target = self.volume_target
        observation = self.volume_observation
        if target and self.deferred_snapshot and (
                audio.optical_target(self.deferred_snapshot) if isinstance(target, audio.OpticalPath)
                else self.deferred_snapshot.playback_target()) != target:
            self.discard_volume()
            self.finish_drag_volume(False)
            return GLib.SOURCE_REMOVE
        if not self.dragging:
            self.volume_target = None
            self.volume_observation = None
        if target and target == self.footer_volume_target():
            value = round(self.scale.get_value())
            if value != self.volume_sent:
                self.volume_sent = value if self.dragging else None
                self.submit_level(lambda level: self.queue_request(target, percent=level), value, observation)
        return GLib.SOURCE_REMOVE

    def toggle_mute(self, *_):
        if self.optical_default():
            self.toggle_optical_mute()
            return
        if self.footer_volume_target():
            self.toggle_analog_mute()

    def toggle_analog_mute(self):
        target = self.ready_target
        level = audio.playback_level(self.snapshot) if self.snapshot else None
        if target and target.mute and level and level[1] is not None:
            self.queue_request(target, muted=not level[1])

    def optical_mute_available(self, snapshot):
        return (not self.command_busy()
                and audio.level_readback(snapshot, self.ready_optical, "mute") is not None)

    def toggle_optical_mute(self, *_):
        if self.optical_mute_available(self.snapshot):
            _, muted = audio.optical_level(self.snapshot)
            self.queue_request(self.ready_optical, muted=not muted)

    @staticmethod
    def level_key(change):
        if "application" in change:
            return change["application"]
        if "capture_key" in change:
            key = change["capture_key"]
            return key if key in ("volume", "balance", "mute") or type(change["value"]) is int else None
        if "percent" in change:
            return "volume"
        if "balance" in change or "trims" in change or "channel_volume" in change:
            return "balance"
        if "muted" in change:
            return "mute"
        if "setting" in change and type(change["value"]) is int:
            return change["setting"]

    def submit_level(self, submit, value, observation):
        self.level_event_snapshot = observation
        try:
            submit(value)
        finally:
            self.level_event_snapshot = None

    def invalidate_level_intents(self, snapshot):
        def stale(identity, basis):
            target, key = identity
            current = audio.level_readback(snapshot, target, key)
            active = self.active_level
            own = active and active[0] == target and (key == active[1]
                  or key in ("volume", "balance") and active[1] in ("volume", "balance"))
            return current is None or (not own and current != basis)

        cancelled = False
        if self.request_level and stale(*self.request_level):
            self.request = self.request_level = None
            cancelled = True
        for identity, (_, basis) in tuple(self.level_intents.items()):
            if stale(identity, basis):
                del self.level_intents[identity]
                cancelled = True
        if cancelled:
            self.write_message = tr("Setting canceled: the target or audio value changed.")
            LOG.info("%s", self.write_message)

    def refuse_ae9_request(self, latest, target, change):
        if not ((latest and latest.card and latest.card.key == "ae9") or getattr(target, "model", None) == "ae9"):
            return False
        if (latest and change.keys() == {"listen", "listen_expected"} and self.listen_cancel
                and not self.listen_cancel.is_set() and target == latest.capture_target("mic")
                and change["listen_expected"] == audio.ae9_listen_basis(latest)
                and change["listen"] in audio.ae9_listen_modes(latest)):
            return False
        if latest and audio.ae9_level_request(latest, target, change):
            return False
        if latest and target and getattr(target, "model", None) == "ae9" and latest.playback_target() == target:
            if (change.keys() == {"channels", "mint_expected"} and self.test_cancel
                    and change["mint_expected"] == audio.ae9_setup_basis(latest) and change["channels"]
                    and all(ch in audio.testable_channels(latest) for ch in change["channels"])):
                return False
            if (change.keys() == {"profile", "mint_expected"}
                    and change["mint_expected"] == audio.ae9_dsp_basis(latest)
                    and audio.profile_changes(latest, change["profile"])):
                return False
            if (change.keys() == {"rate", "approved_plan"} and change["approved_plan"]
                    and change["approved_plan"].plan and change["approved_plan"] == audio.rate_consent(latest, change["rate"])):
                return False
            if (change.keys() == {"processing", "mint_expected"}
                    and change["processing"] in audio.processing_choices(latest)
                    and change["mint_expected"] == audio.ae9_processing_basis(latest, change["processing"])):
                return False
        if (latest and change.keys() in ({"setting", "value"}, {"setting", "value", "mint_expected"})
                and audio.ae9_setting_request(latest, target, change["setting"], change["value"])
                and change["setting"] != "direct"
                and ("mint_expected" not in change or change["mint_expected"] ==
                     audio.ae9_setting_basis(change["setting"])(latest))):
            return False
        if "listen" in change and self.listen_cancel:
            self.listen_cancel.set()
            self.listen_cancel = self.listen_mode = None
        if "channels" in change and self.test_cancel:
            self.test_cancel.set()
            self.test_cancel = None
        family = ("capture" if isinstance(target, audio.CaptureTarget) else
                  "profile" if "profile" in change else "clock" if "rate" in change else "playback")
        reason = latest.ae9_command_blocker(self.snapshot, family) if latest else "identity"
        LOG.debug("AE-9 · %s · %s", family, reason)
        self.write_message = tr("Control unavailable for this output.")
        self.sync_controls()
        return True

    def queue_request(self, target, **change):
        latest = self.deferred_snapshot or self.snapshot
        if self.refuse_ae9_request(latest, target, change):
            return
        ae9_setting = getattr(target, "model", None) == "ae9" and "setting" in change
        if ae9_setting:
            change.setdefault("mint_expected", audio.ae9_setting_basis(change["setting"])(latest))
        key = None if ae9_setting and change["setting"] not in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_RANGES) else self.level_key(change)
        basis = audio.level_readback(latest, target, key) if key else None
        event = self.level_event_snapshot
        if key and event and audio.level_readback(event, target, key) != basis:
            readback = self.level_readback
            if not (readback and event is readback[0]() and target == readback[1]
                    and key in readback[2] and readback[2][key] == basis):
                self.write_message = tr("Setting canceled: the audio value changed before it was sent.")
                self.sync_controls()
                for update in self.live_updates:
                    update(self.snapshot)
                return
        if not self.worker:
            return
        if key and (basis is None or self.switching):
            self.write_message = tr("Setting canceled: the audio target changed.")
            self.sync_controls()
            return
        if key:
            # A value waiting behind a refresh can also arrive from another
            # slider. Keep only the latest request for this exact property.
            identity = target, key
            self.level_intents.pop(identity, None)
        if self.request or self.writing:
            if key:
                if self.request_level and self.request_level[0] == identity:
                    self.request = self.request_level = None
                if len(self.level_intents) < 256:
                    self.level_intents[identity] = change, basis
                    LOG.debug("Consigne de niveau en attente · %s", key)
                else:
                    self.write_message = tr("Setting refused: too many commands are pending.")
                    self.sync_controls()
                return
            if self.command_busy():
                LOG.debug(tr("Request ignored: a command is in progress."))
                return
            # An in-flight level write finishes before the command can start.
        LOG.info("Demande audio · %s", " · ".join(
            f"{key}={value['name'] if key == 'profile' else value}" for key, value in change.items()
            if key not in ("mint_expected", "context")
        ))
        if not key:
            self.discard_balance()
        focus = self.get_focus()
        while focus and not focus.get_name().startswith("audio-control-"):
            focus = focus.get_parent()
        self.command_focus = (self.page, focus.get_name()) if focus else None
        self.write_message = self.processing_feedback = None
        self.switching = ("destination" in change or change.get("setting") in ("output", "processed_mode")
                          or ae9_setting and change["setting"] == "stream_layout"
                          or "processing" in change or "rate" in change)
        if self.request and self.request_level and not self.switching:
            identity, previous_basis = self.request_level
            self.level_intents = {identity: (self.request[1], previous_basis), **self.level_intents}
        self.request = target, change
        self.request_level = ((target, key), basis) if key else None
        if self.switching:
            self.level_intents.clear()
            self.sync_playback_meter()
            self.update_signal_activity(self.snapshot)
        self.sync_controls()
        self.start_request()

    def start_request(self):
        if self.pending is not None or self.writing:
            return
        latest = self.deferred_snapshot or self.snapshot
        if self.request is None:
            while self.level_intents:
                target, key = next(iter(self.level_intents))
                change, basis = self.level_intents.pop((target, key))
                capture_ok = (not isinstance(target, audio.CaptureTarget) or self.page == "mixer"
                              or (self.page == "recording" and self.capture_key == target.source))
                if capture_ok and audio.level_readback(latest, target, key) == basis:
                    self.queue_request(target, **change)
                    return
                self.write_message = tr("Setting canceled: the target or audio value changed.")
                LOG.info("%s · %s", self.write_message, key)
                self.sync_controls()
        if self.pending is None and self.request:
            target, change = self.request
            self.request = None
            level, self.request_level = self.request_level, None
            if self.refuse_ae9_request(latest, target, change):
                self.level_intents.clear()
                self.switching = False
                return
            if level and audio.level_readback(latest, target, level[0][1]) != level[1]:
                self.write_message = tr("Setting canceled: the target or audio value changed.")
                LOG.info("%s · %s", self.write_message, level[0][1])
                self.sync_controls()
                self.start_request()
                return
            self.active_level = level[0] if level else None
            expected = {"expected_level": level[1]} if level else {}
            self.writing = True
            if isinstance(target, audio.OpticalPath):
                if change.get("setting") == "output":
                    self.start_worker(audio.change_optical_rca, target, context=change["mint_expected"])
                else:
                    operation = (audio.change_default if "destination" in change else
                                 audio.change_optical_mute if "muted" in change else audio.change_optical_volume)
                    self.start_worker(operation, target, **change, **expected)
            elif "listen" in change:
                cancel = self.listen_cancel
                self.start_worker(audio.run_ae9_listen, target, change["listen"], cancel,
                                  change["listen_expected"], lambda mode: GLib.idle_add(self.listen_started, mode),
                                  progress=lambda snap: GLib.idle_add(self.listen_progress, cancel, snap))
            elif isinstance(target, audio.CaptureTarget):
                self.start_worker(audio.change_capture, target, key=change["capture_key"], value=change["value"], **expected,
                                  **({"voice_expected": change["voice_expected"]} if "voice_expected" in change else {}))
            elif isinstance(target, audio.StreamTarget):
                self.start_worker(audio.change_application, target, **change, **expected)
            elif "profile" in change:
                self.start_worker(audio.change_sbx_profile, target, **change)
            elif "processing" in change:
                self.sample_target = self.ready_target = None
                self.processing_request = change["processing"]
                self.sync_controls()
                self.start_worker(audio.change_processing, target, self.processing_request,
                                  report=self.report_playback, preference=change.get("preference"),
                                  **({"mint_expected": change["mint_expected"]} if target.model == "ae9" else {}))
            elif "rate" in change:
                if change.get("authorize_rate"):
                    self.rate_authorization = target
                self.start_worker(audio.change_playback_rate, target, change["rate"],
                                  replace_forcing=change.get("replace_forcing", False),
                                  approved_clock=change.get("approved_clock"), approved_plan=change.get("approved_plan"),
                                  report=self.report_playback, restoring=change.get("restoring", False))
            elif "setting" in change:
                key = change["setting"]
                # These settings leave the route in place. render() still
                # invalidates the target if the next observation differs.
                if (not level and key not in LIVE_SETTINGS and key not in audio.EQ_CONTROLS
                        and key not in ("eq_flat", "sbx_scout")
                        and not (target.model == "ae9" and key in (*ae9_card.DSP_CONTROLS, *ae9_card.SETUP_CONTROLS))):
                    self.sample_target = self.ready_target = None
                if key == "output":
                    self.start_worker(audio.change_setting, target, report=self.report_playback, **change)
                else:
                    self.start_worker(audio.change_setting, target, **change, **expected)
            elif "channels" in change:
                token = self.test_cancel
                self.start_worker(
                    audio.test_channels, target, change["channels"], token,
                    lambda channel: GLib.idle_add(self.show_active_channel, token, channel),
                    expected=change.get("mint_expected"),
                )
            else:
                self.start_worker(audio.change_playback, target, **change, **expected)

    @property
    def resize_animations_paused(self):
        return self.resize_animation_at is not None

    def watch_resize_animations(self, *_):
        surface = self.get_surface()
        if surface is not None and self.resize_surface is None:
            self.resize_surface = surface
            self.resize_geometry = surface.get_width(), surface.get_height()
            self.configure_handler = watch_x11_configure(surface, self.prepare_window_layout)
            self.resize_layout_handler = surface.connect("layout", self.observe_resize_geometry)
            self.state_handler = surface.connect("notify::state", self.window_state_changed)
            self.window_state_changed(surface)
            self.request_layout_frame()

    def sync_path_visibility(self, *_):
        radar = self.radar() if self.radar else None
        if radar and radar.get_mapped():
            ok, rect = radar.compute_bounds(self.scroll)
            visible = ok and rect.get_y() < self.scroll.get_height() and rect.get_y() + rect.get_height() > 0
            radar.sync_radar(radar, visible and not self.presentation_suspended)
        if self.path_diagram:
            self.path_diagram.sync_animation()

    def window_state_changed(self, surface, *_):
        hidden = Gdk.ToplevelState.MINIMIZED | Gdk.ToplevelState.SUSPENDED
        presentation_suspended = bool(surface.get_state() & hidden)
        if self.presentation_suspended == presentation_suspended:
            return
        self.presentation_suspended = presentation_suspended
        self.sync_path_visibility()
        if presentation_suspended:
            self.stop_listen()
            self.cancel_layout_frame()
        else:
            self.request_layout_frame()

    def cancel_layout_frame(self):
        if self.layout_tick:
            self.remove_tick_callback(self.layout_tick)
            self.layout_tick = 0

    def request_layout_frame(self):
        # Muffin can allocate the children after the top level. Coalesce
        # requests and keep ticking only during the resize quiet period.
        if self.resize_surface and not self.presentation_suspended and not self.layout_tick:
            self.layout_tick = self.add_tick_callback(self.finish_layout)

    def finish_layout(self, *_):
        self.on_frame()
        self.sync_path_visibility()
        if self.resize_animations_paused:
            return GLib.SOURCE_CONTINUE
        self.layout_tick = 0
        return GLib.SOURCE_REMOVE

    def unwatch_resize_animations(self, *_):
        if self.resize_surface is not None:
            if self.configure_handler:
                self.resize_surface.get_display().disconnect(self.configure_handler)
                self.configure_handler = 0
            self.cancel_layout_frame()
            self.resize_surface.disconnect(self.state_handler)
            self.resize_surface.disconnect(self.resize_layout_handler)
            self.resize_surface = None
            self.resize_layout_handler = 0
        self.resize_geometry = None
        self.resize_animation_at = None
        if self.meter.capture_token:
            self.capture_monitor_target = None
            self.meter.stop()
        if self.snapshot and self.snapshot.card and self.snapshot.card.key == "ae9":
            self.playback_meter.stop()
            self.optical_meter.stop()
        if self.audio_writer.closing.is_set():
            self.pending_meter_presentations.clear()

    def prepare_window_layout(self, width, height):
        self.set_typography(width, height)
        self.apply_layout(Layout.for_window(width))

    def observe_resize_geometry(self, _surface, width, height):
        self.request_layout_frame()
        geometry = width, height
        if min(geometry) > 0 and geometry != self.resize_geometry:
            self.resize_geometry = geometry
            self.resize_animation_at = GLib.get_monotonic_time()
            # The tick can precede this allocation. Reflow before its first paint.
            self.sync_window_layout(self.get_width(), self.get_height())

        # A second allocation in this frame can change the available width
        # of the detail rows after their parent has changed columns.
        if self.overview_details_pending and self.page == "overview":
            # A short-lived desktop sound can arrive after the resize pause.
            # Lay out new application rows in their first allocated frame.
            self.overview_details_pending = False
            self.place_detail_grids()
        elif self.resize_animations_paused and self.page in ("overview", "recording"):
            self.place_detail_grids()
            self.reflow_signal_path(self.get_width())

    def reflow_signal_path(self, width):
        if self.path_diagram is not None:
            stacked = self.layout.columns == 1
            height = self.scroll.get_height() if stacked else -1
            if self.identity_column.get_size_request()[1] != height:
                self.identity_column.set_size_request(-1, height)
            style = self.identity.get_style_context()
            padding, border = style.get_padding(), style.get_border()
            available = self.layout.identity - padding.left - padding.right - border.left - border.right
            self.path_diagram.reflow(max(1, available), viewport_height=self.scroll.get_height())

    def sync_window_layout(self, width, height):
        size = width, height
        if width <= 0 or height <= 0 or self.layout_size == size:
            return
        self.layout_size = size
        self.set_typography(width)
        layout = Layout.for_window(width)
        if layout == self.layout:
            # A height-only resize can still change the connector illustration.
            self.size_connector_artwork()
        else:
            self.apply_layout(layout)
        self.size_meter_rails(width)

    def defer_meter_presentation(self, source, initial):
        if self.audio_writer.closing.is_set():
            return True
        if self.presentation_suspended or (self.resize_animations_paused and not initial):
            self.pending_meter_presentations.add(source)
            return True
        return False

    def resume_resize_animations(self):
        if self.resize_animations_paused:
            if GLib.get_monotonic_time() - self.resize_animation_at < RESIZE_QUIET_US:
                return
            self.resize_animation_at = None
            if self.path_diagram is not None:
                self.path_diagram.sync_animation()
            if self.meter_widgets:
                self.pending_meter_presentations.add("capture")
        if self.pending_meter_presentations:
            pending, self.pending_meter_presentations = self.pending_meter_presentations, set()
            for source, changed in (("playback", self.playback_meter_changed),
                                    ("optical", self.optical_meter_changed),
                                    ("capture", self.meter_changed)):
                if source in pending:
                    changed()

    def on_frame(self, *_):
        self.resume_resize_animations()
        width = self.get_width()
        if width > 0:
            self.sync_window_layout(width, self.get_height())
            if (self.snapshot and self.snapshot.card and self.snapshot.card.key == "ae9"
                    and self.page in ("overview", "playback", "mixer", "recording")):
                # A frame tick is needed for Muffin's delayed child allocations.
                # Run the costly GTK measurements only when the geometry or
                # a readback affecting the layout has actually changed.
                widgets = [self, self.grid, self.scroll, *self.panels,
                           self.identity_column, self.identity, *self.context_panels,
                           *(grid for grid, *_ in self.detail_grids), *self.mixer_strips]
                if self.connector_art and self.page == "overview":
                    widgets.extend((self.connector_art, self.connector_art.get_parent()))
                if self.path_diagram:
                    widgets.append(self.path_diagram)
                geometry = tuple((widget.get_width(), widget.get_height()) for widget in widgets)
                if geometry == self.frame_layout_geometry:
                    return GLib.SOURCE_CONTINUE
                self.frame_layout_geometry = geometry
            # Children may still be allocating after a page, theme or font change.
            self.size_connector_artwork()
            self.place_analog_parts()
            self.place_detail_grids()
            self.reflow_signal_path(width)
            self.size_mixer_instruments()
            self.size_meter_rails(width)
            if self.eq_chart:
                wide = self.grid.get_width() >= 1420
                height = self.get_height()
                graph_height = max(116, min(155 if wide else 175, round(height * (.11 if wide else .12)))) + 31
                if self.eq_chart.get_content_height() != graph_height:
                    self.eq_chart.set_content_height(graph_height)
                gain_height = max(88, min(125 if wide else 120, round(height * .09)))
                for scale in self.eq_scales:
                    if scale.get_size_request()[1] != gain_height:
                        scale.set_size_request(30, gain_height)
        return GLib.SOURCE_CONTINUE

    def size_meter_rails(self, width):
        for display, _ in self.playback_widgets:
            display.size_rails(width)
            self.reserve_overview_meter(display)
        if self.page in ("overview", "playback") and self.optical_display:
            self.optical_display.size_rails(width)
        for _, display, _ in self.capture_summaries:
            display.size_rails(width)
        if self.meter_widgets:
            display = self.meter_widgets[4]
            height = (min(18, max(12, round(self.get_height() * .012)))
                      if display.get_parent().has_css_class("recording-zxr-meter") else None)
            display.size_rails(width, height=height)

    def set_typography(self, width, height=None):
        for size, name in ((1600, "font-desktop"), (2560, "font-ultrawide")):
            if self.shell.has_css_class(name) != (width >= size):
                (self.shell.add_css_class if width >= size else self.shell.remove_css_class)(name)
        tall = width >= 1600 and (self.get_height() if height is None else height) >= 1150
        if self.shell.has_css_class("recording-tall") != tall:
            (self.shell.add_css_class if tall else self.shell.remove_css_class)("recording-tall")

    def navigation_bounds_changed(self, _adjustment):
        GLib.idle_add(self.reveal_navigation_focus)

    def reveal_navigation_focus(self):
        if self.navigation.get_mapped():
            focus = self.get_focus()
            if focus and focus.is_ancestor(self.navigation):
                self.navigation.get_child().scroll_to(focus, None)
        return GLib.SOURCE_REMOVE

    def apply_layout(self, layout):
        old = self.layout
        if layout == old:
            return

        self.layout = layout
        compact = layout.sidebar == NAV_COMPACT_WIDTH
        if old is None or compact != (old.sidebar == NAV_COMPACT_WIDTH):
            (self.navigation.add_css_class if compact else self.navigation.remove_css_class)("compact")
            for caption in self.nav_captions:
                caption.set_visible(not compact)
                row = caption.get_parent()
                if row.has_css_class("ob-brand") or isinstance(row.get_parent(), Gtk.Button):
                    row.set_halign(Gtk.Align.CENTER if compact else Gtk.Align.FILL)
        self.navigation.set_size_request(layout.sidebar, -1)
        margin = layout.padding + layout.inset
        self.main_area.set_margin_start(margin)
        self.main_area.set_margin_end(margin)
        self.main_area.set_margin_top(layout.padding)
        self.main_area.set_margin_bottom(layout.padding)
        self.main_area.set_spacing(8 if compact else 12)
        self.footer.set_size_request(-1, layout.bar_height)
        grouped = layout.bar_output_width > 0
        self.footer_output.set_halign(Gtk.Align.CENTER if grouped else Gtk.Align.FILL)
        self.footer_output.set_size_request(layout.bar_output_width or -1, -1)
        self.footer_signal.set_orientation(H if layout.bar_columns > 1 else V)
        self.footer_signal.set_halign(Gtk.Align.CENTER if layout.bar_columns > 1 else Gtk.Align.FILL)
        (self.footer.add_css_class if layout.bar_height == 72 else
         self.footer.remove_css_class)("footer-ultrawide")
        self.workspace.set_row_spacing(layout.gap)
        self.workspace.set_column_spacing(layout.gap)
        self.identity_column.set_spacing(layout.gap)
        self.size_context_panels(self.context_panels)
        self.identity.set_size_request(layout.identity, -1)
        if layout.identity < 180:
            self.identity.add_css_class("overview-identity-compact")
        else:
            self.identity.remove_css_class("overview-identity-compact")
        self.grid.set_column_spacing(layout.gap)
        self.grid.set_row_spacing(layout.gap)
        if self.page == "playback":
            self.panels[1].set_spacing(layout.gap)
        self.size_artwork()
        if (old is None or old.columns != layout.columns or old.mixer_wide != layout.mixer_wide
                or old.record_columns != layout.record_columns or old.sbx_wide != layout.sbx_wide
                or self.page == "mixer" and old.sidebar != layout.sidebar):
            self.place_panels()
        if old is None or old.bar_columns != layout.bar_columns:
            self.place_footer()

    def render_card_identity(self, snapshot):
        card, session = snapshot.card, snapshot.session
        default = (display_text(session.default_output) if session.default_output
                   else session.default_sink) if session else None
        state = (card.key, card.name) if card else (None, display_text(snapshot.status))
        model = card.key if card else None
        if state != self.identity_state:
            self.identity_state = state
            keep_art = model is not None and self.identity_art_model == model
            child = self.identity.get_first_child()
            while child:
                following = child.get_next_sibling()
                if child != self.path_panel and (not keep_art or child != self.card_art):
                    self.identity.remove(child)
                child = following
            if not keep_art:
                self.card_art = None
                self.identity_art_model = model
            if card and self.card_art is None:
                self.card_art = artwork(f"{card.key}.webp", 540, 405)
                self.identity.prepend(self.card_art)
            content = box(V, 8)
            self.identity.insert_child_after(content, self.card_art)
            self.identity_status = label("", "ob-subtle", "ob-value")
            self.identity_status.set_max_width_chars(10)
            content.append(self.identity_status)
            if card:
                name = label(card.name, "ob-device")
                name.set_max_width_chars(10)
                content.append(name)
            self.identity_default = label("", "ob-value")
            self.identity_default.set_max_width_chars(10)
            content.append(self.identity_default)
        status = display_text(snapshot.status)
        if self.identity_status.get_label() != status:
            self.identity_status.set_label(status)
        output = tr("· Default output: {output}").format(output=default or tr("unconfirmed")) if card else ""
        if self.identity_default.get_label() != output:
            self.identity_default.set_label(output)

    def connector_diagnostics(self, snapshot):
        if snapshot.card.key == "zxr":
            presence = zxr_acm_jack_presence(snapshot.card)
            return tr("ACM headphones · {connection} · Unknown usage").format(
                connection=display_text(JACK_PRESENCE_TEXT[presence]))
        now = self.ae9_connector_states(snapshot)
        facts = []
        if now["analog_pcm"][3]:
            if snapshot.simulated and now["front_l"][3]:
                facts.append(tr("Playback on PCM 0 · front RCA"))
            elif now["acm_playback"][3] and now["acm_hp35"][3] is not True:
                facts.append(tr("Playback on PCM 0 · ACM headphones · jack unconfirmed"))
            elif now["front_l"][3] is None and now["acm_playback"][3] is None:
                facts.append(tr("Playback on PCM 0 · physical output unconfirmed"))
        if now["acm_capture"][3]:
            facts.append(tr("Capture on PCM 0 · ACM microphone · shared input"))
        return "\n".join(facts)

    def render_diagnostic(self, snapshot):
        card, session = snapshot.card, snapshot.session
        if not card:
            return (panel(display_text(snapshot.status)),)
        info = panel(tr("Card information"))
        for title, value in ((tr("Open Blaster version"), APP_VERSION),
                             (tr("ALSA card"), card.alsa), (tr("PCI address"), card.pci), (tr("PCI ID"), card.pci_id),
                             (tr("Subsystem ID"), card.subsystem_id),
                             (tr("Loaded module version"), card.driver), (tr("Bound module"), card.module),
                             ("Srcversion", card.module_srcversion), ("Build ID", card.module_build_id),
                             (tr("Running kernel"), card.kernel_release), (tr("Observation date"), card.driver_observed_date)):
            entry = box(V, 3)
            entry.append(label(title, "ob-subtle"))
            row = box(H, 5)
            reading = label(value or tr("Not observed"), "identity-code")
            reading.set_hexpand(True)
            if title == tr("PCI ID") and card.pci:
                reading.set_tooltip_text(tr("PCI address: {address}").format(address=card.pci))
            row.append(reading)
            date = title == tr("Observation date")
            if value or date:
                copy = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER)
                copy.add_css_class("identity-copy")
                copy.set_tooltip_text(tr("Copy: {field}").format(field=title))
                copy.update_property([Gtk.AccessibleProperty.LABEL], [tr("Copy: {field}").format(field=title)])
                if date:
                    copy.connect("clicked", lambda button, reading=reading: button.get_clipboard().set_content(
                        Gdk.ContentProvider.new_for_value(reading.get_label())))
                    copy.set_visible(bool(value))
                    self.observation_date_widgets = reading, copy
                else:
                    copy.connect("clicked", lambda button, value=value: button.get_clipboard().set_content(
                        Gdk.ContentProvider.new_for_value(value)))
                row.append(copy)
            entry.append(row)
            info.append(entry)
        services = ["ALSA"]
        if session:
            services.append("PipeWire")
            if session.wireplumber_seen:
                services.append("WirePlumber")
        status = box(V, 3)
        status.append(label(tr("Audio state"), "ob-subtle"))
        status.append(label(" · ".join(services)))
        if not card.mixer_readable:
            status.append(label(tr("ALSA controls unavailable"), "ob-subtle"))
        info.append(status)
        if snapshot.simulated:
            info.append(label(tr("Reference identifiers. Driver and states are simulated."), "ob-subtle"))

        route = panel(tr("Audio state"))
        route.append(self.live_stat(tr("Processing"), lambda snap: audio.treatment_display(snap.card)))
        route.append(self.live_stat(tr("ALSA output request"), lambda snap:
                                    display_text(snap.card.requested_output or "Non confirmée")))
        route.append(self.live_stat(tr("ACP port"), lambda snap:
                                    display_text(selected_output(snap))))
        route.append(self.live_stat(tr("PipeWire source"), lambda snap:
                                    snap.session.default_capture or tr("Not observed")
                                    if snap.session else tr("Not observed")))
        route.append(self.live_stat(tr("PCM format"), lambda snap: playback_format(snap.card)))
        route.append(self.live_stat(tr("Analog output"), lambda snap:
                                    snap.session.analog_sink or tr("Not observed") if snap.session else tr("Not observed")))
        route.append(self.live_stat(tr("Optical output"), lambda snap:
                                    snap.session.optical_sink or tr("Not observed") if snap.session else tr("Not observed")))
        route.append(self.live_stat(tr("Selected input"), lambda snap:
                                    source.title if (source := snap.capture_source(self.capture_key)) else tr("Not observed")))
        if card.key in ("ae7", "ae9"):
            route.append(self.live_stat("Capture Volume · ALSA", lambda snap:
                str(value.value) if (value := snap.card.capture_settings.get("mic_volume"))
                and value.value is not None else tr("Not observed")))
        if card.key == "zxr":
            route.append(self.live_stat("Capture Volume · ALSA", lambda snap:
                " / ".join(map(str, snap.card.mic_channels)) or tr("Not observed")))
        if card.key == "ae9":
            self.ae9_readbacks(route, (("direct", "Direct"), ("sbx_master", tr("SBX effects")),
                                      ("master_volume", tr("ALSA master level")),
                                      ("master_switch", tr("ALSA playback switch"))))
            self.ae9_readbacks(route, (("monitor_used", tr("Legacy monitor control (constant zero)")),), capture=True)
            route.append(self.live_stat(tr("Mint profile"), lambda snap:
                snap.session.ae9_analog_route.profile_name if snap.session and snap.session.ae9_analog_route
                else tr("Not observed")))
        route.append(self.live_stat(tr("PipeWire sample rate"), lambda snap:
                                    rate_text(snap.session.node_rate) if snap.session and snap.session.node_rate
                                    else tr("Not observed")))
        if card.key in ("ae9", "zxr"):
            details = self.live_label(self.connector_diagnostics, "ob-subtle")
            details.set_visible(bool(details.get_label()))
            self.live_updates.append(lambda _snap: details.set_visible(bool(details.get_label())))
            route.append(details)
        return info, route

    def size_artwork(self):
        layout = self.layout
        if layout and self.card_art:
            width = layout.artwork_width
            height = round(width * .75)
            if self.card_art.get_size_request()[1] != height:
                self.card_art.set_size_request(-1, height)
        self.size_connector_artwork()

    def size_connector_artwork(self):
        if self.layout and self.connector_art and self.page == "overview":
            height = self.layout.connection_height
            if self.connector_model in CONNECTOR_MAPS:
                height = min(318, max(206, round(self.get_height() * .24))) + 24
            if self.connector_model == "ae9":
                height = min(300, max(224, round(self.get_height() * .22)))
            if self.connector_art.get_size_request()[1] != height:
                self.connector_art.set_size_request(-1, height)

    def sync_navigation(self):
        for page, button in self.nav_buttons.items():
            selected = self.page == page
            (button.add_css_class if selected else button.remove_css_class)("selected")
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
            ])

    def show_page(self, page):
        if self.page != page:
            self.stop_channel_test()
            self.stop_listen()
            self.cancel_capture()
            self.level_intents.clear()
            if self.request_level:
                self.request = self.request_level = None
            current = self.deferred_snapshot or self.snapshot
            self.level_drag = self.deferred_snapshot = None
            self.test_notice = None
            if self.path_panel and self.path_panel.get_parent() == self.identity:
                self.identity.remove(self.path_panel)
            self.path_panel = self.path_diagram = self.path_update = self.path_status = None
            self.path_buttons = {}
            self.page = page
            if (self.preferences_writable and self.preferences.get("startup") == "last"
                    and page != "settings" and page != self.preferences.get("last_page")):
                self.save_preference("last_page", page)
            self.sync_navigation()
            self.render(current, force=True)
            self.scroll.get_vadjustment().set_value(0)

    def size_context_panels(self, panels):
        # The left column's width comes from Layout. Wrapping labels in
        # contextual panels must not feed their unwrapped natural width
        # back into the workspace's column negotiation.
        width = self.layout.identity if self.layout else 248
        for panel in panels:
            if getattr(panel, "context_width", None) == width:
                continue
            panel.context_width = width
            widgets = [panel]
            while widgets:
                widget = widgets.pop()
                if isinstance(widget, Gtk.Label) and widget.get_wrap():
                    metrics = widget.get_pango_context().get_metrics(None, None)
                    em = max(metrics.get_approximate_char_width(), metrics.get_approximate_digit_width())
                    chars = max(1, min(14, (width - 100) * Pango.SCALE // em))
                    widget.set_max_width_chars(chars)
                child = widget.get_first_child()
                while child is not None:
                    widgets.append(child)
                    child = child.get_next_sibling()
            if panel == self.acm_panel:
                for button, track in self.acm_connector_controls.values():
                    button.get_child().set_orientation(V if width < 180 else H)
                    track.set_halign(Gtk.Align.END)

    def place_panels(self):
        columns = self.layout.columns if self.layout else 1
        if self.page == "mixer" and self.layout and not self.layout.mixer_wide:
            columns = 1
        recording = self.layout.record_columns if self.layout else 1
        path_page = self.page in ("playback", "recording")
        shared_height = path_page and columns == 2
        self.identity_column.set_valign(Gtk.Align.FILL if shared_height else Gtk.Align.START)
        self.identity.set_valign(Gtk.Align.FILL if path_page else Gtk.Align.START)
        self.identity.set_vexpand(path_page)
        self.grid.set_valign(Gtk.Align.FILL if shared_height else Gtk.Align.START)
        if not path_page or shared_height:
            if self.identity_column.get_size_request()[1] != -1:
                self.identity_column.set_size_request(-1, -1)
        if self.page == "mixer":
            right_panels = self.panels[:3]
            context = self.panels[3:]
        else:
            right_panels = self.panels
            context = ((self.acm_panel,) if self.page == "overview" and self.acm_panel is not None
                       and self.snapshot.card and self.snapshot.card.key == "ae9" else ())
        focus = self.get_focus()
        restore_focus = focus and focus.is_ancestor(self.workspace)
        # Keep the identity itself mounted. Only context panels of the
        # previous page, or sections actually renewed, are removed.
        for widget in self.context_panels:
            if widget not in context and widget.get_parent() == self.identity_column:
                self.identity_column.remove(widget)
        for widget in context:
            if widget.get_parent() != self.identity_column:
                if widget.get_parent() == self.grid:
                    self.grid.remove(widget)
                self.identity_column.append(widget)
        # Retain layout order after replacing a section while its sibling stays.
        previous = self.identity
        for widget in context:
            if widget.get_prev_sibling() != previous:
                self.identity_column.reorder_child_after(widget, previous)
            previous = widget
        self.context_panels = context
        self.size_context_panels(context)
        child = self.grid.get_first_child()
        while child:
            following = child.get_next_sibling()
            if child not in right_panels:
                self.grid.remove(child)
            child = following
        if self.page == "recording" and recording > 1:
            if recording == 3:
                positions = ((0, 0, 3, 1), (3, 0, 3, 1), (0, 1, 6, 1), (6, 0, 7, 2))
            else:
                positions = ((0, 0, 1, 1), (1, 0, 1, 1), (0, 1, 2, 1), (0, 2, 2, 1))
        elif self.page == "mixer" and columns == 2:
            if self.layout.sidebar == 250 and self.mixer_strips:
                inputs = len(self.mixer_strips) - 2
                positions = ((0, 0, 2 + inputs, 1), (0, 1, 2, 1), (2, 1, inputs, 1))
            else:
                positions = ((0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1))
        elif self.page == "sbx":
            wide = bool(self.layout and self.layout.sbx_wide)
            positions = (((0, 0, 5, 1), (5, 0, 12, 1), (0, 1, 17, 1)) if wide else
                         ((0, 0, 1, 1), (0, 1, 1, 1), (0, 2, 1, 1)))
        elif self.page == "equalizer" and columns == 2:
            positions = ((0, 0, 2, 1), (0, 1, 1, 1), (1, 1, 1, 1))
        elif self.page == "playback" and columns == 2:
            positions = ((0, 0, 1, 1), (1, 0, 1, 1), (0, 1, 2, 1))
        else:
            positions = tuple((index % columns, index // columns, 1, 1)
                              for index in range(len(right_panels)))
        manager = self.grid.get_layout_manager()
        for index, (widget, position) in enumerate(zip(right_panels, positions)):
            if path_page:
                # The last recording row absorbs surplus height, leaving the
                # source and format at their natural, matched height.
                expand = shared_height and (self.page == "playback" or index == 2)
                if widget.get_vexpand() != expand:
                    widget.set_vexpand(expand)
            if widget.get_parent() != self.grid:
                self.grid.attach(widget, *position)
                continue
            cell = manager.get_layout_child(widget)
            if (cell.get_column(), cell.get_row(), cell.get_column_span(), cell.get_row_span()) != position:
                column, row, width, height = position
                cell.set_column(column)
                cell.set_row(row)
                cell.set_column_span(width)
                cell.set_row_span(height)
        if restore_focus and self.get_focus() != focus and focus.is_ancestor(self.workspace):
            focus.grab_focus()

    def place_footer(self):
        columns = self.layout.bar_columns if self.layout else 1
        focus = self.get_focus()
        restore_focus = focus and focus.is_ancestor(self.footer)
        while child := self.footer.get_first_child():
            self.footer.remove(child)
        classes = ["ob-card", "overview-footer", "footer-wide" if columns == 3 else "footer-compact"]
        if self.layout and self.layout.bar_height == 72:
            classes.append("footer-ultrawide")
        self.footer.set_css_classes(classes)
        for index, widget in enumerate(self.footer_zones):
            if index and index < columns:
                widget.add_css_class("footer-divided")
            else:
                widget.remove_css_class("footer-divided")
            span = 2 if columns == 2 and index == 2 else 1
            self.footer.attach(widget, index % columns, index // columns, span, 1)
        if restore_focus:
            focus.grab_focus()

    def view_snapshot(self, snapshot):
        """Keep topology and control availability in the layout comparison."""
        card, session = snapshot.card, snapshot.session
        if session:
            applications = displayed_playback_applications(session) if self.page in ("overview", "mixer") else ()
            system_serials = {entry.serial for entry in session.applications if entry.system_sound}
            session = replace(
                session, optical_levels=(audio.OpticalLevels((1., 1.), (1., 1.), False, False)
                                         if session.optical_levels else None),
                volume=(0, False) if session.volume else None, playback_active=False,
                graph_rate=None, graph_clock=None, default_capture=None, node_rate=None, node_format=None,
                capture_apps=tuple(replace(entry, volumes=(1,) if entry.volumes else (),
                                           muted=False if entry.muted is not None else None)
                                   for entry in session.capture_apps) if self.page == "mixer" else (),
                capture_client_nodes=(), capture_stereo_nodes=(), ae9_capture_readers=(),
                ae9_route_levels=(((), False, session.ae9_route_levels[2]) if session.ae9_route_levels else None),
                ae9_analog_channels=None,
                ae9_defaults=(),
                optical_rate=None, optical_format=None, optical_running=False, optical_silent=False,
                zxr_linked_streams=() if self.page not in ("overview", "mixer") else tuple(
                    serial for serial in session.zxr_linked_streams if serial not in system_serials),
                stereo_gains=self.gain_shape(session.stereo_gains),
                inputs={key: replace(source, gains=self.gain_shape(source.gains),
                                     state="", node_format=(None, None, None),
                                     muted=False if source.muted is not None else None)
                        for key, source in session.inputs.items()},
                # The application rows already represent the legacy list when needed.
                streams=(),
                applications=tuple(
                    replace(entry, volumes=(1,) if entry.volumes else (), running=None, media_role=None,
                            muted=False if entry.muted is not None else None)
                    for entry in applications),
            )
        if card and card.key == "ae9":
            # Opening or closing a capture PCM changes readings, not the page.
            card = replace(card, capture=None, ae9_running_pcms=frozenset(),
                           capture_formats=dict.fromkeys(card.capture_formats, (None, None)))
            if session:
                # The profile and channel count determine the instruments.
                # A monitor can be renewed without replacing those instruments.
                clock = snapshot.session.graph_clock
                # Only changes to the available menu entries affect the layout.
                if self.page == "playback" and clock:
                    session = replace(session, graph_clock=replace(clock, forced_rate=0, forced_quantum=0,
                                                                   quantum=None))
                session = replace(session, monitor=None, ae9_optical_monitor=None)
        if card:
            settings = {
                key: replace(value, value=0) if value.value is not None and (
                    key in LIVE_SETTINGS or key in audio.EQ_GAINS
                    or (card.key == "ae9" and key in ae9_card.SETUP_RANGES)
                    or (card.key == "ae9" and key in ("master_volume", "master_switch", "filter", "playback_bits"))
                    or (key.startswith("sbx_") and key.endswith("_level"))
                    or (card.key == "ae9" and self.page == "sbx" and key.startswith("sbx_")
                        and key.endswith("_switch") and not value.inactive)
                    or (card.key == "zxr" and key in audio.ZXR_INTEGER_RANGES)
                ) else value for key, value in card.settings.items()
            }
            for key, reading in settings.items():
                effect = key.startswith("sbx_") or key.startswith("eq_")
                live = (key in LIVE_SETTINGS or key in ("line_virtual", "virtual", "mirror") or card.key == "ae9" and (
                    key in ae9_card.SETUP_CONTROLS and key not in ("speakers", "headphone_profile")
                    or key in ("acm_headphones", "master_volume", "master_switch", "playback_bits")))
                if not effect and not live:
                    continue
                settings[key] = replace(reading, value=0 if reading.value is not None else None,
                                        writable=False, inactive=reading.inactive if reading.value is None else None)
            capture = {key: replace(value, value=0) if value.value is not None and (
                       key in LIVE_CAPTURE_SETTINGS or card.key == "ae9" and key in ("monitor", "mic_jack")) else value
                       for key, value in card.capture_settings.items() if key != "mic_volume"}
            if self.page not in ("recording", "mixer", "diagnostic"):
                capture = {key: replace(value, value=0 if value.value is not None else None,
                                        writable=False, inactive=None)
                           for key, value in capture.items()}
            elif card.key == "ae9":
                for key in (*LIVE_CAPTURE_SETTINGS, "monitor", "mic_jack"):
                    if key in capture:
                        capture[key] = replace(capture[key], writable=False, inactive=None)
            if card.key == "zxr":
                if self.page == "playback":
                    settings.pop("jack_headphones", None)
                # The menu and faders handle these readbacks and editability in place.
                for key in ("morph", *audio.ZXR_MIC_BANDS):
                    if key in capture:
                        capture[key] = replace(capture[key], value=0, writable=False, inactive=None)
                for key in ("morph_enabled", "mic_eq_switch"):
                    if key in capture:
                        capture[key] = replace(capture[key], value=0)
                for key in ("noise_level", "smart_level", "focus_angle", "monitor_level"):
                    if key in capture:
                        capture[key] = replace(capture[key], value=0)
            card = replace(card, processing="DSP" if card.processing == "DSP · SBX actif" else card.processing,
                           master_raw=None, master_enabled=None,
                           ae9_diagnostics=(), driver_observed_date=None,
                           optical_pcm=(None, None) if card.optical_pcm is not None else None,
                           master_channels=(0,) * len(card.master_channels),
                           mic_channels=(0,) * len(card.mic_channels), mic_enabled=None, settings=settings,
                           capture_settings=capture, pcm_format=None,
                           pcm=(0, card.pcm[1]) if card.pcm else None)
        return replace(snapshot, card=card, session=session, clock_observation=None, clock_owner=None)

    @staticmethod
    def gain_shape(gains):
        return (1.,) * len(gains) if gains is not None else None

    def live_label(self, text, *classes):
        widget = label(text(self.snapshot), *classes)
        def update(snapshot):
            value = text(snapshot)
            if value != widget.get_label():
                widget.set_label(value)
        self.live_updates.append(update)
        return widget

    def live_stat(self, title, text):
        item = box(V, 4)
        item.append(label(display_text(title), "ob-subtle"))
        item.append(self.live_label(text, "ob-value"))
        return item

    def log_audio_state(self, snapshot):
        card, session = snapshot.card, snapshot.session
        if session and LOG.isEnabledFor(logging.DEBUG):
            raw = card.capture_settings.get("mic_volume") if card else None
            inputs = tuple((key, source.target.node_id, audio.capture_level(snapshot, key),
                            raw.value if key == "mic" and raw else None)
                           for key, source in session.inputs.items())
            capture_state = (session.default_capture, inputs)
            if capture_state != self.logged_capture_state:
                self.logged_capture_state = capture_state
                for key, node, level, alsa in inputs:
                    LOG.debug("Entrée %s · défaut Cinnamon=%s · nœud=%s · PipeWire=%r · Capture Volume ALSA=%r.",
                              key, key == session.default_capture, node, level, alsa)
        route = (session.ae9_analog_route if card and card.key == "ae9" else
                 session.playback_route) if session else None
        controls = tuple(card.settings.get(key) if card else None
                         for key in ("direct", "sbx_master", "eq_switch", "sbx_scout"))
        identity = (card.name, card.alsa, card.driver, card.pci, card.mixer_readable) if card else None
        mode = card.processing if card else None
        playing = session.playback_active if session else None
        port = card.output if card else None
        # Trace les changements de contexte, sans répéter chaque relevé périodique.
        summary = (snapshot.status, identity, port, mode)
        node_format = (session.node_rate, session.node_format) if session else None
        ae9_levels = (audio.ae9_master_basis(snapshot), card.master_writable, card.switch_writable,
                      snapshot.playback_target(), session.default_output, session.ae9_analog_channels
                      ) if card and card.key == "ae9" and session else None
        state = (summary, playing, controls, route.name if route else None,
                 route.serial if route else None, self.ready_target is not None, card.pcm if card else None,
                 card.pcm_format if card else None, node_format, snapshot.generation, ae9_levels)
        previous = self.logged_audio_state
        if state == previous:
            return
        self.logged_audio_state = state
        if not card:
            LOG.info("%s", snapshot.status)
            return

        if previous is None or summary != previous[0]:
            _, sbx, eq, _ = controls
            LOG.info("Carte %s · pilote %s · sortie %s · traitement %s.",
                     card.name, card.driver or "inconnu", port or "non confirmée", mode or "non confirmé")
            if mode == "Direct":
                LOG.info("Le chemin Direct contourne SBX et l’Égaliseur.")
            elif card.key != "ae9" and sbx and sbx.value is False and eq and not eq.writable:
                LOG.info("Égaliseur suspendu. Activer le maître dans Effets SBX.")
        LOG.debug("État · ALSA=%s · PCI=%s · mixeur lisible=%s · route PipeWire=%s · "
                  "nœud=%s · série=%s · format du nœud=%s · PCM=%s %s · lecture active=%s · "
                  "cible confirmée=%s · génération=%s.",
                  card.alsa, card.pci, card.mixer_readable, route.name if route else "non confirmée",
                  route.node_id if route else None, route.serial if route else None, node_format,
                  card.pcm, card.pcm_format, playing, self.ready_target is not None, snapshot.generation)
        if ae9_levels:
            (levels, raw, enabled), writable, switch, target, default, channels = ae9_levels
            LOG.debug("AE-9 · Master ALSA=%r · switch=%r · route ACP=%r · droits ALSA=%s/%s · "
                      "volume admis=%s · défaut=%s · blocage=%s · concordance=%s · PCM=%s · canaux liés=%s.",
                      raw, enabled, levels, writable, switch, bool(target and target.volume),
                      default, snapshot.ae9_command_blocker(snapshot, "playback"),
                      audio.ae9_levels_agree(snapshot), card.pcm_endpoint, channels)
        for key, reading in zip(("Direct", "SBX", "EQ", "Scout"), controls):
            if reading is None:
                LOG.debug("Contrôle %s non relevé.", key)
            else:
                LOG.debug("Contrôle %s · valeur relue=%s · écriture ALSA=%s · inactif=%s.",
                          key, self.dsp_unavailable(reading) or ("activé" if reading.value else "désactivé"),
                          reading.writable, reading.inactive)

    # Panels own the callbacks registered during their construction. Replacing
    # one removes just those callbacks and keeps sibling GTK widgets mapped.
    PANEL_BINDINGS = ("live_updates", "setting_widgets", "capture_widgets", "detail_grids")

    def bound_panel(self, build, snapshot):
        offsets = [len(getattr(self, name)) for name in self.PANEL_BINDINGS]
        widget = build(snapshot)
        self.panel_bindings[widget] = tuple(
            getattr(self, name)[offset:] for name, offset in zip(self.PANEL_BINDINGS, offsets))
        return widget

    def replace_bound_panel(self, index, build, snapshot):
        old = self.panels[index]
        for name, bindings in zip(self.PANEL_BINDINGS, self.panel_bindings.pop(old)):
            registered = getattr(self, name)
            for binding in bindings:
                registered.remove(binding)
        new = self.bound_panel(build, snapshot)
        self.panels = (*self.panels[:index], new, *self.panels[index + 1:])

    @staticmethod
    def same_ae9(before, now):
        if not (before.card and now.card and before.card.key == now.card.key == "ae9"
                and before.session and now.session and before.generation == now.generation
                and before.simulated == now.simulated):
            return False
        fields = ("name", "alsa", "pci", "pci_id", "subsystem_id", "driver",
                  "module", "module_srcversion", "module_build_id")
        return all(getattr(before.card, field) == getattr(now.card, field) for field in fields)

    def application_layout(self, snapshot, normalized):
        return (normalized.session.applications, snapshot.session.analog_sink,
                snapshot.session.optical_sink, normalized.session.zxr_linked_streams)

    def capture_layout(self, snapshot, normalized):
        # Targets are captured by the fader and microphone callbacks. A new
        # input binding must renew those controls, even on the same card.
        return (normalized.session.inputs, normalized.card.capture_formats,
                normalized.card.capture_settings, "mic_volume" in snapshot.card.capture_settings,
                snapshot.capture_target(self.capture_key), snapshot.capture_target("mic"),
                audio.capture_session_controls(snapshot, self.capture_key),
                audio.capture_session_controls(snapshot, self.capture_key, "mute"),
                self.microphone_session_is_hardware(snapshot))

    def overview_playback_layout(self, snapshot):
        optical, both = self.overview_routes(snapshot)
        pcm = optical and ((snapshot.session.optical_path and snapshot.session.optical_path.pcm)
                           or snapshot.ae9_playback_pcm(optical=True))
        return optical, both, bool(pcm), selected_output(snapshot) == "Casque"

    def overview_capture_layout(self, snapshot):
        source = snapshot.capture_source(self.capture_key)
        return (source.title if source else None,
                self.capture_key == "mic" and "capture_bits" in snapshot.card.capture_settings)

    def playback_analog_layout(self, snapshot, normalized):
        card, session = snapshot.card, snapshot.session
        route = session.ae9_analog_route
        output = selected_output(snapshot)
        keys = ("headphone_profile", "speakers",
                "speaker_redirect", "speaker_crossover", "speaker_sub_boost",
                *(f"speaker_{kind}_{i}" for i in range(6) for kind in ("level", "distance")))
        return (output, bool(route), route.profile_name if route else None, session.channels if route else None,
                route.alternate_profile_name if route and route.alternate_profile is not None else None,
                bool(route and route.alternate_profile is not None),
                self.speaker_configuration(snapshot) if output == "Enceintes" else None,
                tuple((key, normalized.card.settings.get(key)) for key in keys),
                snapshot.playback_target() if output == "Enceintes" else None)

    def playback_format_layout(self, snapshot, normalized):
        card, session = snapshot.card, snapshot.session
        return (audio.rate_card_key(card), audio.rate_choices(card, session.channels),
                normalized.session.graph_clock, self.rate_preference(snapshot), snapshot.rate_policy,
                session.default_output == "optique", session.optical_sink, card.optical_pcm is not None,
                tuple((key, normalized.card.settings.get(key)) for key in
                      ("playback_bits", "virtual", "filter", "optical", "mirror")))

    def mixer_playback_layout(self, snapshot):
        return (snapshot.playback_target(), audio.optical_target(snapshot),
                selected_output(snapshot), audio.ae9_session_level(snapshot),
                snapshot.session.optical_sink, bool(audio.optical_level(snapshot)))

    def mixer_capture_layout(self, snapshot, normalized):
        return (self.capture_layout(snapshot, normalized), normalized.session.capture_apps,
                tuple((key, snapshot.capture_target(key),
                       audio.capture_session_controls(snapshot, key),
                       audio.capture_session_controls(snapshot, key, "mute"))
                      for key in CAPTURE_LABELS))

    def refresh_existing_view(self, previous, snapshot):
        before, now = self.view_snapshot(previous), self.view_snapshot(snapshot)
        mic_volume_changed = (self.page == "recording" and self.same_ae9(previous, snapshot)
                              and ("mic_volume" in previous.card.capture_settings) !=
                                  ("mic_volume" in snapshot.card.capture_settings))
        shared_volume_changed = (self.page == "recording" and
                                 self.microphone_session_is_hardware(previous) !=
                                 self.microphone_session_is_hardware(snapshot))
        if before == now and not mic_volume_changed and not shared_volume_changed and not (
                self.page == "overview" and self.overview_routes(previous) != self.overview_routes(snapshot)):
            return True
        old_panels = self.panels
        adjustment = self.scroll.get_vadjustment()
        scroll_position = adjustment.get_value()
        focus = self.get_focus()
        while focus and not focus.get_name().startswith("audio-control-"):
            focus = focus.get_parent()
        focus_name = focus.get_name() if focus and focus.is_ancestor(self.workspace) else None

        # On AE-9, profile and mode transitions also renew observations that
        # individual panels don't consume. Compare the dependencies of each
        # panel, including the targets held by callbacks.
        if self.same_ae9(previous, snapshot):
            if self.page == "recording":
                return self.capture_layout(previous, before) == self.capture_layout(snapshot, now)
            if self.page == "overview":
                if self.overview_playback_layout(previous) != self.overview_playback_layout(snapshot):
                    self.playback_widgets = []
                    self.optical_display = self.optical_caption = None
                    self.replace_bound_panel(0, self.render_overview_playback, snapshot)
                if self.overview_capture_layout(previous) != self.overview_capture_layout(snapshot):
                    self.capture_summaries = []
                    self.replace_bound_panel(2, self.render_overview_capture, snapshot)
                if self.application_layout(previous, before) != self.application_layout(snapshot, now):
                    self.replace_bound_panel(3, self.render_applications, snapshot)
                self.overview_details_pending = True
            elif self.page == "playback":
                if self.playback_analog_layout(previous, before) != self.playback_analog_layout(snapshot, now):
                    self.discard_balance()
                    self.balance_controls = self.analog_parts = None
                    self.replace_bound_panel(0, self.render_analog, snapshot)
                    if self.analog_parts is None:
                        self.channel_plan = None
                if self.playback_format_layout(previous, before) != self.playback_format_layout(snapshot, now):
                    self.playback_widgets = []
                    self.optical_display = self.optical_caption = None
                    self.replace_bound_panel(1, self.render_playback_formats, snapshot)
            elif self.page == "mixer":
                if self.application_layout(previous, before) != self.application_layout(snapshot, now):
                    self.replace_bound_panel(0, self.render_applications, snapshot)
                if self.mixer_playback_layout(previous) != self.mixer_playback_layout(snapshot):
                    capture_strips = self.mixer_strips[2:]
                    self.mixer_instruments = [entry for entry in self.mixer_instruments if entry[0] == self.panels[2]]
                    self.playback_widgets = []
                    self.optical_display = None
                    self.replace_bound_panel(1, self.render_mixer_playback, snapshot)
                    self.mixer_strips = (*self.mixer_strips, *capture_strips)
                if self.mixer_capture_layout(previous, before) != self.mixer_capture_layout(snapshot, now):
                    self.mixer_instruments = [entry for entry in self.mixer_instruments if entry[0] == self.panels[1]]
                    self.capture_summaries = []
                    self.capture_source_buttons = {}
                    self.replace_bound_panel(2, self.render_mixer_capture, snapshot)
                if (selected_output(previous) != selected_output(snapshot)
                        or audio.ae9_channel_names(previous) != audio.ae9_channel_names(snapshot)):
                    self.discard_balance()
                    self.balance_controls = None
                    self.replace_bound_panel(3, self.render_mixer_channels, snapshot)
            elif self.page in ("sbx", "equalizer", "scout"):
                prefix = "eq_" if self.page == "equalizer" else "sbx_"
                if self.page == "scout":
                    keys = ("sbx_scout",)
                else:
                    keys = tuple(key for key in before.card.settings.keys() | now.card.settings.keys()
                                 if key.startswith(prefix))
                def inventory(snap):
                    return tuple((key, snap.card.settings.get(key)) for key in keys)
                return (inventory(before) == inventory(now)
                        and selected_output(previous) == selected_output(snapshot))
            elif self.page == "encoder":
                return previous.session.optical_sink == snapshot.session.optical_sink
            elif self.page == "settings":
                return True
            else:
                return False
        else:
            if self.page not in ("overview", "mixer") or not before.session or not now.session:
                return False
            session = replace(now.session, applications=before.session.applications,
                              zxr_linked_streams=before.session.zxr_linked_streams)
            if replace(now, session=session) != before:
                return False
            index = 3 if self.page == "overview" else 0
            self.replace_bound_panel(index, self.render_applications, snapshot)
            self.overview_details_pending = self.page == "overview"

        if self.panels is not old_panels:
            self.frame_layout_geometry = None
            self.place_panels()
            self.request_layout_frame()
            self.sync_controls()
            if focus_name and not self.get_focus():
                for widget, _ in (*self.capture_widgets, *self.setting_widgets):
                    if widget.get_name() == focus_name and widget.is_sensitive():
                        widget.grab_focus()
                        break
            if scroll_position and adjustment.get_value() != scroll_position:
                adjustment.set_value(scroll_position)
        return True

    def render(self, snapshot, force=False, *, intermediate=False):
        if not snapshot.card and self.snapshot and self.snapshot.card:
            self.discard_volume()
            self.cancel_capture()
            self.discard_balance()
            self.level_intents.clear()
            self.request = self.request_level = self.level_readback = None
            self.stop_channel_test()
            self.stop_listen()
            self.ready_optical = self.sample_optical = None
            self.ready_target = self.sample_target = None
            self.switching = False
        self.invalidate_level_intents(snapshot)
        if self.rate_draft and self.rate_draft[0] != snapshot.rate_policy:
            self.rate_draft = None
        if self.rate_preview and self.rate_preview[0] != self.rate_preview_context(
                snapshot, prepare_speaker_layout=self.rate_preview[0].prepare_speaker_layout):
            self.rate_draft = None
            self.cancel_rate_preview()
            self.write_message = audio.RATE_PREVIEW_CHANGED
        if (self.level_drag is not None or self.dragging) and not force:
            # Keep the widget under the pointer until GTK completes the gesture.
            self.deferred_snapshot = snapshot
            self.sync_capture_meter(snapshot)
            self.sync_playback_meter(snapshot)
            if self.update_connectors and snapshot.card and snapshot.card.key == "ae9":
                self.update_connectors()
            if self.path_update:
                self.path_update(snapshot)
            return
        if not force:
            # A fresh observation may arrive before the idle drag-end handler.
            self.deferred_snapshot = None
        # Only distinct observations confirm the target. Page redraws reuse state.
        if (not intermediate and not force and not self.writing
                and snapshot is not self.target_observation):
            self.target_observation = snapshot
            digital = audio.optical_target(snapshot)
            self.ready_optical = digital if digital == self.sample_optical else None
            if digital != self.sample_optical:
                if isinstance(self.volume_target, audio.OpticalPath):
                    self.discard_volume()
                self.sample_optical = digital
            target = snapshot.playback_target()
            self.ready_target = target if target == self.sample_target else None
            if target != self.sample_target:
                self.discard_volume()
                self.discard_balance()
                self.stop_channel_test()
                if self.request and isinstance(self.request[0], audio.PlaybackTarget):
                    self.write_message = tr("Request canceled: the output changed.")
                    self.request = self.request_level = None
                    self.switching = False
            self.sample_target = target
        if self.processing_feedback and self.processing_context(snapshot) != self.processing_feedback:
            self.write_message = self.processing_feedback = None
        previous = self.snapshot
        self.snapshot = snapshot
        self.render_card_identity(snapshot)
        if self.page == "diagnostic" and self.observation_date_widgets and snapshot.card:
            reading, copy = self.observation_date_widgets
            value = snapshot.card.driver_observed_date or tr("Not observed")
            if reading.get_label() != value:
                reading.set_label(value)
                copy.set_visible(bool(snapshot.card.driver_observed_date))
        if self.rate_control_target and self.rate_control_target != snapshot.playback_target():
            self.rate_control_target = None
        self.log_audio_state(snapshot)
        previous_capture = self.capture_key
        identity = self.capture_identity(snapshot)
        if identity != self.capture_preference_card:
            self.capture_preference_card = identity
            self.follow_capture = True
            self.capture_key = "mic"
            self.selected_mix_card = None
        if self.follow_capture:
            preferences = self.preferences.get("capture_inputs", {})
            saved = preferences.get(identity) if identity and isinstance(preferences, dict) else None
            if isinstance(saved, str) and saved in CAPTURE_LABELS and self.capture_available(snapshot, saved):
                self.capture_key = saved
            elif snapshot.session and snapshot.session.default_capture in CAPTURE_LABELS:
                self.capture_key = snapshot.session.default_capture
            else:
                self.capture_key = "mic"
        elif not self.capture_available(snapshot, self.capture_key):
            self.follow_capture = True
            self.capture_key = (snapshot.session.default_capture if snapshot.session
                                and snapshot.session.default_capture in CAPTURE_LABELS else "mic")
        if previous and (previous_capture != self.capture_key
                         or previous.capture_target(self.capture_key) != snapshot.capture_target(self.capture_key)):
            self.cancel_capture()
        self.sync_capture_meter(snapshot, redraw=force and previous_capture == self.capture_key)
        self.sync_playback_meter()
        self.sync_controls()
        if not force and self.page == "help" and self.help_entries:
            self.render_card_identity(snapshot)
            self.size_artwork()
            return
        if (not force and self.page == "settings" and self.demonstrated and snapshot.simulated
                and previous and previous.simulated):
            # Keep the selector, its focus and the Settings scroll position while readings change.
            self.render_card_identity(snapshot)
            self.size_artwork()
            for update in self.live_updates:
                update(snapshot)
            return
        if (not force and previous and previous_capture == self.capture_key
                and (self.page != "overview" or self.same_ae9(previous, snapshot)
                     or self.overview_routes(snapshot) == self.overview_routes(previous))
                and (snapshot == previous or self.refresh_existing_view(previous, snapshot))):
            for update in self.live_updates:
                update(snapshot)
            self.meter_changed()
            self.playback_meter_changed()
            return
        self.frame_layout_geometry = None
        adjustment = self.scroll.get_vadjustment()
        scroll_position = adjustment.get_value()
        self.clear_help()
        self.live_updates.clear()
        self.panel_bindings = {}
        self.observation_date_widgets = None
        self.setting_widgets = []
        self.capture_widgets = []
        self.capture_source_buttons = {}
        self.detail_grids = []
        self.overview_details_pending = False
        self.mixer_strips = ()
        self.master_mixer_scale = None
        self.mixer_instruments = []
        self.meter_widgets = None
        self.capture_history_paths = None
        self.optical_display = self.optical_caption = None
        self.playback_widgets = []
        self.capture_summaries = []
        self.discard_balance()
        self.balance_controls = None
        self.analog_parts = None
        self.channel_plan = None
        self.eq_chart = None
        self.eq_scales = []
        if self.page == "playback":
            self.panels = self.render_playback(snapshot)
        elif self.page == "recording":
            self.panels = self.render_capture(snapshot)
        elif self.page == "mixer":
            self.panels = self.render_mixer(snapshot)
        elif self.page == "sbx":
            self.panels = self.render_sbx(snapshot)
        elif self.page == "equalizer":
            self.panels = self.render_equalizer(snapshot)
        elif self.page == "scout":
            self.panels = self.render_scout(snapshot)
        elif self.page == "encoder":
            self.panels = self.render_encoder(snapshot)
        elif self.page == "diagnostic":
            self.panels = self.render_diagnostic(snapshot)
        elif self.page == "settings":
            self.panels = self.render_settings(snapshot)
        elif self.page == "help":
            self.panels = (self.render_help(),)
        else:
            self.panels = self.render_overview(snapshot)
        self.size_artwork()
        self.place_panels()
        self.sync_controls()
        for update in self.live_updates:
            update(snapshot)
        if not force and scroll_position:
            page = self.page

            def restore_scroll():
                if self.page == page:
                    adjustment.set_value(scroll_position)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(restore_scroll)
        self.playback_meter_changed(initial=True)
        self.meter_changed(initial=True)

    @staticmethod
    def output_reading(snapshot, name):
        card, session = snapshot.card, snapshot.session
        if name and card and session:
            model = card.name.removeprefix("Sound Blaster ")
            if name == session.analog_sink:
                return f"{model} · {tr('Analog')}"
            if name == session.optical_sink:
                return f"{model} · S/PDIF"
        return name

    @staticmethod
    def overview_routes(snapshot):
        session = snapshot.session
        if not session or not snapshot.card:
            return False, False
        if snapshot.card.key == "ae9":
            active = bool(snapshot.ae9_playback_pcm(optical=True))
            analog = bool(snapshot.ae9_playback_pcm())
        elif snapshot.card.key == "zxr":
            active = audio.optical_active(session)
            analog = session.playback_active
        else:
            return False, False
        primary = (session.default_output == "optique" if active == analog else active)
        return primary, bool(active and analog)

    def render_overview(self, snapshot):
        self.overview_details_pending = True
        return (self.bound_panel(self.render_overview_playback, snapshot),
                self.render_connections(snapshot.card),
                self.bound_panel(self.render_overview_capture, snapshot),
                self.bound_panel(self.render_applications, snapshot))

    def render_overview_playback(self, snapshot):
        card, session = snapshot.card, snapshot.session
        optical, both = self.overview_routes(snapshot)
        playback = panel(tr("S/PDIF playback") if optical else "Lecture analogique")
        optical_pcm = optical and ((session.optical_path and session.optical_path.pcm)
                                   or snapshot.ae9_playback_pcm(optical=True))
        output = "S/PDIF · PCM 4" if optical_pcm else (
            "S/PDIF" if optical else selected_output(snapshot))
        read_level = audio.optical_level if optical else audio.playback_level
        levels = box(H, 12, "overview-summary")
        icon = (Gtk.Image.new_from_icon_name("media-optical-symbolic") if optical else
                playback_icon("headphone" if output == "Casque" else "speaker", 28))
        icon.add_css_class("ob-playback-icon")
        levels.append(icon)
        route = self.live_label(lambda snap: display_text(output if optical else selected_output(snap)), "ob-value")
        route.set_hexpand(True)
        levels.append(route)
        levels.append(self.live_label(lambda snap: display_text("Son coupé") if (
            (current := read_level(snap)) and current[1]) else "", "ob-subtle"))
        playback.append(levels)
        def sink_text(snap):
            session = snap.session
            if optical:
                sink = session.optical_sink or tr("Optical output unconfirmed")
                return sink + (tr(" · default") if session.default_output == "optique" else tr(" · non-default"))
            sink = session.analog_sink if session and session.analog_sink else tr("Analog route unconfirmed")
            if session and session.default_output == "optique":
                sink += tr(" · non-default (S/PDIF is the default)")
            return sink

        sink_label = self.live_label(lambda snap: self.output_reading(snap, sink_text(snap)), "ob-subtle")
        def update_sink(snap):
            text = sink_text(snap)
            if sink_label.get_tooltip_text() != text:
                sink_label.set_tooltip_text(text)
        self.live_updates.append(update_sink)
        playback.append(sink_label)
        self.append_playback_meter(playback, optical=optical, paired=both)
        if both:
            self.append_playback_meter(playback, optical=not optical, paired=True)
        playback.append(Gtk.Separator())

        def format_summary(snap):
            if optical:
                path = snap.session.optical_path
                if path and path.pcm_format and snap.session.optical_rate:
                    return f"PCM 4 · {rate_text(snap.session.optical_rate)} · {path.pcm_format}"
                if snap.ae9_playback_pcm(optical=True):
                    pcm, encoding = snap.card.optical_pcm
                    return f"PCM 4 · {rate_text(pcm[0])} · {encoding}"
                return tr("PCM format unconfirmed")
            rate = snap.session.node_rate if snap.session else None
            return playback_format(snap.card) + (f" · PipeWire {rate_text(rate)}" if rate else "")

        if optical:
            playback.append(self.live_stat("Format et fréquence", format_summary))
        else:
            playback.append(self.detail_grid((
                self.live_stat("Configuration", audio_configuration),
                self.live_stat("Traitement", lambda snap: audio.treatment_display(snap.card)), self.live_stat("Format et fréquence", format_summary),
            ), ((510, 3), (290, 2))))

        return playback

    def render_overview_capture(self, snapshot):
        card = snapshot.card
        recording = panel("Enregistrement")
        source, pcm, fmt, level, state = self.capture_display(snapshot)
        heading = box(H, 12, "overview-summary")
        mic = Gtk.Image.new_from_icon_name("audio-input-microphone-symbolic")
        mic.set_pixel_size(28)
        mic.add_css_class("ob-playback-icon")
        mic.add_css_class("overview-mic")
        heading.append(mic)
        summary = (label(display_text(CAPTURE_LABELS[self.capture_key]), "ob-value") if source
                   else self.live_stat(CAPTURE_LABELS[self.capture_key], lambda snap: self.capture_display(snap)[4]))
        if source:
            summary.set_tooltip_text(source.title)
        summary.set_hexpand(True)
        heading.append(summary)
        if source:
            reading = self.live_label(lambda snap: f"{current[0]} %" if (
                (current := audio.capture_level(snap, self.capture_key)) and current[0] is not None)
                else "—", "ob-volume-large")
            heading.append(reading)
        recording.append(heading)
        if source:
            recording.append(self.live_label(lambda snap: self.capture_display(snap)[4], "ob-subtle"))
        recording.append(self.live_label(self.capture_source_note, "ob-subtle"))
        self.append_capture_summary(recording, self.capture_key)
        recording.append(Gtk.Separator())
        rec_facts = column_flow(2)
        def capture_format(snap):
            _, pcm, fmt, _, _ = self.capture_display(snap)
            return f"{pcm_text(pcm)} · {fmt}" if fmt else pcm_text(pcm)

        rec_facts.append(self.live_stat("Format de capture", capture_format))
        bits = card.capture_settings.get("capture_bits") if card and self.capture_key == "mic" else None
        if bits:
            rec_facts.append(self.live_stat(tr("Requested bit depth"), lambda snap:
                str(snap.card.capture_settings["capture_bits"].value or tr("Not observed")).replace("-bit", " bits")))
        recording.append(rec_facts)

        return recording

    def sync_playback_meter(self, snapshot=None):
        snapshot = snapshot or self.snapshot
        session = snapshot.session if snapshot and not snapshot.simulated else None
        measuring_path = self.page == "playback" and self.path_view == "analog" and self.path_flow(snapshot, False)[0]
        target = (session.monitor if session and session.playback_active
                  and (measuring_path or self.page in ("overview", "mixer")) and not self.switching else None)
        if target and snapshot.card and snapshot.card.key == "zxr" and (
                not self.ready_target or snapshot.playback_target() != self.ready_target
                or target.generation != self.ready_target.generation
                or target.serial != self.ready_target.route.serial):
            target = None
        path = audio.optical_target(snapshot)
        monitor = None
        if session and snapshot.card and snapshot.card.key == "ae9":
            target = None
            if not self.switching and shutil.which("pw-record"):
                levels_visible = (self.page in ("overview", "playback", "mixer")
                                  and (self.get_mapped() or self.demonstrated)
                                  and not self.audio_writer.closing.is_set())
                if levels_visible:
                    target = snapshot.ae9_playback_monitor()
                    monitor = snapshot.ae9_playback_monitor(optical=True)
        if (self.page in ("overview", "mixer") and not self.switching and path
                and path == self.ready_optical and path.optical):
            if audio.optical_active(session):
                monitor = audio.PlaybackMonitor(path.pci, path.optical[1], "optical_out", path.profile, path.generation)
            # Pinned analog playback can outlive a default change. Monitoring grants no control.
            route = path.analog_route
            if (session.default_output == "optique" and session.playback_active and route
                    and audio.route_identity(route) and session.analog_node == route.node_id
                    and session.channels == 2 and snapshot.card.pcm_endpoint == "pcm0p"
                    and snapshot.card.pcm and snapshot.card.pcm[1] == 2):
                target = audio.PlaybackMonitor(path.pci, route.serial, route.name, route.profile, path.generation)
        self.playback_meter.follow(target)
        self.optical_meter.follow(monitor)

    def optical_meter_changed(self, *, initial=False):
        if self.connector_model == "ae9" and self.update_connectors:
            self.update_connectors()
        if self.page == "playback":
            self.update_signal_activity(self.deferred_snapshot or self.snapshot)
        meter = self.optical_meter
        if self.optical_display and not self.defer_meter_presentation("optical", initial or meter.levels is None):
            self.optical_display.set_levels(meter.levels, meter.peaks)
            snapshot = self.deferred_snapshot or self.snapshot
            disabled = (snapshot and snapshot.card and snapshot.card.key == "ae9"
                        and ae9_card.active_value(snapshot.card.settings, "optical") is False)
            message = (tr("Optical output disabled") if disabled else meter.message if meter.requested else
                       tr("Measurement unavailable") if snapshot and snapshot.ae9_playback_pcm(optical=True) else
                       tr("No confirmed optical PCM stream"))
            if self.optical_caption and self.optical_caption.get_label() != message:
                self.frame_layout_geometry = None
                self.optical_caption.set_label(message)
            if self.optical_display.get_tooltip_text() != message:
                self.optical_display.set_tooltip_text(message)

    def playback_meter_changed(self, *, initial=False):
        if self.update_connectors:
            self.update_connectors()
        self.update_signal_activity(self.deferred_snapshot or self.snapshot)
        if self.defer_meter_presentation("playback", initial or self.playback_meter.levels is None):
            return
        snapshot = self.deferred_snapshot or self.snapshot
        session = snapshot.session if snapshot else None
        monitor = session.monitor if session and (not snapshot.card or snapshot.card.key != "ae9") else None
        if not session or not (monitor or self.playback_meter.requested):
            status = tr("Output monitor unavailable")
        elif not session.playback_active:
            status = tr("No playback signal observed")
        else:
            status = self.playback_meter.message
        for meter, caption in self.playback_widgets:
            meter.set_levels(self.playback_meter.levels, self.playback_meter.peaks)
            if caption.get_label() != status:
                self.frame_layout_geometry = None
                caption.set_label(status)
                caption.set_tooltip_text(status)

    @staticmethod
    def playback_measure_status():
        status = label("", "ob-subtle")
        status.set_wrap(False)
        status.set_ellipsize(Pango.EllipsizeMode.END)
        return status

    @staticmethod
    def playback_channel_names(snapshot, optical=False, *, vertical=False):
        stereo = (_p("left channel", "L"), _p("right channel", "R"))
        if optical or not snapshot.card or snapshot.card.key != "ae9" or not snapshot.session:
            return stereo
        monitor = snapshot.ae9_playback_pcm()
        layout = (monitor.channels if monitor else
                  ae9_card.SURROUND_CHANNELS if snapshot.session.channels == 6 else ae9_card.STEREO_CHANNELS)
        if layout == ae9_card.SURROUND_CHANNELS:
            if vertical:
                return layout
            return tuple(display_text(SPEAKER_NAMES[channel]) for channel in layout)
        return stereo

    def reserve_overview_meter(self, meter):
        stacked = (self.page == "overview" and self.layout and self.layout.columns == 1
                   and self.snapshot.card and self.snapshot.card.key == "ae9"
                   and any(display is meter for display, _ in self.playback_widgets))
        margin = 0
        if stacked and 0 < len(meter.rails) < 6:
            # One column puts the connector panel below the analog meter.
            # Reserve the channel rows so a profile switch does not move it.
            row = max(widget.measure(V, -1)[1] for widget in
                      (meter.get_child_at(0, 0), meter.rails[0], meter.readouts[0]))
            margin = (6 - len(meter.rails)) * (row + meter.get_row_spacing())
        if meter.get_margin_bottom() != margin:
            meter.set_margin_bottom(margin)

    def update_meter_channels(self, meter, names):
        if tuple(names) != meter.names:
            meter.set_channel_names(names)
            if not meter.vertical:
                meter.size_rails(self.get_width())
                self.reserve_overview_meter(meter)
            self.frame_layout_geometry = None
            self.request_layout_frame()

    def append_playback_meter(self, parent, *, optical=False, paired=False):
        console = box(V, 8, "capture-console", "overview-meter")
        title = tr("S/PDIF level") if optical else tr("Analog level") if paired else tr("Output level")
        if paired:
            route = "optique" if optical else "analogique"
            title += tr(" · default") if self.snapshot.session.default_output == route else tr(" · non-default")
        console.append(label(title, "ob-value"))
        display = MeterDisplay(self.playback_channel_names(self.snapshot, optical), DRAWING_AVAILABLE)
        console.append(display)
        if not optical:
            self.live_updates.append(lambda snap:
                self.update_meter_channels(display, self.playback_channel_names(snap)))
        status = self.playback_measure_status()
        console.append(status)
        console.set_tooltip_text(tr("Signal measured in PipeWire, before the converter."))
        parent.append(console)
        if optical:
            self.optical_display, self.optical_caption = display, status
            self.optical_meter_changed(initial=True)
        else:
            self.playback_widgets.append((display, status))
            display.size_rails(self.get_width())
            self.reserve_overview_meter(display)

    @staticmethod
    def capture_names(snapshot, key, *, vertical=False):
        source = snapshot.capture_source(key)
        if snapshot.card and snapshot.card.key == "ae9" and source:
            names = source.target.channels
            if len(names) == 6:
                return names if vertical else tuple(display_text(SPEAKER_NAMES[name]) for name in names)
            if len(names) == 2:
                return (_p("left channel", "L"), _p("right channel", "R"))
        return ("Max",) if key == "mic" else (_p("left channel", "L"), _p("right channel", "R"))

    def append_capture_summary(self, parent, key):
        console = box(V, 8, "capture-console", "overview-meter")
        console.append(label(tr("Peak channel level"), "ob-value"))
        names = self.capture_names(self.snapshot, key) if self.snapshot.card and self.snapshot.card.key == "ae9" else ("Max",)
        meter = MeterDisplay(names, DRAWING_AVAILABLE)
        console.append(meter)
        if self.snapshot.card and self.snapshot.card.key == "ae9":
            self.live_updates.append(lambda snap: self.update_meter_channels(meter, self.capture_names(snap, key)))
        status = label("", "ob-subtle")
        console.append(status)
        parent.append(console)
        self.capture_summaries.append((key, meter, status))

    def connector_states(self, model):
        if model == "ae9":
            return self.ae9_connector_states()
        card, session = self.snapshot.card, self.snapshot.session
        route = session.playback_route if session else None
        hardware_output = audio.RCA_DIRECT if audio.rca_direct(self.snapshot) else (
            card.requested_output if model == "zxr" else card.output)
        output = (hardware_output if route and route.profile_confirmed and route.output == hardware_output
                  and not self.switching else None)
        monitor = self.playback_meter
        levels = (monitor.levels if output and session.monitor and monitor.target == session.monitor
                  and session.playback_active else None)
        target = self.snapshot.capture_target("mic")
        input_levels = self.meter.levels if target and self.meter.target == target else None

        def signal(measurements):
            return any(math.isfinite(value) for value in measurements) if measurements else None

        def presence(settings, key):
            value = settings.get(key)
            return value.value if value and type(value.value) is bool else None

        def source(key):
            return self.capture_key == key if self.snapshot.capture_source(key) else None

        def capture_used(key):
            observed = self.snapshot.capture_source(key)
            if observed and session:
                node = observed.target.node_id
                if key == "line" and node in session.capture_client_nodes:
                    return True if node in session.capture_stereo_nodes else None
                return node in session.capture_client_nodes

        def playback_used(selected, *, stereo=False):
            if selected is False:
                return False
            if selected is None or session is None:
                return None
            if not session.playback_active:
                return False
            if stereo and not session.zxr_linked_streams:
                return None
            if model == "ae7" and session.channels != 2:
                return None
            return True

        front = output in ("Enceintes", audio.RCA_DIRECT) if output else None
        phones = output == "Casque" if output else None
        speaker_mode = card.settings.get("speakers")
        multichannel = bool(card.pcm and card.pcm[1] == 6 and session and session.channels == 6)
        layout = None
        if front:
            if audio.requested_processing(card) == "Direct" or card.processing == "Direct":
                layout = "2.0"
            elif speaker_mode:
                layout = speaker_mode.value
        rear = None if front is None or (front and not layout) else (
            multichannel if layout in ("4.0", "4.1", "5.1") else False)
        center = None if front is None or (front and not layout) else (
            layout == "2.1" or (multichannel and layout in ("4.1", "5.1")))
        optical = optical_used = None
        if session and session.optical_node is not None:
            mirror = card.settings.get("mirror")
            optical_used = any(app.running is True and session.optical_node in app.sink_nodes
                               for app in session.applications)
            if any(session.optical_node in stream.sink_nodes for stream in session.applications):
                optical = True
            elif mirror:
                optical = bool(mirror.value and output)
                if optical:
                    optical_used = None
        jack = presence(card.settings, "jack_headphones")
        acm = zxr_acm_jack_presence(card) if model == "zxr" else None
        return {
            # Sélection, signal du flux, branchement, utilisation par un client.
            "mic": (source("mic"), signal(input_levels), presence(card.capture_settings, "mic_jack"),
                    capture_used("mic")),
            "phones": (phones, signal(levels) if phones else None, jack if model == "ae7" else None,
                       playback_used(phones) if model == "ae7" else False if phones is False else None),
            "acm": (None, None, acm, None),
            "front": (front, signal(levels) if front else None, presence(card.settings, "jack_front"),
                      playback_used(front)),
            "front_l": (front, signal(levels[:1]) if front and levels else None, None,
                        playback_used(front, stereo=True)),
            "front_r": (front, signal(levels[1:2]) if front and levels else None, None,
                        playback_used(front, stereo=True)),
            "rear": (rear, None, presence(card.settings, "jack_rear"), False if rear is False else None),
            "center": (center, None, None, False if center is False else None),
            "line_l": (source("line"), None, None, capture_used("line")),
            "line_r": (source("line"), None, None, capture_used("line")),
            "optical_in": (source("optical"), None, None, capture_used("optical")),
            "optical_out": (optical, None, None, optical_used),
        }

    def ae9_connector_states(self, snapshot=None):
        snapshot = snapshot or self.snapshot
        card, session = snapshot.card, snapshot.session
        unknown = (None, None, None, None)
        analog = snapshot.ae9_playback_pcm()
        optical = snapshot.ae9_playback_pcm(optical=True)
        route = session.ae9_analog_route if session else None
        applied = selected_output(snapshot)
        mapped = None
        if route and applied in ae9_card.PORTS.values():
            positions = session.ae9_analog_channels
            if positions == ():
                mapped = ()
            elif (positions and set(positions).issubset(
                    ae9_card.SURROUND_CHANNELS if route.profile_name in ae9_card.ACP_SURROUND else
                    ae9_card.STEREO_CHANNELS if route.profile_name in ae9_card.ACP_STEREO else ())
                  and session.channels == (6 if route.profile_name in ae9_card.ACP_SURROUND else 2)
                  and card.pcm_endpoint == "pcm0p" and "pcm0p" in card.ae9_running_pcms
                  and card.pcm == (session.node_rate, session.channels) and session.node_rate
                  and card.pcm_format and session.node_format
                  and card.pcm_format.replace("_", "") == session.node_format.replace("_", "")):
                mapped = positions
        elif snapshot.simulated and analog:
            mapped = ae9_card.STEREO_CHANNELS
        requested = card.requested_output
        front = requested == "Enceintes" if requested in ("Enceintes", "Casque") else None
        virtual = ae9_card.active_value(card.settings, "line_virtual")
        direct = ae9_card.active_value(card.settings, "direct")
        rca = (True if applied == "Enceintes" else
               True if applied == "Casque" and virtual is True and direct is False else
               False if applied == "Casque" and (virtual is False or direct is True) else None)
        if route:
            front = rca if applied in ae9_card.PORTS.values() else None
        configuration = ae9_card.active_value(card.settings, "speakers")
        layout = (ae9_card.SURROUND_CHANNELS if direct is True and route
                  and route.profile_name in ae9_card.ACP_SURROUND else SPEAKER_LAYOUTS.get(configuration, ()))
        phones = ae9_card.jack_presence(card.settings.get("acm_headphones"))
        microphone = ae9_card.jack_presence(card.capture_settings.get("mic_jack"))

        def used(positions):
            return bool(set(positions).intersection(mapped)) if mapped is not None else None

        def speaker_use(positions):
            if rca is False:
                return False
            if rca is True:
                return used(positions)

        def surround_use(positions):
            if applied == "Casque":
                return False
            if applied == "Enceintes" and layout:
                return speaker_use(tuple(position for position in positions if position in layout))

        def measurements(meter, target):
            return meter.levels if target and meter.target == target else None

        def signal(levels):
            return any(math.isfinite(value) for value in levels) if levels else None

        def capture(key, channel=None):
            target = snapshot.capture_meter_target(key)
            levels = measurements(self.meter, target)
            connected = (snapshot.ae9_passive_capture_pcm(key) or
                         target and self.meter.target == target and self.meter.capture_verified)
            if channel is not None and levels is not None:
                levels = levels[channel:channel + 1]
            selected = self.capture_key == key if snapshot.capture_source(key) else None
            return selected, signal(levels), None, True if connected else None

        levels = measurements(self.playback_meter, analog)

        def channel_signal(positions):
            if levels and analog:
                return signal(tuple(value for channel, value in zip(analog.channels, levels)
                                    if channel in positions))

        optical_selected = session.default_output == "optique" if session and session.default_output else None
        optical_used = True if optical else None
        if ae9_card.active_value(card.settings, "optical") is False:
            optical_used = False
        if (session and session.optical_node is not None and not session.optical_running
                and ae9_card.active_value(card.settings, "mirror") is False):
            optical_used = False
        mic_capture = capture("mic")
        hp_path = (True if applied == "Casque" and rca is False else False if rca is True else None)
        acm_playback = used(ae9_card.STEREO_CHANNELS) if hp_path is True else hp_path
        hp_used = acm_playback if route and (phones or acm_playback is False) else None
        hp_signal = signal(levels) if hp_used is True else None
        mic_source = snapshot.capture_source("mic")
        mic_used = (True if mic_capture[3] else False if mic_source and mic_source.state in ("idle", "suspended")
                    else None) if microphone else None
        return {
            # Selection/readback, meter reading, physical presence, stream usage.
            "front_l": (front, channel_signal(("FL",)) if speaker_use(("FL",)) else None,
                        None, speaker_use(("FL",))),
            "front_r": (front, channel_signal(("FR",)) if speaker_use(("FR",)) else None,
                        None, speaker_use(("FR",))),
            "rear": (None, channel_signal(("RL", "RR")) if surround_use(("RL", "RR")) else None,
                     None, surround_use(("RL", "RR"))),
            "center": (None, channel_signal(("FC", "LFE")) if surround_use(("FC", "LFE")) else None,
                       None, surround_use(("FC", "LFE"))),
            "optical_out": (optical_selected, signal(measurements(self.optical_meter, optical)),
                            None, optical_used),
            "optical_in": capture("optical"),
            "line_l": capture("line", 0),
            "line_r": capture("line", 1),
            "acm_link": unknown,
            "acm_combo": unknown,
            "acm_mic": (mic_capture[0] if microphone and mic_used else None,
                        None, microphone, mic_used),
            "acm_hp35": (hp_path if route and (phones or hp_path is False) else None, hp_signal, phones, hp_used),
            "acm_hp63": unknown,
            "analog_pcm": (None, None, None, bool(mapped) if mapped is not None else True if analog else None),
            "acm_playback": (None, None, None, acm_playback),
            "acm_capture": mic_capture,
        }

    def render_connections(self, card):
        model = card.key if card else None
        if self.connector_panel is not None and self.connector_model == model:
            return self.connector_panel
        connections = self.connector_panel = panel("Connectique")
        self.connector_model = model
        self.connector_art = self.update_connectors = None
        self.acm_connector_controls.clear()
        self.acm_panel = None
        if not model:
            connections.append(label(tr("Waiting for a compatible card"), "ob-subtle"))
            return connections
        if model not in CONNECTOR_MAPS:
            self.connector_art = artwork(f"conn-{model}.webp", 1000, 550)
            connections.append(self.connector_art)
            connections.append(label(tr("Jack connection and usage unverified"), "ob-subtle"))
            return connections

        figures = self.connector_art = Gtk.Grid(column_homogeneous=True, column_spacing=12)
        if model == "ae9":
            figures.set_column_homogeneous(False)
            figures.set_row_spacing(6)
        figures.set_vexpand(False)
        figures.set_valign(Gtk.Align.START)
        figures.set_hexpand(True)
        # Centre the fixed illustration area, including its jack labels,
        # independently of the height changes in the neighbouring meter.
        limit = 590 if model == "ae9" else 420
        connections.append(capped_width(figures, limit, center=True))
        state = {}
        diagrams = []
        filename = {"zxr": ZXR_CONNECTOR_ART, "ae9": AE9_CONNECTOR_ART, "ae7": AE7_CONNECTOR_ART}[model]
        for column, (title, crop, ports) in enumerate(CONNECTOR_MAPS[model]):
            figure = Gtk.Box(orientation=V, spacing=5, focusable=True, accessible_role=Gtk.AccessibleRole.GROUP)
            figure.add_css_class("connector-figure")
            figure.help_topic = "connectivity"
            title = display_text(title)
            figure.update_property([Gtk.AccessibleProperty.LABEL], [title])
            caption = label(title, "ob-value")
            caption.set_xalign(.5)
            figure.append(caption)
            x, y, width, height = crop
            acm_view = model == "ae9" and column == 1
            if acm_view:
                image = ae9_acm_artwork(filename, crop)
            else:
                image = artwork(filename, width, height, (x, y, x + width, y + height))
                if model == "ae9":
                    image.set_size_request(218, 180)
            image.set_vexpand(True)
            figure.append(image)
            overlay = None
            if DRAWING_AVAILABLE:
                overlay = Gtk.DrawingArea(can_target=False)
                overlay.set_draw_func(lambda _area, cr, w, h, crop=crop, ports=ports, acm_view=acm_view:
                                      self.draw_connector_jacks(cr, w, h, crop, ports, state, acm=acm_view))
                image.add_overlay(overlay)
            if model == "ae9":
                figure.set_hexpand(column == 1)
            figures.attach(figure, column, 0, 1, 1)
            diagrams.append((figure, overlay, ports))
        def update():
            snapshot = (self.deferred_snapshot or self.snapshot) if model == "ae9" else self.snapshot
            if self.page != "overview" or not snapshot.card or snapshot.card.key != model:
                return
            now = self.ae9_connector_states(snapshot) if model == "ae9" else self.connector_states(model)
            if now == state:
                return
            for figure, overlay, ports in diagrams:
                if all(state.get(key) == now[key] for key, *_ in ports):
                    continue
                readings = []
                for key, name, *_ in ports:
                    selected, measured, plugged, used = now[key]
                    route = tr("Displayed source") if key in CONNECTOR_INPUTS else tr("Selected route")
                    unselected = tr("Not selected")
                    if (model == "ae9" and key in ("front_l", "front_r")
                            and (not snapshot.session or not snapshot.session.ae9_analog_route)):
                        route = tr("Speakers requested")
                        unselected = tr("Headphones requested")
                    elif model == "ae9" and key == "optical_out":
                        route = tr("Default output")
                    selection = route if selected else tr("Unknown selection") if selected is None else unselected
                    signal = tr("Signal observed") if measured else tr("Unknown signal") if measured is None else tr("Silence measured")
                    jack = display_text(JACK_PRESENCE_TEXT[plugged])
                    usage = (tr("Stream mapped to this port") if model == "ae9" and used else
                             tr("Used by a stream") if used else tr("Unknown usage") if used is None else tr("Unused"))
                    if (model == "ae9" and key == "optical_out" and used is None
                            and ae9_card.active_value(snapshot.card.settings, "mirror") is True):
                        usage = tr("Mirroring requested · signal not measured")
                    readings.append(f"{display_text(name)} · {selection} · {signal} · {jack} · {usage}")
                description = "\n".join(readings)
                figure.set_tooltip_text(description)
                figure.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])
                # Cairo only paints jack presence and use. Signal changes still
                # update the accessible description and the independent meter.
                if overlay is not None and any(key not in state or state[key][2:] != now[key][2:]
                                               for key, *_ in ports):
                    overlay.queue_draw()
            state.update(now)

        self.update_connectors = update
        if model == "ae9":
            self.acm_panel = self.render_acm_controls()
        return connections

    def render_acm_controls(self):
        controls = panel(tr("ACM settings"))
        for key, title in (("acm_display", tr("ACM display")),
                           ("acm_auto", tr("ACM automatic switching")),
                           ("line_virtual", tr("Headphone virtualization on RCA"))):
            face = box(H, 8)
            caption = label(title)
            caption.set_hexpand(True)
            face.append(caption)
            track = box(H, 0, "capture-switch")
            track.set_valign(Gtk.Align.CENTER)
            track.set_hexpand(False)
            thumb = box(H, 0, "capture-switch-thumb")
            thumb.set_valign(Gtk.Align.CENTER)
            thumb.set_hexpand(True)
            track.append(thumb)
            face.append(track)
            button = Gtk.Button(child=face)
            button.add_css_class("capture-effect")
            button.set_name(f"audio-control-connector-{key}")
            button.update_property([Gtk.AccessibleProperty.LABEL], [title])
            button.acm_value = None

            def changed(widget, key=key):
                if self.page != "overview" or not widget.get_sensitive():
                    return
                value = ae9_card.active_value(self.snapshot.card.settings, key)
                if type(value) is bool:
                    self.request_setting(key, not value)

            button.connect("clicked", changed)
            self.acm_connector_controls[key] = (button, track)
            controls.append(button)
        return controls

    def sync_acm_connector_controls(self):
        snapshot = self.snapshot
        if not snapshot or not snapshot.card or snapshot.card.key != "ae9":
            return
        for key, (button, track) in self.acm_connector_controls.items():
            value = ae9_card.active_value(snapshot.card.settings, key)
            active = value is True
            if track.has_css_class("on") != active:
                (track.add_css_class if active else track.remove_css_class)("on")
            thumb = track.get_first_child()
            if thumb.get_visible() != (type(value) is bool):
                thumb.set_visible(type(value) is bool)
            alignment = Gtk.Align.END if active else Gtk.Align.START
            if thumb.get_halign() != alignment:
                thumb.set_halign(alignment)
            if button.acm_value != value:
                button.acm_value = value
                button.update_state([Gtk.AccessibleState.PRESSED], [
                    int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE)])
            enabled = bool(self.ready_target and not self.command_busy()
                           and audio.choices_for(snapshot, key))
            if button.get_sensitive() != enabled:
                button.set_sensitive(enabled)

    def draw_connector_marker(self, cr, x, y, value, color):
        cr.new_path()
        cr.set_line_width(1)
        cr.set_source_rgb(*color if value is not None else self.colors["muted"])
        if value is None:
            cr.move_to(x - 2, y)
            cr.line_to(x + 2, y)
            cr.stroke()
        else:
            radius = 4 if value and color == self.colors["activity"] and self.connector_model == "ae9" else 3
            cr.arc(x, y, radius, 0, math.tau)
            (cr.fill if value else cr.stroke)()

    def draw_connector_jacks(self, cr, width, height, crop, ports, states, *, acm=False):
        cr.select_font_face("Noto Sans")
        cr.set_font_size(11)
        if acm:
            self.draw_ae9_acm_jacks(cr, width, height, crop, ports, states)
            return
        x, y, art_width, art_height = crop
        scale = min(width / art_width, height / art_height)
        if not scale:
            return
        left, top = (width - art_width * scale) / 2, (height - art_height * scale) / 2

        for key, title, px, py, rim in ports:
            cx, cy = left + (px - x) * scale, top + (py - y) * scale
            rim *= scale
            _, _, plugged, used = states.get(key, (None, None, None, None))
            if title.startswith("TOSLINK "):
                title = title.replace("TOSLINK ", "Opt. ", 1)
            title = display_text(title)
            label_width = 13 + cr.text_extents(title).width
            offset = rim + 11
            right = cx + offset + label_width + 1 <= width
            end = cx + offset if right else cx - offset
            start = end if right else end - label_width
            if start >= 1:
                cr.new_path()
                cr.set_source_rgb(*self.colors["muted"])
                cr.move_to(cx + rim if right else cx - rim, cy)
                cr.line_to(end, cy)
                cr.set_line_width(1)
                cr.stroke()
                cr.set_source_rgb(*self.colors["text"])
                cr.move_to(start + 13, cy + 4)
                cr.show_text(title)
                self.draw_connector_marker(cr, start + 5, cy, used, self.colors["activity"])
            self.draw_connector_marker(cr, cx - rim - 4 if right else cx + rim + 4, cy,
                                       plugged, self.colors["accent"])

    def draw_ae9_acm_jacks(self, cr, width, height, crop, ports, states):
        x, y, art_width, art_height = crop
        bounds = ae9_acm_bounds(width, height, art_width, art_height)
        for (start, end), (left, top, w, h) in zip(
                ((0, AE9_ACM_FRONT_HEIGHT), (AE9_ACM_FRONT_HEIGHT, art_height)), bounds):
            if not w or not h:
                continue
            split_ports = tuple(port for port in ports if start <= port[3] - y < end)
            sx, sy = w / art_width, h / (end - start)
            centers = tuple(left + (port[2] - x) * sx for port in split_ports)
            labels = ae9_acm_labels(cr, width, centers, (display_text(p[1]) for p in split_ports))
            bottom = top + h
            for (key, _, _, py, rim), cx, (label_x, size, lines) in zip(split_ports, centers, labels):
                marker_y = top + (py - y - start + rim) * sy + 5
                label_center = label_x + size / 2
                _, _, plugged, used = states.get(key, (None, None, None, None))
                cr.new_path()
                cr.set_line_width(1)
                cr.set_source_rgb(*self.colors["muted"])
                cr.move_to(cx, marker_y + 4)
                cr.line_to(cx, bottom + 3)
                cr.line_to(label_center, bottom + 15)
                cr.stroke()
                cr.set_source_rgb(*self.colors["panel"])
                cr.arc(cx, marker_y, 4.5, 0, math.tau)
                cr.fill()
                self.draw_connector_marker(cr, cx, marker_y, plugged, self.colors["accent"])
                self.draw_connector_marker(cr, label_x + 5, bottom + 22, used, self.colors["activity"])
                cr.set_source_rgb(*self.colors["text"])
                for index, line in enumerate(lines):
                    cr.move_to(label_x + 12, bottom + 26 + 13 * index)
                    cr.show_text(line)

    def output_hint(self, button, port, choices):
        if self.optical_default():
            hint = (tr("Select Mint’s RCA Direct stereo profile · PCM 1.") if port == audio.RCA_DIRECT and port in choices else
                    tr("Return to analog, then select {port}.").format(port=display_text(port)) if port in choices else
                    tr("Return unavailable: PCM 0 target or port unconfirmed. See Playback."))
            button.set_tooltip_text(hint)
        elif self.snapshot.card and self.snapshot.card.key == "ae9":
            button.set_tooltip_text(tr("Port available in the active ACP profile") if port in choices else
                                    tr("Port unavailable in the active ACP profile"))
        elif button.get_tooltip_text():
            button.set_tooltip_text(None)

    def request_output(self, _button, port):
        card = self.snapshot.card
        if port == audio.RCA_DIRECT:
            self.confirm_mint_output("output", port)
        elif self.optical_default():
            if port in audio.optical_return_ports(self.snapshot):
                self.confirm_default(_button, port)
        elif audio.rca_direct(self.snapshot):
            self.confirm_mint_output("output", port)
        elif port != (card.requested_output if card and card.key == "zxr" else selected_output(self.snapshot)):
            self.request_setting("output", port)

    def confirm_default(self, button, port=None):
        path = self.ready_optical
        destination = audio.optical_destination(self.snapshot)
        if not path or not destination or path != audio.optical_target(self.snapshot) or self.command_busy():
            return
        context = audio.optical_context(self.snapshot)
        name = "S/PDIF" if destination == "optique" else tr("analog")
        if port:
            name += f" · {display_text(port)}"
        detail = "" if path.optical else (tr("The combined profile preserves inputs but may interrupt playback and capture. "))

        def closed(dialog, result):
            try:
                if dialog.choose_finish(result) != 1:
                    return
            except GLib.Error:
                return
            if (self.command_busy() or self.ready_optical != path
                    or audio.optical_context(self.deferred_snapshot or self.snapshot) != context):
                self.write_message = tr("Switch canceled: the output or session changed.")
                self.sync_controls()
                return
            self.discard_volume()
            self.queue_request(path, destination=destination, context=context, port=port)

        Gtk.AlertDialog(message=tr("Set {output} as the default output?").format(output=name),
                        detail=detail + tr("Volume may differ. Pinned streams keep their destination."),
                        buttons=[tr("Cancel"), _p("confirm selection", "Select")], cancel_button=0, default_button=0).choose(self, None, closed)

    def confirm_mint_output(self, key, value):
        optical = self.optical_default() and key == "output" and value == audio.RCA_DIRECT
        target = self.ready_optical if optical else self.ready_target
        if not target or self.command_busy():
            return
        if (target != audio.optical_rca_target(self.snapshot) if optical
                else value not in (audio.processing_choices(self.snapshot) if key == "processing"
                                   else audio.choices_for(self.snapshot, key))):
            return
        self.discard_volume()
        self.discard_balance()
        ae9 = not optical and target.model == "ae9"
        read_context = audio.ae9_switch_basis if ae9 else audio.optical_context if optical else audio.mint_context
        if ae9 and key == "processing":
            read_context = lambda snap: audio.ae9_processing_basis(snap, value)
        context = read_context(self.snapshot)
        if ae9 and key == "processing":
            destination = value
        else:
            destination = "RCA Direct · PCM 1" if value == audio.RCA_DIRECT else f"{display_text(value)} · PCM 0"
        if ae9 and key == "stream_layout":
            destination = (tr("Stereo (2.0)") if value == 2 else "5.1") + " · PCM 0"
        route = target.analog_route if optical else target.route
        stops_optical = (value == audio.RCA_DIRECT and "+output:optical_out" in route.profile_name
                         and "+output:optical_out" not in (route.alternate_profile_name or ""))
        if key == "processed_mode":
            destination = tr("Speakers · PCM 0, then {mode}").format(mode=value)

        def closed(dialog, result):
            try:
                accepted = dialog.choose_finish(result) == 1
            except GLib.Error:
                return
            if not accepted:
                return
            if (self.command_busy() or (self.ready_optical if optical else self.ready_target) != target
                    or read_context(self.deferred_snapshot or self.snapshot) != context):
                self.write_message = tr("Switch canceled: the output or session has changed.")
                self.sync_controls()
                return
            self.discard_volume()
            if ae9 and key == "processing":
                self.queue_request(target, processing=destination, mint_expected=context)
            else:
                self.queue_request(target, setting=key, value=value, mint_expected=context)

        title = (f"{display_text('Traitement')} · {destination} ?" if ae9 and key == "processing" else
                 tr("Switch the Mint profile to {destination}?").format(destination=destination))
        Gtk.AlertDialog(message=title,
                        detail=(tr("This RCA Direct profile removes the S/PDIF output. ") if stops_optical else "")
                        + tr("Playback and capture may be interrupted. The new output may have a different volume. Open Blaster will leave pinned streams in place."),
                        buttons=[tr("Cancel"), destination if ae9 and key == "processing" else tr("Switch profile")], cancel_button=0, default_button=0
                        ).choose(self, None, closed)

    def request_setting(self, key, value):
        target = self.ready_target
        if target and value in audio.choices_for(self.snapshot, key):
            if target.model == "ae9" and key == "line_virtual" and value:
                self.confirm_ae9_action(target, tr("Lower the headphone volume first. The headphone mix will play through the RCA speakers at headphone volume and mute the headphone jack."), setting=key, value=value)
                return
            if target.model == "ae9" and key == "stream_layout":
                self.confirm_mint_output(key, value)
                return
            if type(value) is not int:
                self.discard_volume()
            self.queue_request(target, setting=key, value=value)
        else:
            LOG.debug("Réglage %s indisponible · cible confirmée=%s.", key, target is not None)

    def audio_select(self, title, current, values, permitted, show, choose, read=None, *,
                     readback_only=(), immediate=False, reapply=False):
        button = Gtk.MenuButton()
        button.add_css_class("playback-select")
        face = select_face(show(current))
        button.set_child(face)
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        popover = Gtk.Popover(has_arrow=False, position=Gtk.PositionType.BOTTOM)
        popover.add_css_class("audio-options")
        options = box(V, 2)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                     max_content_height=260, propagate_natural_height=True)
        buttons = {}
        last_state = None
        button_ref = button.weak_ref()

        def submit(value):
            menu = button_ref()
            if menu is not None and menu.is_ancestor(self.grid):
                choose(value)
            return GLib.SOURCE_REMOVE

        def picked(option, value):
            menu = option.get_ancestor(Gtk.Popover)
            if menu is not None:
                menu.popdown()
                if reapply or value != current:
                    if immediate:
                        submit(value)
                    else:
                        GLib.idle_add(submit, value)

        for value in dict.fromkeys(values if current is None else (*values, current)):
            if value in readback_only:
                continue
            text = label(show(value))
            text.set_wrap(False)
            text.set_ellipsize(Pango.EllipsizeMode.END)
            option = Gtk.Button(child=text, sensitive=value in permitted)
            option.set_tooltip_text(show(value))
            option.add_css_class("audio-option")
            buttons[value] = option
            option.connect("clicked", picked, value)
            options.append(option)

        def update(value, allowed, paused=False):
            nonlocal current, last_state
            state = (value, allowed, paused)
            if state == last_state:
                return
            current = value
            last_state = state
            face.get_first_child().set_label(show(value))
            if paused:
                button.set_tooltip_text(tr("Saved setting: {value}").format(value=show(value)))
            elif getattr(button, "help_topic", None):
                button.set_tooltip_text(button.help_tooltip)
            for item, option in buttons.items():
                (option.add_css_class if item == value else option.remove_css_class)("selected")
                option.update_state([Gtk.AccessibleState.PRESSED], [
                    int(Gtk.AccessibleTristate.TRUE if item == value else Gtk.AccessibleTristate.FALSE),
                ])
                option.set_sensitive(item in allowed)

        if read:
            self.live_updates.append(lambda snap: update(*read(snap)))
        update(*(read(self.snapshot) if read else (current, permitted)))

        owner = button.weak_ref()

        def open_menu(_popover):
            menu = owner()
            if menu is None:
                return
            width = max(215, menu.get_width() - 12)
            if scroller.get_size_request()[0] != width:
                scroller.set_size_request(width, -1)
            selected = buttons.get(current)
            if selected and selected.is_sensitive():
                selected.grab_focus()

        popover.connect("show", open_menu)
        scroller.set_child(options)
        popover.set_child(scroller)
        button.set_popover(popover)
        return button

    def setting_control(self, parent, snapshot, key, title, labels=None, note=None, analog=False):
        card = snapshot.card
        setting = card.settings.get(key) if card else None
        parent.append(label(title, "ob-value" if analog else "ob-subtle"))
        if setting is None:
            parent.append(label(tr("Unavailable in this configuration"), "ob-subtle"))
            return
        names = labels or {}
        manual_eq = card.key == "zxr" and key == "eq_preset"

        def show(value):
            if value is None:
                return tr("Value unavailable")
            if manual_eq and value == "Custom":
                return tr("Manual setting")
            return names.get(value, tr(str(value)))
        choices = audio.choices_for(snapshot, key)
        values = (audio.headphone_profiles(setting.choices) if key == "headphone_profile" and card.key != "ae9"
                  else setting.choices)
        read = lambda snap: (snap.card.settings[key].value, audio.choices_for(snap, key))
        button = self.audio_select(title, setting.value, values, choices, show,
                                   lambda value: self.request_setting(key, value), read,
                                   readback_only=("Custom",) if manual_eq else (),
                                   reapply=card.key == "ae9" and key == "eq_preset")
        button.set_name(f"audio-control-{key}")
        topic = {"filter": "pcm", "speakers": "speakers", "eq_preset": "eq",
                 "sbx_smart_mode": "sbx", "optical": "optical", "mirror": "optical"}.get(key)
        if topic:
            help_text.attach_help(button, topic)
        parent.append(button)
        self.setting_widgets.append((button, key))
        if analog and note:
            parent.append(label(note, "ob-subtle"))

    def render_headphone_gain(self, parent, snapshot):
        title = tr("Headphone gain · ALSA")
        parent.append(label(title, "ob-value"))
        setting = snapshot.card.settings.get("gain")
        if setting is None:
            parent.append(label(tr("Headphone gain unavailable"), "ob-subtle"))
            return
        names = {"Low": "Low (IEM) · 16–31 Ω", "Normal": "Normal · 32–149 Ω",
                 "High": "High · 150–600 Ω"}
        choices = audio.choices_for(snapshot, "gain")
        select = self.audio_select(title, setting.value, setting.choices, choices,
                                   lambda value: names.get(value, value),
                                   lambda value: self.request_setting("gain", value),
                                   lambda snap: (snap.card.settings["gain"].value, audio.choices_for(snap, "gain")))
        select.set_name("audio-control-gain")
        self.setting_widgets.append((select, "gain"))
        parent.append(select)
        parent.append(label(
            tr("Low, Normal and High are hardware Headphone Gain settings exposed by ALSA. Choose the setting that matches your headphones."),
            "ob-subtle",
        ))

    def available_channels(self):
        snapshot = self.snapshot
        if not self.channel_plan or self.command_busy() or self.test_cancel:
            return ()
        if snapshot is None or snapshot.card is None:
            return ()
        if snapshot.simulated:
            limit = ("FL", "FR") if snapshot.card.key == "ae7" else self.channel_plan.names
            return tuple(channel for channel in self.channel_plan.names
                         if channel in limit and snapshot.card.key != "zxr")
        if self.ready_target and audio.can_test_channels(snapshot):
            return tuple(c for c in audio.testable_channels(snapshot) if c in self.channel_plan.names)
        return ()

    def sync_channel_plan(self):
        plan = self.channel_plan
        snapshot = self.snapshot
        if not plan or snapshot is None:
            return
        selected = self.channel_selection
        title = plan.names[selected]
        simulated = snapshot.simulated
        available = self.available_channels()
        if self.test_active:
            status = f"{tr("Simulated test") if simulated else tr("Test running")} · {title}"
        else:
            status = self.test_notice or (tr("Select a channel to test it.") if selected in available
                                          else tr("Test unavailable for the selected channel."))
        plan.sync(selected, self.test_active, available, bool(self.test_cancel or self.test_timer), status)

    def choose_channel(self, _button, channel):
        self.channel_selection = channel
        self.test_notice = None
        if channel in self.available_channels():
            self.run_channel_test((channel,))
        self.sync_channel_plan()

    def start_channel_test(self, _button):
        self.run_channel_test(self.available_channels())

    def run_channel_test(self, channels):
        snapshot = self.snapshot
        if not channels or snapshot is None:
            return
        self.test_notice = None
        if snapshot.simulated:
            remaining = iter(channels)

            def step():
                self.test_timer = 0
                self.test_active = next(remaining, None)
                if self.test_active:
                    self.channel_selection = self.test_active
                    self.test_timer = GLib.timeout_add(1100, step)
                else:
                    self.test_notice = tr("Simulated test complete.")
                self.sync_channel_plan()
                return GLib.SOURCE_REMOVE

            step()
        elif self.ready_target:
            self.discard_volume()
            detail = tr("Check the connections and lower the volume before testing {channels}.")
            self.confirm_ae9_action(self.ready_target, detail.format(channels=", ".join(channels)), channels=channels)

    def show_active_channel(self, token, channel):
        if token is self.test_cancel and not token.is_set() and self.channel_plan:
            self.channel_selection = self.test_active = channel
            self.sync_channel_plan()
        return GLib.SOURCE_REMOVE

    def stop_channel_test(self, *_):
        if self.test_timer:
            GLib.source_remove(self.test_timer)
            self.test_timer = 0
            self.test_notice = tr("Simulated test stopped.")
        if self.test_cancel:
            self.test_cancel.set()
            if self.request and "channels" in self.request[1]:
                self.request = None
                self.test_cancel = None
            self.test_notice = tr("Test stopped.")
        self.test_active = None
        self.sync_channel_plan()

    def render_balance(self, parent, snapshot, output, *, compact=False):
        if not compact:
            parent.append(Gtk.Separator())
        title = tr("Left/right balance")
        if snapshot.card.key == "ae9" and len(audio.ae9_channel_names(snapshot)) == 6:
            title += " · FL / FR"
        parent.append(label(title, "ob-value"))
        row = box(H, 10)
        setting = Gtk.Scale.new_with_range(H, -100, 100, 1)
        setting.set_name("audio-control-playback-balance")
        setting.add_css_class("ob-volume-fader")
        setting.add_css_class("playback-balance")
        setting.set_draw_value(False)
        setting.set_hexpand(True)
        setting.update_property([Gtk.AccessibleProperty.LABEL], [title])
        center = Gtk.Button(child=label(tr("Center")))
        center.add_css_class("playback-button")
        for widget in (label(_p("left channel", "L")), setting, label(_p("right channel", "R"))):
            row.append(widget)
        if not compact:
            row.append(center)
        parent.append(row)
        if compact:
            parent.append(center)
        status = label("", "ob-subtle")
        parent.append(status)
        setting.set_sensitive(snapshot.simulated)
        center.set_sensitive(snapshot.simulated)
        if snapshot.simulated:
            key = snapshot.card.key, output
            setting.set_value(self.balance.get(key, 0))

            def display(slider):
                value = round(slider.get_value())
                self.balance[key] = value
                status.set_label(self.balance_text(value))

            setting.connect("value-changed", display)
            center.connect("clicked", lambda *_: setting.set_value(0))
            display(setting)
            return

        self.balance_controls = setting, center, status

        def read(snap):
            return audio.playback_balance(snap)

        def submit(value):
            if audio.can_balance(self.snapshot, self.ready_target):
                self.queue_request(self.ready_target, balance=value)

        value = read(snapshot)
        setting.set_value(value or 0)
        status.set_label(self.balance_text(value))
        self.bind_level_slider(setting, submit, lambda value: status.set_label(self.balance_text(value)), read=read)
        center.connect("clicked", lambda *_: setting.set_value(0))

    @staticmethod
    def balance_text(value):
        if not value:
            return tr("Centered")
        side = tr("Left") if value < 0 else tr("Right")
        return f"{side} · {abs(value)} %"

    def discard_balance(self):
        if self.balance_controls:
            scale = self.balance_controls[0]
            self.cancel_level_timer(scale)
            if self.level_drag is scale:
                self.level_drag = None

    def sync_balance(self, target):
        if not self.balance_controls or self.snapshot is None:
            return
        setting, center, status = self.balance_controls
        enabled = audio.can_balance(self.snapshot, target)
        setting.set_sensitive(enabled)
        center.set_sensitive(enabled)
        if not enabled:
            gains = audio.playback_gains(self.snapshot)
            status.set_label(tr("Raise the volume to adjust the balance.") if gains and not max(gains[:2])
                             else tr("Per-channel balance unconfirmed"))
        elif setting not in self.level_timers and self.level_drag is not setting:
            status.set_label(self.balance_text(round(setting.get_value())))

    def place_analog_parts(self):
        if not self.analog_parts:
            return
        panel, grid, settings, plan, wide = self.analog_parts
        width = grid.get_width()
        if width <= 0:
            return
        next_wide = width >= 620
        if not plan.headphones:
            plan_width = width * 2 / 3 if next_wide else width
            height = min(650, max(270, round(plan_width * .83)))
            if plan.backdrop.get_size_request()[1] != height:
                plan.backdrop.set_size_request(-1, height)
        if wide == next_wide:
            return
        wide = next_wide
        self.analog_parts = panel, grid, settings, plan, wide
        manager = grid.get_layout_manager()
        manager.get_layout_child(settings).set_column_span(1 if wide else 3)
        plan_cell = manager.get_layout_child(plan)
        plan_cell.set_column(1 if wide else 0)
        plan_cell.set_column_span(2 if wide else 3)
        plan_cell.set_row(0 if wide else 1)

    def detail_grid(self, items, breakpoints, spans=None):
        grid = Gtk.Grid(column_homogeneous=True, column_spacing=10, row_spacing=10)
        for row, item in enumerate(items):
            item.set_hexpand(True)
            grid.attach(item, 0, row, 1, 1)
        self.detail_grids.append((grid, items, breakpoints, spans))
        return grid

    def place_detail_grids(self):
        mixer_columns = 1
        mixer_width = 0
        if self.mixer_strips:
            layout = self.layout
            # Base the reflow on the visible space. A strip grid that is still
            # in its wide layout can be wider than the viewport after shrinking.
            workspace_width = self.get_width() - layout.sidebar - 2 * (layout.padding + layout.inset)
            mixer_width = workspace_width - layout.identity - layout.gap
            proportional = layout.mixer_wide and layout.sidebar == 250
            if proportional:
                inputs = len(self.mixer_strips) - 2
                pitch = (mixer_width + layout.gap) / (inputs + 2)
                mixer_width = round(inputs * pitch - layout.gap)
            elif layout.mixer_wide:
                mixer_width = (mixer_width - layout.gap) // 2
            playback = self.panels[1]
            allocated, bounds = playback.compute_bounds(self.grid)
            if allocated:
                mixer_width -= round(bounds.get_width()) - playback.get_width()
            strip_width = max(strip.measure(H, -1)[0] for strip in self.mixer_strips)
            spacing = self.mixer_strips[0].get_parent().get_column_spacing()
            inputs = len(self.mixer_strips) - 2
            for count, threshold in ((inputs, 780 if inputs == 4 else 610), (2, 440)):
                if mixer_width >= max(threshold, count * strip_width + (count - 1) * spacing):
                    mixer_columns = count
                    break
        for grid, items, breakpoints, spans in self.detail_grids:
            effects = grid.has_css_class("sbx-effects")
            width = self.grid.get_width() if effects else grid.get_width()
            if grid.has_css_class("recording-mic-options") and width:
                gap = self.layout.gap
                if grid.get_column_spacing() != gap:
                    grid.set_column_spacing(gap)
            if grid.has_css_class("recording-zxr-source-options"):
                tall = self.shell.has_css_class("recording-tall") and self.layout.record_columns > 1
                if grid.get_vexpand() != tall:
                    grid.set_vexpand(tall)
                    for item in items:
                        item.set_vexpand(tall)
            if items and items[0] in self.mixer_strips:
                columns = min(mixer_columns, len(items))
                spacing = grid.get_column_spacing()
                if proportional and mixer_columns == len(self.mixer_strips) - 2:
                    # Account for the two panel borders/paddings and their
                    # different number of inter-strip gaps.
                    pitches = ((self.panels[1].get_width() + spacing) / 2,
                               (self.panels[2].get_width() + spacing) / mixer_columns)
                    margin = max(0, round((grid.get_parent().get_width() + spacing
                                           - columns * min(pitches)) / 2)) if min(pitches) > spacing else 0
                elif columns < mixer_columns and not proportional:
                    # Center the two outputs on the same strip pitch as the inputs.
                    available = min(mixer_width, grid.get_parent().get_width()) + spacing
                    margin = (available * (mixer_columns - columns)) // (2 * mixer_columns)
                else:
                    margin = 0
                if grid.get_margin_start() != margin:
                    grid.set_margin_start(margin)
                    grid.set_margin_end(margin)
            else:
                columns = next((count for minimum, count in breakpoints if width >= minimum), 1)
            manager = grid.get_layout_manager()
            visible_items = (item for item in items if item.get_visible()) if grid.has_css_class("help-grid") else items
            for index, item in enumerate(visible_items):
                cell = manager.get_layout_child(item)
                wide = spans and columns == len(items)
                column = sum(spans[:index]) if wide else index % columns
                row = index // columns
                span = spans[index] if wide else 1
                if effects and columns == 2:
                    column, span = (1 if index == len(items) - 1 else column * 2), 2
                if cell.get_column() != column or cell.get_row() != row or cell.get_column_span() != span:
                    cell.set_column(column)
                    cell.set_row(row)
                    cell.set_column_span(span)
        if self.mixer_strips:
            self.align_mixer_strips(self.mixer_strips)

    def ae9_readbacks(self, parent, fields, *, capture=False):
        def value(snapshot, key):
            settings = (snapshot.card.capture_settings if capture else snapshot.card.settings) if snapshot.card else {}
            reading = settings.get(key)
            if not reading:
                return tr("Control not observed")
            if key in ("acm_headphones", "mic_jack"):
                return display_text(JACK_PRESENCE_TEXT[ae9_card.jack_presence(reading)])
            if unavailable := self.dsp_unavailable(reading):
                return unavailable
            if reading.inactive:
                return tr("Inactive")
            if type(reading.value) is bool:
                return tr("On") if reading.value else _p("masculine state", "Off")
            if key == "mic_gain":
                return f"{reading.value * 10:+d} dB"
            if key == "master_volume":
                return f"{(reading.value - 254) / 2:g} dB"
            return str(reading.value)

        settings = self.snapshot.card.capture_settings if capture else self.snapshot.card.settings
        for key, title in fields:
            if key in settings:
                parent.append(self.live_stat(title, lambda snap, key=key: value(snap, key)))

    def ae9_calibration(self, snapshot, parent, configuration):
        expander = Gtk.Expander(label=tr("Speaker calibration"))
        body = box(V, 8)
        expander.set_child(body)
        parent.append(expander)
        if configuration in ("2.0", "4.0"):
            body.append(label(tr("No subwoofer in this layout. Redirection reduces bass."), "ob-subtle"))
        for key, title in (("speaker_redirect", tr("Bass redirection")),
                           ("speaker_crossover", tr("Cutoff (Hz)")),
                           ("speaker_sub_boost", tr("Subwoofer boost"))):
            self.detail_control(body, snapshot, key, title)
        for i, code in enumerate(ae9_card.SURROUND_CHANNELS):
            row = box(V, 4)
            row.append(label(f"{code} · {display_text(SPEAKER_NAMES[code])}", "ob-value"))
            self.detail_control(row, snapshot, f"speaker_level_{i}", tr("Level (dB)"))
            self.detail_control(row, snapshot, f"speaker_distance_{i}", tr("Distance (cm)"))
            body.append(row)

    def local_peq(self, parent):
        section = Gtk.Expander(label=tr("Local headphone PEQ"))
        body = box(V, 6)
        section.set_child(body)
        parent.append(section)
        name = Gtk.Entry(placeholder_text=tr("Curve name"))
        body.append(name)
        text = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        scroll = Gtk.ScrolledWindow(min_content_height=95, child=text)
        body.append(scroll)
        buffer = text.get_buffer()
        buffer.set_text(peq.to_apo([peq.Band()]))
        chart = Gtk.DrawingArea(content_height=90)
        if DRAWING_AVAILABLE:
            body.append(chart)
        result = label("", "ob-subtle")
        actions = box(H, 6)
        body.append(actions)
        body.append(result)
        saved = self.preferences.get("ae9_peq", {})
        if not isinstance(saved, dict):
            section.set_sensitive(False)
            return
        loaded = None
        names = Gtk.StringList.new(sorted(saved))
        picker = Gtk.DropDown(model=names)
        picker.set_visible(bool(saved))
        body.prepend(picker)
        points = []

        def draw(area, cr, width, height):
            cr.set_source_rgba(.45, .5, .55, .55)
            cr.move_to(0, height / 2)
            cr.line_to(width, height / 2)
            cr.stroke()
            cr.set_source_rgb(.14, .45, .92)
            cr.set_line_width(2)
            for i, gain in enumerate(points):
                cr.line_to(i * width / (len(points) - 1), height / 2 - gain * height / 48)
            cr.stroke()

        if DRAWING_AVAILABLE:
            chart.set_draw_func(draw)

        def preview(*_):
            raw = buffer.get_text(*buffer.get_bounds(), False)
            bands, notes = peq.parse_apo(raw) if len(raw) <= 8192 else ([], [])
            lines = [line for line in raw.splitlines() if line.strip()
                     and not line.lstrip().startswith(("#", "Preamp", "preamp"))]
            valid = bands and not notes and len(lines) == len(bands)
            points[:] = peq.curve(bands, peq.log_freqs(160, 20, 20000)) if valid else []
            chart.queue_draw()
            result.set_label(f"20 Hz – 20 kHz · {max(points):+.1f} dB" if points else tr("Check the APO filters."))
            return raw if valid else None

        def load(*_):
            nonlocal loaded
            item = picker.get_selected_item()
            if item and isinstance(saved.get(item.get_string()), str):
                loaded = item.get_string()
                name.set_text(loaded)
                buffer.set_text(saved[loaded])

        def edit(_, remove):
            nonlocal saved, loaded
            key = name.get_text().strip()
            updated = dict(saved)
            if not key or len(key) > 80 or not key.isprintable():
                result.set_label(tr("Curve name"))
                return
            if key in saved and loaded != key:
                result.set_label(tr("Load the saved curve first."))
                return
            if remove:
                if key not in saved or saved[key] != buffer.get_text(*buffer.get_bounds(), False):
                    result.set_label(tr("Load the saved curve first."))
                    return
                del updated[key]
            else:
                raw = preview()
                if not raw:
                    return
                updated[key] = raw
            if not self.save_preference("ae9_peq", updated, expected=saved):
                result.set_label(tr("Could not save Open Blaster preferences."))
                return
            saved = updated
            loaded = None if remove else key
            names.splice(0, names.get_n_items(), sorted(saved))
            picker.set_visible(bool(saved))
            load_button.set_sensitive(bool(saved))
            if key in saved:
                picker.set_selected(sorted(saved).index(key))
            result.set_label(tr("Local curves") + f" · {len(saved)}")

        load_button = Gtk.Button(label=tr("Load curve"), sensitive=bool(saved))
        load_button.connect("clicked", load)
        actions.append(load_button)
        for title, remove in ((tr("Save curve"), False), (tr("Delete curve"), True)):
            button = Gtk.Button(label=title, sensitive=self.preferences_writable)
            button.connect("clicked", edit, remove)
            actions.append(button)
        buffer.connect("changed", preview)
        preview()

    def confirm_ae9_action(self, target, detail, **change):
        expected = audio.ae9_setup_basis(self.snapshot)
        page = self.page

        def closed(dialog, result):
            try:
                accepted = dialog.choose_finish(result) == 1
            except GLib.Error:
                return
            if not accepted or self.page != page or self.command_busy() or self.ready_target != target:
                return
            latest = self.deferred_snapshot or self.snapshot
            if expected != audio.ae9_setup_basis(latest):
                self.write_message = tr("Switch canceled: the output or session has changed.")
                self.sync_controls()
                return
            if "channels" in change:
                if not all(c in self.available_channels() for c in change["channels"]):
                    return
                self.test_cancel = Event()
            self.queue_request(target, mint_expected=expected, **change)

        Gtk.AlertDialog(message=display_text(target.route.output), detail=detail,
                        buttons=[tr("Cancel"), tr("Continue")], cancel_button=0, default_button=0
                        ).choose(self, None, closed)

    def render_analog(self, snapshot):
        card, session = snapshot.card, snapshot.session
        output = selected_output(snapshot)
        analog = panel("Sortie analogique")
        header = analog.get_first_child()
        analog.remove(header)
        header.set_hexpand(True)
        heading = box(H, 8)
        heading.append(header)
        heading.append(Gtk.Image.new_from_icon_name("audio-volume-high-symbolic"))
        analog.append(heading)
        if card and card.key == "zxr":
            direct = audio.rca_direct(snapshot)
            analog.append(stat(tr("Output · PCM 1") if direct else tr("Output"), display_text(output)))
            if self.optical_default() and not audio.optical_return_ports(snapshot):
                analog.append(label(tr("Port selection unavailable · check the PCM 0 port and ALSA setting."), "ob-subtle"))
            analog.append(self.live_stat(tr("ACM jack detection"), lambda snap:
                          display_text(JACK_PRESENCE_TEXT[zxr_acm_jack_presence(snap.card)])))
            analog.append(self.live_stat("Traitement", lambda snap: audio.treatment_display(snap.card)))
            if gain := card.settings.get("acm_gain"):
                analog.append(stat(tr("ACM 600 Ω relay · requested state"), tr("Enabled") if gain.value else _p("masculine state", "Off")))
            settings = box(V, 10)
            settings.set_valign(Gtk.Align.START)
            if audio.uses_pcm1(snapshot) and not direct:
                analog.append(label(tr("PCM 1 route, profile or channels unconfirmed."), "ob-subtle"))
            elif direct or (card.requested_output == "Enceintes" and audio.requested_processing(card) == "Direct"):
                title = tr("Effective layout") if direct else tr("Requested layout")
                settings.append(stat(title, tr("Stereo 2.0 · FL / FR")))
                if direct:
                    settings.append(label(tr("Software volume · DSP calibration suspended"), "ob-subtle"))
                    settings.append(self.live_label(lambda snap: audio.processed_mode_block(snap) or "", "ob-subtle"))
                self.append_analog_plan(analog, settings, snapshot, output, "2.0",
                                        {code: SPEAKER_NAMES[code] for code in ("FL", "FR")})
            elif card.requested_output == "Enceintes":
                self.setting_control(settings, snapshot, "speakers", tr("Speaker configuration"), analog=True)
                settings.append(stat(tr("Negotiated channels"), audio_configuration(snapshot)))
                if setting := card.settings.get("speakers"):
                    self.append_speaker_layout_recovery(settings)
                    if "5.1" in setting.choices and session and session.channels == 2:
                        settings.append(label(tr("5.1 requires a confirmed six-channel profile. "
                                                 "The current profile is stereo."), "ob-subtle"))
                    setup = Gtk.Expander(label=tr("Speaker calibration"))
                    controls = box(V, 8)
                    for key, title in (
                        ("speaker_redirect", tr("Bass redirection")), ("speaker_crossover", tr("Cutoff (Hz)")),
                        ("speaker_full_front", tr("Full-range fronts")), ("speaker_full_rear", tr("Full-range rears")),
                        ("speaker_eq", tr("Speaker equalization")), ("speaker_sub_boost", tr("Subwoofer gain")),
                    ):
                        self.detail_control(controls, snapshot, key, title)
                    for index in audio.zxr_speaker_indices(setting.value):
                        channel = (tr("Front left"), tr("Front right"), tr("Center speaker"), tr("Subwoofer"), tr("Rear left"), tr("Rear right"))[index]
                        field = box(V, 6, "capture-console")
                        field.append(label(channel, "ob-value"))
                        self.detail_control(field, snapshot, f"speaker_level_{index}", tr("Level (dB)"))
                        self.detail_control(field, snapshot, f"speaker_distance_{index}", tr("Distance (cm)"))
                        self.detail_control(field, snapshot, f"speaker_polarity_{index}", tr("Inverted polarity"))
                        controls.append(field)
                    setup.set_child(controls)
                    settings.append(setup)
                configuration = str(setting.value) if setting else "Non confirmée"
                names = {code: SPEAKER_NAMES[code] for code in SPEAKER_LAYOUTS.get(configuration, ("FL", "FR"))}
                self.append_analog_plan(analog, settings, snapshot, "Enceintes", configuration, names)
            elif card.requested_output == "Casque":
                settings.append(stat("Connectique", tr("ACM 6.35 mm jack")))
                self.append_analog_plan(analog, settings, snapshot, "Casque", "Stéréo",
                                        {"FL": tr("Left"), "FR": tr("Right")})
            return analog
        if card and card.key == "ae9":
            analog.append(self.detail_grid((
                self.live_stat(tr("Output"), lambda snap: display_text(selected_output(snap))),
                self.live_stat(tr("Processing"), lambda snap: audio.treatment_display(snap.card)),
            ), ((280, 2),)))
        if not card or output not in ("Casque", "Enceintes"):
            if card and card.key == "ae9" and session and session.ae9_analog_route:
                self.append_profile_choices(analog, snapshot)
            if not card or card.key != "ae9":
                analog.append(label(display_text(output), "ob-subtle"))
            return analog

        if card.key == "ae7":
            analog.append(self.detail_grid((
                self.live_stat(tr("Output"), lambda snap: display_text(selected_output(snap))),
                self.live_stat(tr("Processing"), lambda snap: audio.treatment_display(snap.card)),
            ), ((280, 2),)))
        headphones = output == "Casque"
        settings = box(V, 10)
        settings.set_valign(Gtk.Align.START)
        settings.set_margin_top(4)
        if card.key == "ae9" and session and session.ae9_analog_route:
            self.append_profile_choices(settings, snapshot)
        if headphones:
            settings.append(Gtk.Separator())
            connection = {"ae9": tr("ACM · 3.5 / 6.35 mm"), "ae7": tr("3.5 mm card jack · ACM possible"),
                          "zxr": tr("6.35 mm card jack · ACM possible")}.get(card.key, "Non confirmée")
            row = box(H, 10)
            title = label("Connectique", "ob-subtle")
            title.set_size_request(91, -1)
            row.append(title)
            connector = label(connection, "ob-value")
            connector.set_hexpand(True)
            connector.set_xalign(1)
            row.append(connector)
            settings.append(row)
            if card.key == "ae7":
                self.render_headphone_gain(settings, snapshot)
            elif card.key == "ae9":
                settings.append(playback_heading(tr("Hardware gain"), tr("Not reported"), "ob-subtle"))
                settings.append(label(tr("ACM selector positions"), "ob-value"))
                gains = Gtk.Grid(column_homogeneous=True, column_spacing=8)
                for index, (name, value) in enumerate(
                    (("IEM", "16–31 Ω"), (tr("Normal"), "32–149 Ω"), (tr("High"), "150–600 Ω"))
                ):
                    item = stat(name, value)
                    item.add_css_class("playback-inspector")
                    gains.attach(item, index, 0, 1, 1)
                settings.append(gains)
                settings.append(label(tr("Set the gain on the ACM. On the AE-9, the 3.5 mm jack takes priority."),
                                      "ob-subtle"))
            configuration = "Stéréo"
            names = {"FL": tr("Left"), "FR": tr("Right")}
            profile = card.settings.get("headphone_profile")
            if profile and (card.key == "ae9" or profile.value != "Off" or audio.choices_for(snapshot, "headphone_profile")):
                self.setting_control(settings, snapshot, "headphone_profile", tr("Headphone profile"),
                                     {"Off": _p("masculine state", "Disabled")}, analog=True)
            if card.key == "ae9":
                if profile and profile.value != "Off":
                    settings.append(label(tr("FIR requested, DSP loading unconfirmed."), "ob-subtle"))
                self.local_peq(settings)
        else:
            self.setting_control(settings, snapshot, "speakers", tr("Speaker setup"),
                                 {"2.0": tr("Stereo (2.0)")},
                                 tr("Configurations shown in simulation. ALSA capabilities still need verification.")
                                 if snapshot.simulated else None, analog=True)
            configuration = self.speaker_configuration(snapshot)
            names = {code: SPEAKER_NAMES[code] for code in SPEAKER_LAYOUTS.get(configuration, ("FL", "FR"))}
            if card.key == "ae9":
                self.ae9_calibration(snapshot, settings, configuration)
            if card.key != "ae9" and audio.choices_for(snapshot, "stream_layout"):
                self.append_profile_choices(settings, snapshot)
        self.append_analog_plan(analog, settings, snapshot, output, configuration, names)
        return analog

    def append_profile_choices(self, parent, snapshot):
        session = snapshot.session
        if snapshot.card.key == "ae9":
            active = len(audio.ae9_channel_names(snapshot))
        else:
            route = session.playback_route if session else None
            active = session.channels if route and route.profile_confirmed else None
        parent.append(label(tr("Mint profile"), "ob-value"))
        row = box(H, 8)
        row.set_halign(Gtk.Align.START)
        for count, title in ((2, tr("Stereo (2.0)")), (6, "5.1")):
            selected = count == active
            face = box(V, 3)
            icons = Gtk.Grid(column_homogeneous=True, column_spacing=3, row_spacing=2,
                             halign=Gtk.Align.CENTER)
            columns = 2 if count == 2 else 3
            for index in range(count):
                icons.attach(playback_icon("sub" if count == 6 and index == 4 else "speaker", 19),
                             index % columns, index // columns, 1, 1)
            face.append(icons)
            caption = box(H, 4)
            caption.set_halign(Gtk.Align.CENTER)
            caption.append(label("2.0" if count == 2 else "5.1"))
            if selected:
                caption.append(Gtk.Image.new_from_icon_name("object-select-symbolic"))
            face.append(caption)
            button = Gtk.Button(child=face)
            button.add_css_class("playback-button")
            if selected:
                button.add_css_class("capture-selected")
            button.set_size_request(88, 88)
            button.set_name(f"audio-control-stream-layout-{count}")
            button.update_property([Gtk.AccessibleProperty.LABEL], [title])
            button.update_state([Gtk.AccessibleState.PRESSED], [int(Gtk.AccessibleTristate.TRUE if selected
                                                                   else Gtk.AccessibleTristate.FALSE)])
            button.set_tooltip_text(title)
            button.connect("clicked", lambda *_args, count=count: self.request_setting("stream_layout", count))
            self.setting_widgets.append((button, ("stream_layout", count)))
            row.append(button)
        parent.append(row)

    @staticmethod
    def speaker_configuration(snapshot):
        card, session = snapshot.card, snapshot.session
        if card.key == "ae9" and ae9_card.active_value(card.settings, "direct") is True and session:
            return "5.1" if session.channels == 6 else "2.0"
        speakers = card.settings.get("speakers")
        return str(speakers.value) if speakers else (
            "2.0" if session and session.channels == 2 else "Non confirmée")

    def append_analog_plan(self, analog, settings, snapshot, output, configuration, names):
        columns = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
        self.render_balance(settings, snapshot, output, compact=True)
        if self.channel_selection not in names:
            self.channel_selection = "FL"
        plan = self.channel_plan
        if (plan is not None and plan.configuration == configuration and plan.headphones == (output == "Casque")
                and plan.names == {channel: display_text(name) for channel, name in names.items()}):
            plan.get_parent().remove(plan)
        else:
            plan = ChannelPlan(names, configuration, output == "Casque",
                               self.choose_channel, self.start_channel_test, self.stop_channel_test)
        self.channel_plan = plan
        columns.set_vexpand(True)
        columns.attach(settings, 0, 0, 3, 1)
        columns.attach(plan, 0, 1, 3, 1)
        analog.append(columns)
        self.analog_parts = analog, columns, settings, plan, False

    def render_playback(self, snapshot):
        analog = self.bound_panel(self.render_analog, snapshot)
        formats = self.bound_panel(self.render_playback_formats, snapshot)
        if self.path_panel is None:
            self.path_panel = self.build_signal_path()
            self.identity.append(self.path_panel)
        self.live_updates.append(self.path_update)
        return analog, formats

    def render_playback_formats(self, snapshot):
        card, session = snapshot.card, snapshot.session
        fmt = panel("Format audio")
        requested = box(V, 8)
        if audio.rate_card_key(card):
            self.render_rate_preferences(requested, snapshot)
            if card.key != "ae9":
                requested.append(stat(tr("Analog PCM bit depth"), tr("24 valid bits as set by the driver")))
        else:
            requested.append(stat(tr("Sample rate mode"), tr("Sample rate negotiated by the session")))
            if audio.uses_pcm1(snapshot):
                requested.append(self.live_label(self.zxr_rate_summary, "ob-subtle"))
            if card and card.key == "ae7":
                requested.append(stat(tr("Analog PCM bit depth"), tr("24 valid bits as set by the driver")))
        facts = box(V, 8)
        facts.append(label(tr("PipeWire sample rate"), "ob-value"))
        def default_format(snap):
            if not snap.session:
                return None, None
            if snap.session.default_output == "optique" and snap.card and snap.card.key in ("zxr", "ae9"):
                return snap.session.optical_rate, snap.session.optical_format
            return snap.session.node_rate, snap.session.node_format

        facts.append(self.live_label(lambda snap: rate_text(rate) if (rate := default_format(snap)[0])
                     else tr("Rate not negotiated"), "ob-volume-large"))
        facts.append(self.live_stat(tr("PipeWire format"), lambda snap: default_format(snap)[1] or tr("Not negotiated")))
        facts.append(self.live_stat(tr("Graph sample rate"), lambda snap:
                     rate_text(snap.session.graph_rate) if snap.session and snap.session.graph_rate else tr("No reading")))
        facts.append(self.live_stat(tr("Analog PCM format"), lambda snap: playback_format(snap.card)))
        fmt.append(self.detail_grid((requested, facts), ((620, 2),)))
        if card and card.key == "ae9":
            self.append_playback_meter(fmt)
        controls = card.settings if card else {}
        if card and card.key == "ae9":
            self.setting_control(requested, snapshot, "playback_bits", tr("Playback bit depth on next open"), analog=True)
        processing = []
        if "virtual" in controls:
            virtual = box(V, 8)
            self.setting_control(virtual, snapshot, "virtual", tr("Headphone virtualization"),
                                 {False: _p("feminine state", "Disabled"), True: tr("Enabled by the driver")},
                                 tr("Read-only on the AE-7") if card.key == "ae7" else None, analog=True)
            processing.append(virtual)
        if "filter" in controls:
            dac = box(V, 8)
            self.setting_control(dac, snapshot, "filter", tr("DAC digital filter"),
                                 note=tr("Digital-to-analog converter filter."), analog=True)
            processing.append(dac)
        if processing:
            fmt.append(Gtk.Separator())
            fmt.append(label(tr("Audio processing"), "ob-heading"))
            fmt.append(self.detail_grid(processing, ((620, 2),)) if len(processing) > 1 else processing[0])

        optical = panel("Sortie numérique S/PDIF")
        optical.set_vexpand(False)
        optical_default = self.optical_default() or bool(card and card.key == "ae9" and session
                                                        and session.default_output == "optique")
        optical.append(stat(tr("Independent output · default") if optical_default else tr("Independent output"),
                            self.output_reading(snapshot, session.optical_sink if session else None)
                            or tr("No confirmed optical output")))
        if session and session.optical_sink:
            optical.get_last_child().set_tooltip_text(session.optical_sink)
        if card and card.key == "ae9" and card.optical_pcm is not None:
            def optical_pcm(snap):
                pcm, encoding = snap.card.optical_pcm or (None, None) if snap.card else (None, None)
                return f"{pcm_text(pcm)} · {encoding}" if pcm and encoding else tr("PCM format not observed")

            optical.append(self.live_stat(tr("Optical output · PCM 4"), optical_pcm))
        if card and card.key == "ae9":
            self.append_playback_meter(optical, optical=True)
        optical_mode = box(V, 8)
        mirror = box(V, 8)
        if card and card.key == "zxr":
            destination = audio.optical_destination(snapshot)
            button = Gtk.Button(label=tr("Return to analog") if self.optical_default() else tr("Select S/PDIF"))
            button.connect("clicked", self.confirm_default)
            optical_mode.append(button)
            self.capture_widgets.append((button, lambda snap: bool(self.ready_optical and audio.optical_destination(snap))))
            if not destination:
                reason = (tr("WirePlumber not detected") if session and not session.wireplumber_seen
                          else tr("PCM 0 analog port missing or ambiguous") if self.optical_default()
                          and session.optical_path and not session.optical_path.analog_route
                          else tr("ZxR combined profile, port or default output unconfirmed"))
                optical_mode.append(label(reason, "ob-subtle"))
        else:
            self.setting_control(optical_mode, snapshot, "optical", tr("Optical output"),
                                 {False: _p("feminine state", "Disabled"), True: tr("On")})
        self.setting_control(mirror, snapshot, "mirror", tr("Analog mirroring"),
                             {False: _p("feminine state", "Disabled"), True: tr("On")})
        optical.append(self.detail_grid((optical_mode, mirror), ((480, 2),)))
        formats = box(V, self.layout.gap if self.layout else 16)
        formats.set_valign(Gtk.Align.FILL)
        formats.append(fmt)
        formats.append(optical)
        optical.set_vexpand(True)

        return formats

    def build_signal_path(self):
        path = box(V, 8, "identity-signal-path")
        path.set_vexpand(True)
        path_modes = Gtk.Box(orientation=V, spacing=4, homogeneous=True, halign=Gtk.Align.FILL)
        path_modes.add_css_class("signal-path-toggle")
        for key, title in (("analog", tr("Analog")), ("optical", "S/PDIF")):
            button = Gtk.Button(label=title)
            button.add_css_class("playback-button")
            button.set_tooltip_text(tr("Show the {path} signal path and keep the current output.").format(path=title))
            button.update_state([Gtk.AccessibleState.PRESSED], [int(Gtk.AccessibleTristate.FALSE)])
            button.connect("clicked", self.select_signal_path, key)
            self.path_buttons[key] = button
            path_modes.append(button)
        path.append(path_modes)
        path.append(Gtk.Separator())

        diagram = self.add_signal_diagram(path, (
            (tr("Incoming stream"), "media-playback-start-symbolic"),
            ("PipeWire", "signal-graph"),
            ("ALSA · PCM", "signal-pcm"),
            (tr("Card and output"), "signal-speakers"),
        ))
        output_icon = diagram.stages[-1].get_first_child()
        output_kind = "speakers"

        comparison = label("", "ob-subtle")
        comparison.set_wrap(False)
        comparison.set_width_chars(10)
        comparison.set_max_width_chars(10)
        comparison.set_ellipsize(Pango.EllipsizeMode.END)
        comparison.set_hexpand(True)
        readings = box(V, 4)
        readings.append(self.path_status)
        readings.append(comparison)
        path.append(readings)

        def update(snap):
            nonlocal output_kind
            optical = self.path_view == "optical"
            session, card = snap.session, snap.card
            sink = (session.optical_sink if optical else session.analog_sink) if session else None
            sink_id = (session.optical_node if optical else session.analog_node) if session else None
            entries = session.applications if session else ()
            if not entries and session:
                entries = tuple(audio.PlaybackApplication(title, route, None, None)
                                for title, route in session.streams)
            flows = {}
            path_rates = set()
            for entry in entries:
                if (sink_id in entry.sink_nodes if sink_id is not None else sink and entry.destination == sink):
                    path_rates.add(entry.rate)
                    if not entry.system_sound:
                        flows.setdefault(entry.title, set()).add(entry.rate)
            sources = []
            for title, observed_rates in flows.items():
                frequencies = [rate_text(rate) for rate in sorted(r for r in observed_rates if r)]
                if None in observed_rates:
                    frequencies.append(tr("Unknown sample rate"))
                sources.append(f"{title} · {' / '.join(frequencies)}")

            rate = (session.optical_rate if optical else session.node_rate) if session else None
            encoding = (session.optical_format if optical else session.node_format) if session else None
            node = tr("Output unconfirmed")
            if sink:
                node = tr("Optical output") if optical else tr("Analog output")
                node += "\n" + (rate_text(rate) if rate else tr("Unknown sample rate"))
                if encoding:
                    node += f" · {encoding}"

            pcm_rate = None
            pcm = tr("PCM format not observed")
            if optical and session and session.optical_path and session.optical_path.pcm and session.optical_running:
                pcm_rate = session.optical_rate
                pcm = tr("PCM 4 · {rate}\nStereo · {format}").format(rate=rate_text(pcm_rate), format=session.optical_path.pcm_format)
            elif optical and snap.ae9_playback_pcm(optical=True):
                pcm_rate, encoding = snap.session.optical_rate, snap.card.optical_pcm[1]
                pcm = tr("PCM 4 · {rate}\nStereo · {format}").format(rate=rate_text(pcm_rate), format=encoding)
            if card and card.pcm and not optical:
                pcm_rate, channels = card.pcm
                endpoint = card.pcm_endpoint
                name = f"PCM {endpoint[3:-1]}" if endpoint else "PCM"
                channels_text = tr("Stereo") if channels == 2 else _n("{count} channel", "{count} channels", channels).format(count=channels)
                pcm = f"{name} · {rate_text(pcm_rate)}\n{channels_text} · {card.pcm_format or tr("Unknown format")}"

            output = ("S/PDIF" if sink else tr("S/PDIF unconfirmed")) if optical else selected_output(snap)
            headphones = output.startswith("Casque")
            destination = destination_details = output
            treatment = tr("Card and output")
            if card:
                destination_details = f"{card.name}\n{display_text(output)}"
                if not optical:
                    display = audio.treatment_display(card)
                    treatment = display.removesuffix(tr(" · effective path unconfirmed"))
                    if treatment == tr("Processing unconfirmed"):
                        treatment = tr("Mode unconfirmed")
                    destination_details += f"\n{display}"
                    if (card.key == "zxr" and card.requested_output and not audio.uses_pcm1(snap)
                            and not (session and session.playback_route and session.playback_route.profile_name)):
                        headphones = card.requested_output == "Casque"
                        output = tr("Headphones requested") if headphones else tr("Speakers requested")
                destination = f"{card.name}\n{display_text(output)}"

            diagram.set_stage_title(3, treatment)
            diagram.set_stage_reading(0, "\n".join(sources) or tr("No stream identified"))
            diagram.set_stage_reading(1, node, f"{sink}\n{node}" if sink else node)
            diagram.set_stage_reading(2, pcm)
            diagram.set_stage_reading(3, destination, destination_details)
            kind = "optical" if optical else "headphone" if headphones else "speakers"
            if kind != output_kind:
                if kind == "optical":
                    output_icon.ob_svg = None
                    output_icon.set_from_icon_name("media-optical-symbolic")
                else:
                    name = "headphone" if kind == "headphone" else "signal-speakers"
                    set_svg(output_icon, name)
                output_kind = kind
            differences = sorted(rate for rate in path_rates if rate and pcm_rate and rate != pcm_rate)
            text = ""
            if differences:
                incoming = " / ".join(map(rate_text, differences))
                text = tr("Sample rate mismatch · stream {stream_rate} → PCM {pcm_rate}").format(stream_rate=incoming, pcm_rate=rate_text(pcm_rate))
            if comparison.get_label() != text:
                comparison.set_label(text)
                comparison.set_tooltip_text(text or None)
            for key, button in self.path_buttons.items():
                selected = key == self.path_view
                if button.has_css_class("capture-selected") != selected:
                    (button.add_css_class if selected else button.remove_css_class)("capture-selected")
                    button.update_state([Gtk.AccessibleState.PRESSED], [
                        int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
                    ])
            self.update_signal_activity(snap)

        self.path_update = update
        return path

    def add_signal_diagram(self, panel, steps):
        stages, titles, values = [], [], []
        for title, symbol in steps:
            stage = box(H, 10, "playback-path-stage")
            icon = (Gtk.Image.new_from_icon_name(symbol) if symbol.endswith("-symbolic")
                    else playback_icon(symbol, 30))
            icon.set_pixel_size(30)
            icon.set_valign(Gtk.Align.CENTER)
            icon.add_css_class("signal-path-icon")
            stage.append(icon)
            reading = box(V, 2)
            reading.set_hexpand(True)
            reading.set_valign(Gtk.Align.CENTER)
            heading = label(title, "ob-value")
            heading.set_wrap(False)
            heading.set_ellipsize(Pango.EllipsizeMode.END)
            reading.append(heading)
            lines = []
            for _ in range(2):
                value = label(" ", "ob-subtle")
                value.set_wrap(False)
                value.set_ellipsize(Pango.EllipsizeMode.END)
                reading.append(value)
                lines.append(value)
            stage.append(reading)
            stages.append(stage)
            titles.append(heading)
            values.append(tuple(lines))
        # Leave space for the playback view selector when the window is short.
        diagram = self.path_diagram = SignalPathDiagram(
            stages, titles, values, DRAWING_AVAILABLE, vertical=True)
        diagram.set_vexpand(True)
        panel.append(diagram)
        self.path_status = label("", "ob-subtle")
        self.path_status.set_wrap(False)
        self.path_status.set_width_chars(10)
        self.path_status.set_max_width_chars(10)
        self.path_status.set_ellipsize(Pango.EllipsizeMode.END)
        return diagram

    def build_capture_signal_path(self):
        path = box(V, 8, "identity-signal-path")
        path.set_vexpand(True)
        diagram = self.add_signal_diagram(path, (
            (tr("Input"), "audio-input-microphone-symbolic"),
            ("ALSA · PCM", "signal-pcm"),
            ("PipeWire", "signal-graph"),
            ("Destination", "audio-x-generic-symbolic"),
        ))
        path.append(self.path_status)
        icons = {"mic": "audio-input-microphone-symbolic", "line": "audio-card-symbolic",
                 "optical": "media-optical-symbolic", "what_u_hear": "audio-x-generic-symbolic"}
        origin_icon = diagram.stages[0].get_first_child()

        def update(snap):
            key = self.capture_key
            card = snap.card
            source, pcm, encoding, *_ = self.capture_display(snap, key)
            zxr = card and card.key == "zxr"
            title = display_text(CAPTURE_LABELS[key])
            origin = {"mic": tr("Microphone input"), "line": tr("Analog input"),
                      "optical": tr("Digital input"), "what_u_hear": tr("Internal mix")}[key]
            if zxr:
                origin = {"mic": tr("ACM microphone"), "line": "DBpro · RCA", "optical": "DBpro · TOSLINK"}.get(key, origin)
            diagram.set_stage_title(0, title)
            if origin_icon.get_icon_name() != icons[key]:
                origin_icon.set_from_icon_name(icons[key])
            diagram.set_stage_reading(0, origin)
            pcm_text_value = tr("PCM unconfirmed")
            if card and key in card.capture_formats:
                channel = (audio.ZXR_CAPTURE_PCMS if zxr else ae9_card.CAPTURE_PCMS
                           if card.key == "ae9" else audio.CAPTURE_PCMS).get(key)
                name = f"PCM {channel}" if channel is not None else "PCM"
                if pcm:
                    rate, channels = pcm
                    layout = tr("Stereo") if channels == 2 else "Mono" if channels == 1 else _n("{count} channel", "{count} channels", channels).format(count=channels)
                    pcm_text_value = f"{name} · {rate_text(rate)}\n{layout} · {encoding or tr("Unknown format")}"
                else:
                    pcm_text_value = tr("{name}\nFormat not negotiated").format(name=name)
            diagram.set_stage_reading(1, pcm_text_value)
            if source:
                rate, channels, encoding = source.node_format
                fmt = pcm_text((rate, channels)) if rate and channels else tr("Format not negotiated")
                if encoding:
                    fmt += f" · {encoding}"
                diagram.set_stage_reading(2, f"{source.title}\n{fmt}")
            else:
                diagram.set_stage_reading(2, tr("Source unconfirmed"))
            self.update_capture_signal_activity(snap)

        self.path_update = update
        return path

    def update_capture_signal_activity(self, snapshot):
        if self.page != "recording" or self.path_diagram is None:
            return
        key = self.capture_key
        source, pcm, _, _, status = self.capture_display(snapshot, key)
        target = snapshot.capture_meter_target(key)
        measuring = target is not None and target == self.meter.target
        if measuring and target.model == "ae9":
            measuring = self.meter.capture_verified
        linked = source is not None and source.target.node_id in snapshot.session.capture_client_nodes
        destination = (tr("Connected application") if linked else tr("Open Blaster level meter") if measuring
                       else tr("No link") if source else tr("Not confirmed"))
        if linked and snapshot.card.key == "ae9":
            names = [app.title for app in snapshot.session.capture_apps if app.target
                     and app.target.capture.node_id == source.target.node_id]
            if names:
                destination = " / ".join(names)
        self.path_diagram.set_stage_reading(3, destination)
        active = False
        if source and source.state == "running" and status == tr("Capturing") and pcm:
            if measuring and self.meter.levels:
                active = any(math.isfinite(value) for value in self.meter.levels)
                status = tr("Signal measured in PipeWire") if active else tr("Silence measured")
            elif linked:
                active, status = True, tr("Capture active · signal not measured")
            elif measuring:
                status = tr("Waiting for measurement")
        self.path_diagram.set_active(active)
        if self.path_status.get_label() != status:
            self.path_status.set_label(status)
            self.path_status.set_tooltip_text(status)

    @staticmethod
    def path_flow(snapshot, optical):
        session = snapshot.session if snapshot else None
        if session is None:
            return False, tr("Output unconfirmed")
        settings = snapshot.card.settings if snapshot.card else {}
        optical_switch = settings.get("optical") if optical else None
        if optical_switch and optical_switch.value is False:
            return False, tr("Optical output disabled")
        sink_id = session.optical_node if optical else session.analog_node
        mirror = settings.get("mirror") if optical else None
        if sink_id is None:
            return False, tr("Mirroring requested · signal not measured") if mirror and mirror.value else tr("Output unconfirmed")
        entries = [entry for entry in session.applications if sink_id in entry.sink_nodes]
        running = [entry for entry in entries if entry.running]
        if not (session.optical_running if optical else session.playback_active) or not running:
            if mirror and mirror.value:
                return False, tr("Mirroring requested · signal not measured")
            uncertain = any(entry.running is None for entry in entries)
            return False, tr("Stream activity unknown") if uncertain else tr("No streams playing")
        level = audio.playback_level(snapshot) if not optical else None
        if ((session.optical_silent if optical else level and (level[1] or level[0] == 0))
                or all(entry.muted is True or entry.volumes and not any(entry.volumes) for entry in running)):
            return False, tr("Muted")
        return True, tr("Stream active · signal not measured")

    def update_signal_activity(self, snapshot):
        if self.path_diagram is None or self.page != "playback":
            return
        optical = self.path_view == "optical"
        active, status = self.path_flow(snapshot, optical)
        if self.switching or snapshot and not optical and selected_output(snapshot) == "Bascule en cours":
            active, status = False, tr("Switch in progress")
        elif active:
            meter = self.optical_meter if optical else self.playback_meter
            target = (snapshot.ae9_playback_monitor(optical=optical) if snapshot.card and snapshot.card.key == "ae9"
                      else snapshot.session.monitor if not optical else None)
            if target and meter.target == target and meter.levels:
                active = any(math.isfinite(value) for value in meter.levels)
                status = tr("Signal measured") if active else tr("Silence measured")
        self.path_diagram.set_active(active)
        if self.path_status.get_label() != status:
            self.path_status.set_label(status)
            self.path_status.set_tooltip_text(
                tr("Signal measured in PipeWire, before the converter.") if status == tr("Signal measured") else status)

    def select_signal_path(self, _button, key):
        if self.path_view != key and self.path_update:
            self.path_view = key
            self.sync_playback_meter()
            self.path_update(self.snapshot)

    @staticmethod
    def capture_identity(snapshot):
        card = snapshot.card if snapshot and not snapshot.simulated else None
        if card and card.pci and card.alsa:
            return f"{card.key}:{card.pci}:{card.alsa}"

    @staticmethod
    def capture_available(snapshot, key):
        return bool(snapshot.capture_source(key) or
                    snapshot.card and key in snapshot.card.capture_formats)

    def select_capture(self, _button, key):
        current = self.deferred_snapshot or self.snapshot
        if key not in CAPTURE_LABELS or not self.capture_available(current, key):
            return
        self.follow_capture = False
        identity = self.capture_identity(current)
        if identity:
            self.save_preference("capture_inputs", key, card_key=identity)
        card = self.snapshot.card
        self.selected_mix_card = ((card.alsa, card.pci) if card and card.key == "zxr"
                                  and key == "what_u_hear" else None)
        if key == self.capture_key:
            self.sync_capture_meter(self.deferred_snapshot or self.snapshot)
            return
        self.stop_listen()
        self.cancel_capture()
        if card and card.key == "ae9":
            self.capture_monitor_target = None
        self.capture_key = key
        current = self.deferred_snapshot or self.snapshot
        self.render(current, force=True)
        if current.card and current.card.key == "ae9":
            self.sync_capture_meter(current)
        if key in self.capture_source_buttons:
            self.capture_source_buttons[key].grab_focus()

    def cancel_level_timer(self, scale):
        self.level_observations.pop(scale, None)
        if timer := self.level_timers.pop(scale, 0):
            GLib.source_remove(timer)

    def cancel_capture(self):
        for scale in tuple(self.level_timers):
            self.cancel_level_timer(scale)
        self.level_observations.clear()
        self.level_drag = None
        for identity in tuple(self.level_intents):
            if isinstance(identity[0], audio.CaptureTarget):
                del self.level_intents[identity]
        if self.request and isinstance(self.request[0], (audio.CaptureTarget, audio.StreamTarget)):
            self.request = self.request_level = None

    def capture_request(self, key, value, target=None):
        snapshot = self.snapshot
        if snapshot is None:
            return
        target = target or snapshot.capture_target(self.capture_key)
        if (target and self.page in ("recording", "mixer")
                and (self.page == "mixer" or self.capture_key == target.source)
                and snapshot.capture_target(target.source) == target):
            expected = ({"voice_expected": audio.ae9_voice_basis(snapshot)}
                        if target.model == "ae9" and key in (*ae9_card.VOICE_CHOICES, "monitor") else {})
            self.queue_request(target, capture_key=key, value=value, **expected)

    def capture_mute(self, target):
        snapshot = self.snapshot
        if not target or not snapshot or snapshot.capture_target(target.source) != target:
            return
        key = target.source
        level = audio.capture_level(snapshot, key)
        if level and audio.capture_session_controls(snapshot, key, "mute"):
            self.capture_request("mute", not level[1], target)

    def capture_source_note(self, snapshot):
        default = snapshot.session.default_capture if snapshot.session else None
        if default == self.capture_key:
            return tr("Cinnamon default input")
        if default:
            return tr("Cinnamon default input · {source}").format(source=display_text(CAPTURE_LABELS[default]))
        return tr("Cinnamon input differs or is unconfirmed")

    def capture_display(self, snapshot, key=None):
        key = key or self.capture_key
        source = snapshot.capture_source(key)
        pcm, fmt = snapshot.card.capture_formats.get(key, (None, None)) if snapshot.card else (None, None)
        level = audio.capture_level(snapshot, key)
        exposed = snapshot.card and key in snapshot.card.capture_formats
        line_mute = snapshot.card.capture_settings.get("line_mute") if snapshot.card and key == "line" else None
        state = ((tr("PCM exposed · PipeWire source unconfirmed") if exposed else tr("Input unavailable"))
                 if not source else tr("Error reported by PipeWire") if source.state == "error"
                 else tr("Muted") if (level and level[1]) or (line_mute and line_mute.value is True)
                 else tr("Session muted") if source.muted else
                 tr("Capturing") if pcm and source.state == "running" else
                 tr("Idle") if source.state in ("idle", "suspended") else tr("Signal unconfirmed"))
        return source, pcm, fmt, level, state

    def capture_control(self, parent, snapshot, key, title, labels=None, hint=None):
        setting = snapshot.card.capture_settings.get(key) if snapshot.card else None
        parent.append(label(title, "ob-value"))
        zxr_preset = bool(snapshot.card and snapshot.card.key == "zxr" and key == "morph")
        if zxr_preset and (not setting or not setting.choices):
            parent.append(label(tr("No presets provided by the driver"), "ob-subtle"))
            return
        if setting is None:
            parent.append(label(tr("Unavailable on this card"), "ob-subtle"))
            return
        names = labels or {}
        def read(snap):
            settings = snap.card.capture_settings
            voice = settings.get("voice")
            paused = key in ("mic_eq", "morph") and voice is not None and voice.value is False
            return settings[key].value, audio.capture_choices(snap, key), paused

        button = self.audio_select(title, setting.value, setting.choices, audio.capture_choices(snapshot, key),
                                   lambda value: ((tr("Preset not observed") if zxr_preset else tr("Value unavailable"))
                                                  if value is None else names.get(value, tr(str(value)))),
                                   lambda value: self.capture_request(key, value), read)
        help_text.attach_help(button, "crystalvoice" if hint else "mic" if key == "mic_gain" else "capture", hint)
        if hint:
            help_text.attach_help(parent, "crystalvoice", hint)
        button.set_name(f"audio-control-capture-{key}")
        parent.append(button)
        self.capture_widgets.append((button, lambda snap: audio.capture_choices(snap, key)))

    def render_zxr_mic_equalizer(self, snapshot):
        panel = box(V, 8, "capture-choice")
        panel.set_name("recording-zxr-mic-equalizer")
        panel.append(self.capture_effect_switch(snapshot, "mic_eq_switch", tr("Microphone equalization"),
                                                tr("Enables the microphone equalizer.")))
        chart = Gtk.Grid(column_spacing=4, row_spacing=4)
        chart.attach(Gtk.Label(label="dB", xalign=0, css_classes=["ob-subtle"]), 0, 0, 1, 1)
        chart.attach(Gtk.Label(label="0 dB", xalign=0, css_classes=["ob-subtle"]), 0, 1, 1, 1)
        values, faders, captions = (Gtk.Box(orientation=H, spacing=2, homogeneous=True, hexpand=True)
                                    for _ in range(3))
        faders.add_css_class("mic-eq-zero-line")
        for row, widgets in enumerate((values, faders, captions)):
            chart.attach(widgets, 1, row, 1, 1)

        target = snapshot.capture_target("mic")
        for index, key in enumerate(audio.ZXR_MIC_BANDS, 1):
            title = tr("Band {band}").format(band=index)
            minimum, maximum = audio.ZXR_INTEGER_RANGES[key]
            scale = Gtk.Scale.new_with_range(V, minimum, maximum, 1)
            scale.set_name(f"audio-control-capture-{key}")
            scale.set_draw_value(False)
            scale.set_inverted(True)
            scale.set_halign(Gtk.Align.CENTER)
            scale.set_size_request(26, 95)
            scale.add_css_class("ob-volume-fader")
            scale.add_css_class("eq-band-fader")
            scale.add_css_class("mic-eq-fader")
            scale.update_property([Gtk.AccessibleProperty.LABEL], [tr("{band} · gain in dB").format(band=title)])
            value = Gtk.Label(css_classes=["eq-band-value", "mic-eq-value"])
            caption = label(title, "eq-band-label")
            caption.set_xalign(.5)
            caption.set_justify(Gtk.Justification.CENTER)
            values.append(value)
            faders.append(scale)
            captions.append(caption)

            def read(snap, band=key):
                reading = snap.card.capture_settings.get(band)
                return reading.value if reading else None

            def show(gain, field=value, slider_ref=scale.weak_ref()):
                text = "—" if gain is None else f"{gain / 10:g}".replace(".", ",").replace("-", "−")
                field.set_label(text)
                if (slider := slider_ref()) is not None:
                    slider.update_property([Gtk.AccessibleProperty.VALUE_TEXT],
                                           [tr("Gain not observed") if gain is None else f"{text} dB"])

            def submit(gain, band=key):
                if target and gain in audio.capture_choices(self.snapshot, band):
                    self.capture_request(band, gain, target)

            gain = read(snapshot)
            scale.set_value(gain if gain is not None else 0)
            show(gain)
            self.capture_widgets.append((scale, lambda snap, band=key: audio.capture_choices(snap, band)))
            self.bind_level_slider(scale, submit, show, read=read)

            def update(snap, slider=scale, read_band=read, display=show):
                gain = read_band(snap)
                unknown = gain is None
                if unknown != slider.has_css_class("mic-eq-unread"):
                    display(gain)
                    (slider.add_css_class if unknown else slider.remove_css_class)("mic-eq-unread")

            self.live_updates.append(update)

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                     vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        scroller.set_child(chart)
        panel.append(scroller)
        return panel

    def capture_slider(self, parent, title, key, minimum, value, source=None, vertical=False,
                       *, separate_mute=False):
        capture_key = source or self.capture_key
        snapshot = self.snapshot
        target = snapshot.capture_target(capture_key) if snapshot else None

        def submit(current):
            latest = self.snapshot
            if target and latest and latest.capture_target(capture_key) == target:
                self.capture_request(key, current, target)

        def read(snapshot):
            if key == "balance":
                return audio.capture_balance(snapshot, capture_key)
            level = audio.capture_level(snapshot, capture_key)
            return level[0] if level else None

        def available(snap):
            return (target is not None and snap.capture_target(capture_key) == target
                    and audio.capture_session_controls(snap, capture_key, key)
                    and (key != "balance" or audio.capture_balance(snap, capture_key) is not None))

        mute = None
        if key == "volume":
            if separate_mute:
                mute = Gtk.Button(halign=Gtk.Align.START)
                mute.add_css_class("playback-button")
                mute.add_css_class("recording-mute")
                mute.connect("clicked", lambda *_: self.capture_mute(target))
            else:
                mute = self.mute_button(lambda _button: self.capture_mute(target), "entrée")
            mute.set_name(f"audio-control-capture-{capture_key}-mute")
            self.capture_widgets.append((mute, bool(snapshot and audio.capture_session_controls(
                snapshot, capture_key, "mute"))))

            def update(snapshot):
                level = audio.capture_level(snapshot, capture_key)
                muted = level[1] if level else None
                if separate_mute:
                    mute.set_label(tr("Unmute input") if muted else tr("Mute input"))
                    (mute.add_css_class if muted else mute.remove_css_class)("capture-muted")
                    mute.update_state([Gtk.AccessibleState.PRESSED], [
                        int(Gtk.AccessibleTristate.TRUE if muted else Gtk.AccessibleTristate.FALSE),
                    ])
                else:
                    self.set_mute_icon(mute, muted, "entrée")

            self.live_updates.append(update)
        scale = self.level_slider(parent, title, minimum, value, available, submit, vertical=vertical,
                                  focus_id=f"capture-{capture_key}-{key}", read=read,
                                  mute=None if separate_mute else mute, read_disabled=True)
        if separate_mute and mute:
            parent.append(mute)
        return scale

    def level_slider(self, parent, title, minimum, value, enabled, submit, vertical=False,
                     focus_id=None, centered_readout=False, read=None, mute=None, read_disabled=False, maximum=100):
        suffix = " %" if maximum == 100 else f"/{maximum}"
        reading = label(tr("Unavailable") if value is None else f"{value}{suffix}", "ob-subtle")
        if value is not None or vertical:
            if value is None:
                reading.set_label("—")
                reading.set_tooltip_text(tr("Volume unavailable"))
            reading.set_wrap(False)
            reading.set_xalign(1)
            reading.set_width_chars(5 if vertical else 6)
        if centered_readout:
            reading.add_css_class("sbx-level")
            reading.set_halign(Gtk.Align.CENTER)
            reading.set_sensitive(value is not None)
            parent.append(reading)
        else:
            row = box(H, 4 if vertical else 8)
            text = label(title, "ob-subtle" if vertical else "ob-value")
            if vertical:
                # Long translated captions must not determine the width of
                # every mixer strip. The instrument layout aligns the rows.
                text.set_width_chars(8)
                text.set_max_width_chars(17)
            text.set_hexpand(True)
            row.append(text)
            row.append(reading)
            parent.append(row)
        scale = Gtk.Scale.new_with_range(V if vertical else H, minimum, maximum, 1)
        scale.add_css_class("ob-volume-fader")
        if focus_id:
            scale.set_name("audio-control-" + focus_id)
        if vertical:
            scale.set_size_request(-1, 104)
            scale.set_inverted(True)
            scale.add_css_class("mixer-fader")
        scale.set_draw_value(False)
        scale.set_value(value if value is not None else 0)
        scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        if mute:
            row = box(H, 6, "volume-with-mute")
            if vertical:
                row.set_halign(Gtk.Align.CENTER)
            else:
                scale.set_hexpand(True)
            row.append(mute)
            row.append(scale)
            parent.append(row)
        else:
            parent.append(scale)
        self.capture_widgets.append((scale, enabled))
        if enabled or (read_disabled and read):
            self.bind_level_slider(scale, submit, lambda current: reading.set_label(f"{current}{suffix}"),
                                   read=read)
        return scale

    def bind_level_slider(self, scale, submit, show_value, *, read=None):
        page = self.page
        scale_ref = scale.weak_ref()
        previous = scale.get_value()
        sent = None
        vertical = scale.get_orientation() == V
        limits = scale.get_adjustment()
        minimum, maximum = limits.get_lower(), limits.get_upper()

        def apply():
            nonlocal sent
            scale = scale_ref()
            self.level_timers.pop(scale, None)
            observation = self.level_observations.pop(scale, None)
            if (submit and scale is not None and self.worker and self.page == page and scale.is_ancestor(self.workspace)
                    and scale.is_sensitive()):
                value = round(scale.get_value())
                dragging = self.level_drag is scale
                if not dragging or sent != value:
                    if dragging:
                        sent = value
                    self.submit_level(submit, value, observation)
            return GLib.SOURCE_REMOVE

        def complete(commit, observation=None):
            scale = scale_ref()
            self.level_timers.pop(scale, None)
            self.level_observations.pop(scale, None)
            if scale is None:
                return GLib.SOURCE_REMOVE
            value = round(scale.get_value())
            latest, self.deferred_snapshot = self.deferred_snapshot, None
            if latest is not None and self.worker:
                self.render(latest)
            belongs = self.worker and self.page == page and scale.is_ancestor(self.workspace)
            if belongs and commit and submit and scale.is_sensitive() and value != sent:
                self.submit_level(submit, value, observation)
            elif belongs:
                if read:
                    update_readback(self.snapshot)
                else:
                    scale.handler_block(value_changed)
                    scale.set_value(previous)
                    scale.handler_unblock(value_changed)
                    show_value(round(scale.get_value()))
            return GLib.SOURCE_REMOVE

        def changed(scale):
            if submit:
                self.level_observations[scale] = self.deferred_snapshot or self.snapshot
            show_value(round(scale.get_value()))
            if scale is self.master_mixer_scale:
                self.discard_volume()
            if submit and scale not in self.level_timers:
                self.level_timers[scale] = GLib.timeout_add(FADER_INTERVAL_MS, apply)

        def preview(x, y):
            scale = scale_ref()
            if scale is None:
                return
            rect = scale.get_range_rect()
            length = rect.height if vertical else rect.width
            position = rect.y + rect.height - y if vertical else x - rect.x
            if self.level_drag is scale and length:
                ratio = max(0, min(1, position / length))
                scale.set_value(round(minimum + (maximum - minimum) * ratio))

        def begin(gesture, x, y):
            nonlocal sent
            scale = gesture.get_widget()
            self.cancel_level_timer(scale)
            scale.grab_focus()
            sent = None
            self.level_drag = scale
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            preview(x, y)

        def update(gesture, x, y):
            started, start_x, start_y = gesture.get_start_point()
            if started:
                preview(start_x + x, start_y + y)

        def end(gesture, *_):
            if self.level_drag is gesture.get_widget():
                # GTK may scroll the focused scale during release. Keep the last motion value.
                scale = gesture.get_widget()
                observation = self.level_observations.get(scale, self.deferred_snapshot or self.snapshot)
                self.cancel_level_timer(scale)
                self.level_drag = None
                # Submit after GTK completes the gesture.
                self.level_timers[scale] = GLib.idle_add(complete, True, observation)

        def cancel(*_):
            if self.level_drag is scale_ref():
                scale = scale_ref()
                self.cancel_level_timer(scale)
                self.level_drag = None
                self.level_timers[scale] = GLib.idle_add(complete, False)

        gesture = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect("drag-begin", begin)
        gesture.connect("drag-update", update)
        gesture.connect("drag-end", end)
        gesture.connect("cancel", cancel)
        scale.add_controller(gesture)
        value_changed = scale.connect("value-changed", changed)

        shown = previous

        def update_readback(snapshot):
            nonlocal shown
            scale = scale_ref()
            if scale is None:
                return
            if scale in self.level_timers or self.level_drag is scale or self.request or self.writing or self.level_intents:
                return
            value = read(snapshot)
            if value is not None and (scale.get_value() != max(minimum, min(maximum, value)) or shown != value):
                scale.handler_block(value_changed)
                scale.set_value(value)
                scale.handler_unblock(value_changed)
                show_value(value)
                shown = value

        if read:
            self.live_updates.append(update_readback)

    def sync_ae9_capture_meter(self, snapshot, *, redraw):
        meter = self.meter
        visible = (self.page in ("overview", "recording", "mixer") and self.get_mapped()
                   and not self.audio_writer.closing.is_set())
        target = snapshot.capture_meter_target(self.capture_key) if visible else None
        if not target or not shutil.which("pw-record"):
            reason = snapshot.ae9_capture_reason(self.capture_key) if visible and not snapshot.simulated else None
            if not visible or reason == tr("Input muted"):
                self.capture_monitor_target = None
            message = reason or tr("Measurement unavailable")
            if meter.target or meter.message != message:
                meter.stop(message)
            return
        if meter.target and meter.target != target:
            meter.stop(tr("Waiting for measurement"))
        if meter.target == target:
            meter.confirm_capture(snapshot.ae9_capture_reader_state(target, meter.capture_token))
        elif not redraw and not meter.retiring and target != self.capture_monitor_target:
            # One attempt per qualified selection. A redraw only retires stale readers.
            self.capture_monitor_target = target
            meter.start(target)

    def sync_capture_meter(self, snapshot, *, redraw=False):
        if snapshot.card and snapshot.card.key == "ae9":
            self.sync_ae9_capture_meter(snapshot, redraw=redraw)
            return
        if self.meter.capture_token:
            self.meter.stop(tr("Measurement unavailable"))
        source, _, _, level, _ = self.capture_display(snapshot)
        capture = snapshot.capture_meter_target(self.capture_key)
        needs_selection = (capture is not None and capture.model == "zxr" and capture.source == "what_u_hear"
                           and self.selected_mix_card != (capture.alsa, capture.pci))
        if needs_selection:
            capture = None
        self.meter.select_history_target(capture)
        target = (capture
                  if source and not source.muted and not (level and level[1])
                  and shutil.which("pw-record") else None)
        now = GLib.get_monotonic_time()
        if target != self.capture_monitor_target:
            self.capture_monitor_target = target
            self.capture_retry_at = 0
        if target and self.meter.target != target and not self.meter.retiring and now >= self.capture_retry_at:
            self.capture_retry_at = now + 10_000_000
            self.meter.start(target)
        elif not target:
            message = (tr("Select What U Hear to measure its signal") if needs_selection else
                       tr("Input muted") if capture and source and (source.muted or level and level[1])
                       else tr("Measurement unavailable"))
            if self.meter.target or self.meter.message != message:
                self.meter.stop(message)

    def meter_changed(self, *, initial=False):
        snapshot = self.deferred_snapshot or self.snapshot
        if snapshot is None:
            return
        self.update_capture_signal_activity(snapshot)
        if self.update_connectors:
            self.update_connectors()
        levels = self.meter.levels
        if not self.meter.target:
            self.capture_history_paths = None
            for key, (target, _) in tuple(self.last_capture.items()):
                if target.model == "ae9":
                    del self.last_capture[key]
        if levels and self.meter.target:
            self.last_capture[self.meter.target.source] = self.meter.target, max(levels)
        if self.defer_meter_presentation("capture", initial):
            return
        for key, display, status in self.capture_summaries:
            source = snapshot.capture_source(key)
            last = self.last_capture.get(key)
            showing_current = key == self.capture_key
            if showing_current and self.meter.target and self.meter.target == snapshot.capture_meter_target(key):
                pair = len(display.rails) > 1
                display.set_levels((levels if pair else (max(levels),)) if levels else None,
                                   self.meter.peaks if pair else (self.meter.peak,))
                text = self.meter.message
            elif last and last[0] == snapshot.capture_meter_target(key):
                display.set_levels((last[1],) if len(display.rails) == 1 else None)
                text = tr("Last measurement · {level}").format(level=dbfs(last[1]))
                if showing_current:
                    text = f"{self.meter.message} · {text}"
            else:
                display.set_levels(None)
                text = self.meter.message if showing_current else tr("Input not selected") if source else tr("Measurement unavailable")
            if status.get_label() != text:
                self.frame_layout_geometry = None
                status.set_label(text)
        if not self.meter_widgets:
            return
        readout, peak, status, clear, meter, chart, signal = self.meter_widgets
        current = self.meter.target is not None and self.meter.target == snapshot.capture_meter_target(self.capture_key)
        levels = levels if current else None
        peak_value = self.meter.peak if current else None
        live = bool(levels and max(levels) > -math.inf)
        signal.get_last_child().set_label(tr("Signal present") if live else self.capture_display(snapshot)[4])
        dot = signal.get_first_child()
        if dot.has_css_class("active") != live:
            (dot.add_css_class if live else dot.remove_css_class)("active")
        readout.set_label(dbfs(max(levels)) if levels else "— dBFS")
        peak.set_label(tr("Peak  ") + dbfs(peak_value))
        saturated = current and self.meter.saturated
        status.set_label(tr("Clipping detected") if saturated else self.meter.message
                         if current or self.meter.target is None else tr("Waiting for measurement"))
        if saturated:
            status.add_css_class("capture-muted")
        else:
            status.remove_css_class("capture-muted")
        mono = len(meter.rails) == 1
        meter.set_levels((max(levels),) if mono and levels else levels,
                         (peak_value,) if mono else self.meter.peaks if current else None)
        clear.set_sensitive(peak_value is not None)
        chart.queue_draw()

    def draw_history(self, _area, cr, width, height):
        cr.set_source_rgba(*self.colors["muted"], .28)
        for index in (1, 2, 3):
            y = height * index / 4
            cr.move_to(0, y)
            cr.line_to(width, y)
        cr.stroke()
        if not self.resize_animations_paused or self.capture_history_paths is None:
            snapshot = self.deferred_snapshot or self.snapshot
            if self.meter.trace_target and self.meter.trace_target == snapshot.capture_meter_target(self.capture_key):
                self.capture_history_paths = self.meter.history_paths(GLib.get_monotonic_time())
            else:
                self.capture_history_paths = ()
        if self.capture_history_paths:
            cr.set_line_width(2)
            for points in self.capture_history_paths:
                cr.set_source_rgb(*self.colors["activity"])
                if len(points) == 1:
                    x, db = points[0]
                    cr.arc(x * width, height * min(1, max(0, -db / 60)), 1.5, 0, 2 * math.pi)
                    cr.fill()
                    continue
                for x, db in points:
                    cr.line_to(x * width, height * min(1, max(0, -db / 60)))
                trace = cr.copy_path()
                cr.line_to(points[-1][0] * width, height)
                cr.line_to(points[0][0] * width, height)
                cr.close_path()
                cr.set_source_rgba(*self.colors["activity"], .17)
                cr.fill()
                cr.append_path(trace)
                cr.set_source_rgb(*self.colors["activity"])
                cr.stroke()

    @staticmethod
    def capture_read_only(value):
        field = label(value, "capture-read-only")
        field.set_tooltip_text(tr("Observed value"))
        return field

    def capture_effect_switch(self, snapshot, key, title, hint):
        face = box(H, 8)
        text = label(title)
        text.set_hexpand(True)
        face.append(text)
        button = Gtk.Button(child=face)
        button.add_css_class("capture-effect")
        if key == "voice":
            button.add_css_class("capture-master")
        help_text.attach_help(button, "crystalvoice", hint)
        button.set_name(f"audio-control-capture-{key}")
        button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, hint])
        if snapshot.card and key in snapshot.card.capture_settings:
            master_name = tr("voice processing") if snapshot.card.key == "zxr" else "Voice Clarity"
            mark = box(H, 0, "capture-switch")
            mark.set_valign(Gtk.Align.CENTER)
            mark.set_hexpand(False)
            thumb = box(H, 0, "capture-switch-thumb")
            thumb.set_valign(Gtk.Align.CENTER)
            thumb.set_hexpand(True)
            mark.append(thumb)
            face.append(mark)

            def update(snap):
                controls = snap.card.capture_settings
                stored = bool(controls[key].value)
                master = controls.get("voice")
                engaged = stored and (key in ("voice", "monitor") or bool(master and master.value))
                if mark.has_css_class("on") != engaged:
                    (mark.add_css_class if engaged else mark.remove_css_class)("on")
                thumb.set_halign(Gtk.Align.END if engaged else Gtk.Align.START)
                button.set_tooltip_text(tr("Setting saved. Enable {processing} to apply it.").format(processing=master_name)
                                        if stored and not engaged else hint)
                button.update_state([Gtk.AccessibleState.PRESSED], [
                    int(Gtk.AccessibleTristate.TRUE if engaged else Gtk.AccessibleTristate.FALSE),
                ])

            def toggle(_button):
                setting = self.snapshot.card.capture_settings.get(key) if self.snapshot.card else None
                if setting is not None:
                    self.capture_request(key, not bool(setting.value),
                                         self.snapshot.capture_target("mic") if key == "monitor" and self.snapshot.card.key == "ae9" else None)

            self.live_updates.append(update)
            button.connect("clicked", toggle)
        else:
            face.append(label(tr("Unavailable"), "ob-subtle"))
        self.capture_widgets.append((button, lambda snap: audio.capture_choices(snap, key)))
        return button

    def render_zxr_microphone(self, details, snapshot):
        settings = snapshot.card.capture_settings
        port = box(V, 6, "recording-mic-field")
        port.append(label(tr("Jack"), "ob-value"))
        port.append(self.capture_read_only(tr("ACM microphone")))
        gain = box(V, 6, "recording-mic-field")
        self.capture_control(gain, snapshot, "mic_gain", tr("Microphone gain"), {
            0: "0 dB", 1: "+10 dB", 2: "+20 dB", 3: "+30 dB",
        })
        fields = self.detail_grid((port, gain), ((440, 2),))
        fields.add_css_class("recording-mic-options")
        details.append(capped_width(fields, 1088))  # V19.5 microphone fields, 68 rem
        has_effects = bool(settings.keys() - {"mic_gain", "line_mute"})
        if not has_effects:
            return

        expander = Gtk.Expander(label=tr("Voice processing and advanced settings"),
                                expanded=self.zxr_capture_expanded)
        expander.set_name("recording-zxr-advanced")
        expander.connect("notify::expanded", lambda widget, _:
                         setattr(self, "zxr_capture_expanded", widget.get_expanded()))
        details.append(expander)
        controls = box(V, 8, "capture-console", "recording-zxr-controls")
        expander.set_child(controls)
        header = box(H, 8)
        title = label("CrystalVoice", "ob-heading")
        title.set_hexpand(True)
        header.append(title)
        header.append(self.live_label(lambda snap:
            (_p("singular state", "Enabled in ALSA") if master.value else _p("effect state", "Off"))
            if (master := snap.card.capture_settings.get("voice")) else tr("State not observed"), "ob-subtle"))
        controls.append(header)
        controls.append(Gtk.Separator())
        master = self.capture_effect_switch(snapshot, "voice", tr("Voice processing"),
                                            tr("Enables voice processing for the microphone input."))
        controls.append(master)
        if "mic_eq_switch" in settings or any(band in settings for band in audio.ZXR_MIC_BANDS):
            controls.append(self.render_zxr_mic_equalizer(snapshot))
        groups = []
        for key, title, hint, fields in (
            ("noise", tr("Noise reduction"), tr("Reduces ambient noise picked up by the microphone."),
             (("noise_level", tr("Intensity (%)")),)),
            ("echo", tr("Echo cancellation"), tr("Reduces echoes picked up by the microphone."), ()),
            ("smart", "Smart Volume", tr("Smooths out changes in microphone level."),
             (("smart_level", tr("Intensity (%)")),)),
            ("morph_enabled", tr("Voice morph"), tr("Enables voice morphing."), ()),
            ("focus", "Voice Focus", tr("Narrows the pickup area around the voice."),
             (("focus_angle", tr("Voice Focus angle (°)")),)),
            ("monitor", tr("Hardware mic monitoring"), tr("State read from ALSA. Control unverified in Open Blaster."),
             (("monitor_level", tr("Mic monitoring level (%)")),)),
        ):
            if key != "morph_enabled" and key not in settings and not any(field in settings for field, _ in fields):
                continue
            group = box(V, 8, "capture-choice")
            group.append(self.capture_effect_switch(snapshot, key, title, hint))
            if key == "morph_enabled":
                self.capture_control(group, snapshot, "morph", tr("Voice preset"), hint=
                    tr("The driver supplies these choices. Enable CrystalVoice and then Voice morph to change the preset. The last observed value stays visible when disabled."))
            inputs = []
            for field, caption in fields:
                if field in settings:
                    entry = box(V, 4)
                    self.detail_control(entry, snapshot, field, caption, capture=True)
                    inputs.append(entry)
            if inputs:
                group.append(self.detail_grid(tuple(inputs), ((530, 4), (310, 2))))
            groups.append(group)
        if groups:
            columns = tuple((width, count) for width, count in ((840, 3), (520, 2)) if len(groups) % count == 0)
            controls.append(self.detail_grid(tuple(groups), columns))

    def ae9_voice_status(self, snapshot):
        settings = snapshot.card.capture_settings
        if ae9_card.active_value(settings, "voice") is None:
            return tr("State not observed")
        if not ae9_card.voice_wanted(settings):
            return tr("Effects are remembered while Voice Clarity is off.") if not (
                ae9_card.active_value(settings, "voice")) else tr("Master enabled · no effects requested")
        pcm, _ = snapshot.card.capture_formats.get("mic", (None, None))
        if pcm and pcm[0] != 48000:
            return tr("Reopening at 48 kHz is required")
        return tr("48 kHz requested · DSP effect unmeasured")

    def listen_started(self, mode):
        if self.listen_cancel and not self.listen_cancel.is_set():
            self.listen_mode = mode
            self.sync_controls()
            for update in self.live_updates:
                update(self.snapshot)
        return GLib.SOURCE_REMOVE

    def listen_progress(self, cancel, snapshot):
        if self.worker and cancel is self.listen_cancel and not cancel.is_set():
            self.render(snapshot, intermediate=True)
        return GLib.SOURCE_REMOVE

    def stop_listen(self, *_):
        if self.listen_cancel:
            self.listen_cancel.set()
            if self.request and "listen" in self.request[1]:
                self.request = None
                self.listen_cancel = self.listen_mode = None

    def request_listen(self, mode):
        snapshot = self.snapshot
        expected = audio.ae9_listen_basis(snapshot)
        if (self.page != "recording" or self.capture_key != "mic" or not expected
                or self.writing or self.command_busy() or mode not in audio.ae9_listen_modes(snapshot)):
            return
        page, source = self.page, self.capture_key

        def confirmed(dialog, result):
            try:
                accepted = dialog.choose_finish(result) == 1
            except GLib.Error:
                return
            latest = self.deferred_snapshot or self.snapshot
            if (not accepted or not self.worker or self.page != page or self.capture_key != source
                    or self.writing or self.command_busy() or self.presentation_suspended
                    or audio.ae9_listen_basis(latest) != expected or mode not in audio.ae9_listen_modes(latest)):
                return
            self.listen_cancel = Event()
            self.queue_request(expected[0], listen=mode, listen_expected=expected)

        Gtk.AlertDialog(message=tr("Microphone monitoring"),
                        detail=tr("Use isolated headphones at low volume. Keep the microphone away from the headphones."),
                        buttons=[tr("Cancel"), tr("Continue")], default_button=0, cancel_button=0
                        ).choose(self, None, confirmed)

    def render_ae9_listen(self, parent, snapshot):
        title = tr("Microphone monitoring")
        names = {"off": tr("Disabled"), "hardware": tr("Hardware (DSP)"),
                 "software": tr("Software (PipeWire)"), "unknown": tr("State unconfirmed")}

        def read(snap):
            if not snap.card or snap.card.key != "ae9":
                return "unknown", ()
            monitor = ae9_card.active_value(snap.card.capture_settings, "monitor")
            current = self.listen_mode or ("hardware" if monitor is True else "off" if monitor is False else "unknown")
            allowed = (("off",) if self.listen_cancel or
                       monitor is True and False in audio.capture_choices(snap, "monitor")
                       else audio.ae9_listen_modes(snap) if not self.command_busy() else ())
            return current, allowed

        def choose(mode):
            if mode != "off":
                self.request_listen(mode)
            elif self.listen_cancel:
                self.stop_listen()
            else:
                self.capture_request("monitor", False, self.snapshot.capture_target("mic"))

        parent.append(label(title, "ob-value"))
        current, allowed = read(snapshot)
        menu = self.audio_select(title, current, ("off", "hardware", "software"), allowed,
                                 names.__getitem__, choose, read, readback_only=("unknown",), reapply=True)
        menu.set_name("audio-control-mic-monitoring")
        # A running listen command remains cancellable via the same selector.
        self.capture_widgets.append((menu, lambda snap: bool(read(snap)[1])))
        parent.append(menu)

    def microphone_session_is_hardware(self, snapshot):
        if not snapshot.card:
            return False
        if snapshot.card.key in ("ae7", "zxr"):
            return True
        source = snapshot.capture_source("mic")
        binding = source.target.binding if source else None
        # The AE-9 lot 6 readbacks proved the analog-input ACP/ALSA
        # coupling on this dedicated driver. An independent input does
        # not inherit that conclusion. Writes still use the qualified
        # target checked by capture_slider and the backend.
        return bool(snapshot.card.key == "ae9" and snapshot.card.driver == "0.14.1-zxr"
                    and binding and binding.name == "analog-input" and binding.route is not None)

    def render_capture(self, snapshot):
        card = snapshot.card
        source, pcm, fmt, level, _state = self.capture_display(snapshot)
        sources = panel("Source d’enregistrement")
        zxr = card and card.key == "zxr"
        ae9 = card and card.key == "ae9"
        if zxr:
            sources.add_css_class("recording-zxr-sources")
        for key, title, note, icon_name in (
            ("mic", "Microphone", tr("Microphone, ACM, or headset mic"), "audio-input-microphone-symbolic"),
            ("line", tr("Line input"), tr("Line input selection is not integrated"), "audio-card-symbolic"),
            ("optical", tr("Optical input"), tr("TOSLINK output only"), "media-optical-symbolic"),
            ("what_u_hear", "What U Hear", tr("Internal card mix"), "audio-x-generic-symbolic"),
        ):
            available = bool(snapshot.capture_source(key) or card and key in card.capture_formats)
            if zxr and key in ("line", "optical"):
                note = ("DBpro · RCA · PCM 6" if key == "line" else "DBpro · TOSLINK · PCM 3") if available else (
                    tr("DBpro capture PCM not exposed"))
            elif zxr and key == "mic":
                note = tr("ACM microphone")
            elif ae9:
                note = ({"mic": tr("ACM microphone · PCM 0"), "line": tr("ACM RCA input · PCM 3"),
                         "optical": tr("S/PDIF input · PCM 1"), "what_u_hear": tr("Internal mix · capture PCM 2")}[key]
                        if available else tr("Input unavailable"))
            face = box(H, 10)
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(18)
            icon.set_valign(Gtk.Align.CENTER)
            icon.add_css_class("capture-source-icon")
            face.append(icon)
            info = box(V, 3)
            info.set_hexpand(True)
            info.append(label(title, "ob-value"))
            info.append(label(note if ae9 or available or key in ("line", "optical") else tr("Input unavailable"),
                              "ob-subtle"))
            face.append(info)
            if available:
                indicator = box(H, 0, "capture-source-indicator")
                indicator.set_valign(Gtk.Align.CENTER)
                face.append(indicator)
            button = Gtk.Button(child=face, sensitive=available)
            button.add_css_class("capture-source")
            if key == self.capture_key:
                button.add_css_class("capture-selected")
            button.update_property([Gtk.AccessibleProperty.LABEL], [title])
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if key == self.capture_key else Gtk.AccessibleTristate.FALSE),
            ])
            help_text.attach_help(button, "inputs", note)
            button.connect("clicked", self.select_capture, key)
            self.capture_source_buttons[key] = button
        source_grid = self.detail_grid(tuple(self.capture_source_buttons.values()), ((600, 2),))
        source_grid.set_row_homogeneous(True)
        if zxr:
            source_grid.add_css_class("recording-zxr-source-options")
        sources.append(source_grid)
        if source:
            if zxr:
                def node_format(snap):
                    observed = snap.capture_source(self.capture_key)
                    rate, channels, encoding = observed.node_format if observed else (None, None, None)
                    description = f"{pcm_text((rate, channels))} · {encoding}" if rate and channels and encoding else tr("Not negotiated")
                    return tr("PipeWire source · {source}\nNode format · {format}").format(source=observed.title, format=description) if observed else ""
                sources.append(self.live_label(node_format, "ob-subtle"))
            else:
                reading = stat(tr("PipeWire source"), display_text(CAPTURE_LABELS[self.capture_key]))
                reading.set_tooltip_text(source.title)
                sources.append(reading)

        format_panel = panel("Format de capture")
        resolution = box(V, 8, "recording-zxr-format-field" if zxr else "capture-console")
        if zxr:
            resolution.append(label(tr("PCM bit depth"), "ob-value"))
            resolution.append(self.capture_read_only(fmt or tr("Rate not negotiated")))
        elif self.capture_key == "mic" and not ae9:
            self.capture_control(resolution, snapshot, "capture_bits", tr("PCM bit depth"),
                                 {"24-bit": "24 bits", "32-bit": "32 bits"})
        elif ae9:
            if self.capture_key == "mic":
                self.capture_control(resolution, snapshot, "capture_bits", tr("Capture bit depth on next open"))
            resolution.append(self.live_stat(tr("PCM bit depth"), lambda snap:
                self.capture_display(snap)[2] or tr("Rate not negotiated")))
        else:
            resolution.append(stat(tr("PCM bit depth"), fmt or tr("Rate not negotiated")))
        format_panel.append(resolution)
        frequency = box(V, 8, "recording-zxr-format-field" if zxr else "capture-console")
        frequency.append(label(tr("Sample rate"), "ob-value"))
        if ae9:
            reading = self.live_label(lambda snap: pcm_text(self.capture_display(snap)[1]), "capture-read-only")
            def update_rates(snap):
                available = ae9_card.capture_rates(self.capture_key, snap.card.capture_settings)
                reading.set_tooltip_text(" · ".join(rate_text(rate) for rate in available))
            self.live_updates.append(update_rates)
            update_rates(snapshot)
            frequency.append(reading)
        else:
            frequency.append(self.capture_read_only(pcm_text(pcm)))
        format_panel.append(frequency)
        format_panel.append(self.live_label(lambda snap:
            tr("Effective format: {format}. The session negotiates the stream sample rate.").format(
                format=self.capture_display(snap)[2] or tr("not negotiated")), "ob-subtle"))
        reference = Gtk.Expander(label=tr("Creative reference"), valign=Gtk.Align.END)
        reference.set_vexpand(False)
        reference.set_child(label(
            tr("Capture capabilities depend on the source. Values shown are read from the open PCM.")
            if zxr or ae9 else tr("The selected bit depth applies the next time the PCM opens. The active stream’s sample rate and format are read separately."), "ob-subtle"))
        format_panel.append(reference)

        levels = box(V, 10, "ob-card", "overview-panel")
        heading = box(H, 8)
        title = label(tr("Input level"), "ob-heading")
        title.set_hexpand(True)
        heading.append(title)
        signal_state = self.treatment_status("", False)
        signal_state.set_valign(Gtk.Align.CENTER)
        heading.append(signal_state)
        levels.append(heading)
        console = box(V, 12, "capture-console", "capture-instrument")
        console.set_vexpand(not zxr)
        if zxr:
            console.add_css_class("recording-zxr-meter")
        head = box(H, 8)
        instant = box(V, 2)
        instant.append(label(tr("Current level"), "ob-subtle"))
        readout = label("— dBFS", "capture-db")
        instant.append(readout)
        head.append(instant)
        chart = Gtk.DrawingArea(content_height=52, hexpand=True)
        history = box(V, 4)
        history.set_hexpand(True)
        if DRAWING_AVAILABLE:
            chart.set_draw_func(self.draw_history)
            history.append(chart)
        history.append(label(tr("History · 12 s") if DRAWING_AVAILABLE else tr("Plot unavailable"),
                             "ob-subtle"))
        head.append(history)
        console.append(head)
        names = ("M",) if self.capture_key == "mic" and not ae9 else self.capture_names(snapshot, self.capture_key)
        meter = MeterDisplay(names, DRAWING_AVAILABLE)
        console.append(meter)
        actions = box(H, 6)
        peak = label(tr("Peak"), "ob-subtle")
        peak.set_hexpand(True)
        clear = Gtk.Button(child=label(tr("Clear peak")), sensitive=False)
        if zxr:
            clear.add_css_class("recording-peak-button")
        clear.connect("clicked", lambda *_: self.meter.clear_peak())
        help_text.attach_help(clear, "capture", tr("Reset the measured peak level marker."))
        actions.append(peak)
        actions.append(clear)
        console.append(Gtk.Separator())
        console.append(actions)
        meter_status = label("", "ob-subtle")
        meter_status.set_vexpand(False)
        levels.append(console)
        levels.append(meter_status)
        self.meter_widgets = readout, peak, meter_status, clear, meter, chart, signal_state

        microphone = self.capture_key == "mic"
        session_control = audio.capture_session_controls(snapshot, self.capture_key)
        shared_volume = microphone and self.microphone_session_is_hardware(snapshot)
        raw_mic = bool(ae9 and "mic_volume" in card.capture_settings)
        mic_volume_in_details = microphone and (shared_volume or not raw_mic)
        if not mic_volume_in_details and (not microphone or source):
            self.capture_slider(levels, tr("Input volume"), "volume", 0, level[0] if level else None,
                                separate_mute=bool(zxr))
        levels.append(self.live_label(self.capture_source_note, "ob-subtle"))
        if ae9:
            selected = snapshot.capture_target(self.capture_key)
            button = Gtk.Button(label=tr("Cinnamon default input") + " → " + display_text(CAPTURE_LABELS[self.capture_key]))
            button.add_css_class("playback-button")
            button.set_name("audio-control-default-input")
            button.connect("clicked", lambda *_: self.capture_request("default", self.snapshot.session.ae9_defaults, selected))
            self.capture_widgets.append((button, lambda snap: bool(selected and snap.session and
                audio.ae9_capture_allowed(snap, selected, "default", snap.session.ae9_defaults))))
            levels.append(button)
        if source and not session_control and not mic_volume_in_details:
            levels.append(label(tr("Read-only session volume"), "ob-subtle"))
        if not microphone:
            balance = audio.capture_balance(snapshot, self.capture_key)
            self.capture_slider(levels, tr("Left / right balance"), "balance", -100, balance)

        dbpro_key = self.capture_key if zxr and self.capture_key in ("line", "optical") else None
        details = panel(CAPTURE_LABELS[dbpro_key or self.capture_key] if dbpro_key or ae9
                        else "Microphone" if microphone else tr("Internal mix"))
        if mic_volume_in_details:
            self.capture_slider(details, tr("Input volume"), "volume", 0, level[0] if level else None,
                                separate_mute=bool(zxr))
        if dbpro_key:
            details.append(stat(tr("Origin"), "DBpro · RCA · PCM 6" if dbpro_key == "line" else "DBpro · TOSLINK · PCM 3"))
            details.append(self.live_stat(tr("State"), lambda snap: self.capture_display(snap)[4]))
            if dbpro_key == "line":
                details.append(self.live_stat(tr("RCA hardware mute"), lambda snap:
                    (tr("On") if setting.value else _p("feminine state", "Off"))
                    if (setting := snap.card.capture_settings.get("line_mute")) else tr("Control not observed")))
            else:
                details.append(label(tr("S/PDIF carrier not measured."), "ob-subtle"))
        elif ae9 and not microphone:
            details.append(stat(tr("Origin"), {
                "line": tr("ACM RCA input · PCM 3"), "optical": tr("S/PDIF input · PCM 1"),
                "what_u_hear": tr("Internal mix · capture PCM 2"),
            }[self.capture_key]))
            details.append(self.live_stat(tr("State"), lambda snap: self.capture_display(snap)[4]))
        elif not microphone:
            details.append(stat(tr("Origin"), tr("Internal mix · capture PCM 2")))
            details.append(self.live_stat(tr("State"), lambda snap: self.capture_display(snap)[4]))
            details.append(label(tr("Monitoring is unavailable for this mix."), "ob-subtle"))
        elif zxr:
            self.render_zxr_microphone(details, snapshot)
        elif ae9:
            microphone_settings = box(V, 8)
            microphone_settings.append(stat(tr("Jack"), tr("ACM microphone")))
            self.capture_control(microphone_settings, snapshot, "mic_gain", tr("Microphone gain"),
                                 {i: f"+{10*i} dB" for i in range(3)})
            volume = card.capture_settings.get("mic_volume")
            if volume and not shared_volume:
                def hardware_percent(snap):
                    setting = snap.card.capture_settings.get("mic_volume")
                    return round(setting.value * 100 / 99) if setting and setting.value is not None else None
                self.level_slider(microphone_settings, tr("Input volume") + " · ALSA", 0,
                                  hardware_percent(snapshot),
                                  lambda snap: bool(audio.capture_choices(snap, "mic_volume")),
                                  lambda percent: self.capture_request("mic_volume", round(percent * 99 / 100)),
                                  focus_id="ae9-capture-alsa", read_disabled=True, read=hardware_percent)
            self.ae9_readbacks(microphone_settings, (
                ("mic_jack", tr("ACM 3.5 mm microphone jack")),
                ("phantom", tr("48 V phantom power · ALSA readback")),
            ), capture=True)
            crystal = box(V, 8, "capture-console")
            crystal.append(label("CrystalVoice", "ob-heading"))
            crystal.append(self.live_label(self.ae9_voice_status, "ob-subtle"))
            crystal.append(self.capture_effect_switch(snapshot, "voice", "CrystalVoice",
                                                       tr("Enables hardware voice processing.")))
            crystal.append(self.detail_grid([
                self.capture_effect_switch(snapshot, key, title, title)
                for key, title in (("echo", tr("Echo cancellation")),
                                   ("noise", tr("Noise reduction")), ("smart", tr("Smart Volume")))
            ], ((530, 3),)))
            for key, title in (("mic_eq", tr("Microphone equalization")), ("morph", tr("Voice morph"))):
                self.capture_control(crystal, snapshot, key, title)
            self.render_ae9_listen(microphone_settings, snapshot)
            details.append(self.detail_grid((microphone_settings, crystal), ((730, 2),)))
        else:
            settings = card.capture_settings if card else {}
            jack = settings.get("mic_jack")
            fields = column_flow(2)
            port = box(V, 6, "capture-console")
            port.append(label(tr("Jack"), "ob-value"))
            port.append(self.capture_read_only(tr("Mic/line jack · mic mode")))
            port.append(label((tr("Jack plugged in") if jack.value else tr("Jack unplugged"))
                              if jack else tr("Jack connection not observed"), "ob-subtle"))
            fields.append(port)
            gain = box(V, 6, "capture-console")
            self.capture_control(gain, snapshot, "mic_gain", tr("Microphone gain"), {
                0: "0 dB", 1: "+10 dB", 2: "+20 dB", 3: "+30 dB",
            })
            fields.append(gain)
            details.append(fields)
            detail = box(V, 8, "capture-console")
            voice_header = box(H, 8)
            voice_icon = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
            voice_icon.set_pixel_size(18)
            voice_icon.add_css_class("sbx-icon")
            voice_icon.set_valign(Gtk.Align.CENTER)
            voice_header.append(voice_icon)
            brand = box(V, 2)
            brand.set_hexpand(True)
            brand.append(label("CrystalVoice", "ob-heading"))
            voice_header.append(brand)
            detail.append(voice_header)
            def voice_status(snap):
                controls = snap.card.capture_settings if snap.card else {}
                master = controls.get("voice")
                if master is None:
                    return tr("State not observed")
                if not master.value:
                    return _p("masculine state", "Disabled")
                engaged = any(controls[key].value not in (False, "Off", "Neutral")
                              for key in ("echo", "noise", "smart", "mic_eq", "morph") if key in controls)
                if not engaged:
                    return tr("Master enabled · no effects requested")
                _, acquired, _, _, _ = self.capture_display(snap, "mic")
                if acquired and acquired[0] != 48000:
                    return tr("Reopening at 48 kHz is required")
                return tr("Setting active · 48 kHz")

            voice_header.append(self.live_label(voice_status, "ob-value", "ob-subtle"))
            detail.append(Gtk.Separator())
            effects = []
            for key, title, hint in (
                ("voice", "Voice Clarity", tr("Enables hardware voice processing.")),
                ("noise", tr("Noise reduction"), tr("Reduces ambient noise picked up by the microphone.")),
                ("echo", tr("Echo cancellation"), tr("Reduces echoes picked up by the microphone.")),
                ("smart", "Smart Volume", tr("Smooths out changes in microphone level.")),
            ):
                effects.append(self.capture_effect_switch(snapshot, key, title, hint))
            switches = self.detail_grid(effects[1:], ((530, 3),))
            detail.append(self.detail_grid((effects[0], switches), ((950, 2),), (1, 3)))
            presets = []
            for key, title, hint in (
                ("mic_eq", tr("Microphone equalization"), tr("Applies an equalizer preset to the microphone.")),
                ("morph", tr("Voice morph"), tr("Applies a voice morph preset.")),
            ):
                group = box(V, 6, "capture-choice")
                self.capture_control(group, snapshot, key, title, hint=hint)
                presets.append(group)
            detail.append(self.detail_grid(presets, ((420, 2),)))
            detail.append(self.live_label(lambda snap: (
                tr("Effects are remembered while Voice Clarity is off.")
                if (control := snap.card.capture_settings.get("voice") if snap.card else None)
                   and not control.value else tr("Voice processing applies to the compatible stream.")),
                "ob-subtle"))
            details.append(detail)
            details.append(label(tr("Hardware mic monitoring and 48 V are unavailable on the AE-7."), "ob-subtle"))
        if self.path_panel is None:
            self.path_panel = self.build_capture_signal_path()
            self.identity.append(self.path_panel)
        self.live_updates.append(self.path_update)
        self.meter_changed(initial=True)
        return sources, format_panel, levels, details


    def render_applications(self, snapshot, *, capture=False):
        applications = panel(tr("Connected application") if capture else "Applications en lecture")
        entries = snapshot.session.capture_apps if capture else displayed_playback_applications(snapshot.session)
        if not entries:
            applications.append(label(tr("No playback stream observed") if snapshot.session
                                      else tr("PipeWire session unavailable"), "ob-subtle"))
            return applications
        rows = []
        for index, entry in enumerate(entries):
            identity = box(H, 8)
            identity.append(application_image(entry, 28))
            detail = (tr("Source · {rate}").format(rate=rate_text(entry.rate))
                      if entry.rate else tr("Sample rate not observed"))
            if entry.media_name and entry.media_name != entry.title and sum(
                    item.title == entry.title for item in entries) > 1:
                detail = f"{entry.media_name} · {detail}"
            if sum((item.title, item.media_name, item.rate, item.destination) ==
                   (entry.title, entry.media_name, entry.rate, entry.destination) for item in entries) > 1:
                detail = tr("Stream {number} · {description}").format(number=index + 1, description=detail)
            identity.append(stat(entry.title, detail, translate_title=False))
            destination = (tr("Destination unconfirmed")
                           if not entry.sink_nodes and entry.destination == "Destination non confirmée"
                           else entry.destination)
            route = stat(tr("Input") if capture else tr("Stream destination"),
                         destination if capture else self.output_reading(snapshot, destination))
            route.set_tooltip_text(destination)
            knobs = box(V, 4)
            serial = entry.serial or (entry.target.serial if entry.target else None)
            def current(snapshot, target=entry.target):
                return audio.application_stream(snapshot, target) if snapshot else None

            def observed(snapshot, serial=serial, generation=snapshot.generation):
                if serial and snapshot.session and snapshot.generation == generation:
                    observed_apps = snapshot.session.capture_apps if capture else snapshot.session.applications
                    return next((item for item in observed_apps
                                 if item.serial == serial or (item.target and item.target.serial == serial)), None)

            def submit(value, lookup=current):
                stream = lookup(self.snapshot)
                if stream:
                    self.queue_request(stream.target, application="volume", value=value)

            def toggle(_button, lookup=current):
                stream = lookup(self.snapshot)
                if stream and stream.muted is not None:
                    self.queue_request(stream.target, application="mute", value=not stream.muted)

            mute = self.mute_button(toggle, "application")
            mute.set_name(f"audio-control-flux-mute-{serial}")
            self.capture_widgets.append((mute, lambda snap, lookup=current, observed_mute=entry.muted is not None: bool(lookup(snap) and observed_mute)))
            self.live_updates.append(lambda snap, button=mute, lookup=observed: self.set_mute_icon(
                button, stream.muted if (stream := lookup(snap)) else None, "application"))
            self.level_slider(knobs, tr("Application volume"), 0, entry.percent,
                              lambda snap, lookup=current, supported=bool(entry.volumes) and (capture or entry.muted is not None):
                                  bool(supported and lookup(snap)),
                              submit, focus_id=f"flux-volume-{serial}",
                              mute=mute, read_disabled=True, read=lambda snap, lookup=observed:
                              stream.percent if (stream := lookup(snap)) else None)
            info = box(V, 4)
            info.append(identity)
            info.append(route)
            group = self.detail_grid((info, knobs), ((390, 2),), (1, 1))
            group.add_css_class("mixer-app-row")
            rows.append(group)
        applications.append(self.detail_grid(rows, ((1450, 2),)))
        return applications

    def size_mixer_instruments(self):
        if not self.mixer_instruments:
            return
        height = self.get_height()
        width = min(panel.get_width() for panel, _, _, _ in self.mixer_instruments)
        compact = width <= 450 or height <= 850
        length = (max(130, min(180, round(height * (.18 if height <= 850 else .16))))
                  if compact else max(180, min(240, round(height * .14))))
        rail_width = 16 if compact else 22 if width >= 800 else 18
        headers = [instrument.get_first_child().get_first_child()
                   for _, instrument, _, _ in self.mixer_instruments]
        # Measure the actual caption/readout at their allocated widths,
        # independently from the previous row's height request.
        header_height = 0
        for header in headers:
            child = header.get_first_child()
            while child is not None:
                if child.get_width() > 0:
                    header_height = max(header_height, child.measure(V, child.get_width())[1])
                child = child.get_next_sibling()
        for header in headers:
            if header_height and header.get_size_request()[1] != header_height:
                header.set_size_request(-1, header_height)
        for _, instrument, scale, meter in self.mixer_instruments:
            spacing = 6 if compact else 12 if width >= 800 else 8
            if instrument.get_spacing() != spacing:
                instrument.set_spacing(spacing)
            if scale.get_size_request()[1] != length:
                scale.set_size_request(-1, length)
            slider = instrument.get_first_child()
            header = slider.get_first_child()
            if header.get_width() > 0:
                offset = header.measure(V, header.get_width())[1] + slider.get_spacing()
                if meter.get_margin_top() != offset:
                    meter.set_margin_top(offset)
            if meter.get_valign() != Gtk.Align.START:
                meter.set_valign(Gtk.Align.START)
            meter.size_vertical(length, rail_width)

    @staticmethod
    def mixer_instrument():
        instrument = box(H, 12, "mixer-instrument")
        instrument.set_halign(Gtk.Align.CENTER)
        instrument.set_valign(Gtk.Align.START)
        return instrument

    @staticmethod
    def align_mixer_strips(strips):
        strips = [strip for strip in strips if not strip.has_css_class("mixer-unavailable")]
        headings = [strip.get_first_child() for strip in strips]
        if not all(heading.get_width() > 0 for heading in headings):
            return
        # Measure each label at the width where GTK actually wraps it.
        height = max(sum(child.measure(V, heading.get_width())[1]
                         for child in (heading.get_first_child(), heading.get_last_child()))
                     + heading.get_spacing() for heading in headings)
        for heading in headings:
            if heading.get_size_request()[1] != height:
                heading.set_size_request(-1, height)
        # Measure the contents so that the requested height can also shrink
        # when descriptions wrap on fewer lines after a resize.
        height = 0
        for strip in strips:
            allocated, bounds = strip.compute_bounds(strip.get_parent())
            if not allocated:
                return
            content = round(bounds.get_height()) - strip.get_height()
            child = strip.get_first_child()
            while child is not None:
                content += child.measure(V, strip.get_width())[1]
                child = child.get_next_sibling()
                if child is not None:
                    content += strip.get_spacing()
            height = max(height, content)
        for strip in strips:
            if strip.get_size_request()[1] != height:
                strip.set_size_request(-1, height)

    def mixer_capture_strip(self, snapshot, key, title, panel):
        strip = box(V, 7, "mixer-strip")
        zxr = snapshot.card and snapshot.card.key == "zxr"
        if key == "line" and not (zxr or snapshot.card and snapshot.card.key == "ae9"):
            strip.append(stat(title, tr("Line input selection is not integrated")))
            strip.add_css_class("mixer-unavailable")
            return strip
        name, _, fmt, level, _ = self.capture_display(snapshot, key)
        heading = self.live_stat(title, lambda snap: self.capture_display(snap, key)[4])
        strip.append(heading)
        instrument = self.mixer_instrument()
        slider = box(V, 4)
        scale = self.capture_slider(slider, "Volume", "volume", 0, level[0] if level else None,
                                   source=key, vertical=True)
        instrument.append(slider)
        meter = MeterDisplay(self.capture_names(snapshot, key, vertical=True), DRAWING_AVAILABLE, vertical=True)
        instrument.append(meter)
        strip.append(instrument)
        self.mixer_instruments.append((panel, instrument, scale, meter))
        measure_state = label("", "ob-subtle")
        self.capture_summaries.append((key, meter, measure_state))
        strip.append(measure_state)

        caption = label(tr("Selected") if key == self.capture_key
                        else _p("select a source", "Select") if zxr else tr("Select input"))
        caption.set_xalign(.5)
        select = Gtk.Button(child=caption, valign=Gtk.Align.END, vexpand=True)
        select.update_property([Gtk.AccessibleProperty.LABEL], [
            f"{title} · {tr("selected") if key == self.capture_key else tr("select")}",
        ])
        select.add_css_class("playback-button")
        select.add_css_class("capture-choice")
        if key == self.capture_key:
            select.add_css_class("capture-selected")
        select.set_sensitive(bool(name or zxr and key in snapshot.card.capture_formats))
        if snapshot.card and snapshot.card.key == "ae9":
            def update_format(snap):
                _, _, encoding, _, _ = self.capture_display(snap, key)
                tooltip = tr("PCM format: {format}").format(format=encoding) if encoding else None
                if strip.get_tooltip_text() != tooltip:
                    strip.set_tooltip_text(tooltip)
            self.live_updates.append(update_format)
        elif fmt:
            strip.set_tooltip_text(tr("PCM format: {format}").format(format=fmt))
        select.connect("clicked", self.select_capture, key)
        self.capture_source_buttons[key] = select
        strip.append(select)
        return strip

    def render_mixer(self, snapshot):
        applications = self.bound_panel(self.render_applications, snapshot)
        playback = self.bound_panel(self.render_mixer_playback, snapshot)
        rec = self.bound_panel(self.render_mixer_capture, snapshot)
        channels = self.bound_panel(self.render_mixer_channels, snapshot)
        if snapshot.card and snapshot.card.key == "zxr" and "monitor" in snapshot.card.capture_settings:
            return applications, playback, rec, channels, self.render_mixer_listen(snapshot)
        return applications, playback, rec, channels

    def render_mixer_playback(self, snapshot):
        card, session = snapshot.card, snapshot.session
        target = snapshot.playback_target()
        playback = panel("Lecture")
        analog = box(V, 7, "mixer-strip")
        analog_heading = stat(tr("Analog"), display_text(selected_output(snapshot)))
        analog.append(analog_heading)
        instrument = self.mixer_instrument()
        slider = box(V, 4)
        volume = audio.playback_level(snapshot)

        def master(value):
            if target and target == self.ready_target:
                self.queue_request(target, percent=value)

        def mute_master(_button):
            if target and target == self.ready_target:
                self.toggle_analog_mute()

        mute = self.mute_button(mute_master, "sortie")
        mute.set_name("audio-control-sortie-mute")
        self.capture_widgets.append((mute, lambda snap: bool(
            target and target == self.ready_target and target.mute and audio.route_binding(target))))
        self.live_updates.append(lambda snap: self.set_mute_icon(
            mute, level[1] if (level := audio.playback_level(snap)) else None, "sortie"))
        scale = self.level_slider(slider, tr("Software volume") if audio.uses_pcm1(snapshot)
                          else tr("ALSA volume for the requested output") if (
                              card and card.key == "ae9" and not audio.ae9_session_level(snapshot))
                          else tr("ALSA master") if card and card.key == "zxr" else "Volume",
                          0, volume[0] if volume else None, bool(target and target.volume and audio.route_binding(target)),
                          master, vertical=True, focus_id="sortie-volume", mute=mute, read_disabled=True,
                          read=lambda snap: level[0] if (level := audio.playback_level(snap)) else None)
        self.master_mixer_scale = scale
        instrument.append(slider)
        meter = MeterDisplay(self.playback_channel_names(snapshot, vertical=True), DRAWING_AVAILABLE, vertical=True)
        instrument.append(meter)
        self.live_updates.append(lambda snap:
            self.update_meter_channels(meter, self.playback_channel_names(snap, vertical=True)))
        analog.append(instrument)
        if card and card.key in ("zxr", "ae9"):
            def hardware_master(snap):
                values = []
                if not snap.card:
                    return tr("Control not observed")
                if snap.card.key == "ae9":
                    raw = ae9_card.active_value(snap.card.settings, "master_volume")
                    if raw is not None:
                        values.append(tr("Raw level {value}").format(value=raw))
                elif len(snap.card.master_channels) == 2:
                    left, right = snap.card.master_channels
                    values.append(tr("Raw levels L {left} / R {right}").format(left=left, right=right))
                elif snap.card.master_channels:
                    values.append(tr("Raw level {value}").format(value=snap.card.master_channels[0]))
                enabled = (ae9_card.active_value(snap.card.settings, "master_switch")
                           if snap.card.key == "ae9" else snap.card.master_enabled)
                if enabled is not None:
                    values.append(tr("Switch on") if enabled else tr("Switch off"))
                return " · ".join(values) or tr("Control not observed")

            analog.append(self.live_stat(tr("ALSA hardware master"), hardware_master))
        self.mixer_instruments.append((playback, instrument, scale, meter))
        status = self.playback_measure_status()
        analog.append(status)
        self.playback_widgets.append((meter, status))
        optical = box(V, 7, "mixer-strip")
        optical_heading = stat("S/PDIF", session.optical_sink if session and session.optical_sink
                               else tr("Output unconfirmed"))
        optical.append(optical_heading)
        optical_instrument = self.mixer_instrument()
        optical_slider = box(V, 4)
        optical_mute = self.mute_button(self.toggle_optical_mute, "sortie")
        optical_mute.set_name("audio-control-spdif-mute")
        self.capture_widgets.append((optical_mute, self.optical_mute_available))
        self.live_updates.append(lambda snap: self.set_mute_icon(
            optical_mute, level[1] if (level := audio.optical_level(snap)) else None, "sortie"))
        digital = audio.optical_target(snapshot)
        value = audio.optical_level(snapshot)

        def adjust_optical(level):
            if digital and digital == self.ready_optical:
                self.queue_request(digital, percent=level)

        optical_scale = self.level_slider(
            optical_slider, "Volume", 0, value[0] if value else None,
            lambda snap: bool(digital and digital == self.ready_optical and audio.optical_level(snap)), adjust_optical,
            vertical=True, mute=optical_mute, focus_id="spdif-volume",
            read=lambda snap: (audio.optical_level(snap) or (None,))[0])
        if value:
            optical_scale.set_tooltip_text(self.optical_gain_hint(snapshot))
            self.live_updates.append(lambda snap: optical_scale.set_tooltip_text(self.optical_gain_hint(snap)))
        optical_meter = MeterDisplay((_p("left channel", "L"), _p("right channel", "R")), DRAWING_AVAILABLE, vertical=True)
        optical_instrument.append(optical_slider)
        optical_instrument.append(optical_meter)
        self.mixer_instruments.append((playback, optical_instrument, optical_scale, optical_meter))
        self.optical_display = optical_meter
        self.optical_meter_changed(initial=True)
        optical.append(optical_instrument)
        note = (tr("Software gain · balance preserved") if value else
                tr("Stereo PCM or software gain unconfirmed") if card and card.key == "zxr" else
                tr("Volume and balance are unavailable for this output"))
        optical.append(label(note, "ob-subtle"))
        outputs = self.detail_grid((analog, optical), ())
        outputs.set_valign(Gtk.Align.START)
        playback.append(outputs)

        self.mixer_strips = (analog, optical)
        return playback

    def render_mixer_capture(self, snapshot):
        card, session = snapshot.card, snapshot.session
        rec = panel("Enregistrement")
        zxr = card and card.key == "zxr"
        inputs_spec = (("mic", "Microphone"), ("line", tr("Line input")), ("what_u_hear", "What U Hear"))
        if card and card.key == "ae9":
            inputs_spec = (*inputs_spec[:2], ("optical", tr("Optical input")), inputs_spec[2])
        if zxr:
            inputs_spec = (inputs_spec[0], ("line", tr("DBpro RCA")), ("optical", tr("DBpro TOSLINK")), inputs_spec[2])
        strips = tuple(self.mixer_capture_strip(snapshot, key, title, rec) for key, title in inputs_spec)
        inputs = self.detail_grid(strips, ())
        inputs.add_css_class("mixer-capture-inputs")
        inputs.set_vexpand(False)
        rec.append(inputs)
        if session and session.capture_apps:
            rec.append(self.render_applications(snapshot, capture=True))
        rec.append(self.live_label(self.capture_source_note, "ob-subtle"))
        self.mixer_strips = (*self.mixer_strips[:2], *strips)
        return rec

    def render_mixer_channels(self, snapshot):
        card = snapshot.card
        target = snapshot.playback_target()
        channels = panel("Canaux analogiques")
        if card:
            self.render_balance(channels, snapshot, selected_output(snapshot), compact=True)
        if card and card.key == "ae9":
            names = audio.ae9_channel_names(snapshot)
            if names:
                def available(snap):
                    return audio.can_ae9_channels(snap, self.ready_target)

                for index, code in enumerate(names):
                    self.level_slider(channels, display_text(SPEAKER_NAMES[code]), 0, self.mixer_channel_level(snapshot, index),
                                      available, lambda value, code=code: self.queue_request(
                                          self.ready_target, channel_volume=(code, value)),
                                      focus_id=f"sortie-canal-{index}", read_disabled=True,
                                      read=lambda snap, i=index: self.mixer_channel_level(snap, i))
                reset = Gtk.Button(child=label(tr("Reset channels")), halign=Gtk.Align.START)
                reset.add_css_class("playback-button")
                reset.connect("clicked", lambda *_: self.queue_request(self.ready_target, trims=(100,) * len(names)))
                self.capture_widgets.append((reset, available))
                channels.append(reset)
            return channels
        gains = audio.playback_gains(snapshot)
        if target and target.volume and audio.route_binding(target) and gains is not None:
            channels.append(label(tr("Attenuation relative to the main volume"), "ob-subtle"))
            def balance_available(snap):
                return self.ready_target == target and audio.can_balance(snap, target)

            for index, title in enumerate((tr("Front left"), tr("Front right"))):
                self.level_slider(channels, title, 0, self.mixer_channel_level(snapshot, index), balance_available,
                                  lambda value, index=index: self.mixer_trim(target, index, value),
                                  focus_id=f"sortie-canal-{index}", read_disabled=True,
                                  read=lambda snap, i=index: self.mixer_channel_level(snap, i))
            reset = Gtk.Button(child=label(tr("Reset channels")), halign=Gtk.Align.START)
            reset.add_css_class("playback-button")
            reset.connect("clicked", lambda *_: self.queue_request(target, trims=(100, 100)))
            self.capture_widgets.append((reset, True))
            channels.append(reset)
        return channels

    def render_mixer_listen(self, snapshot):
        listen = panel("Retour d’écoute")
        listen.append(stat("Destination", display_text(selected_output(snapshot))))
        listen.append(self.live_stat(tr("Mic monitoring setting"), lambda snap:
            (tr("On") if setting.value else _p("feminine state", "Off"))
            if (setting := snap.card.capture_settings.get("monitor")) and type(setting.value) is bool
            else tr("Control not observed")))
        return listen

    @staticmethod
    def dsp_unavailable(setting):
        if setting and setting.value is None:
            return tr("Inactive · value unavailable") if setting.inactive else tr("Value unavailable")
        return None

    @classmethod
    def equalizer_status(cls, card):
        controls = card.settings if card else {}
        switch, scout = controls.get("eq_switch"), controls.get("sbx_scout")
        if not switch:
            return tr("Unavailable"), False, False
        if unavailable := cls.dsp_unavailable(switch):
            return unavailable, False, False
        view = ProcessingView.from_card(card)
        zxr = view.zxr
        if view.shows_effect_mode("Direct"):
            return tr("Suspended in Direct"), False, False
        path = (audio.requested_processing(card) == "DSP" if view.ae9 else
                audio.zxr_processed_output(card) if zxr else audio.equalizer_path(card))
        if scout and scout.value is True and not scout.inactive and path:
            return tr("Controlled by Scout Mode"), False, True
        if scout and scout.value is None and path:
            return tr("Processing unconfirmed"), False, False
        if switch.inactive:
            return tr("Inactive"), False, False
        if not path:
            return tr("Processing unconfirmed"), False, False
        if zxr or view.ae9:
            return (tr("Enabled in ALSA") if switch.value else tr("Disabled in ALSA")), bool(switch.value), False
        return (tr("Active") if switch.value else tr("Disabled")), bool(switch.value), False

    @staticmethod
    def treatment_switch(checked, active):
        track = box(H, 0, "treatment-switch")
        track.set_valign(Gtk.Align.CENTER)
        if active:
            track.add_css_class("active")
        thumb = box(H, 0, "treatment-thumb")
        thumb.set_hexpand(True)
        thumb.set_valign(Gtk.Align.CENTER)
        thumb.set_halign(Gtk.Align.END if checked else Gtk.Align.START)
        if checked is not None:
            track.append(thumb)
        return track

    @staticmethod
    def treatment_status(text, active):
        status = box(H, 5)
        dot = Gtk.Box(valign=Gtk.Align.CENTER)
        dot.add_css_class("sbx-status-dot")
        if active:
            dot.add_css_class("active")
        status.append(dot)
        status.append(label(text, "ob-value"))
        return status

    @staticmethod
    def sync_treatment_status(widget, text, active):
        dot = widget.get_first_child()
        if dot.has_css_class("active") != active:
            (dot.add_css_class if active else dot.remove_css_class)("active")
        caption = widget.get_last_child()
        if caption.get_label() != text:
            caption.set_label(text)

    @staticmethod
    def sync_treatment_switch(track, checked, active):
        if track.has_css_class("active") != active:
            (track.add_css_class if active else track.remove_css_class)("active")
        thumb = track.get_first_child()
        if thumb:
            thumb.set_halign(Gtk.Align.END if checked else Gtk.Align.START)

    @staticmethod
    def equalizer_band_label(band):
        return band.replace("kHz", " k").removesuffix("Hz")

    def equalizer_gain(self, key, title, snapshot, vertical=False):
        reading = snapshot.card.settings.get(key) if snapshot.card else None
        value = reading.value if reading else None
        group = box(V, 4)
        divisor = 10 if snapshot.card and snapshot.card.key == "zxr" else 1
        scale = Gtk.Scale.new_with_range(V if vertical else H, -12 * divisor, 12 * divisor, 1)
        gain_text = lambda gain: f"{gain / divisor:g}"
        scale.set_value(value if value is not None else 0)
        scale.set_draw_value(False)
        scale.set_opacity(1 if value is not None else 0)
        scale.set_name("audio-control-" + key)
        scale.add_css_class("ob-volume-fader")
        scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        scale_ref = scale.weak_ref()

        def announce(gain):
            if (slider := scale_ref()) is not None:
                description = ((self.dsp_unavailable(reading) or tr("Gain not observed")) if gain is None
                               else f"{gain_text(gain).replace('.', ',')} dB")
                slider.update_property([Gtk.AccessibleProperty.VALUE_TEXT], [description])

        announce(value)
        self.setting_widgets.append((scale, key))
        if vertical:
            group.add_css_class("eq-band")
            scale.add_css_class("eq-band-fader")
            scale.set_size_request(30, 95)
            scale.set_halign(Gtk.Align.CENTER)
            scale.set_inverted(True)
            self.eq_scales.append(scale)
            digits = 5 if divisor == 10 else 3
            entry = Gtk.Entry(halign=Gtk.Align.CENTER, width_chars=digits,
                              max_width_chars=digits, xalign=.5, input_purpose=Gtk.InputPurpose.NUMBER)
            entry.set_placeholder_text("—")
            entry.add_css_class("eq-band-value")
            entry.set_name("audio-control-entry-" + key)
            entry.update_property([Gtk.AccessibleProperty.LABEL], [tr("{band} · gain in dB").format(band=title)])
            if value is not None:
                entry.set_text(gain_text(value))
            self.setting_widgets.append((entry, key))

            def edited(field):
                slider = scale_ref()
                if slider is None:
                    return
                try:
                    candidate = (round(float(field.get_text().replace(",", ".")) * divisor)
                                 if divisor == 10 else int(field.get_text()))
                except (ValueError, OverflowError):
                    candidate = None
                if field.is_sensitive() and candidate is not None and -12 * divisor <= candidate <= 12 * divisor:
                    slider.set_value(candidate)
                field.set_text(gain_text(round(slider.get_value())))

            entry.connect("activate", edited)
            focus = Gtk.EventControllerFocus()
            focus.connect("leave", lambda controller: edited(controller.get_widget()))
            entry.add_controller(focus)
            group.append(entry)
            group.append(scale)
            caption = Gtk.Label(label=title)
            caption.add_css_class("eq-band-label")
            group.append(caption)
            show_value = lambda gain: entry.set_text(gain_text(gain))
        else:
            title_row = box(H, 4)
            caption = label(title, "ob-value")
            caption.set_hexpand(True)
            output = label("—" if value is None else f"{value / divisor:+g} dB", "ob-subtle")
            title_row.append(caption)
            title_row.append(output)
            group.append(title_row)
            group.append(scale)
            group.append(label(tr("Positive gain reduces headroom."), "ob-subtle"))
            show_value = lambda gain: output.set_label(f"{gain / divisor:+g} dB")
        if reading is not None:
            def show(gain):
                show_value(gain)
                announce(gain)

            self.bind_level_slider(scale, lambda gain: self.request_setting(key, gain), show,
                                   read=lambda snap:
                                   setting.value if snap.card and (setting := snap.card.settings.get(key)) else None)
        return group

    def detail_control(self, parent, snapshot, key, title, *, capture=False):
        readings = snapshot.card.capture_settings if capture else snapshot.card.settings
        reading = readings.get(key)
        if not reading:
            return
        if unavailable := self.dsp_unavailable(reading):
            parent.append(stat(title, unavailable))
            return
        setup = snapshot.card.key == "ae9" and key in ae9_card.SETUP_RANGES
        if not (setup or key in audio.ZXR_INTEGER_RANGES) or len(reading.choices) < 2:
            labels = {True: tr("Enabled"), False: _p("masculine state", "Off")} if type(reading.value) is bool else None
            if capture:
                self.capture_control(parent, snapshot, key, title, labels)
            else:
                self.setting_control(parent, snapshot, key, title, labels, analog=True)
            return
        field = box(V, 4)
        parent.append(field)
        multiplier = 10 if key == "sbx_bass_crossover" else 1
        step = ae9_card.SETUP_RANGES[key][2] if setup else 1
        reading_row = stat(title, f"{reading.value * multiplier:g}")
        field.append(reading_row)
        number = reading_row.get_last_child()
        scale = Gtk.Scale.new_with_range(H, reading.choices[0] / step, reading.choices[-1] / step, 1)
        scale.set_value(reading.value / step)
        scale.set_draw_value(False)
        scale.set_name(f"audio-control-{'capture-' if capture else ''}{key}")
        scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        scale.add_css_class("ob-volume-fader")
        allowed = audio.capture_choices if capture else audio.choices_for
        if capture:
            self.capture_widgets.append((scale, lambda snap: allowed(snap, key)))
            target = snapshot.capture_target("mic")

            def submit(value):
                if target:
                    self.capture_request(key, value, target)
        else:
            self.setting_widgets.append((scale, key))
            target = snapshot.playback_target()

            def submit(value):
                if target == self.ready_target:
                    self.request_setting(key, value * step)
        def read(snap):
            item = (snap.card.capture_settings if capture else snap.card.settings).get(key)
            return item.value // step if item and item.value is not None else None

        self.bind_level_slider(scale, submit, lambda value: number.set_label(f"{value * multiplier * step:g}"),
                               read=read)
        field.append(scale)

    @staticmethod
    def draw_equalizer(_area, cr, width, height, bands, pregain, applied):
        left, right, top, bottom = 32, width - 18, 8, height - 23
        if right <= left or bottom <= top:
            return

        valid = pregain is not None and all(gain is not None for gain in bands)
        curve = []
        if valid:
            for point in range(181):
                index = min(8, point // 20)
                fraction = point / 20 - index
                smooth = fraction * fraction * (3 - 2 * fraction)
                curve.append(bands[index] + (bands[index + 1] - bands[index]) * smooth + pregain)
        limit = max(12, math.ceil(max(map(abs, curve), default=0) / 6) * 6)
        middle = (top + bottom) / 2
        cr.set_font_size(11)
        colors = _area.get_root().colors
        muted, divider, accent = colors["muted"], colors["line"], colors["accent"]
        for frac in (0, .25, .5, .75, 1):
            y = top + (bottom - top) * frac
            cr.set_source_rgb(*(muted if frac == .5 else divider))
            cr.set_line_width(1.5 if frac == .5 else 1)
            cr.move_to(left, y)
            cr.line_to(right, y)
            cr.stroke()
            cr.set_source_rgb(*muted)
            db = round(limit * (1 - 2 * frac))
            cr.move_to(1, y + 4)
            cr.show_text(f"{db:+d}" if db else "0")

        for index, frequency in enumerate(audio.EQ_BANDS):
            x = left + (right - left) * index / 9
            cr.set_source_rgb(*divider)
            cr.set_line_width(1)
            cr.move_to(x, top)
            cr.line_to(x, bottom)
            cr.stroke()
            if width >= 480 or index % 2 == 0 or index == 9:
                cr.set_source_rgb(*muted)
                cr.move_to(x - 9, bottom + 16)
                cr.show_text(Overview.equalizer_band_label(frequency))

        if not curve:
            return
        coords = [(left + (right - left) * n / 180, middle - gain * (bottom - top) / (2 * limit))
                  for n, gain in enumerate(curve)]
        cr.move_to(*coords[0])
        for x, y in coords[1:]:
            cr.line_to(x, y)
        outline = cr.copy_path()
        cr.line_to(right, middle)
        cr.line_to(left, middle)
        cr.close_path()
        color = accent if applied else muted
        cr.set_source_rgba(*color, .12 if applied else .08)
        cr.fill()
        cr.append_path(outline)
        cr.set_source_rgb(*color)
        cr.set_line_width(2.4)
        if not applied:
            cr.set_dash((5, 4))
        cr.stroke()
        cr.set_dash(())

    def render_equalizer(self, snapshot):
        card = snapshot.card
        settings = card.settings if card else {}
        switch = settings.get("eq_switch")
        scout = settings.get("sbx_scout")
        view = ProcessingView.from_card(card)
        zxr = view.zxr
        direct = view.shows_effect_mode("Direct")
        checked = switch.value if switch else None
        status, active, scout_controls_eq = self.equalizer_status(card)

        main = box(V, 10, "ob-card", "overview-panel", "equalizer")
        header = box(H, 10)
        name = label(tr("Graphic equalizer"), "ob-heading")
        name.set_hexpand(True)
        header.append(name)
        badge = self.treatment_status(status, active)
        header.append(badge)
        main.append(header)

        face = box(H, 8)
        track = self.treatment_switch(checked, active)
        face.append(track)
        name = label(tr("Equalizer"))
        name.set_wrap(False)
        face.append(name)
        master = Gtk.Button(child=face, halign=Gtk.Align.START)
        master.add_css_class("playback-button")
        master.add_css_class("sbx-master")
        master.add_css_class("eq-master")
        if active:
            master.add_css_class("selected")
        master.update_property([Gtk.AccessibleProperty.LABEL], [tr("Equalizer")])
        if checked is not None:
            master.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if checked else Gtk.AccessibleTristate.FALSE),
            ])
        help_text.attach_help(master, "eq")
        master.connect("clicked", lambda *_: self.request_setting(
            "eq_switch", not self.snapshot.card.settings["eq_switch"].value))
        self.setting_widgets.append((master, "eq_switch"))

        def update_master(snap):
            text, active, _ = self.equalizer_status(snap.card)
            switch = snap.card.settings.get("eq_switch") if snap.card else None
            checked = switch.value if switch else None
            self.sync_treatment_status(badge, text, active)
            self.sync_treatment_switch(track, checked, active)
            (master.add_css_class if active else master.remove_css_class)("selected")
            master.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if checked else Gtk.AccessibleTristate.FALSE)])
        self.live_updates.append(update_master)

        local = box(V, 4)
        local.append(label(tr("Local profile"), "ob-value"))
        profile = Gtk.MenuButton(sensitive=False, child=select_face(tr("Unavailable")))
        profile.add_css_class("playback-select")
        local.append(profile)
        preset = box(V, 4)
        self.setting_control(preset, snapshot, "eq_preset", tr("Hardware preset"), analog=True)
        pregain = self.equalizer_gain("eq_pregain", tr("Pre-gain"), snapshot)
        flat = Gtk.Button(label=tr("Flatten"), halign=Gtk.Align.START)
        flat.add_css_class("playback-button")
        help_text.attach_help(flat, "eq", tr("Reset all ten bands to 0 dB and retain pre-gain."))
        flat.connect("clicked", lambda *_: self.request_setting("eq_flat", True))
        self.setting_widgets.append((flat, "eq_flat"))
        toolbar = self.detail_grid((master, local, preset, pregain, flat), ((740, 5), (410, 2)))
        toolbar.set_column_homogeneous(False)
        for button in (master, flat):
            button.set_hexpand(False)
            button.set_valign(Gtk.Align.CENTER)
        main.append(toolbar)

        bands = tuple(settings[key].value if key in settings else None for key in audio.EQ_BAND_KEYS)
        level = settings["eq_pregain"].value if "eq_pregain" in settings else None
        if level is not None and all(gain is not None for gain in bands):
            margin = label("", "eq-margin")

            def update_margin(snap):
                eq = snap.card.settings
                boost = (max(eq[key].value for key in audio.EQ_BAND_KEYS) + eq["eq_pregain"].value) / (10 if zxr else 1)
                warning = "eq-margin-warning"
                (margin.add_css_class if boost > 0 else margin.remove_css_class)(warning)
                margin.set_label(tr("Estimated maximum gain: +{gain:g} dB. Allow the same headroom on the input signal.").format(gain=boost) if boost > 0
                                 else tr("This model’s curve has no positive gain."))

            self.live_updates.append(update_margin)
            main.append(margin)
        def eq_note(snap):
            view = ProcessingView.from_card(snap.card)
            if view.shows_effect_mode("Direct"):
                return tr("Select DSP in Playback.")
            _, _, scout_controls = self.equalizer_status(snap.card)
            if scout_controls:
                return tr("Scout uses its own curve. Personal settings are saved.")
            scout = snap.card.settings.get("sbx_scout") if snap.card else None
            return tr("Scout Mode state unavailable. Equalizer settings are locked.") if self.dsp_unavailable(scout) else ""
        note = self.live_label(eq_note, "ob-subtle")
        self.live_updates.append(lambda snap: note.set_visible(bool(eq_note(snap))))
        main.append(note)

        console = box(V, 8, "capture-console", "eq-console")
        def curve_note(snap):
            controls = snap.card.settings if snap.card else {}
            if any(k not in controls or controls[k].value is None for k in audio.EQ_GAINS):
                return tr("Curve unavailable")
            if self.equalizer_status(snap.card)[1]:
                return tr("Enabled in ALSA") if zxr or view.ae9 else tr("Active processing")
            return tr("Stored settings")
        console.append(self.live_stat(tr("Estimated curve"), curve_note))
        if DRAWING_AVAILABLE:
            self.eq_chart = Gtk.DrawingArea(content_height=150, hexpand=True)
            def paint(area, cr, width, height):
                settings = self.snapshot.card.settings if self.snapshot.card else {}
                values = tuple(settings[key].value if key in settings else None for key in audio.EQ_BAND_KEYS)
                pregain = settings.get("eq_pregain")
                self.draw_equalizer(area, cr, width, height,
                                    tuple(value / (10 if zxr else 1) if value is not None else None for value in values),
                                    pregain.value / (10 if zxr else 1)
                                    if pregain and pregain.value is not None else None, self.equalizer_status(self.snapshot.card)[1])

            self.eq_chart.set_draw_func(paint)
            curve = (self.equalizer_status(card)[1], *(settings[k].value if k in settings else None
                                                      for k in audio.EQ_GAINS))

            def refresh_curve(snap):
                nonlocal curve
                current = (self.equalizer_status(snap.card)[1], *(snap.card.settings[k].value
                           if k in snap.card.settings else None for k in audio.EQ_GAINS))
                if current != curve:
                    curve = current
                    self.eq_chart.queue_draw()

            self.live_updates.append(refresh_curve)
            console.append(self.eq_chart)
        console.append(label(tr("Gain in dB · frequency in Hz. Interpolated across octaves."),
                             "ob-subtle"))
        main.append(console)
        faders = [self.equalizer_gain(key, self.equalizer_band_label(frequency), snapshot, vertical=True)
                  for key, frequency in zip(audio.EQ_BAND_KEYS, audio.EQ_BANDS)]
        main.append(self.detail_grid(faders, ((620, 10), (275, 5), (0, 2))))
        main.append(label(tr("The sliders can be adjusted with the keyboard. “Flatten” preserves pre-gain."),
                          "ob-subtle"))

        listening = panel("Profils d’écoute par modèle")
        listening.append(label(tr("Listening profiles unavailable."), "ob-subtle"))
        context = panel("Préréglages et sortie")
        context.append(stat("Configuration", display_text(selected_output(snapshot))))
        def preset_readback(snap):
            preset = snap.card.settings.get("eq_preset") if snap.card else None
            if not preset:
                return tr("Not observed")
            if zxr and preset.value == "Custom":
                return tr("Manual setting")
            return self.dsp_unavailable(preset) or preset.value

        context.append(self.live_stat(tr("Hardware setting read back") if zxr else tr("Last hardware preset"),
                                      preset_readback))
        context.append(label(tr("Manual adjustments can change the curve of the last preset."),
                             "ob-subtle"))
        return main, listening, context

    def sbx_state(self, snapshot):
        card = snapshot.card
        settings = card.settings if card else {}
        master = settings.get("sbx_master")
        scout = settings.get("sbx_scout")
        view = ProcessingView.from_card(card)
        path, zxr = view.reported, view.zxr
        direct = view.shows_effect_mode("Direct")
        enabled = (bool(master and master.value and not master.inactive and not direct)
                   if view.ae9 else view.shows_effect_mode("SBX"))
        scouting = bool(scout and scout.value and enabled)
        master_state = self.dsp_unavailable(master) or ("Direct" if direct else tr("Controlled by Scout Mode") if scouting else
                        _p("singular state", "Enabled in ALSA") if zxr and enabled else _p("singular state", "Active") if enabled else
                        _p("effect state", "Off") if path == "DSP" or zxr and master else
                        tr("Processing unconfirmed") if master else tr("State not observed"))
        if view.ae9 and master and master.value is not None and not master.inactive:
            master_state = tr("Enabled in ALSA") if master.value else tr("Disabled in ALSA")

        return master, scout, view, direct, enabled, scouting, master_state

    def render_sbx(self, snapshot):
        card = snapshot.card
        settings = card.settings if card else {}
        master, scout, view, direct, enabled, scouting, master_state = self.sbx_state(snapshot)
        zxr = view.zxr

        controls = panel("Réglages SBX")
        badge = self.treatment_status(master_state, enabled)
        controls.append(badge)
        toolbar = box(H, 8)
        text = label(tr("SBX effects"))
        checked = (master.value if card and card.key == "ae9" else enabled) if master and master.value is not None else None
        track = self.treatment_switch(checked, enabled)
        toolbar.append(track)
        toolbar.append(text)
        toggle = Gtk.Button(child=toolbar, halign=Gtk.Align.START, valign=Gtk.Align.END)
        toggle.add_css_class("playback-button")
        toggle.add_css_class("sbx-master")
        if enabled:
            toggle.add_css_class("selected")
        toggle.update_property([Gtk.AccessibleProperty.LABEL], [tr("SBX effects")])
        if master and master.value is not None:
            toggle.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if enabled else Gtk.AccessibleTristate.FALSE),
            ])
        help_text.attach_help(toggle, "sbx")
        toggle.connect("clicked", lambda *_: self.request_setting("sbx_master", not self.sbx_state(self.snapshot)[4]))
        self.setting_widgets.append((toggle, "sbx_master"))
        fields = box(V, 4)
        fields.append(label(tr("Processing profile"), "ob-value"))
        users = self.preferences.get("sbx_profiles", {})
        users = users if isinstance(users, dict) else {}
        builtins = {profile["name"]: profile for profile in sbx_profiles.BUILTIN}
        personal_names = users.keys() - builtins.keys() - {"custom"}
        profiles = builtins | {name: profile for name, profile in users.items() if name in personal_names}
        names = {"Default": tr("Default"), "Gaming": tr("Gaming"), "Movie": tr("Movie"),
                 "Music": tr("Music"), "Night": _p("preset", "Night"), "custom": tr("Manual settings")}

        previous_snap, variants = None, {}

        def profile_selection(snap):
            nonlocal previous_snap, variants
            settings = snap.card.settings if snap.card else {}
            if snap is not previous_snap:
                variants = {name: audio.profile_changes(snap, profile) for name, profile in profiles.items()}
                previous_snap = snap
            allowed = tuple(name for name, changes in variants.items() if changes)
            matches = tuple(name for name in allowed if all(
                settings[key].value == value for key, value in variants[name].items()))
            if self.sbx_profile_choice:
                target, name = self.sbx_profile_choice
                if target != snap.playback_target() or (name not in matches and not self.command_busy()):
                    self.sbx_profile_choice = None
                elif name in matches:
                    return name, allowed
            return next(iter(matches), "custom"), allowed

        selected, allowed = profile_selection(snapshot)
        profile = self.audio_select(tr("Processing profile"), selected, tuple(profiles), allowed,
                                    lambda key: names.get(key, key),
                                    lambda key: self.request_profile(key, profiles[key]), profile_selection)
        profile.set_name("audio-control-sbx-profile")
        self.capture_widgets.append((profile, lambda snap: bool(profile_selection(snap)[1])))
        fields.append(profile)
        reset = Gtk.Button(label=tr("Reset"), valign=Gtk.Align.END)
        reset.add_css_class("playback-button")
        reset.connect("clicked", lambda *_: self.request_profile("Default", profiles["Default"]))
        self.capture_widgets.append((reset, lambda snap: "Default" in profile_selection(snap)[1]))
        controls.append(self.detail_grid((toggle, fields, reset), ((530, 3), (300, 2)), (1, 2, 1)))
        def control_note(snap):
            _, scout, view, direct, _, scouting, _ = self.sbx_state(snap)
            if direct:
                return tr("Direct bypasses DSP. Switch back to DSP in Playback to adjust SBX.")
            if scouting:
                return (tr("Scout temporarily controls the equalizer and Smart Volume.") if view.ae9
                        else tr("Scout Mode controls processing. SBX settings are locked."))
            return self.dsp_unavailable(scout) or ""
        note = self.live_label(control_note, "ob-subtle")
        self.live_updates.append(lambda snap: note.set_visible(bool(control_note(snap))))
        controls.append(note)
        controls.append(label(tr("Values are preserved when SBX is disabled. SBC presets include their EQ curve."),
                              "ob-subtle"))

        engine = box(V, 8, "ob-card", "overview-panel")
        heading = box(H, 6)
        name = label("Acoustic Engine", "ob-heading")
        name.set_hexpand(True)
        heading.append(name)
        count = label("", "ob-subtle")
        heading.append(count)
        engine.append(heading)
        def engine_note(snap):
            _, _, view, _, enabled, _, _ = self.sbx_state(snap)
            return "" if enabled else tr("Processing unconfirmed.") if view.reported is None else tr("Effects suspended.")
        engine_status = self.live_label(engine_note, "ob-subtle")
        self.live_updates.append(lambda snap: engine_status.set_visible(bool(engine_note(snap))))
        engine.append(engine_status)
        effects = (
            ("surround", tr("Surround"), tr("Widens the soundstage and adds virtualization."), "audio-speakers-symbolic"),
            ("crystalizer", "Crystalizer", tr("Enhances detail, transients and contrast."), "starred-symbolic"),
            ("bass", tr("Bass"), tr("Boosts low frequencies according to the output."), "audio-volume-high-symbolic"),
            ("smart", tr("Smart Volume"), tr("Manages dynamics and listening mode."), "audio-x-generic-symbolic"),
            ("dialog", "Dialog+", tr("Enhances dialogue and voices."), "audio-input-microphone-symbolic"),
        )
        cards, active_effects, effect_widgets = [], [], {}
        for effect, title, description, icon in effects:
            toggle_key, level_key = f"sbx_{effect}_switch", f"sbx_{effect}_level"
            state = settings.get(toggle_key)
            level = settings.get(level_key)
            supported = bool(state) and (zxr or effect != "bass" or audio.bass_supported(snapshot))
            active = supported and enabled and state.value is True and not state.inactive
            if active:
                active_effects.append(title)
            tile = box(V, 8, "capture-console", "sbx-effect")
            if active:
                tile.add_css_class("selected")
            head = box(H, 8)
            image = Gtk.Image.new_from_icon_name(icon)
            image.set_pixel_size(22)
            image.add_css_class("sbx-icon")
            head.append(image)
            caption = box(V, 2)
            caption.append(label(title, "ob-value"))
            caption.append(self.treatment_status(
                self.dsp_unavailable(state) or (tr("Unavailable") if not supported else "Direct" if direct else
                tr("Controlled by Scout") if scouting and effect == "smart" else
                tr("Inactive") if state.inactive else
                _p("singular state", "Enabled in ALSA") if active and (zxr or view.ae9) else _p("singular state", "Active") if active else
                tr("Ready") if state.value else _p("effect state", "Off")), active,
            ))
            head.append(caption)
            tile.append(head)
            body = label(description, "ob-subtle")
            body.set_vexpand(True)
            body.set_valign(Gtk.Align.START)
            tile.append(body)
            slider = self.level_slider(tile, tr("Intensity ") + title, 0, level.value if level else None,
                              lambda snap, key=level_key: audio.choices_for(snap, key),
                              lambda value, key=level_key: self.request_setting(key, value),
                              focus_id=level_key, centered_readout=True,
                              read=lambda snap, key=level_key:
                              reading.value if snap.card and (reading := snap.card.settings.get(key)) else None)
            if unavailable := self.dsp_unavailable(level):
                slider.set_opacity(0)
                tile.append(label(unavailable, "ob-subtle"))
            ticks = box(H, 4)
            minimum = label("0", "meter-tick")
            minimum.set_hexpand(True)
            ticks.append(minimum)
            ticks.append(label("100", "meter-tick"))
            tile.append(ticks)
            action = Gtk.Button(label=tr("Unavailable") if not state or state.value is None else
                                tr("Disable") if state.value else tr("Enable"))
            action.add_css_class("playback-button")
            action.update_property([Gtk.AccessibleProperty.LABEL], [tr("Toggle {effect}").format(effect=title)])
            action.connect("clicked", lambda _, key=toggle_key:
                           self.request_setting(key, not self.snapshot.card.settings[key].value))
            effect_widgets[toggle_key] = (title, tile, caption.get_last_child(), action)
            self.setting_widgets.append((action, toggle_key))
            tile.append(action)
            if effect == "smart":
                self.setting_control(tile, snapshot, "sbx_smart_mode", tr("Smart Volume mode"),
                                     {"Normal": tr("Normal"), "Loud": tr("Loud"), "Night": _p("Smart Volume", "Night")}, analog=True)
            if zxr and effect == "bass":
                self.detail_control(tile, snapshot, "sbx_bass_crossover", tr("X-Bass cutoff (Hz)"))
            cards.append(tile)
        count.set_label(f"{len(active_effects)} / 5 {tr("requested") if zxr or view.ae9 else tr("active")}")
        effects_grid = self.detail_grid(cards, ((970, 5), (640, 2)))
        effects_grid.add_css_class("sbx-effects")
        engine.append(effects_grid)
        if not zxr and not view.ae9:
            engine.append(label(tr("Bass is available with headphones or stereo (2.0) speakers."), "ob-subtle"))

        details = Gtk.Expander(label=tr("Processing chain and personal profiles"))
        path = box(V, 8, "capture-console")
        path.append(label(tr("Processing chain"), "ob-heading"))
        stages = [stat(tr("Input"), tr("Playback stream")),
                  stat(tr("Effects"), " · ".join(active_effects) or (
                      tr("No effects selected") if enabled else tr("SBX bypassed") if master else tr("State not observed")
                  )),
                  stat(tr("Analog destination"), display_text(selected_output(snapshot)))]
        previous = None

        def update_effects(snap):
            nonlocal previous
            master, scout, view, direct, enabled, scouting, text = self.sbx_state(snap)
            readings = snap.card.settings if snap.card else {}
            state = (master, scout, view, tuple(readings.get(k) for k in effect_widgets),
                     audio.bass_supported(snap))
            if previous == state:
                return
            previous = state
            self.sync_treatment_status(badge, text, enabled)
            checked = (master.value if view.ae9 else enabled) if master and master.value is not None else None
            self.sync_treatment_switch(track, checked, enabled)
            (toggle.add_css_class if enabled else toggle.remove_css_class)("selected")
            toggle.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if enabled else Gtk.AccessibleTristate.FALSE)])
            active_titles = []
            for key, (title, tile, status, action) in effect_widgets.items():
                setting = readings.get(key)
                supported = bool(setting) and (view.zxr or key != "sbx_bass_switch" or audio.bass_supported(snap))
                active = supported and enabled and setting.value is True and not setting.inactive
                if active:
                    active_titles.append(title)
                (tile.add_css_class if active else tile.remove_css_class)("selected")
                text = self.dsp_unavailable(setting) or (
                    tr("Unavailable") if not supported else "Direct" if direct else
                    tr("Controlled by Scout") if scouting and key == "sbx_smart_switch" else
                    tr("Inactive") if setting.inactive else
                    _p("singular state", "Enabled in ALSA") if active and (view.zxr or view.ae9) else
                    _p("singular state", "Active") if active else
                    tr("Ready") if setting.value else _p("effect state", "Off"))
                self.sync_treatment_status(status, text, active)
                action.set_label(tr("Unavailable") if not setting or setting.value is None else
                                 tr("Disable") if setting.value else tr("Enable"))
            count.set_label(f"{len(active_titles)} / 5 {tr('requested') if view.zxr or view.ae9 else tr('active')}")
            stages[1].get_last_child().set_label(" · ".join(active_titles) or (
                tr("No effects selected") if enabled else tr("SBX bypassed") if master else tr("State not observed")))

        self.live_updates.append(update_effects)
        path.append(self.detail_grid(stages, ((620, 3),)))
        personal = box(V, 5)
        personal.append(label(tr("Current settings"), "ob-heading"))
        personal.append(self.live_stat(tr("Profile"), lambda snap: names.get(
            key, key) if (key := profile_selection(snap)[0]) else tr("Manual settings")))
        name_entry = Gtk.Entry(placeholder_text=tr("Profile name"), max_length=64)
        personal.append(name_entry)
        feedback = label("", "ob-subtle")
        save = Gtk.Button(label=tr("Save SBX profile"))
        save.add_css_class("playback-button")
        save.connect("clicked", lambda *_: self.save_profile(name_entry.get_text(), feedback))
        self.capture_widgets.append((save, lambda snap: self.preferences_writable and bool(profile_selection(snap)[1])))
        personal.append(save)
        remove = Gtk.Button(label=tr("Remove personal profile"), halign=Gtk.Align.START)
        remove.add_css_class("playback-button")

        def remove_profile(_):
            selected, _ = profile_selection(self.snapshot)
            if selected not in personal_names or self.command_busy():
                return
            remaining = {name: profile for name, profile in users.items() if name != selected}
            if self.save_preference("sbx_profiles", remaining):
                self.sbx_profile_choice = None
                self.render(self.snapshot, force=True)
            else:
                feedback.set_label(tr("Could not remove the profile."))

        remove.connect("clicked", remove_profile)

        def update_remove(snap):
            selected, _ = profile_selection(snap)
            remove.set_sensitive(self.preferences_writable and selected in personal_names and not self.command_busy())

        self.live_updates.append(update_remove)
        personal.append(remove)
        personal.append(feedback)
        path.append(personal)
        details.set_child(path)
        controls.append(details)
        games = panel("Profils de jeux")
        games.append(label(tr("Game profiles are not available yet."), "ob-subtle"))
        return controls, engine, games

    def request_profile(self, name, profile):
        changes = audio.profile_changes(self.snapshot, profile) if self.ready_target else None
        if not changes or self.command_busy():
            return
        self.sbx_profile_choice = self.ready_target, name
        if any(self.snapshot.card.settings[key].value != value for key, value in changes.items()):
            expected = {"mint_expected": audio.ae9_dsp_basis(self.snapshot)} if self.ready_target.model == "ae9" else {}
            self.queue_request(self.ready_target, profile=profile, **expected)
        else:
            for update in self.live_updates:
                update(self.snapshot)

    def save_profile(self, name, feedback):
        name = name.strip()
        reserved = {"custom", *(item["name"] for item in sbx_profiles.BUILTIN)}
        users = self.preferences.get("sbx_profiles", {})
        users = users if isinstance(users, dict) else {}
        if not name or name in reserved or name in users or not name.isprintable():
            feedback.set_label(tr("Choose a unique profile name."))
            return
        if not self.ready_target or not self.snapshot.card:
            return
        settings = self.snapshot.card.settings
        try:
            profile = {"name": name, "fx": {
                title: [settings[f"sbx_{key}_switch"].value, settings[f"sbx_{key}_level"].value]
                for key, title in audio.SBX_EFFECTS.items()
            }, "sv_mode": settings["sbx_smart_mode"].value, "eq_on": settings["eq_switch"].value,
                "eq_preset": settings["eq_preset"].value,
                "eq": [settings[key].value for key in ("eq_pregain", *audio.EQ_BAND_KEYS)]}
        except KeyError:
            feedback.set_label(tr("Some profile controls could not be read."))
            return
        if (any(value is None for pair in profile["fx"].values() for value in pair)
                or any(value is None for value in profile["eq"])
                or any(profile[key] is None for key in ("sv_mode", "eq_on", "eq_preset"))):
            feedback.set_label(tr("Some profile controls could not be read."))
            return
        if self.save_preference("sbx_profiles", dict(users, **{name: profile})):
            self.render(self.snapshot, force=True)
            self.sbx_profile_choice = self.ready_target, name
            for update in self.live_updates:
                update(self.snapshot)
        else:
            feedback.set_label(tr("Could not save the profile."))

    def scout_shortcut_value(self, key, values):
        value = self.preferences.get(key)
        return value if isinstance(value, str) and value in values else next(iter(values))

    def scout_focus_changed(self, *_):
        if not self.is_active():
            self.scout_keycode = None

    def scout_key_released(self, _controller, _keyval, keycode, _state):
        if self.scout_keycode == keycode:
            self.scout_keycode = None

    def scout_key_pressed(self, controller, keyval, keycode, state):
        if self.scout_keycode == keycode:
            return True
        if self.preferences.get("scout_shortcut") is not True or not self.ready_target:
            return False
        focus = self.get_focus()
        if (isinstance(focus, (Gtk.Editable, Gtk.Range, Gtk.MenuButton))
                or (focus and (focus.get_ancestor(Gtk.Popover) or focus.get_ancestor(Gtk.MenuButton)))):
            return False
        modifiers = self.scout_shortcut_value("scout_modifiers", SCOUT_MODIFIERS)
        key = self.scout_shortcut_value("scout_key", SCOUT_KEYS)
        if (state & Gtk.accelerator_get_default_mod_mask()) != SCOUT_MODIFIERS[modifiers]:
            return False
        if chr(Gdk.keyval_to_unicode(keyval)).upper() != key:
            event = controller.get_current_event() if controller and key.isdigit() else None
            if not isinstance(event, Gdk.KeyEvent):
                return False
            mapped, entries, keyvals = self.get_display().map_keycode(keycode)
            if not mapped or not any(entry.group == event.get_layout()
                                     and chr(Gdk.keyval_to_unicode(symbol)) == key
                                     for entry, symbol in zip(entries, keyvals)):
                return False
        choices = audio.choices_for(self.snapshot, "sbx_scout")
        if not choices or self.command_busy():
            return False
        self.scout_keycode = keycode
        self.toggle_scout()
        return True

    def toggle_scout(self, *_):
        card = self.snapshot.card if self.snapshot else None
        reading = card.settings.get("sbx_scout") if card else None
        if reading is not None and reading.value is not None:
            self.request_setting("sbx_scout", not reading.value)

    def scout_shortcuts(self, snapshot):
        section = panel("Raccourci clavier")
        check = Gtk.CheckButton(label=tr("Enable shortcut"))
        check.set_active(self.preferences.get("scout_shortcut") is True)
        check.set_sensitive(self.preferences_writable)
        section.append(check)
        check_ref = check.weak_ref()
        choices = []
        feedback = label("", "ob-subtle")

        def change(key, value):
            if self.save_preference(key, value):
                self.render(self.snapshot)
            else:
                feedback.set_label(tr("Could not save the shortcut."))
                control = check_ref()
                if key == "scout_shortcut" and control is not None:
                    control.handler_block(toggled)
                    control.set_active(self.preferences.get(key) is True)
                    control.handler_unblock(toggled)

        toggled = check.connect("toggled", lambda button: change("scout_shortcut", button.get_active()))
        for key, title, values in (("scout_modifiers", tr("Modifiers"), tuple(SCOUT_MODIFIERS)),
                                   ("scout_key", tr("Key"), SCOUT_KEYS)):
            field = box(V, 6)
            field.append(label(title, "ob-value"))

            def read(_, key=key, values=values):
                return self.scout_shortcut_value(key, values), values if check.get_active() else ()

            widget = self.audio_select(title, self.scout_shortcut_value(key, values), values, values,
                                       display_text, lambda value, key=key: change(key, value), read)
            field.append(widget)
            choices.append(field)
            self.live_updates.append(lambda _snap, widget=widget:
                                     widget.set_sensitive(self.preferences_writable and check.get_active()))
        section.append(self.detail_grid(choices, ((345, 2),)))
        readout = box(H, 8, "scout-key-readout")
        title = label(tr("Assigned shortcut"), "ob-subtle")
        title.set_hexpand(True)
        readout.append(title)
        readout.append(self.live_label(lambda _:
            f"{display_text(self.scout_shortcut_value('scout_modifiers', SCOUT_MODIFIERS))} + "
            f"{self.scout_shortcut_value('scout_key', SCOUT_KEYS)}", "scout-chip"))
        section.append(readout)
        section.append(label(tr("The shortcut works when Open Blaster has keyboard focus and the cursor is outside a text field."), "ob-subtle"))
        section.append(feedback)
        return section

    @staticmethod
    def scout_status_row(title, value):
        row = box(H, 8, "scout-status-row")
        name = label(title, "ob-subtle")
        name.set_hexpand(True)
        row.append(name)
        if isinstance(value, str):
            value = label(value, "ob-value")
            value.set_xalign(1)
        row.append(value)
        return row

    def scout_state(self, snapshot):
        card = snapshot.card
        controls = card.settings if card else {}
        reading, master = (controls.get(key) for key in ("sbx_scout", "sbx_master"))
        value = bool(reading and reading.value)
        view = ProcessingView.from_card(card)
        zxr = view.zxr
        direct = view.shows_effect_mode("Direct")
        enabled = bool(master and master.value and (card.processing == "DSP · SBX actif"
                       or view.ae9 and not master.inactive and not direct
                       or zxr and view.requested == "SBX"))
        active = value and not reading.inactive and (not direct if zxr else enabled)
        if not reading:
            state, note = tr("Unavailable"), tr("The Scout Mode control was not observed.")
        elif reading.value is None:
            state = self.dsp_unavailable(reading)
            note = tr("The ALSA control is present. The command needs a readable value.")
        elif direct:
            state, note = tr("Unavailable (Direct)"), tr("Scout Mode is unavailable in Direct mode.")
        elif reading.inactive:
            state, note = tr("Inactive"), tr("The saved value is readable. The ALSA control is inactive.")
        elif card.key == "ae9":
            state = tr("Enabled in ALSA") if reading.value else tr("Disabled in ALSA")
            note = tr("Scout temporarily controls the equalizer and Smart Volume.")
        elif zxr and active and not enabled:
            state = _p("singular state", "Enabled in ALSA")
            note = tr("Scout is still requested. You can turn it off if the output is confirmed.")
        elif master and master.value is False:
            state, note = tr("SBX off"), tr("Enable the master switch in SBX effects to use Scout.")
        elif not enabled:
            state, note = tr("Processing unconfirmed"), tr("The output and processing mode must be confirmed.")
        else:
            state = (_p("singular state", "Enabled in ALSA") if zxr else _p("singular state", "Active")) if active else _p("masculine state", "Disabled")
            note = (tr("Scout temporarily controls the equalizer and Smart Volume.") if audio.choices_for(snapshot, "sbx_scout")
                    else tr("Controls are waiting for confirmation of the output and processing mode."))

        return reading, master, view, value, direct, enabled, active, state, note

    def render_scout(self, snapshot):
        card = snapshot.card
        reading, master, view, value, direct, enabled, active, state, note = self.scout_state(snapshot)
        zxr = view.zxr
        scout = box(V, 10, "ob-card", "overview-panel", "scout-hero")
        if active:
            scout.add_css_class("active")
        header = box(H, 8)
        title = label("Scout Mode", "ob-heading")
        title.set_hexpand(True)
        header.append(title)
        badge = self.treatment_status(state, active)
        header.append(badge)
        scout.append(header)
        illustration = box(V, 8, "scout-illustration")
        dial = scout_dial(active)
        ripple = dial.get_last_child()
        self.radar = ripple.weak_ref() if hasattr(ripple, "sync_radar") else None
        illustration.append(dial)
        copy = box(V, 8, "scout-description")
        copy.set_valign(Gtk.Align.CENTER)
        toggle = Gtk.Button(child=label(tr("Scout Mode unavailable") if not reading or reading.value is None
                                       else tr("Disable Scout Mode") if value else tr("Enable Scout Mode")),
                            halign=Gtk.Align.START)
        toggle.add_css_class("playback-button")
        toggle.add_css_class("scout-toggle")
        toggle.set_name("audio-control-sbx-scout")
        if active:
            toggle.add_css_class("capture-selected")
        if reading and reading.value is not None:
            toggle.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE),
            ])
        help_text.attach_help(toggle, "scout")
        toggle.connect("clicked", self.toggle_scout)
        self.setting_widgets.append((toggle, "sbx_scout"))
        copy.append(toggle)
        feature = self.detail_grid((illustration, copy), ((530, 2),), (2, 3))
        feature.set_column_spacing(0)
        feature.set_row_spacing(0)
        feature.add_css_class("scout-feature")
        scout.append(feature)
        notice = label(note, "ob-subtle")
        scout.append(notice)

        treatments = panel("Traitements de lecture")
        treatments.append(label(tr("Scout uses the SBX master switch and temporarily takes over EQ and Smart Volume."),
                                "ob-subtle"))
        eq_state, eq_active, scout_eq = self.equalizer_status(card)
        sbx_state = self.dsp_unavailable(master) or ((_p("plural state", "Enabled in ALSA") if zxr or view.ae9 else _p("plural state", "Active")) if enabled
                     else _p("alternate wording", "Unavailable") if direct or not master else _p("plural state", "Disabled"))
        badges = []
        for title, text, on in (
            ("Scout Mode", state, active),
            (tr("Equalizer"), eq_state, scout_eq or eq_active),
            (tr("SBX effects"), sbx_state, enabled),
        ):
            status = self.treatment_status(text, on)
            badges.append(status)
            treatments.append(self.scout_status_row(title, status))
        previous_state = active

        def update(snap):
            nonlocal previous_state
            reading, master, view, value, direct, enabled, active, state, note = self.scout_state(snap)
            self.sync_treatment_status(badge, state, active)
            if notice.get_label() != note:
                notice.set_label(note)
            if previous_state != active:
                previous_state = active
                dial.set_active(active)
                (scout.add_css_class if active else scout.remove_css_class)("active")
                self.sync_path_visibility()
            (toggle.add_css_class if active else toggle.remove_css_class)("capture-selected")
            text = (tr("Scout Mode unavailable") if not reading or reading.value is None
                    else tr("Disable Scout Mode") if value else tr("Enable Scout Mode"))
            if toggle.get_child().get_label() != text:
                toggle.get_child().set_label(text)
            toggle.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE)])
            eq_state, eq_active, scout_eq = self.equalizer_status(snap.card)
            sbx_state = self.dsp_unavailable(master) or (
                (_p("plural state", "Enabled in ALSA") if view.zxr or view.ae9 else _p("plural state", "Active")) if enabled
                else _p("alternate wording", "Unavailable") if direct or not master else _p("plural state", "Disabled"))
            for status, text, on in zip(badges, (state, eq_state, sbx_state),
                                        (active, scout_eq or eq_active, enabled)):
                self.sync_treatment_status(status, text, on)

        self.live_updates.append(update)
        treatments.append(label(tr("When Scout is turned off, the driver restores EQ and Smart Volume."), "ob-subtle"))

        availability = panel("Disponibilité")
        for title, value in (
            (tr("Selected card"), card.name.removeprefix("Sound Blaster ") if card else tr("Not identified")),
            (tr("Analog output"), display_text(selected_output(snapshot))),
            (tr("Manufacturer feature"), tr("Documented")),
            (tr("Linux support"), tr("ALSA control observed") if reading else tr("Control not observed")),
        ):
            availability.append(self.scout_status_row(title, value))
        references = Gtk.Expander(label=tr("Creative references"))
        links = box(V, 3)
        if card and card.key in ("ae7", "ae9"):
            article = {"ae7": "200221", "ae9": "200213"}[card.key]
            links.append(Gtk.LinkButton(uri=f"https://support.creative.com/kb/ShowArticle.aspx?sid={article}",
                                        label=tr("Product guide"), halign=Gtk.Align.START))
        links.append(Gtk.LinkButton(
            uri="https://files.creative.com/manualdn/Manuals/TSD/14190/qfWrGlGToW/"
                "Sound%20Blaster%20Command%20Software%20Guide.pdf",
            label=tr("Sound Blaster Command guide"), halign=Gtk.Align.START))
        references.set_child(links)
        availability.append(references)
        panels = scout, self.scout_shortcuts(snapshot), treatments, availability
        for section in panels:
            section.add_css_class("scout-panel")
        return panels

    def help_key_pressed(self, _controller, keyval, _keycode, state):
        if keyval != Gdk.KEY_F1 or state & Gtk.accelerator_get_default_mod_mask():
            return False
        focus = self.get_focus()
        while focus and not getattr(focus, "help_topic", None):
            focus = focus.get_parent()
        self.open_help(focus.help_topic if focus else None)
        return True

    def open_help(self, topic=None):
        self.show_page("help")
        search, filter_help = self.help_search, self.help_filter
        if search is None or filter_help is None:
            return
        search.set_text("")
        filter_help(search)
        if topic in self.help_entries:
            item = self.help_entries[topic]
            item.set_expanded(True)
            item.grab_focus()
        else:
            search.grab_focus()

    def clear_help(self):
        self.help_entries.clear()
        self.help_search = self.help_filter = None

    def render_help(self):
        contents = box(V, 16)
        contents.set_hexpand(True)
        guide = panel("Guide d’Open Blaster")
        field = box(V, 4)
        field.set_hexpand(True)
        field.append(label(tr("Search help"), "ob-value"))
        search = Gtk.SearchEntry(placeholder_text=tr("E.g. Direct, 48 V, game profile, AE-7"), width_chars=14)
        search.add_css_class("help-search")
        field.append(search)
        toolbar = box(H, 8)
        toolbar.append(field)
        clear = Gtk.Button(label=tr("Clear search"), valign=Gtk.Align.END)
        clear.add_css_class("playback-button")
        clear.connect("clicked", lambda *_: (search.set_text(""), search.grab_focus()))
        toolbar.append(clear)
        guide.append(toolbar)
        count = label("", "ob-subtle")
        guide.append(count)
        contents.append(guide)
        groups, matches = [], []
        self.help_search = search
        self.help_entries = {}
        for heading, topics in help_text.groups():
            group = panel(heading)
            entries = []
            for key, title, page, body in topics:
                summary = label(title, "help-summary")
                summary.set_max_width_chars(38)
                topic = Gtk.Expander(label_widget=summary)
                topic.add_css_class("help-topic")
                detail = box(V, 8, "help-topic-body")
                detail.append(label(body))
                action = Gtk.Button(label=tr("Open related tab"), halign=Gtk.Align.START)
                action.add_css_class("playback-button")
                if page in self.nav_buttons:
                    action.connect("clicked", lambda _, page=page: self.show_page(page))
                else:
                    action.set_label(tr("Tab unavailable"))
                    action.set_sensitive(False)
                detail.append(action)
                topic.set_child(detail)
                group.append(topic)
                self.help_entries[key] = topic
                entries.append((topic, help_text.search_key(f"{heading} {title} {body}")))
            groups.append(group)
            matches.append(entries)
        grid = self.detail_grid(groups, ((1780, 4), (1300, 3), (800, 2)))
        grid.add_css_class("help-grid")
        contents.append(grid)

        def filter_help(entry):
            words = help_text.search_key(entry.get_text()).split()
            total = 0
            for group, entries in zip(groups, matches):
                group_count = 0
                for item, text in entries:
                    found = all(word in text for word in words)
                    item.set_visible(found)
                    item.set_expanded(bool(words and found))
                    group_count += found
                group.set_visible(bool(group_count))
                total += group_count
            count.set_label(_n("{count} topic available", "{count} topics available", total).format(count=total)
                            if total else tr("No topics match this search."))

        self.help_filter = filter_help
        search.connect("changed", filter_help)
        filter_help(search)
        return contents

    def render_encoder(self, snapshot):
        card, session = snapshot.card, snapshot.session
        encoder = panel("Encodage temps réel")
        encoder.append(stat("Format", "Dolby Digital / DTS"))
        encoder.append(label(tr("Encoding control is not integrated for AE-7.") if card and card.key == "ae7"
                             else tr("Encoding capability is not confirmed."), "ob-subtle"))
        route = panel("Conditions de sortie")
        route.append(stat(tr("Optical output"), session.optical_sink if session and session.optical_sink
                          else tr("No confirmed route")))
        signal = panel("Chemin du signal envisagé")
        signal.append(stat(tr("Encoded stream"), tr("No output")))
        signal.append(stat("Destination", tr("S/PDIF optical output")))
        support = panel("Prise en charge")
        support.append(stat("Carte", card.name if card else tr("Not identified")))
        support.append(stat("DTS Neo:PC", tr("Unavailable")))
        return encoder, route, signal, support

    def read_preferences(self):
        try:
            data = json.loads(self.preferences_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError(tr("Invalid preferences format"))
        for key, choices in (
            ("language", ("system", "fr", "en")), ("theme", THEMES), ("meter_rate", METER_INTERVALS), ("motion", ("system", "reduce")),
            ("startup", ("overview", "last")), ("last_page", NAV_PAGES.values()),
            ("scout_modifiers", SCOUT_MODIFIERS), ("scout_key", SCOUT_KEYS),
        ):
            value = data.get(key)
            if not isinstance(value, str) or value not in choices:
                data.pop(key, None)
        if type(data.get("scout_shortcut")) is not bool:
            data.pop("scout_shortcut", None)
        return data

    def load_preferences(self):
        try:
            return self.read_preferences()
        except (OSError, ValueError):
            LOG.warning(tr("Could not read Open Blaster preferences."))
            return {}

    def save_preference(self, key, value, *, card_key=None, expected=None):
        if not self.preferences_writable:
            return False
        name = None
        try:
            current = self.read_preferences()
            if expected is not None and current.get(key, {}) != expected:
                return False
            if card_key and key == "capture_inputs":
                inputs = current.get(key)
                updated = {**current, key: {**(inputs if isinstance(inputs, dict) else {}), card_key: value}}
            else:
                updated = rates.update_card(current, card_key, key, value) if card_key else {**current, key: value}
            self.preferences_file.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.preferences_file.parent,
                                    delete=False) as file:
                name = Path(file.name)
                json.dump(updated, file, ensure_ascii=False, indent=2)
            name.replace(self.preferences_file)
        except (OSError, ValueError):
            if name:
                name.unlink(missing_ok=True)
            LOG.warning(tr("Could not save Open Blaster preferences."))
            return False
        self.preferences = updated
        return True

    def restore_zxr_rate(self, snapshot):
        core = snapshot.core_generation
        if audio.uses_pcm1(snapshot) or (snapshot.session and snapshot.session.default_output == "optique"):
            # Returning to PCM 0 later is not a new session startup.
            self.rate_core = core
            return
        if (not self.preferences_writable or core is None or core == self.rate_core
                or self.snapshot is not snapshot or not self.ready_target
                or snapshot.playback_target() != self.ready_target or not snapshot.clock_observation
                or not snapshot.rate_policy):
            return
        # A card invalidation can change the target generation without a new Core.
        # Consume this opportunity even when someone else controls the clock.
        self.rate_core = core
        if self.command_busy() or self.rate_draft or self.rate_preview:
            return
        pref = snapshot.rate_policy.preference
        if audio.startup_rate_plan(snapshot, pref):
            self.queue_request(self.ready_target, rate=pref, approved_plan=audio.rate_consent(snapshot, pref),
                               restoring=True)

    def zxr_rate_summary(self, snapshot):
        policy, session = snapshot.rate_policy, snapshot.session
        clock = session.graph_clock if session else None
        quantum = (tr("forced {quantum}").format(quantum=clock.forced_quantum)
                   if clock else tr("not observed"))
        nominal = (tr("PipeWire nominal quantum · {quantum}").format(quantum=clock.quantum)
                   if clock and clock.quantum else None)
        pcm = (tr("PCM read back · {rate}").format(rate=rate_text(snapshot.card.pcm[0]))
               if snapshot.card.pcm else None)
        if audio.uses_pcm1(snapshot):
            reason = tr("Apply is unavailable: rate and quantum controls are unverified on PCM 1.")
            if clock and (clock.forced_rate or clock.forced_quantum) and not snapshot.clock_owner:
                reason += tr(" External or inherited override preserved.")
            readback = [reason, tr("PipeWire quantum read back · {quantum}").format(quantum=quantum)]
            if nominal:
                readback.append(nominal)
            if pcm:
                readback.append(pcm)
            return "\n".join(readback)
        if not policy:
            return tr("Persistent configuration unavailable.")
        saved = policy.preference
        mode = audio.requested_processing(snapshot.card)
        supported = audio.playable_now(snapshot.card, 2, mode)
        limit = rate_text(max(supported)) if supported else tr("not observed")
        state = (tr("Authorization needs renewal") if saved.rate is not None and not policy.scope else
                 tr("Persistent management authorized") if policy.scope else tr("Management disabled"))
        if not clock:
            return tr("{state} · clock unconfirmed").format(state=state)
        requested = self.rate_preference(snapshot)
        proposal = audio.rate_consent(snapshot, requested)
        plan = proposal.plan if requested.rate is not None or self.rate_draft else None
        if policy.pending_removal:
            state = tr("Authorization revoked · file removal still pending")
        elif self.rate_draft and plan:
            state += tr(" · change needs confirmation")
        lines = [state, tr("{mode} · limit {rate} · quantum {quantum}").format(mode=mode or tr('Unknown mode'), rate=limit, quantum=quantum)]
        if nominal:
            lines.append(nominal)
        if requested.rate is not None:
            lines.append(tr("Requested · {rate} · quantum {quantum}").format(
                rate=rate_text(requested.rate) if requested.rate else tr("Automatic"),
                quantum=requested.quantum or tr("Automatic")))
        active_quantum = clock.forced_quantum or clock.quantum or 0
        warning = self.zxr_quantum_warning(snapshot, plan or rates.RatePlan(0, requested.quantum or active_quantum))
        if warning:
            lines.append(warning)
        if pcm:
            lines.append(pcm)
        if mode in ("DSP", "SBX") and (reason := audio.zxr_processing_clock_block(snapshot)):
            lines.append(reason)
        if policy.conflict:
            lines.append(tr("Conflicting configuration · file retained"))
        elif (clock.forced_rate or clock.forced_quantum) and not snapshot.clock_owner:
            lines.append(tr("External or inherited override · {rate} Hz · quantum {quantum}").format(rate=clock.forced_rate, quantum=clock.forced_quantum))
            if (policy.scope and snapshot.playback_target() and snapshot.clock_observation
                    and policy.scope == audio.zxr_rate_scope(snapshot, snapshot.clock_observation[1])):
                lines.append(tr("Values match the saved authorization · source unverified."))
            if proposal.replace_forcing:
                lines.append(tr("One-time override needs confirmation · {rate} Hz · quantum {quantum}").format(rate=proposal.plan.rate, quantum=proposal.plan.quantum))
            elif not snapshot.clock_observation or not audio.zxr_rate_ready(snapshot):
                lines.append(tr("PCM 0 route or clock revision unconfirmed."))
            else:
                lines.append(tr("Choose different compatible values that preserve the existing override."))
        elif not snapshot.clock_observation:
            lines.append(tr("Route or clock unconfirmed"))
        elif plan:
            rate = rate_text(plan.rate) if plan.rate else "Auto"
            applied = ((plan.rate, plan.quantum) == (clock.forced_rate, clock.forced_quantum)
                       and audio.zxr_rate_reconfirmed(snapshot, plan))
            caption = tr("Observed setting") if applied and not self.rate_draft else tr("Suggested setting")
            text = f"{caption} · {rate} · quantum {plan.quantum or 'Auto'}"
            if plan.rate and plan.rate not in clock.allowed_rates:
                text += tr(" when PipeWire next starts")
            elif policy.scope and not self.rate_draft and policy.scope != audio.zxr_rate_scope(snapshot, plan):
                text += tr(" · needs confirmation")
            lines.append(text)
        elif self.rate_preference(snapshot).rate is not None:
            lines.append(tr("Setting incompatible with the current graph"))
        return "\n".join(lines)

    def zxr_rate_detail(self, snapshot, preference, plan):
        policy = snapshot.rate_policy
        clock = snapshot.session.graph_clock if snapshot.session else None
        warning = (tr("These settings affect the entire PipeWire graph. They may interrupt or change audio for other applications and devices.\n\n"))
        if preference.rate is None:
            detail = tr("Revoke restoration for this card. Only overrides still owned by Open Blaster will be released.")
            if not snapshot.clock_owner:
                detail += tr(" Overrides will stay as they are.")
                if clock:
                    plan = rates.RatePlan(clock.forced_rate, clock.forced_quantum)
            if policy.owned:
                detail += tr(" The Open Blaster rate list will be removed if no other card uses it.")
        else:
            detail = (tr("ZxR · {address} · {mode} · {output}\n"
                          "Request · {rate} Hz · quantum {quantum}\n"
                          "Persistent authorization for this card and these values. The settings are restored at "
                          "startup and after PipeWire restarts if the output, mode and clock permit it.").format(
                          address=snapshot.card.pci,
                          mode=audio.requested_processing(snapshot.card),
                          output=display_text(snapshot.card.requested_output),
                          rate=preference.rate or 'Auto',
                          quantum=preference.quantum or 'Auto'))
            if preference.rate != plan.rate:
                detail += tr("\nThe effective sample rate is limited to {rate}.").format(rate=rate_text(plan.rate))
            if not preference.quantum and plan.quantum:
                detail += "\n" + tr("Recommended automatic quantum · {quantum} frames.").format(quantum=plan.quantum)
            if not policy.allowed:
                detail += tr("\nCreate 90-openblaster-rates.conf to allow 44.1 / 48 / 88.2 / 96 / 192 kHz.")
            else:
                detail += tr("\nPersistent rate list preserved.")
            if plan.rate and plan.rate not in clock.allowed_rates:
                detail += tr("\nThis setting will apply when PipeWire next starts.")
        if not clock:
            return warning + detail
        return (warning + detail + f"\n\nclock.force-rate · {clock.forced_rate} → {plan.rate} Hz"
                f"\nclock.force-quantum · {clock.forced_quantum} → {plan.quantum}"
                + tr("\n0 lets PipeWire decide."))

    def rate_preference(self, snapshot):
        if snapshot.card and snapshot.card.key == "zxr":
            if self.rate_draft and self.rate_draft[0] == snapshot.rate_policy:
                return self.rate_draft[1]
            return snapshot.rate_policy.preference if snapshot.rate_policy else rates.Preference()
        return rates.for_card(self.preferences, audio.rate_card_key(snapshot.card))

    def remember_rate_preference(self, card_key, field, value):
        if (self.command_busy() or not self.snapshot
                or not card_key or audio.rate_card_key(self.snapshot.card) != card_key
                or (field == "rate" and value and value not in audio.rate_choices(self.snapshot.card))):
            return
        if self.snapshot.card.key == "zxr":
            if not self.preferences_writable or not self.snapshot.rate_policy or self.rate_preview:
                return
            pref = self.rate_preference(self.snapshot)
            revoke = field == "rate" and value is None
            draft = rates.Preference() if revoke else replace(pref, rate=pref.rate or 0, restore_at_start=True)
            self.rate_draft = self.snapshot.rate_policy, replace(draft, **{field: value})
            if revoke:
                self.show_rate_plan(self.snapshot, rates.RatePlan(0, 0), tr("Revoke persistent management"))
            else:
                self.render(self.snapshot, force=True)
            return
        if self.save_preference(field, value, card_key=card_key):
            if self.write_message == RATE_SAVE_ERROR:
                self.write_message = None
            self.render(self.snapshot, force=True)
            if field in ("rate", "quantum") and self.ready_target and self.ready_target == self.rate_control_target:
                preference = self.rate_preference(self.snapshot)
                if preference.rate is not None or field == "rate":
                    self.queue_request(self.ready_target, rate=preference,
                                       approved_clock=self.snapshot.session.graph_clock)
        else:
            self.write_message = RATE_SAVE_ERROR
            self.render(self.snapshot, force=True)

    def rate_preference_select(self, parent, snapshot, title, field, choices, show):
        card_key = audio.rate_card_key(snapshot.card)
        current = getattr(self.rate_preference(snapshot), field)
        select = self.audio_select(title, current, choices, choices, show,
                                   lambda value: self.remember_rate_preference(card_key, field, value))
        select.set_name(f"audio-control-rate-{field}")
        select.set_sensitive(self.preferences_writable)
        self.capture_widgets.append((select, lambda _snap: self.preferences_writable))
        parent.append(select)

    def render_rate_preferences(self, parent, snapshot):
        card_key = audio.rate_card_key(snapshot.card)
        preference = self.rate_preference(snapshot)
        choices = audio.rate_choices(snapshot.card, snapshot.session.channels if snapshot.session else None)
        if snapshot.card.key == "ae9":
            clock = snapshot.session.graph_clock if snapshot.session else None
            choices = tuple(rate for rate in choices if clock and rate in clock.allowed_rates
                            and rates.quantum_allowed(clock, rates.quantum_for(rate)))
        parent.append(label(tr("Sample rate mode"), "ob-value"))
        modes = box(H, 4)
        modes.add_css_class("linked")
        modes.add_css_class("rate-mode")
        fixed = preference.rate or rates.last_fixed(self.preferences, card_key)
        if fixed not in choices:
            fixed = 48000 if 48000 in choices else next(iter(choices), 48000)
        for title, name, value, selected in (
                (tr("Automatic"), "auto", 0, preference.rate == 0),
                (tr("Fixed"), "fixe", fixed, bool(preference.rate))):
            button = Gtk.Button(label=title, sensitive=self.preferences_writable and bool(choices),
                                hexpand=True)
            button.add_css_class("playback-button")
            button.set_name(f"audio-control-rate-{name}")
            if selected:
                button.add_css_class("selected")
            button.update_state([Gtk.AccessibleState.PRESSED],
                                [int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE)])
            button.connect("clicked", lambda _, value=value:
                           self.remember_rate_preference(card_key, "rate", value))
            self.capture_widgets.append((button, lambda _snap: self.preferences_writable and bool(choices)))
            modes.append(button)
        parent.append(modes)
        if preference.rate:
            parent.append(label(tr("Requested sample rate"), "ob-value"))
            self.rate_preference_select(parent, snapshot, tr("Requested sample rate"), "rate", choices, rate_text)
        zxr = snapshot.card.key == "zxr"
        if zxr:
            parent.append(label(tr("Requested quantum"), "ob-value"))
            self.rate_preference_select(parent, snapshot, tr("Requested quantum"), "quantum", rates.QUANTA,
                                        lambda value: str(value) if value else tr("Automatic"))
        parent.append(self.live_label(self.rate_summary, "ob-subtle"))
        actions = box(H, 4)
        preview = Gtk.Button(child=label(tr("Apply…") if zxr else tr("Session setting")), halign=Gtk.Align.START)
        preview.add_css_class("playback-button")
        preview.connect("clicked", self.preview_rate_plan)
        self.capture_widgets.append((preview, lambda snap: bool(self.ready_target and self.rate_plan_for_preview(snap))))
        actions.append(preview)
        saved = snapshot.rate_policy.preference if zxr and snapshot.rate_policy else preference
        pending_removal = zxr and snapshot.rate_policy and snapshot.rate_policy.pending_removal
        if (saved.rate is not None or zxr and snapshot.clock_owner or pending_removal) and self.preferences_writable:
            forget = Gtk.Button(child=label(tr("Revoke…") if zxr else tr("Clear selection")))
            forget.add_css_class("flat")
            forget.connect("clicked", lambda *_: self.remember_rate_preference(card_key, "rate", None))
            self.capture_widgets.append((forget, lambda _snap: self.preferences_writable))
            actions.append(forget)
        parent.append(actions)

    @staticmethod
    def zxr_quantum_warning(snapshot, plan):
        card, session = snapshot.card, snapshot.session
        rate = plan.rate or audio.zxr_card.observed_rate(card, session)
        if 0 < plan.quantum < rates.quantum_for(rate):
            return tr("At {rate}, {quantum} frames is below the recommended value. "
                      "A low quantum may cause crackling or dropouts.").format(
                          rate=rate_text(rate), quantum=plan.quantum)
        return ""

    def speaker_layout_quantum(self, snapshot):
        if self.rate_draft and self.rate_draft[0] == snapshot.rate_policy:
            saved, draft = self.rate_draft
            if draft.quantum != saved.preference.quantum:
                return draft.quantum
        return 0

    def append_speaker_layout_recovery(self, parent):
        message = tr("Speaker layout is locked while playback exceeds 96 kHz. Confirm a compatible clock "
                     "or stop playback until PCM 0 is released.")
        hint = label(message, "ob-subtle")
        button = Gtk.Button(child=label(tr("Review compatible sample rate…")), halign=Gtk.Align.START)
        button.set_name("speaker-layout-rate-recovery")

        button.connect("clicked", self.preview_rate_plan, True)
        self.capture_widgets.append((button, lambda snap: bool(self.ready_target and self.ready_target == snap.playback_target())))

        def update(snapshot):
            plan, reason = audio.zxr_speaker_layout_preparation(snapshot, self.speaker_layout_quantum(snapshot))
            hint.set_visible(bool(plan or reason))
            hint.set_label(message + ("\n" + reason if reason else ""))
            button.set_visible(bool(plan))

        self.live_updates.append(update)
        parent.append(hint)
        parent.append(button)

    def rate_plan_for_preview(self, snapshot):
        if audio.rca_direct(snapshot):
            return None
        preference = self.rate_preference(snapshot)
        if snapshot.card and snapshot.card.key == "zxr" and preference.rate is None and not self.rate_draft:
            return None
        return audio.rate_consent(snapshot, preference).plan

    def rate_summary(self, snapshot):
        if snapshot.card and snapshot.card.key == "zxr":
            return self.zxr_rate_summary(snapshot)
        preference = self.rate_preference(snapshot)
        if snapshot.clock_observation and snapshot.clock_observation[1] != rates.RatePlan(0, 0) and not snapshot.clock_owner:
            return tr("External override or override inherited from a previous session. {clock}").format(clock=audio.observed_clock_text(snapshot))
        if audio.dsp_waiting_rate(snapshot.card) and not audio.pending_dsp_rate_plan(snapshot, preference):
            return tr("DSP waiting · no shared sample rate confirmed with the graph.")
        plan = self.rate_plan_for_preview(snapshot)
        if not plan:
            if preference.rate is None:
                return tr("No preference saved. PipeWire keeps the session setting.")
            return tr("Preference saved · no suggested setting for the current graph or profile.")
        clock = snapshot.session.graph_clock
        if plan.rate == clock.forced_rate and plan.quantum == clock.forced_quantum:
            return tr("The suggested setting is already active in PipeWire.")
        value = rate_text(plan.rate) if plan.rate else tr("Automatic")
        if snapshot.playback_target() and snapshot.playback_target() == self.rate_control_target:
            return tr("Suggested setting: {rate}. Clock control is authorized for this session.").format(rate=value)
        return tr("Suggested setting: {rate}. Clock control requires authorization for this session.").format(rate=value)

    def preview_rate_plan(self, _button, for_speaker_layout=False):
        snapshot = self.snapshot
        if (self.command_busy() or self.audio_writer.closing.is_set()
                or not self.ready_target or snapshot.playback_target() != self.ready_target):
            return
        if for_speaker_layout:
            context = self.rate_preview_context(snapshot, prepare_speaker_layout=True)
            if context.plan:
                self.show_rate_plan(snapshot, context.plan, tr("Prepare a speaker layout change?"), context=context)
        elif plan := self.rate_plan_for_preview(snapshot):
            self.show_rate_plan(snapshot, plan, tr("Suggested PipeWire setting"))

    def rate_preview_context(self, snapshot, *, prepare_speaker_layout=False):
        if prepare_speaker_layout:
            preference = rates.Preference(quantum=self.speaker_layout_quantum(snapshot))
            return audio.rate_consent(snapshot, preference, prepare_speaker_layout=True)
        return audio.rate_consent(snapshot, self.rate_preference(snapshot))

    def cancel_rate_preview(self):
        if self.rate_preview:
            _, cancellable = self.rate_preview
            self.rate_preview = None
            cancellable.cancel()

    @staticmethod
    def session_rate_detail(snapshot, preference, plan):
        clock = snapshot.session.graph_clock
        detail = (tr("This authorization applies to this output for the current Open Blaster session. Rate and "
                      "quantum changes affect the entire PipeWire graph, including other streams and devices.\n"
                      "\n"
                      "clock.force-rate: {old_rate} → {rate}\n"
                      "clock.force-quantum: {old_quantum} → {quantum}\n"
                      "\n"
                      "0 lets PipeWire decide. The list of allowed sample rates is preserved.").format(
                      old_rate=clock.forced_rate,
                      rate=plan.rate,
                      old_quantum=clock.forced_quantum,
                      quantum=plan.quantum))
        waiting = audio.dsp_waiting_rate(snapshot.card)
        if waiting:
            detail += tr("\n\nDSP or SBX activation is waiting for a compatible PCM.")
            if audio.pending_dsp_rate_plan(snapshot, preference):
                detail += (tr(" Authorizing here leaves the clock unchanged. Select DSP or SBX again to adjust the clock to the conditions observed at that time."))
            if preference.rate is None:
                detail += tr(" Also select Automatic or a fixed sample rate in Playback.")
        return detail

    def show_rate_plan(self, snapshot, plan, title, *, context=None):
        context = context or self.rate_preview_context(snapshot)
        preference = context.preference
        preparing = context.prepare_speaker_layout
        waiting = audio.dsp_waiting_rate(snapshot.card)
        zxr = snapshot.card.key == "zxr"
        approve = tr("Authorize for this session")
        if context.replace_forcing or preparing:
            clock = snapshot.session.graph_clock
            detail = ""
            if context.replace_forcing:
                if not preparing:
                    title = tr("Replace the current override once?")
                approve = tr("Replace once")
                detail = tr("This instance does not own the external or inherited override. ")
            detail += (tr("The change affects the entire PipeWire graph and may interrupt other streams.\n"
                          "\n"
                          "Forced sample rate · {old_rate} → {rate} Hz\n"
                          "Forced quantum · {old_quantum} → {quantum}\n"
                          "\n"
                          "This change is temporary. Existing authorizations are preserved.").format(
                          old_rate=clock.forced_rate,
                          rate=plan.rate,
                          old_quantum=clock.forced_quantum,
                          quantum=plan.quantum))
            if preparing:
                detail += "\n\n" + tr("Choose the layout separately after PCM 0 confirms a compatible rate or is released.")
        elif zxr:
            detail = self.zxr_rate_detail(snapshot, preference, plan)
            approve = tr("Revoke") if preference.rate is None else tr("Authorize and save")
        else:
            detail = Overview.session_rate_detail(snapshot, preference, plan)
        if zxr and (warning := self.zxr_quantum_warning(snapshot, plan)):
            detail += "\n\n" + warning
        self.cancel_rate_preview()
        token = Gio.Cancellable()
        local_revoke = zxr and not preparing and preference.rate is None and not snapshot.clock_owner
        self.rate_preview = context, token

        def closed(dialog, result):
            try:
                choice = dialog.choose_finish(result)
            except GLib.Error:
                choice = 0
            if not self.rate_preview or self.rate_preview[1] != token:
                return
            self.rate_preview = None
            fresh_context = (self.rate_preview_context(self.snapshot, prepare_speaker_layout=True)
                             if preparing else self.rate_preview_context(self.snapshot))
            if (choice == 1 and self.worker and not self.command_busy()
                    and (local_revoke or self.ready_target and self.ready_target == self.snapshot.playback_target())
                    and context == fresh_context):
                if zxr:
                    if not preparing and not context.replace_forcing:
                        self.rate_draft = None
                    self.rate_core = snapshot.core_generation
                    self.queue_request(context.target, rate=preference, approved_plan=context,
                                       replace_forcing=context.replace_forcing)
                elif snapshot.card.key == "ae9":
                    self.queue_request(context.target, rate=preference, approved_plan=context)
                elif waiting:
                    self.rate_control_target = self.ready_target
                    self.sync_controls()
                elif context.plan == plan:
                    self.rate_control_target = None
                    self.queue_request(self.ready_target, rate=preference, approved_plan=context, authorize_rate=True)
            elif zxr and not preparing:
                self.rate_draft = None
                self.render(self.snapshot, force=True)

        Gtk.AlertDialog(message=title, detail=detail, buttons=[tr("Close"), approve],
                        cancel_button=0, default_button=0).choose(self, token, closed)

    def apply_preferences(self):
        reduced = self.preferences.get("motion") == "reduce"
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-enable-animations", False if reduced else self.system_animations)
        interval = METER_INTERVALS.get(self.preferences.get("meter_rate"), METER_INTERVALS["fluid"])
        self.meter.sample_interval = self.playback_meter.sample_interval = self.optical_meter.sample_interval = interval

    def select_demo_card(self, model):
        if (not self.demonstrated or self.page != "settings" or not self.snapshot.simulated
                or self.audio_writer.closing.is_set() or model not in audio.DEMO_CARDS
                or model == self.snapshot.card.key):
            return
        self.discard_volume()
        self.cancel_capture()
        self.stop_channel_test()
        self.cancel_rate_preview()
        self.level_intents.clear()
        self.request = self.request_level = self.active_level = None
        self.level_event_snapshot = self.level_readback = None
        self.deferred_snapshot = self.command_focus = None
        self.rate_draft = self.rate_control_target = None
        self.write_message = self.processing_request = self.processing_feedback = None
        self.ready_target = self.sample_target = self.ready_optical = self.sample_optical = None
        self.target_observation = None
        self.capture_key = "mic"
        self.follow_capture = True
        self.selected_mix_card = None
        self.zxr_capture_expanded = False
        self.path_view = "analog"
        self.channel_selection = "FL"
        self.test_notice = self.sbx_profile_choice = None
        self.balance.clear()
        self.last_capture.clear()
        self.pending_meter_presentations.clear()
        self.connector_panel = self.connector_art = self.connector_model = self.update_connectors = None
        self.acm_panel = None
        self.acm_connector_controls.clear()
        for meter in (self.meter, self.optical_meter, self.playback_meter):
            meter.select_history_target(None)
            meter.stop()
        self.render(audio.demo(model))

    def render_settings(self, snapshot):
        display = panel("Apparence et accessibilité")
        display.append(stat("Police de l’interface", display_text("Police du système")))
        startup = panel("Ouverture de session")
        routing = panel("Carte et routage")
        demo = self.demonstrated and snapshot.simulated
        if demo:
            title = tr("Simulated card")
            cards = audio.DEMO_CARDS
            routing.append(label(title, "ob-value"))
            selector = self.audio_select(title, snapshot.card.key, cards, cards, cards.get,
                                         self.select_demo_card, lambda snap: (snap.card.key, cards),
                                         immediate=True)
            selector.set_name("demo-card-selector")
            routing.append(selector)
        routing.append(self.live_stat(tr("Simulated default output") if demo else "Sortie système par défaut",
                                      lambda snap: snap.session.default_sink
                                      if snap.session and snap.session.default_sink
                                      else display_text("Non identifiée")))
        reference = self.live_stat("Fréquence de référence PipeWire", lambda snap:
                                   rate_text(snap.session.graph_rate)
                                   if snap.session and snap.session.graph_rate else tr("No reading"))
        reference.set_tooltip_text(tr("The session’s reference or forced sample rate. Each output may negotiate a different format."))
        routing.append(reference)
        if not demo and audio.rate_card_key(snapshot.card) and snapshot.card.key == "ae7":
            routing.append(label(tr("Preferred quantum"), "ob-value"))
            self.rate_preference_select(routing, snapshot, tr("Preferred quantum"), "quantum", rates.QUANTA,
                                        lambda value: tr("{count} samples").format(count=value) if value else tr("Let PipeWire decide"))
            card_key = audio.rate_card_key(snapshot.card)
            restore = Gtk.Switch(active=self.rate_preference(snapshot).restore_at_start,
                                 sensitive=self.preferences_writable, valign=Gtk.Align.CENTER)
            restore.set_name("audio-control-rate-restore_at_start")
            restore.update_property([Gtk.AccessibleProperty.LABEL], [tr("Suggest the sample rate at startup")])
            restore.connect("notify::active", lambda widget, _: self.remember_rate_preference(
                card_key, "restore_at_start", widget.get_active()))
            restore_row = box(H, 8)
            restore_title = label(tr("Suggest the sample rate at startup"), "ob-value")
            restore_title.set_hexpand(True)
            restore_row.append(restore_title)
            restore_row.append(restore)
            routing.append(restore_row)
        files = panel("Sauvegarde et entretien")
        if demo:
            files.append(label(tr("Changes in demonstration mode are temporary."), "ob-subtle"))
        else:
            files.append(stat("Fichier local", str(self.preferences_file)))
        feedback = label("", "ob-subtle")
        files.append(feedback)
        fields = (
            (display, "Apparence", "theme", THEMES),
            (display, "Animations", "motion", {"system": "Suivre le système", "reduce": "Réduire les animations"}),
            (display, "Actualisation des vumètres", "meter_rate",
             {"fluid": "Fluide · 8/s", "balanced": "Standard · 4/s", "eco": "Économie · 2/s"}),
            (startup, "Page à l’ouverture", "startup", {"overview": "Vue d’ensemble", "last": "Dernier onglet audio"}),
        )
        for parent, title, key, options in fields:
            parent.append(label(display_text(title), "ob-value"))
            current = self.preferences.get(key)
            if not isinstance(current, str) or current not in options:
                current = next(iter(options))

            def changed(value, key=key):
                if key == "theme" and not self.preferences_writable:
                    self.preferences[key] = value  # Temporary preview in simulation.
                elif not self.save_preference(key, value):
                    feedback.add_css_class("ob-error")
                    feedback.set_label(tr("Could not save preferences."))
                    return
                feedback.set_label("")
                if key == "theme":
                    self.appearance.apply(self, value)
                    for update in self.live_updates:
                        update(self.snapshot)
                else:
                    self.apply_preferences()
                    self.render(self.snapshot, force=True)

            def read(_snapshot, key=key, options=options):
                return self.preferences.get(key, next(iter(options))), options

            select = self.audio_select(display_text(title), current, options, options,
                                       lambda value, options=options: display_text(options.get(value, value)), changed, read)
            select.set_sensitive(self.preferences_writable or key == "theme")
            parent.append(select)
        languages = {"system": tr("System"), "fr": "Français", "en": "English"}
        display.append(label(tr("Language"), "ob-value"))
        language = self.preferences.get("language", "system")
        def change_language(value):
            if self.save_preference("language", value):
                feedback.set_label(tr("Restart Open Blaster to apply the language."))
                for update in self.live_updates:
                    update(self.snapshot)
            else:
                feedback.set_label(tr("Could not save preferences."))
        language_select = self.audio_select(
            tr("Language"), language, languages, languages, languages.get, change_language,
            lambda _snapshot: (self.preferences.get("language", "system"), languages))
        language_select.set_sensitive(self.preferences_writable)
        display.append(language_select)
        startup.append(label(display_text("Démarrage automatique indisponible."), "ob-subtle"))
        return display, startup, routing, files

    @staticmethod
    def mixer_channel_level(snapshot, index):
        if snapshot.card and snapshot.card.key == "ae9":
            gains = audio.playback_gains(snapshot)
            return round(100 * math.cbrt(gains[index])) if gains and index < len(gains) else None
        balance = audio.playback_balance(snapshot)
        if balance is not None:
            return (100 - max(0, balance), 100 + min(0, balance))[index]

    def mixer_trim(self, target, channel, value):
        snapshot = self.snapshot
        session = snapshot.session if snapshot else None
        if session is None or target != self.ready_target or not audio.can_balance(snapshot, target):
            return
        self.queue_request(target, trims=(value, 100) if channel == 0 else (100, value))



def main():
    parser = argparse.ArgumentParser(description=tr("Open Blaster, a Creative audio interface"))
    parser.add_argument("--version", action="version", version=f"Open Blaster {APP_VERSION}")
    parser.add_argument("--demo", action="store_true", help=tr("show a simulated sound card and audio session (AE-9 by default)"))
    parser.add_argument("--releve", action="store_true", help=tr("print the audio snapshot as JSON"))
    parser.add_argument("--debug", action="store_true", help=tr("enable detailed audio logging"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    if args.debug:
        LOG.setLevel(logging.DEBUG)
    if args.releve:
        report = asdict(audio.demo() if args.demo else audio.observe())
        if card := report["card"]:
            card.pop("ae9_running_pcms")
            card.pop("ae9_optical_pcm_audio")
            if card["optical_pcm"] is None:
                card.pop("optical_pcm")
        if report["session"] is not None:
            # Keep internal write capabilities out of the historical report.
            report["session"].pop("rca_mute_available", None)
            report["session"].pop("optical_path", None)
            report["session"].pop("optical_levels", None)
            report["session"].pop("zxr_device", None)
            report["session"].pop("configured_sinks", None)
            report["session"].pop("ae9_optical_monitor", None)
            if route := report["session"]["playback_route"]:
                route.pop("alternate_profile_name", None)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if not Gtk.init_check() or not Gdk.Display.get_default():
        print(tr("No GTK4 display available."), file=sys.stderr)
        return 1
    app = Gtk.Application(application_id="org.openblaster.OpenBlaster",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.set_accels_for_action("win.refresh", ["F5"])
    LOG.info("Open Blaster · GTK %d.%d.%d · %s.",
             Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version(),
             "simulation" if args.demo else "audio de la session")

    def activate(application):
        Overview(application, args.demo, (1360, 900)).present()

    def interrupt(signum):
        nonlocal interrupted
        if interrupted is None:
            interrupted = signum
            LOG.info("Signal %s reçu. Fermeture d’Open Blaster.", signum.name)
            for window in app.get_windows():
                window.close()
        return GLib.SOURCE_CONTINUE

    app.connect("activate", activate)
    interrupted = None
    sources = [GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signum, interrupt, signum)
               for signum in (signal.SIGINT, signal.SIGTERM)]
    try:
        status = app.run([])
    finally:
        for source in sources:
            GLib.source_remove(source)
    return 128 + interrupted if interrupted is not None else status


if __name__ == "__main__":
    sys.exit(main())
