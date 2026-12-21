# Build and test · Compilation et tests

[English](#english) · [Français](#français) · [README](README.md)

## Meson / Ninja

From the extracted source distribution or development checkout. Use the commands below from the repository root with GCC, Meson 1.10+, Ninja, pkg-config, PipeWire/SPA headers, gettext and the application’s system Python dependencies. The isolated build products are tested by absolute path. Both distribution commands use the Meson stage. The checkout launcher verifies the selected Meson stage before starting the application. Meson/Ninja is the production build chain.

Dans le checkout ou l’archive source extraite, partir de la racine avec GCC, Meson ≥ 1.10, Ninja, pkg-config, les en-têtes PipeWire/SPA, gettext et les dépendances Python système de l’application. Les répertoires suivants sont indépendants. Configurer une fois chacun. Le profil de référence reprend -O2. Aucun de ces profils n’installe de fichier.

```sh
CC=gcc meson setup work/meson-dev --wrap-mode=nodownload -Dbuildtype=debug
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
CC=gcc meson setup work/meson-san --wrap-mode=nodownload -Dbuildtype=debug -Db_sanitize=address,undefined
```

### Private application / Application privée

From the checkout, build with the commands below. The checkout launcher uses the verified Meson runtime. The GTK and PipeWire tests require Bubblewrap. Run the distribution checks separately.

Depuis la racine du checkout, avec les dépendances indiquées plus bas, Bubblewrap, Xvfb, xauth, xdotool, Fontconfig, DejaVu Sans et Noto Sans. Aucun `sudo` ni `meson install`. Après la configuration initiale, relancer la compilation avant chaque essai. Le lanceur du checkout vérifie le stage sélectionné.

```sh
B=work/meson-dev
meson compile -C "$B" -v
OPENBLASTER_BUILD_DIR="$B" ./open-blaster --version
OPENBLASTER_BUILD_DIR="$B" ./open-blaster --demo
```

Par défaut, `./open-blaster` sélectionne `work/meson-release`. La variable `OPENBLASTER_BUILD_DIR` sélectionne un autre build. Un build absent, périmé ou altéré est refusé. `--version` seul lit VERSION et reste disponible avant compilation. Le lanceur du stage et ceux installés exécutent leur instantané distribué.

The checkout defaults to `work/meson-release`. Set `OPENBLASTER_BUILD_DIR` to select another build. Missing, stale or modified builds are refused. A standalone `--version` reads VERSION without building. The distributed launchers execute their own installed snapshot.

La commande sans `--demo` utilise la session audio réelle avec les protections habituelles. Pour l’essai isolé en simulation, utiliser la suite `smoke` ci-dessous. Le fichier desktop conserve `Exec=open-blaster` et suit donc le PATH. Ne pas l’ouvrir directement pour sélectionner le build.

Les fichiers privés sont sous `$B/stage/usr/lib/open-blaster`, le lanceur et les ressources bureau sous `$B/stage/usr/bin` et `$B/stage/usr/share`. Meson vérifie le contenu à chaque passage. Les empreintes et modes figurent dans `$B/stage.json` et `$B/test-root.json`. Avant la compilation, Ninja vérifie les empreintes des sources C et PO et des recettes configurées. Les instantanés de sources produits dans le build alimentent directement le compilateur et msgfmt. Leurs reçus distincts `python/native-proof.json` et `po/catalog-proof.json` lient les empreintes des entrées aux produits effectifs. Un changement de contenu à date restaurée déclenche une nouvelle compilation. Une recette Meson modifiée à date restaurée exige `meson setup --reconfigure "$B"`. Les reçus de compilation restent privés au build. Un reçu de compilation absent ou incohérent force une reconstruction de son produit. Pour le stage et la racine de tests, la comparaison des fichiers et modes reste systématique. En cas de fichier étranger, modifié à la main, obsolète ou de reçu de stage perdu, conserver le dossier et configurer un répertoire neuf.

Ninja checks the source content and configured recipes before compilation. The compiler and msgfmt consume the generated source snapshots, and separate producer receipts bind those inputs to the resulting product hashes. An explicit stale stage is refused. Rebuild with `meson compile -C "$B" stage`. A missing or inconsistent producer receipt triggers recompilation. For a damaged stage or test-root receipt, use a fresh build directory.

### Meson tests / Tests Meson

```sh
B=work/meson-dev
meson test -C "$B" --list
meson test -C "$B" -v --logbase complet
cat "$B/meson-logs/complet.txt"
```

Pour isoler un problème, choisir une ligne. La suite Kit complète demande les deux ZIP de référence présents à la configuration. En leur absence, le contrôle comparatif ne figure pas dans la liste. La suite GTK vérifie toujours le Kit intégré.

```sh
meson test -C "$B" -v --suite smoke
meson test -C "$B" -v --suite gtk
meson test -C "$B" -v fr-noto
## Local checkout with the two verified upstream ZIPs only
meson test -C "$B" -v --suite kit
meson test -C "$B" -v --suite pipewire
```

Les tests isolés montent `$B/test-root` en lecture seule sous `/app`, sans réseau ni carte physique. Les profils GTK couvrent fr/en et Noto/DejaVu. Les bancs route, mixer, rate et metadata créent leurs services privés. Les tests de distribution partagent un build Meson temporaire et utilisent des préfixes isolés. Ils restent hors de la découverte Meson pour éviter la récursion.

```sh
bash python/tests/run-isolated.sh distribution
```

### Debugging / Débogage de la version privée

Pour examiner le chargement du catalogue et de la bibliothèque, utiliser la cible de test avec les chemins privés. Pour déboguer la fenêtre en simulation, lancer Python directement sous GDB, puis saisir `run`.

```sh
B=work/meson-dev
A="$PWD/$B/stage/usr/lib/open-blaster"
meson compile -C "$B" test-root
strace -f -e openat -P "$A/python/pipewire_writer.so" -P "$A/locale/fr/LC_MESSAGES/openblaster.mo" -o "$B/private-open.log" /usr/bin/python3 -IB "$B/test-root/python/tests/check_build.py" "$A/python/pipewire_writer.so" "$A/locale/fr/LC_MESSAGES/openblaster.mo"
gdb --args /usr/bin/python3 -B "$A/python/overview.py" --demo
```

### Build products / Contrôle ciblé des artefacts

Choisir `work/meson-dev` ou `work/meson-release`. Relancer après chaque modification. Le test utilise /usr/bin/python3, vérifie le chemin réellement chargé dans /proc/self/maps, compare les crêtes stéréo et 5.1 au calcul Python et lit le catalogue français. Il ne commande aucune carte.

```sh
B=work/meson-dev
meson compile -C "$B" -v
meson test -C "$B" -v build-products
cat "$B/meson-logs/testlog.txt"
meson introspect "$B" --projectinfo --targets --dependencies --buildoptions > "$B/inspection.json"
ninja -C "$B" -n -d explain
ninja -C "$B" -t commands
nm -D --defined-only "$B/python/pipewire_writer.so"
readelf -dW "$B/python/pipewire_writer.so"
```

Les commandes C sont dans `$B/compile_commands.json`, la configuration dans `$B/meson-logs/meson-log.txt`. Conserver les journaux localement, ils peuvent contenir l’environnement du terminal. Pour diagnostiquer le chargement ou arrêter le test au premier calcul stéréo avec les symboles de développement, relancer la compilation puis utiliser au besoin les commandes suivantes.

```sh
B=work/meson-dev
set -- /usr/bin/python3 -IB python/tests/check_build.py "$B/python/pipewire_writer.so" "$B/po/openblaster.mo"
strace -f -e openat -P "$PWD/$B/python/pipewire_writer.so" -P "$PWD/$B/po/openblaster.mo" -o "$B/open.log" "$@"
gdb -ex 'set breakpoint pending on' -ex 'break ob_peaks_s16le_v1' -ex run --args "$@"
```

### GCC sanitizers / Diagnostic natif

Python charge le module via ctypes. Précharger ASan uniquement dans le processus testé. La détection des fuites de l’interpréteur est désactivée pour ce contrôle des accès mémoire et comportements indéfinis.

```sh
B=work/meson-san
meson compile -C "$B" -v
meson test -C "$B" -v build-products --wrapper "env LD_PRELOAD=$(gcc -print-file-name=libasan.so) ASAN_OPTIONS=detect_leaks=0:halt_on_error=1"
cat "$B/meson-logs/testlog-env.txt"
```

### Distribution from one release build / Distribution depuis un seul build release

Both commands accept the same optional `--build-dir`. Pass the build directory containing `stage.json`, not the stage itself. Without it, each command builds a fresh temporary release with Meson and Ninja. Removal needs neither tool. This checkout requires the Meson files even if a historical binary exists. The public archive includes the Meson build inputs.

Après la configuration de `work/meson-release` ci-dessus, compiler et tester les sources courantes. Les deux commandes relisent le même stage sans le reconstruire. Le contrôle compare les fichiers, permissions et SHA256 au reçu et aux produits du build natif du checkout. Un build de diagnostic, périmé ou incomplet entraîne un refus. Relancer la compilation après chaque changement de source. Sans `--build-dir`, chaque commande prépare son propre build release temporaire. Le retrait utilise seulement le manifeste utilisateur et ne requiert ni Meson ni Ninja.

```sh
B=work/meson-release
meson compile -C "$B" stage
meson test -C "$B" --print-errorlogs
out=$(mktemp -d)
export SOURCE_DATE_EPOCH=1767225600
python3 -B packaging/build-deb.py --build-dir "$B" --output-dir "$out"
(cd "$out" && sha256sum -- *.deb > SHA256SUMS && sha256sum -c SHA256SUMS)
lintian "$out"/*.deb
dpkg-deb -I "$out"/*.deb
dpkg-deb -x "$out"/*.deb "$out/root"
diff -r "$B/stage/usr/lib/open-blaster" "$out/root/usr/lib/open-blaster"
desktop-file-validate "$out"/root/usr/share/applications/*.desktop
xvfb-run -a /usr/bin/python3 -IB python/tests/check_installed_catalog.py "$out/root/usr/lib/open-blaster"
prefix="$out/test prefix"
./install.sh --build-dir "$B" --prefix "$prefix"
"$prefix/bin/open-blaster" --demo --releve
./uninstall.sh --prefix "$prefix"
```

For reproducibility use another empty build directory, the same native toolchain, epoch and maintainer. Compare the receipts and packages. Pour contrôler la reproductibilité, repartir d’un second répertoire vierge avec le même environnement.

```sh
CC=gcc meson setup "$out/build bis" --wrap-mode=nodownload
meson compile -C "$out/build bis" stage
python3 -B packaging/build-deb.py --build-dir "$out/build bis" --output-dir "$out/bis"
cmp "$B/stage.json" "$out/build bis/stage.json"
cmp "$out"/*.deb "$out"/bis/*.deb
```

Both desktop entries share an ID. The user entry names its absolute launcher. The system entry resolves `open-blaster` through PATH. En coexistence, vérifier `command -v open-blaster` et le champ Exec du fichier desktop actif. Utiliser un chemin explicite pour tester chaque version. Retirer la version utilisateur avec son préfixe d’origine, la version système avec son gestionnaire de paquets.

### Reference / Parité avec le témoin validé

Le module release est compilé avec le profil générique -O2 et les symboles locaux retirés à l'édition de liens. Le profil de débogage conserve ses symboles. Pour comparer à un DEB témoin validé, extraire le paquet dans un répertoire temporaire.

Compare the release library and catalog to an extracted, validated Debian package from the same sources and toolchain. A package predating the mandatory PEQ symbol has a different library.

```sh
B=work/meson-release
meson compile -C "$B" stage
meson test -C "$B" -v build-products
reference=$(mktemp -d)
dpkg-deb -x /path/to/validated-open-blaster.deb "$reference"
cmp "$reference/usr/lib/open-blaster/python/pipewire_writer.so" "$B/python/pipewire_writer.so"
cmp "$reference/usr/lib/open-blaster/locale/fr/LC_MESSAGES/openblaster.mo" "$B/po/openblaster.mo"
nm -D --defined-only "$B/python/pipewire_writer.so"
```

La CI teste également la modification des trois sources C et du PO à dates restaurées, avec compilation invalide, reconstruction valide et restauration du témoin. Les sondes C des bancs PipeWire sont des fixtures de test jetables.

## English

Ubuntu 26.04 uses 3.14.3 as the python3-defaults reference. All 3.14.x patch levels are accepted. Check the actual interpreter with `/usr/bin/python3 -V`. The clock policy reader uses `pw-config` from `pipewire-bin`.

Run these commands from the source directory. Use the same system Python for the launcher and its GTK bindings.

| Purpose | Dependencies |
| --- | --- |
| Run and inspect audio | System Python 3.14 or later, PyGObject, GTK4 typelibs (4.22+), Pillow, Cairo bindings, libasound, PipeWire tools and WirePlumber. On Ubuntu/Mint, look for `python3-gi`, `gir1.2-gtk-4.0`, `python3-pil`, `python3-gi-cairo`, `libasound2t64`, `pipewire-bin` and `wireplumber`. |
| Build | Meson 1.10+, Ninja, a C compiler, `pkg-config`, PipeWire and SPA development headers (`libpipewire-0.3-dev`, `libspa-0.2-dev`) and GNU gettext. The Debian package also needs `dpkg-deb` and `readelf` (binutils). Validation uses `lintian` and `desktop-file-utils`. |
| Run isolated tests | Bubblewrap, D-Bus utilities, Xvfb, xauth and xdotool for the demo smoke test. The GTK profiles also require Fontconfig, fonts-dejavu-core and fonts-noto-core. The native benches use PipeWire, WirePlumber and PulseAudio client tools. |

```sh
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
meson compile -C work/meson-release
./open-blaster --demo
meson test -C work/meson-release --print-errorlogs
bash python/tests/run-isolated.sh distribution
```

The build requires `meson` (1.10 or later) and `ninja-build` on Ubuntu 26.04 or Mint 27. The stage contains the shared library and French catalog. Check the source distribution with `sha256sum -c SHA256SUMS` before building. The public source archive contains the adapted Kit and its license and provenance. The two private upstream ZIP comparisons are local-only. The delivered Kit tests run in the public GTK suites.

Both the checkout and the source distribution use the same test inputs in `python/tests/fixtures/pipewire/` (ALSA null configuration, Python harness and two C probes). Missing inputs stop the affected bench before services start.

The test runner uses the verified Meson test root, mounted read-only, with no network and no `/dev/snd`. The distribution suite uses an isolated source mount and a Meson build. The demo smoke test checks JSON output and opens a GTK window under Xvfb. The PipeWire benches start dedicated services and exercise simulated devices. Physical playback requires a compatible, separately installed driver and session.

### User installation and removal

Run `install.sh` from the Meson checkout. It installs a launcher, desktop entry and application icon. The application goes in `${XDG_DATA_HOME:-$HOME/.local/share}/open-blaster` and the executable goes in `$HOME/.local/bin`. Use the same environment or prefix when running `uninstall.sh`. Upgrades and removal use the installation manifest and preserve preferences. A modified installed file or a conflicting path is reported before it can be overwritten or removed.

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

The package derives Debian version `0.1.0~alpha.3` from the [application version](VERSION) reported by `./open-blaster --version`. It uses the native Debian architecture and installs under `/usr`. It includes the transport, catalog, license, credits and menu icon. Use a package manager to install or remove `open-blaster` when you intend to change a real system. To inspect without installing, use `dpkg-deb -x` on a temporary directory.

The builder fixes archive timestamps with `SOURCE_DATE_EPOCH`, ownership and compression. A rebuild with the same source, toolchain and metadata must produce the same bytes. The default Debian maintainer metadata uses the project’s public GitHub identity. Use GitHub Issues for support. The build accepts an explicit `OPENBLASTER_MAINTAINER` override. The package was built and reconstructed on Linux Mint 27 and in an isolated Ubuntu 26.04.1 root, with identical DEBs for the same sources and toolchain. The preceding Meson candidate passed both push and manual GitHub Actions runs. Qualify changes to the build workflow with new runs. Other distributions and desktop integration still need their own validation.

On Mint 27, two builds matched byte for byte and the package ran as an ordinary user after extraction. An earlier check also registered, launched and removed the package in a temporary dpkg root using Mint libraries mounted read-only and dependency checks overridden.

APT resolved and installed the alpha.1 package in a clean Ubuntu 26.04.1 LTS amd64 virtual machine from the official Ubuntu Server cloud image. Ubuntu desktop and hardware qualification remain separate. To repeat the software checks in a clean guest, run `apt install ./open-blaster_0.1.0~alpha.3_amd64.deb` and check `open-blaster --version`, French and English launches, all three demo cards and package removal. Then use the per-user installer and uninstaller and verify that the existing preferences are preserved.

CI uses an Ubuntu 26.04 container on the hosted Ubuntu 24.04 runner. Checkout v7, Cache v6, Upload Artifact v7, Download Artifact v8 and Dependency Review v5 use Node.js 24. Check runner version 2.327.1 or later in the setup log. The upload action retains its ZIP wrapper and artifact names. Download extracts the named artifact and fails on a digest mismatch. The independent image and runtime tar SHA256 checks remain in force. Dependabot groups GitHub Actions updates and keeps Docker updates separate. The image cache is keyed by week and Dockerfile. The compile job builds one release stage and test root, runs the distribution suite against that build, and creates the DEB. The archive preserves modes and receipts. Quality and compile check the exact public HEAD and clean source tree before packaging. Each consumer verifies the transferred image SHA256. Every matrix job checks the compile job's runtime SHA256, then verifies both trees against the source list and receipts. The demo, four GTK language/font combinations, four private PipeWire benches and package inspection (including Lintian) use those files. Sources and transported trees are mounted read-only. Jobs retain their logs and dependency inventory. Ruff, ShellCheck, documentation links, dependency review and Dependabot remain enabled. The source job checks the public HEAD, compares two deterministic source archives and independently reconstructs the DEB from an extracted archive. It then tests stale build refusal and recompilation with preserved C and PO timestamps in that disposable extraction. Upload of the source archive remains limited to the designated tag/manual workflow conditions.

To prepare a public candidate locally, use a fresh destination outside the historical candidate. The source generator normalizes resource paths and its inclusion list. The public HEAD must contain exactly the normalized files with matching modes. Keep SHA256SUMS with the generated source archive or local candidate. The public Git tree can omit it, so normal changes and Dependabot updates do not need to edit a generated checksum. A tracked SHA256SUMS, if retained, must match. A divergent HEAD or extra working-tree file fails before compilation. From a clean public checkout run `python3 -B tools/prepare-public-alpha.py --tracked --check-public`. The compile container also checks the exact public source tree before creating a runtime artifact.

```sh
candidate=$(mktemp -d)
python3 -B tools/prepare-public-alpha.py --destination "$candidate/source"
python3 -B tools/prepare-public-alpha.py --verify --destination "$candidate/source"
python3 -B tools/prepare-public-alpha.py --archive "$candidate/sources.tar.gz"
```

Local container replay with Docker and the reviewed public source tree as GITHUB_WORKSPACE (a directory with the normalized list).

```sh
export GITHUB_WORKSPACE="$candidate/source"
export RUNNER_TEMP=$(mktemp -d)
docker build --build-arg "CI_UID=$(id -u)" -t openblaster-alpha-ci .github/ci
bash .github/ci/container.sh compile
mv "$RUNNER_TEMP/openblaster-packages/runtime.tar.gz" "$RUNNER_TEMP/runtime.tar.gz"
export RUNTIME_SHA256=$(sha256sum "$RUNNER_TEMP/runtime.tar.gz" | cut -d ' ' -f1)
for stage in demo dejavu noto route mixer rate metadata package; do
    bash .github/ci/container.sh "$stage"
done
mkdir "$candidate/extracted"
tar -xzf "$candidate/sources.tar.gz" -C "$candidate/extracted" --same-permissions
CI_SOURCE_DIR="$candidate/extracted" bash .github/ci/container.sh reproduce
```

The reproducibility result applies to the same image, toolchain, epoch and sources. Mint and Ubuntu results are recorded separately. GitHub Actions execution must still qualify the remote workflow.

The Debian artifact includes its SHA256 manifest. Successful tag builds and manual runs on the public alpha branch additionally produce a source archive with a fresh manifest and archive checksum. A manual run can therefore validate that distribution before publishing it. GitHub Actions execution is required to qualify the new workflow.

## Français

Le paquet python3-defaults de référence sous Ubuntu 26.04 est en 3.14.3. Tous les correctifs 3.14.x sont admis. Vérifiez l’interpréteur avec `/usr/bin/python3 -V`. La lecture de la configuration d’horloge utilise `pw-config` fourni par `pipewire-bin`.

Lancez ces commandes depuis le répertoire des sources. Utilisez le même Python système pour le lanceur et ses liaisons GTK.

| Usage | Dépendances |
| --- | --- |
| Lancer et observer l’audio | Python système 3.14 ou ultérieur, PyGObject, typelibs GTK4 ≥ 4.22, Pillow, liaisons Cairo, libasound, outils PipeWire et WirePlumber. Sous Ubuntu/Mint, cherchez `python3-gi`, `gir1.2-gtk-4.0`, `python3-pil`, `python3-gi-cairo`, `libasound2t64`, `pipewire-bin` et `wireplumber`. |
| Compiler | Meson ≥ 1.10, Ninja, compilateur C, `pkg-config`, en-têtes de développement PipeWire et SPA (`libpipewire-0.3-dev`, `libspa-0.2-dev`) et GNU gettext. Le paquet Debian utilise aussi `dpkg-deb` et `readelf` (binutils). La validation utilise `lintian` et `desktop-file-utils`. |
| Exécuter les tests isolés | Bubblewrap, outils D-Bus, Xvfb, xauth et xdotool pour le test de démarrage. Les profils GTK requièrent Fontconfig, fonts-dejavu-core et fonts-noto-core. Les bancs natifs utilisent PipeWire, WirePlumber et les clients PulseAudio. |

```sh
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
meson compile -C work/meson-release
./open-blaster --demo
meson test -C work/meson-release --print-errorlogs
bash python/tests/run-isolated.sh distribution
```

Installer `meson` (1.10 ou ultérieur) et `ninja-build` sur Ubuntu 26.04 ou Mint 27. Le stage contient le module natif et le catalogue français. Vérifier l’archive source extraite avec `sha256sum -c SHA256SUMS` avant construction. Elle contient le Kit adapté, sa licence et sa provenance. Les comparaisons des deux ZIP amont sont réservées au checkout interne. Les tests du Kit intégré tournent dans les suites GTK publiques.

Le checkout et la distribution source utilisent les mêmes fichiers de test sous `python/tests/fixtures/pipewire/` (configuration ALSA null, banc Python et deux sondes C). Si un fichier requis manque, le banc concerné s’arrête avant le lancement des services.

Le lanceur de tests monte la racine de tests Meson vérifiée en lecture seule, sans réseau ni `/dev/snd`. La suite de distribution monte les sources et construit avec Meson dans un environnement isolé. Le test de démarrage vérifie le JSON et ouvre une fenêtre GTK sous Xvfb. Les bancs PipeWire démarrent des services dédiés et exercent des périphériques simulés. La lecture matérielle demande un pilote compatible installé séparément et une session audio.

### Installation et désinstallation utilisateur

Lancez `install.sh` depuis le checkout Meson. Il installe un lanceur, une entrée de menu et l’icône de l’application. L’application va dans `${XDG_DATA_HOME:-$HOME/.local/share}/open-blaster` et le lanceur dans `$HOME/.local/bin`. Utilisez le même environnement ou préfixe pour lancer `uninstall.sh`. La mise à jour et la désinstallation utilisent le manifeste d’installation et préservent les préférences. Un fichier installé modifié ou un conflit de chemin est signalé avant son remplacement ou son retrait.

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

Le paquet dérive la version Debian `0.1.0~alpha.3` de la [version applicative](VERSION) affichée par `./open-blaster --version`. Il utilise l’architecture Debian native et s’installe sous `/usr`. Il contient le transport, le catalogue, la licence, les crédits et l’icône du menu. Pour installer ou retirer `open-blaster` sur un système réel, utilisez son gestionnaire de paquets. Pour inspecter le paquet sans l’installer, utilisez `dpkg-deb -x` dans un répertoire temporaire.

La construction fixe les dates d’archive via `SOURCE_DATE_EPOCH`, les propriétaires et la compression. Deux constructions avec les mêmes sources, outils et métadonnées doivent donner les mêmes octets. Les métadonnées Debian utilisent par défaut l’identité GitHub publique du mainteneur. Pour l’assistance, utilisez GitHub Issues. La construction accepte une valeur explicite pour `OPENBLASTER_MAINTAINER`. Le paquet a été construit et reconstruit sous Linux Mint 27 et dans une racine isolée Ubuntu 26.04.1, avec des DEB identiques à sources et outils identiques. Le candidat Meson précédent a réussi les exécutions GitHub Actions push et manuelle. Qualifier les changements du workflow par de nouvelles exécutions. Les autres distributions et l’intégration au bureau demandent leur propre validation.

Sous Mint 27, deux constructions ont produit les mêmes octets et le paquet extrait a fonctionné avec un compte ordinaire. Un contrôle antérieur a aussi enregistré, lancé et retiré le paquet dans une racine dpkg temporaire, avec les bibliothèques Mint montées en lecture seule et contrôle des dépendances outrepassé.

APT a résolu les dépendances et installé le paquet alpha.1 dans une machine virtuelle Ubuntu 26.04.1 LTS amd64 propre, issue de l’image cloud officielle Ubuntu Server. Le bureau et le matériel sous Ubuntu restent à qualifier séparément. Pour rejouer les contrôles logiciels dans un invité propre, lancez `apt install ./open-blaster_0.1.0~alpha.3_amd64.deb` et vérifiez `open-blaster --version`, les lancements en français et en anglais, les trois cartes en démo et la désinstallation du paquet. Testez ensuite les scripts d’installation et de désinstallation utilisateur et vérifiez que les préférences existantes sont conservées.

La CI construit sur Ubuntu 26.04 dans un conteneur lancé par le runner hébergé Ubuntu 24.04. Checkout v7, Cache v6, Upload Artifact v7, Download Artifact v8 et Dependency Review v5 utilisent Node.js 24. Vérifier la version du runner 2.327.1 ou ultérieure dans son journal d’initialisation. Upload conserve l’enveloppe ZIP et le nom des artefacts. Download extrait l’artefact nommé et échoue en cas de divergence d’empreinte. Les contrôles SHA256 indépendants des tar d’image et de runtime sont conservés. Dependabot regroupe les actions GitHub, avec des mises à jour Docker séparées. Cache de l’image par semaine et Dockerfile. Compile construit une fois le stage et la racine de tests, exécute les tests de distribution sur ce build puis produit le DEB. Quality et compile contrôlent HEAD et l’arbre public exact avant construction. Chaque consommateur contrôle le SHA256 de l’image transmise. Chaque job vérifie le SHA256 runtime transmis par compile, les reçus et les modes. Garder SHA256SUMS avec l’archive générée, hors de la branche publique pour faciliter les mises à jour. Un SHA256SUMS suivi doit correspondre. Précontrôle du checkout public propre avec `python3 -B tools/prepare-public-alpha.py --tracked --check-public`. La démo, les quatre couples langue/police, les quatre bancs PipeWire privés et le contrôle Debian avec Lintian réutilisent ces artefacts. Sources et arbres transmis en lecture seule. Journaux, inventaire APT, Ruff, ShellCheck, liens, revue des dépendances et Dependabot conservés. Le job source vérifie HEAD contre la liste publique normalisée, compare deux archives déterministes, reconstruit indépendamment le DEB depuis l’archive extraite puis teste le refus et la reconstruction des produits C/MO à dates restaurées dans cette copie jetable. Voir les commandes de [rejeu local](#english). Les résultats Mint et Ubuntu sont distincts et la qualification effective du workflow exige un passage GitHub Actions.

L’artefact Debian contient son manifeste SHA256. Les exécutions réussies sur les tags et les lancements manuels sur la branche alpha publique produisent aussi une archive source avec son manifeste recalculé et l’empreinte de l’archive. Un lancement manuel permet de valider cette distribution avant publication. Une exécution sur GitHub Actions reste nécessaire pour qualifier le nouveau workflow.

### Mandatory PEQ engine / Moteur PEQ obligatoire

Meson compiles `python/peq.c` into `python/pipewire_writer.so` with libm, generic double precision, fast math disabled and floating-point contraction off. No Python fallback is shipped. Run the verified stage, never the source module in isolation. If the required PEQ engine fails its SHA-256 or ABI check, rebuild in a fresh directory or reinstall the complete package. Do not copy individual libraries.

Meson intègre le moteur dans le module natif existant. Le stage inscrit son empreinte dans `python/peq.py` et l’import contrôle le fichier puis une réponse connue. En cas d’erreur, reconstruire dans un dossier neuf ou réinstaller le paquet complet. Le témoin Python indépendant reste dans les tests. La cible CPU reste générique. Sur Mint 27 et Ubuntu 26.04 amd64, le symbole `hypot` de libm porte la version GLIBC_2.35. Le DEB déduit donc `libc6 (>= 2.35)` au lieu de 2.14. Aucun paquet supplémentaire n’est nécessaire.

```bash
meson compile -C "$B" test-root
meson test -C "$B" --print-errorlogs
nm -D --defined-only "$B/python/pipewire_writer.so" | grep ' ob_peq_curve_v1$'
```

ABI C interne, `int ob_peq_curve_v1(const double *coeff, size_t nc, const double *freq, size_t n, double fs, double *out, size_t capacity)`. Les longueurs comptent des doubles. Chaque filtre actif fournit b0, b1, b2, a0, a1, a2. Les fréquences et la fréquence d’échantillonnage sont en Hz. Le propriétaire garantit les tailles réelles, l’alignement et la durée de vie des zones. La sortie de capacité au moins n ne chevauche aucune entrée. Pointeur nul admis uniquement pour une zone vide. Succès 0, arguments invalides 1, entrée non finie 2, dénominateur nul 3, dépassement numérique 4. Ignorer toute la sortie en cas d’erreur.
