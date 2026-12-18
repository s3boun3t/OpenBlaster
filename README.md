# Open Blaster

[Français](README.fr.md) · [Build and test](BUILD.md) · [Contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [Roadmap](ROADMAP.md) · [Draft release notes](CHANGELOG.md)

Open Blaster is a native Python and GTK4 port of [SbAe9-SBC](https://github.com/3xHelix/SbAe9-SBC) for Creative Sound Blaster cards on Linux. It brings playback, recording, mixing, effects and hardware diagnostics into one interface. The port started from SBC 0.25.0 and SbAe9-Kit 0.4.2.

**Alpha candidate.** `0.1.0-alpha.2` updates the first public alpha.

## Screenshots

<a href="assets/screenshots/overview.png"><img src="assets/screenshots/overview.png" alt="Overview" width="30%"></a>
<a href="assets/screenshots/mixer.png"><img src="assets/screenshots/mixer.png" alt="Mixer" width="30%"></a>
<a href="assets/screenshots/sbx.png"><img src="assets/screenshots/sbx.png" alt="SBX effects" width="30%"></a>

## Compatibility

Hardware checks were carried out on **Linux Mint 27 Cinnamon**. The build and isolated software tests used Python 3.14.4, GTK 4.22.4 and PipeWire 1.6.2. The alpha.1 package was installed through APT in a clean **Ubuntu 26.04.1 LTS** amd64 virtual machine. The GTK regressions fixed in alpha.2 passed in an Ubuntu 26.04.1 virtual machine with DejaVu Sans. Ubuntu desktop and hardware qualification remain separate.

| Card | Playback and mixing | Capture and meters | Processing and limits |
| --- | --- | --- | --- |
| **Sound Blaster ZxR** | **Hardware tested.** Analog speaker and ACM headphone paths on PCM 0, RCA Direct stereo on PCM 1 and S/PDIF stereo PCM on PCM 4 have been exercised across hardware sessions. Optics and the latest profile-transition fixes also have isolated tests. | The ACM microphone and What U Hear have been exercised. Metering requires an identified route. DBpro input coverage, surround, passthrough and encoder playback still need separate qualification. | PCM 0 DSP, SBX and Direct switching and selected effects have hardware or isolated coverage, depending on the operation. Available effects and speaker layouts depend on the driver and profile. |
| **Sound Blaster AE-7** | **Partial hardware validation.** The stereo analog master, mute and per-stream mixer controls were tested on Cinnamon. | Selected input gains and mutes were tested in a live session. Capture and playback metering also have isolated tests. | DSP, SBX and Direct transitions have regression tests. Validation is limited to the tested routes and settings. |
| **Sound Blaster AE-9** | **Observation only.** The standard card's requested output and master can be read when confirmed by the available controls. Hardware writes are disabled. | Stereo analog and optical playback meters and qualified stereo capture paths were tested with simulated AE-9 data. Physical validation is pending. | Effects, routing and controls shown in observation do not establish support for hardware commands. AE-9PE is outside this scope. |
| **Other models** | No control support for this alpha. | No qualification. | See the [roadmap](ROADMAP.md). |

Drivers observed in the hardware work were **0.14.1-zxr** on ZxR and **0.13.1** on AE-7. The AE-9 analysis used local 0.14.1-zxr driver sources. These references describe individual tests. A compatible Sound Core3D driver, the actual ALSA controls and a matching PipeWire/WirePlumber route determine what is available. The driver is installed separately.

## Run

Use the system Python with PyGObject, GTK4 typelibs, Pillow, Cairo bindings and libasound. Install PipeWire client tools (`pw-dump`, `pw-record`) and WirePlumber (`wpctl`) for session observation and metering. See [build instructions](BUILD.md) for the C transport, French catalog and test dependencies.

```sh
./open-blaster --version
./open-blaster --demo
./open-blaster --demo --releve
./open-blaster
```

`--version` reports the application version without a card or display. The card's Information panel shows it separately from the loaded module version. `--releve` emits JSON without opening the window. `--debug` enables detailed diagnostic logging. Without the compiled transport, the app runs in observation mode. French and English are available in Settings. A language change takes effect after a restart. Some observed names and diagnostic messages retain their source wording.

`--demo` starts with a simulated AE-9. In **Settings → Card and routing → Simulated card**, choose ZxR, AE-7 or AE-9 to update the entire interface immediately. The choice lasts until you close the window. Demo mode leaves audio hardware, the audio session and saved preferences untouched. `--demo --releve` always reports the initial AE-9 scenario.

Use the [user installer and uninstaller](BUILD.md#user-installation-and-removal) for an installation without administrator privileges. The [Debian build](BUILD.md#debian-package) produces a native `.deb` outside the source snapshot.

## Controls and reports

- The interface distinguishes the default output, each stream's actual destination and the PCM observed on the card. Pinned streams keep their own routing. Unclear identity or several Creative cards disable hardware commands.
- DSP uses the processed path with the SBX master off. SBX enables supported effects. Direct bypasses processing that requires the DSP path. The requested mode can differ from the mode confirmed by readback.
- Review the scope of each confirmation. Frequency and quantum settings can affect the **entire PipeWire graph**. A pending setting can be refused if the target or ownership changes. An ambiguous route leaves the related commands disabled.
- Contact the maintainer through [GitHub Issues](https://github.com/s3boun3t/OpenBlaster/issues) for questions and bugs. For a bug, start with a simulated reproduction and share only redacted excerpts of any live report. See the [report checklist](CONTRIBUTING.md#ask-a-question-or-report-a-bug).
- Use [private vulnerability reporting](SECURITY.md) once the maintainer enables it for the repository.

[GPL-2.0-only](LICENSE) · [Sources and credits](THIRD_PARTY_NOTICES.md)
