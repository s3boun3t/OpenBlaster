# SPDX-License-Identifier: GPL-2.0-only
"""Guide natif dérivé des rubriques de la maquette V19.5."""
from unicodedata import combining, normalize

from i18n import gettext_text as _


def groups():
    return (
        (_('Getting started and interface'), (
            ('start', _('Getting started and detection'), 'overview', _('Open Blaster automatically detects a compatible Creative card. The card panel on the left shows its identity and loaded driver. Controls require a single card and a confirmed route.')),
            ('overview', _('Overview and levels'), 'overview', _('The overview shows the analog output level, applications and selected input. Meters use dBFS. 0 dBFS is the digital maximum and −∞ is measured silence.')),
            ('connectivity', _('Connections and jack colours'), 'overview', _('The marker by the name indicates use by an observed stream. The marker by the jack indicates the physical connection. A filled dot means yes, an empty circle no and a dash unknown. The tooltip describes the route and measured signal.')),
            ('acm', _('ACM module: display, Auto Switch and RCA'), 'overview', _('The AE-7 ACM is passive. Its jack connections are not detected. Display, automatic switching and RCA settings concern the AE-9 and remain to be qualified in Open Blaster.')),
            ('quick', _('Permanent bar: DSP, SBX and Direct'), 'playback', _('DSP uses the hardware processor. SBX enables its effects master. Direct bypasses DSP and suspends SBX, Equalizer and Scout. On AE-7, switching back to DSP may reopen output at 48 kHz during playback. A short interruption may be audible.')),
            ('routes', _('Detected card, default output and destinations'), 'overview', _('The detected card, Cinnamon default device and each application destination are distinct. The signal path follows observed PipeWire links.')),
        )),
        (_('Playback and formats'), (
            ('output', _('Headphones, speakers, volume and balance'), 'playback', _('Headphones and Speakers select the confirmed analog output. Volume, mute and balance are shared with the Mixer. On AE-7, start at low volume before changing headphone gain.')),
            ('speakers', _('Speaker layout, tests and subwoofer'), 'playback', _('The layout reflects the configuration read back. Channel tests are limited to qualified channels on a confirmed, unmuted output. Multichannel paths and their settings depend on driver capabilities.')),
            ('pcm', _('PCM format, rate and DAC filter'), 'playback', _('The signal path distinguishes the incoming stream, PipeWire, the open ALSA PCM and the output. The graph rate and PCM rate are separate readings and may differ. The DAC filter adjusts the converter using exposed options.')),
            ('dsd', _('Native DSD64 on AE-9'), 'playback', _('Native DSD64 requires a compatible ALSA player, driver and the AE-9 Direct output. The graph rate alone cannot identify it. This scenario remains to be validated in Open Blaster.')),
            ('optical', _('S/PDIF, PCM, independent playback and mirror'), 'playback', _('An independent optical output has its own destination. Mirroring duplicates analog output when driver and format permit it. Available controls depend on the route and loaded driver.')),
        )),
        (_('Recording and mixer'), (
            ('inputs', _('Microphone, line, optical and What U Hear'), 'recording', _('Selection in Open Blaster leaves the Cinnamon default input unchanged. On AE-7, the combined line/microphone jack depends on the driver and line mode selection remains to be implemented. On ZxR, DBpro RCA and TOSLINK inputs and What U Hear depend on exposed PCMs and sources.')),
            ('mic', _('Microphone gain, 48 V phantom power and settings'), 'recording', _('Microphone gain affects the hardware input. The ZxR ACM microphone volume uses both ALSA channels. The AE-9 48 V setting remains to be qualified in Open Blaster.')),
            ('crystalvoice', _('CrystalVoice and hardware monitoring'), 'recording', _('On AE-7, Voice Clarity applies effects to a compatible 48 kHz stream. On ZxR, CrystalVoice groups equalization and microphone effects. The voice menu is adjustable when CrystalVoice and Voice Morph are active and the control is writable.')),
            ('capture', _('Capture format, mono/stereo and peak'), 'recording', _('The requested resolution applies when the PCM opens. Measurements start on the confirmed input and remain in memory. Clearing the peak resets its marker.')),
            ('mixer', _('Mixer: levels, mutes and per-application playback'), 'mixer', _('Each fader controls its output, input or application volume. The meter shows the observed signal. The mute button to the left of the fader retains the stored level.')),
            ('monitor', _('Monitoring and feedback'), 'mixer', _('On ZxR, hardware microphone monitoring is shown when its control is readable. Its control remains to be qualified. Routing What U Hear back to its own output would create a loop.')),
        )),
        (_('Hardware processing and profiles'), (
            ('eq', _('Equalizer, pre-gain and listening profiles'), 'equalizer', _("The equalizer can work in DSP with SBX off when the driver exposes an active control. Direct bypasses the equalizer. Scout temporarily replaces the personal curve. On ZxR, Custom reports a manual curve. Resetting to flat preserves pre-gain.")),
            ('listening', _('Listening profiles by model'), 'equalizer', _('Hardware presets are separate from future per-model JSON listening profiles. Image import and the listening library in the mockup remain to be ported.')),
            ('sbx', _('Acoustic Engine: the five effects'), 'sbx', _('Surround affects space, Crystalizer detail, Bass low frequencies, Smart Volume dynamics and Dialog+ voices. The SBX master enables effects on a compatible DSP path.')),
            ('profiles', _('SBX/EQ game profiles, import and editing'), 'sbx', _('SBC presets and personal profiles store processing settings. JSON game profiles with Steam AppID, their import and editing remain to be ported.')),
            ('automatic', _('Automatic activation and profile priority'), 'sbx', _('Automatically activating a game profile requires reliable stream identification, a compatible route and an associated profile. It remains to be ported. Scout can temporarily take over processing.')),
            ('scout', _('Scout Mode and keyboard shortcut'), 'scout', _('With DSP and SBX active, Scout temporarily replaces Equalizer and Smart Volume. When enabled, the shortcut works in Open Blaster outside text fields.')),
            ('encoder', _('Dolby Digital Live, DTS Connect and passthrough'), 'encoder', _('Dolby Digital Live and DTS Connect encoding depend on the card and driver. They are unavailable on AE-7 in this port. PCM output and passthrough have different requirements.')),
        )),
        (_('Diagnostics and configuration'), (
            ('cards', _('AE-9, AE-7 and ZxR compatibility'), 'diagnostic', _('AE-7 and ZxR have controls on qualified paths. AE-9 is under observation. Controls are locked if several Creative cards are detected.')),
            ('health', _('Diagnostics: PCIe, driver, ALSA and audio services'), 'diagnostic', _('The Information panel shows ALSA and PCI identifiers, the bound module version, its srcversion and Build ID when available. Debug logs detail observations and commands.')),
            ('restart', _('Restarting the sound card and logs'), 'diagnostic', _('Reloading the driver may interrupt streams. The mockup restart command is outside the current port. Running with --debug prints the log in the terminal.')),
            ('settings', _('Preferences, system default and simulations'), 'settings', _('Appearance follows the system by default. Choose Light or Dark to change Open Blaster only. Settings stores this choice, startup page, meter rate and animation preferences locally. System routing is configured in Cinnamon. Language changes apply after restarting Open Blaster. With --demo, the theme change is temporary.')),
        )),
        (_('Advanced diagnostics'), (
            ('alsa', _('ALSA inventory, permissions, values and settings'), 'diagnostic', _('ALSA exposes controls as readable, writable or temporarily inactive. Open Blaster checks availability and reads back requested values. The interactive inventory remains to be ported.')),
            ('session', _('Session, PCM, firmware and reports'), 'diagnostic', _('An open PCM, a linked stream and a default route describe distinct states. Advanced reports and driver traces remain outside the current port.')),
        )),
    )


def search_key(text):
    return "".join(char for char in normalize("NFD", text.casefold()) if not combining(char))


def attach_help(widget, topic, text=None):
    widget.help_topic = topic
    topics = {entry[0]: entry for _, entries in groups() for entry in entries}
    widget.help_tooltip = text or topics[topic][3].split(". ", 1)[0].rstrip(".") + "."
    widget.set_tooltip_text(widget.help_tooltip)
