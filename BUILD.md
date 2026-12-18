# Build and test · Compilation et tests

[English](#english) · [Français](#français) · [README](README.md)

## English

Run these commands from the source directory. Use the same system Python for the launcher and its GTK bindings.

| Purpose | Dependencies |
| --- | --- |
| Run and inspect audio | Python 3, PyGObject, GTK4 typelibs, Pillow, Cairo bindings, libasound, PipeWire tools and WirePlumber. On Ubuntu/Mint, look for `python3-gi`, `gir1.2-gtk-4.0`, `python3-pil`, `python3-gi-cairo`, `libasound2t64`, `pipewire-bin` and `wireplumber`. |
| Build | A C compiler, `pkg-config`, PipeWire and SPA development headers (`libpipewire-0.3-dev`, `libspa-0.2-dev`) and GNU gettext. The Debian package also needs `dpkg-deb` and `readelf` (binutils). |
| Run isolated tests | Bubblewrap, D-Bus utilities, Xvfb, xauth and xdotool for the demo smoke test. The native benches also use PipeWire, WirePlumber and PulseAudio client tools. |

```sh
./tools/construire-ecritures-audio
mkdir -p locale/fr/LC_MESSAGES
msgfmt --check -o locale/fr/LC_MESSAGES/openblaster.mo po/openblaster-python-fr.po
bash python/tests/run-isolated.sh demo
bash python/tests/run-isolated.sh gtk discover -s python/tests
bash python/tests/run-isolated.sh pipewire route
bash python/tests/run-isolated.sh pipewire mixer
bash python/tests/run-isolated.sh pipewire rate
bash python/tests/run-isolated.sh pipewire metadata
```

The compiler places the shared library in `python/pipewire_writer.so`. The catalog is loaded from `locale/fr/LC_MESSAGES/openblaster.mo` at startup. The source candidate ships the inputs for both builds. `sha256sum -c SHA256SUMS` checks the candidate's source files before building.

The test runner uses an isolated runtime with a read-only source tree, no network and no `/dev/snd`. The demo smoke test checks JSON output and opens a GTK window under Xvfb. The PipeWire benches start dedicated services and exercise simulated devices. Physical playback requires a compatible, separately installed driver and session.

### User installation and removal

Run `install.sh` from the source snapshot. It builds the transport and French catalog and installs a launcher, desktop entry and application icon. The application goes in `${XDG_DATA_HOME:-$HOME/.local/share}/open-blaster` and the executable goes in `$HOME/.local/bin`. Use the same environment or prefix when running `uninstall.sh`. Upgrades and removal use the installation manifest and preserve preferences. A modified installed file or a conflicting path is reported before it can be overwritten or removed.

```sh
./install.sh
"$HOME/.local/bin/open-blaster" --demo
./uninstall.sh

prefix=$(mktemp -d)
./install.sh --prefix "$prefix"
"$prefix/bin/open-blaster" --demo --releve
./uninstall.sh --prefix "$prefix"
```

`--prefix` uses that directory's `bin` and `share` subdirectories. It leaves the preference directory under XDG configuration control.

### Debian package

```sh
python3 -B packaging/build-deb.py --output-dir ../open-blaster-packages
dpkg-deb -I ../open-blaster-packages/open-blaster_*.deb
dpkg-deb -c ../open-blaster-packages/open-blaster_*.deb
```

The package derives Debian version `0.1.0~alpha.2` from the [application version](VERSION) reported by `./open-blaster --version`. It uses the native Debian architecture and installs under `/usr`. It includes the transport, catalog, license, credits and menu icon. Use a package manager to install or remove `open-blaster` when you intend to change a real system. To inspect without installing, use `dpkg-deb -x` on a temporary directory.

The builder fixes archive timestamps with `SOURCE_DATE_EPOCH`, ownership and compression. A rebuild with the same source, toolchain and metadata must produce the same bytes. The default Debian maintainer metadata uses the project’s public GitHub identity. Use GitHub Issues for support. The build accepts an explicit `OPENBLASTER_MAINTAINER` override. The package was built on Linux Mint 27. Debian and other target distributions still need separate validation.

On Mint 27, two builds matched byte for byte and the package ran as an ordinary user after extraction. An earlier check also registered, launched and removed the package in a temporary dpkg root using Mint libraries mounted read-only and dependency checks overridden.

APT resolved and installed the alpha.1 package in a clean Ubuntu 26.04.1 LTS amd64 virtual machine from the official Ubuntu Server cloud image. Ubuntu desktop and hardware qualification remain separate. To repeat the software checks in a clean guest, run `apt install ./open-blaster_0.1.0~alpha.2_amd64.deb` and check `open-blaster --version`, French and English launches, all three demo cards and package removal. Then use the per-user installer and uninstaller and verify that the existing preferences are preserved.

The workflow builds an Ubuntu 26.04 container on an Ubuntu runner. It runs the isolated GTK suite with Noto Sans and with DejaVu Sans as the fallback, then runs the four private PipeWire benches and uploads a test package. The test container has no host audio and no network. The Node.js 24 action versions require runner 2.327.1 or later. A GitHub Actions run still needs to confirm checkout, test completion and artifact upload with those versions.

## Français

Lancez ces commandes depuis le répertoire des sources. Utilisez le même Python système pour le lanceur et ses liaisons GTK.

| Usage | Dépendances |
| --- | --- |
| Lancer et observer l’audio | Python 3, PyGObject, typelibs GTK4, Pillow, liaisons Cairo, libasound, outils PipeWire et WirePlumber. Sous Ubuntu/Mint, cherchez `python3-gi`, `gir1.2-gtk-4.0`, `python3-pil`, `python3-gi-cairo`, `libasound2t64`, `pipewire-bin` et `wireplumber`. |
| Compiler | Compilateur C, `pkg-config`, en-têtes de développement PipeWire et SPA (`libpipewire-0.3-dev`, `libspa-0.2-dev`) et GNU gettext. Le paquet Debian utilise aussi `dpkg-deb` et `readelf` (binutils). |
| Exécuter les tests isolés | Bubblewrap, outils D-Bus, Xvfb, xauth et xdotool pour le test de démarrage. Les bancs natifs utilisent aussi PipeWire, WirePlumber et les clients PulseAudio. |

```sh
./tools/construire-ecritures-audio
mkdir -p locale/fr/LC_MESSAGES
msgfmt --check -o locale/fr/LC_MESSAGES/openblaster.mo po/openblaster-python-fr.po
bash python/tests/run-isolated.sh demo
bash python/tests/run-isolated.sh gtk discover -s python/tests
bash python/tests/run-isolated.sh pipewire route
bash python/tests/run-isolated.sh pipewire mixer
bash python/tests/run-isolated.sh pipewire rate
bash python/tests/run-isolated.sh pipewire metadata
```

Le compilateur place la bibliothèque dans `python/pipewire_writer.so`. Le catalogue est chargé depuis `locale/fr/LC_MESSAGES/openblaster.mo` au lancement. Le candidat source fournit les entrées de ces deux constructions. `sha256sum -c SHA256SUMS` vérifie les sources du candidat avant compilation.

Le lanceur de tests utilise un environnement isolé avec les sources en lecture seule, sans réseau ni `/dev/snd`. Le test de démarrage vérifie le JSON et ouvre une fenêtre GTK sous Xvfb. Les bancs PipeWire démarrent des services dédiés et exercent des périphériques simulés. La lecture matérielle demande un pilote compatible installé séparément et une session audio.

### Installation et désinstallation utilisateur

Lancez `install.sh` depuis l’instantané source. Il compile le transport et le catalogue français et installe un lanceur, une entrée de menu et l’icône de l’application. L’application va dans `${XDG_DATA_HOME:-$HOME/.local/share}/open-blaster` et le lanceur dans `$HOME/.local/bin`. Utilisez le même environnement ou préfixe pour lancer `uninstall.sh`. La mise à jour et la désinstallation utilisent le manifeste d’installation et préservent les préférences. Un fichier installé modifié ou un conflit de chemin est signalé avant son remplacement ou son retrait.

```sh
./install.sh
"$HOME/.local/bin/open-blaster" --demo
./uninstall.sh

prefix=$(mktemp -d)
./install.sh --prefix "$prefix"
"$prefix/bin/open-blaster" --demo --releve
./uninstall.sh --prefix "$prefix"
```

`--prefix` utilise les sous-répertoires `bin` et `share` du chemin fourni. Le répertoire des préférences reste déterminé par la configuration XDG.

### Paquet Debian

```sh
python3 -B packaging/build-deb.py --output-dir ../open-blaster-packages
dpkg-deb -I ../open-blaster-packages/open-blaster_*.deb
dpkg-deb -c ../open-blaster-packages/open-blaster_*.deb
```

Le paquet dérive la version Debian `0.1.0~alpha.2` de la [version applicative](VERSION) affichée par `./open-blaster --version`. Il utilise l’architecture Debian native et s’installe sous `/usr`. Il contient le transport, le catalogue, la licence, les crédits et l’icône du menu. Pour installer ou retirer `open-blaster` sur un système réel, utilisez son gestionnaire de paquets. Pour inspecter le paquet sans l’installer, utilisez `dpkg-deb -x` dans un répertoire temporaire.

La construction fixe les dates d’archive via `SOURCE_DATE_EPOCH`, les propriétaires et la compression. Deux constructions avec les mêmes sources, outils et métadonnées doivent donner les mêmes octets. Les métadonnées Debian utilisent par défaut l’identité GitHub publique du mainteneur. Pour l’assistance, utilisez GitHub Issues. La construction accepte une valeur explicite pour `OPENBLASTER_MAINTAINER`. Le paquet a été construit sous Linux Mint 27. Debian et les autres distributions cibles demandent une validation distincte.

Sous Mint 27, deux constructions ont produit les mêmes octets et le paquet extrait a fonctionné avec un compte ordinaire. Un contrôle antérieur a aussi enregistré, lancé et retiré le paquet dans une racine dpkg temporaire, avec les bibliothèques Mint montées en lecture seule et contrôle des dépendances outrepassé.

APT a résolu les dépendances et installé le paquet alpha.1 dans une machine virtuelle Ubuntu 26.04.1 LTS amd64 propre, issue de l’image cloud officielle Ubuntu Server. Le bureau et le matériel sous Ubuntu restent à qualifier séparément. Pour rejouer les contrôles logiciels dans un invité propre, lancez `apt install ./open-blaster_0.1.0~alpha.2_amd64.deb` et vérifiez `open-blaster --version`, les lancements en français et en anglais, les trois cartes en démo et la désinstallation du paquet. Testez ensuite les scripts d’installation et de désinstallation utilisateur et vérifiez que les préférences existantes sont conservées.

Le workflow construit un conteneur Ubuntu 26.04 sur un runner Ubuntu. Il rejoue la suite GTK isolée avec Noto Sans et avec DejaVu Sans en repli, puis lance les quatre bancs PipeWire privés et dépose un paquet de test. Le conteneur de test ne dispose ni du matériel audio de l’hôte ni du réseau. Les actions Node.js 24 exigent au moins le runner 2.327.1. Une exécution sur GitHub Actions reste à effectuer pour confirmer la récupération des sources, les tests et le dépôt de l’artefact avec ces versions.
