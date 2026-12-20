# Draft release notes · Notes de version provisoires

[English](#english) · [Français](#français) · [README](README.md)

## English

### 0.1.0-alpha.2 · Unreleased

- The Sound Blaster AE-9 ACM keeps all six connector labels and their indicators separate in compact layouts with either Noto Sans or DejaVu Sans. Text wraps using the active font's metrics. Connection panels keep a stable height by moving detailed PCM information to Diagnostics.
- The playback signal path switches to a vertical layout when the visible area narrows. The horizontal path keeps its 100/52 px heights, and resizing preserves the animation phase.
- GTK tests wait for actual allocation, reflow, painted nodes and animation progress. The four regression cases passed under Ubuntu 26.04.1 LTS with DejaVu Sans in a virtual machine without network or audio devices.
- CI uses Node.js 24 actions (Checkout v7, Cache v6, Upload Artifact v7, Download Artifact v8 and Dependency Review v5). Dependabot groups GitHub Actions updates. It still runs the isolated full GTK suite with both fonts and all four private PipeWire benches. Meson/Ninja builds one verified stage and test root for the matrix. Source archive reconstruction and GitHub Actions qualification are tracked separately.
- For the amd64 package, use `sudo apt install ./open-blaster_0.1.0~alpha.2_amd64.deb` on a compatible system. See [installation and dependencies](BUILD.md). Ubuntu desktop and hardware coverage remain separate. Hardware validation covers the documented ZxR paths and selected AE-7 functions. The standard AE-9 has partial hardware validation of the analog master, mute and qualified capture paths. Further hardware qualification remains open.

### 0.1.0-alpha.1

- Native GTK4 port of SbAe9-SBC with a persistent playback bar, route and PCM observation, a per-stream mixer, meters and model-aware controls.
- ZxR stereo and optical paths and existing AE-7 stereo controls where the card, driver and route qualify. AE-9 observation and simulated meters with hardware writes disabled. See the [compatibility matrix](README.md#compatibility).
- English and French interface and documentation, a demo mode with a ZxR, AE-7 or AE-9 selector, and optional JSON reports. Local building of the audio transport and the French catalog is documented in [Build and test](BUILD.md).
- Source candidate with the official Open Blaster icon, user installation and removal scripts, a separate Debian build and an isolated CI workflow.

#### Installation

- From the source snapshot, run `./install.sh` without administrator privileges. Try `"$HOME/.local/bin/open-blaster" --demo` and use `./uninstall.sh` to remove that installation. See [prerequisites and user installation](BUILD.md#user-installation-and-removal).
- Install the amd64 package with `sudo apt install ./open-blaster_0.1.0~alpha.1_amd64.deb` on a compatible system. Run `open-blaster --version` to check the application version and `sudo apt remove open-blaster` to uninstall it. Install a compatible Sound Core3D driver separately for hardware use.

#### Validation and limits

- In a clean Ubuntu 26.04.1 LTS amd64 virtual machine, APT installed and removed the test package. The application version, French and English launches, and all three demo cards were checked as an ordinary user. A separate user install, upgrade and removal preserved the existing preferences. Ubuntu desktop integration and physical audio remain to be tested.
- On Linux Mint 27, the source candidate used for packaging validation passed 364 isolated GTK4 tests and four private PipeWire benches. Hardware tests cover the ZxR paths documented in the compatibility matrix and selected AE-7 features. AE-9 observations and meters were checked in simulation. Its hardware writes remain disabled. Driver, profile and routing determine which hardware controls are available.
- Use [GitHub Issues](https://github.com/s3boun3t/OpenBlaster/issues) for questions and bugs. Use the private channel for vulnerabilities once enabled. See [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).

## Français

### 0.1.0-alpha.2 · Non publiée

- Sur le module ACM de la Sound Blaster AE-9, les six libellés de prises et leurs repères restent distincts en largeur compacte avec Noto Sans et DejaVu Sans. Les retours à la ligne s’adaptent aux métriques de la police chargée. Les panneaux Connectique conservent leur hauteur, avec les détails PCM dans Diagnostic.
- Le chemin du signal de Lecture se replie à la verticale lorsque la largeur visible diminue. Le tracé horizontal conserve ses hauteurs de 100 et 52 px, et le redimensionnement préserve la phase de l’animation.
- Les tests GTK attendent l’allocation, le changement de disposition, les nœuds peints et l’avancement de l’animation. Les quatre cas de régression sont passés sous Ubuntu 26.04.1 LTS avec DejaVu Sans dans une VM sans réseau ni périphérique audio.
- La CI utilise les actions Node.js 24 Checkout v7, Cache v6, Upload Artifact v7, Download Artifact v8 et Dependency Review v5. Dependabot regroupe les mises à jour des actions GitHub. Elle exécute toujours la suite GTK4 isolée avec les deux polices et les quatre bancs PipeWire privés. Meson/Ninja produit un stage et une racine de tests vérifiés pour la matrice. La reconstruction de l’archive source et la qualification GitHub Actions sont suivies séparément.
- Pour installer le paquet amd64 sur un système compatible, utilisez `sudo apt install ./open-blaster_0.1.0~alpha.2_amd64.deb`. Voir [l’installation et les dépendances](BUILD.md#français). La qualification du bureau et du matériel sous Ubuntu reste distincte. Les essais matériels couvrent les trajets ZxR documentés et certaines fonctions de l’AE-7. L’AE-9 standard dispose d’une validation matérielle partielle du maître analogique, de la sourdine et des trajets de capture qualifiés. Les autres essais matériels restent ouverts.

### 0.1.0-alpha.1

- Portage natif GTK4 de SbAe9-SBC avec barre de lecture permanente, observation des routes et PCM, mixage par flux, vumètres et commandes adaptées au modèle.
- Parcours ZxR stéréo et optique et commandes stéréo AE-7 existantes lorsque la carte, le pilote et le trajet sont qualifiés. Observation de l’AE-9 et vumètres simulés avec écritures matérielles désarmées. Voir la [matrice de compatibilité](README.fr.md#compatibilité).
- Interface et documentation en français et en anglais, mode démonstration avec sélecteur ZxR, AE-7 ou AE-9, et relevés JSON à la demande. La [procédure de compilation et de test](BUILD.md#français) couvre le transport audio et le catalogue français.
- Candidat distribué sous forme de sources avec l’icône officielle d’Open Blaster, scripts d’installation et de désinstallation utilisateur, construction Debian séparée et workflow CI isolé.

#### Installation depuis les sources ou le paquet

- Depuis l’instantané source, lancez `./install.sh` sans droits administrateur. Essayez `"$HOME/.local/bin/open-blaster" --demo` et retirez cette installation avec `./uninstall.sh`. Consultez les [prérequis et l’installation utilisateur](BUILD.md#installation-et-désinstallation-utilisateur).
- Installez le paquet amd64 avec `sudo apt install ./open-blaster_0.1.0~alpha.1_amd64.deb` sur un système compatible. Vérifiez la version applicative avec `open-blaster --version` et désinstallez avec `sudo apt remove open-blaster`. Installez séparément un pilote Sound Core3D compatible pour utiliser une carte réelle.

#### Validation et limites

- Dans une machine virtuelle Ubuntu 26.04.1 LTS amd64 propre, APT a installé puis retiré le paquet d’essai. La version applicative, les lancements en français et en anglais et les trois cartes en démo ont été vérifiés avec un compte ordinaire. Une installation utilisateur distincte, sa mise à jour et son retrait ont conservé les préférences existantes. L’intégration au bureau et l’audio sur matériel restent à tester sous Ubuntu.
- Sous Linux Mint 27, le candidat source final du lot d’empaquetage a passé 364 tests GTK4 isolés et quatre bancs PipeWire privés. La validation matérielle porte sur les trajets ZxR documentés dans la matrice de compatibilité et certaines fonctions de l’AE-7. L’AE-9 est couverte en simulation et ses écritures matérielles sont désarmées. Le pilote, le profil et le routage déterminent les commandes matérielles disponibles.
- Utilisez [GitHub Issues](https://github.com/s3boun3t/OpenBlaster/issues) pour vos questions et les bugs. Utilisez le canal privé pour les vulnérabilités après son activation. Voir [Contribuer](CONTRIBUTING.md#français) et [Sécurité](SECURITY.md#français).
