# Changelog · Notes de version

[English](#english) · [Français](#français) · [README](README.md)

## English

### 0.1.0-alpha.3 · Release candidate

This version includes the changes from the unpublished alpha.2, as well as the subsequent AE-9, performance and build improvements.

#### For users

- **AE-9 support extended:** standard AE-9 (0071) now offers model-specific playback, input selection (ACM microphone, RCA line-in, optical input and What U Hear), DSP/SBX/Direct modes, DAC settings, speaker calibration, equalizer, Scout and microphone effects where the driver and route permit them.
- **Desktop integration:** headphone/speaker selection is centralized in the bottom playback bar; volume and source changes are synchronized with the confirmed desktop route. Explicitly routed streams remain separate. System notification sounds are filtered from the application list.
- **Interface:** improved layout, connector labels, adaptive vertical signal paths, channel meters (including 5.1), and more consistent resizing. Hardware details are grouped in Diagnostics. The light and dark themes and native GTK4 interface are retained.
- **Performance:** audio state monitoring reacts to events instead of continuously rebuilding the full state. Meter drawing and Scout animation have been optimized, with the aim of reducing unnecessary CPU/GPU work while preserving useful feedback.
- **AE-9 mode transitions:** when an open Direct stream uses a rate incompatible with DSP or SBX, the interface explains that a compatible stream is required. No automatic clock change is made without a separate confirmed request.
- **Installation:** Meson/Ninja is the single production build system. A native Debian package and reproducible source archive can be built. See [build and installation](BUILD.md).

#### For developers

- ALSA read-only observation uses a persistent handle with event-based control invalidation, metadata refresh, identity checks and periodic reconciliation. PipeWire uses differential graph monitoring with renewal on ambiguous records or loss of connection. Commands retain independent identity, route, admission and readback checks.
- The mandatory C PEQ engine uses generic double-precision computation, with fast math and floating-point contraction disabled. Its ABI and stage fingerprint are checked; no Python runtime fallback. The independent Python reference remains in tests. Existing presets and import/export are preserved.
- Native peak reduction and batched Cairo meter drawing preserve peak indicators, themes and six-channel mapping. Unchanged confirmed snapshots avoid redundant GTK widget updates. Scout retains its optimized animation cadence.
- Meson/Ninja builds the native library, translations, runtime and isolated test tree. Producer receipts bind inputs to outputs; package/source reconstruction and tamper/stale-build checks protect distribution integrity. Builds target generic CPUs, not the developer’s processor.
- Local qualification: 4 × 547 GTK4 tests on each of Mint 27 and Ubuntu 26.04.1 (isolated); Kit 51/51, manifest 18/18 and four private PipeWire benches. The packages built on Mint and Ubuntu matched byte for byte with matching tools. Remote CI is pending for this candidate.

#### Compatibility and known limitations

- AE-9 standard, AE-7 and ZxR have partial hardware qualification; not all controls and routes have been physically tested with this version. AE-9PE and the native Linux CA0132 driver are outside the supported scope. A compatible dedicated Sound Core3D driver is installed separately.
- GNOME and Xfce are desktop targets, not fully qualified environments. Ubuntu desktop and hardware qualification remain separate from isolated build tests. See [compatibility](README.md#compatibility).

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

### 0.1.0-alpha.3 · Candidat à la publication

Cette version inclut les changements de l’alpha 2, non publiée, ainsi que les améliorations ultérieures du support AE-9, des performances et de la compilation.

#### Pour les utilisateurs

- **Support AE-9 étendu :** l’AE-9 standard (0071) dispose désormais de réglages de lecture adaptés, des entrées micro ACM, ligne RCA, optique et What U Hear, des modes DSP/SBX/Direct, des réglages DAC, du calibrage des enceintes, de l’égaliseur, de Scout et des effets microphone selon le pilote et le trajet disponibles.
- **Intégration au bureau :** la sélection casque/enceintes est centralisée dans la barre inférieure ; le volume et les changements de source suivent la route confirmée du bureau. Les flux routés explicitement restent distincts. Les sons de notification système sont filtrés de la liste des applications.
- **Interface :** disposition, libellés de connectique, chemins du signal verticaux adaptatifs, vumètres (dont le 5.1) et redimensionnement améliorés. Les détails matériels sont regroupés dans Diagnostic. GTK4 natif et les thèmes clair/sombre sont conservés.
- **Performances :** l’observation des états audio réagit aux événements plutôt que de reconstruire en permanence l’état complet. Le dessin des vumètres et l’animation Scout ont été optimisés pour limiter le travail CPU/GPU inutile sans perdre les retours utiles.
- **Bascules de mode AE-9 :** si un flux Direct ouvert utilise une fréquence incompatible avec DSP ou SBX, l’interface indique qu’un flux compatible est nécessaire. Aucun changement automatique d’horloge sans demande confirmée séparément.
- **Installation :** Meson/Ninja devient l’unique chaîne de construction de production. Un paquet Debian natif et une archive source reproductible peuvent être construits. Voir [compilation et installation](BUILD.md#français).

#### Pour les développeurs

- L’observation ALSA en lecture seule utilise un descripteur persistant : invalidation des contrôles sur événement, actualisation des métadonnées, vérification d’identité et réconciliation périodique. PipeWire utilise une surveillance différentielle du graphe, avec renouvellement en cas d’ambiguïté ou de perte de connexion. Les écritures gardent leurs propres contrôles d’identité, de route, d’admission et de relecture.
- Le moteur PEQ obligatoire en C utilise des calculs génériques en double précision, sans fast math ni contraction des opérations flottantes. Son ABI et l’empreinte du stage sont contrôlées ; aucun repli Python à l’exécution. Le témoin Python indépendant demeure dans les tests. Les profils et l’import/export sont conservés.
- La réduction native des crêtes et le regroupement des tracés Cairo préservent les repères de crête, les thèmes et l’association des six canaux. Les états confirmés inchangés évitent des mises à jour GTK redondantes. Scout conserve sa cadence d’animation optimisée.
- Meson/Ninja construit la bibliothèque native, les traductions, le runtime et l’arbre de tests isolés. Les reçus de compilation lient les entrées aux produits ; la reconstruction du paquet et des sources ainsi que les contrôles d’altération et de péremption protègent la distribution. La compilation cible des CPU génériques, pas celui du développeur.
- Qualification locale : 4 × 547 tests GTK4 sur chacune des distributions Mint 27 et Ubuntu 26.04.1 (isolée), Kit 51/51, manifeste 18/18 et quatre bancs PipeWire privés. Les paquets construits sous Mint et Ubuntu sont identiques octet pour octet à outils identiques. La CI distante de ce candidat reste à effectuer.

#### Compatibilité et limites connues

- L’AE-9 standard, l’AE-7 et la ZxR disposent d’une qualification matérielle partielle ; tous les réglages et trajets n’ont pas été essayés physiquement avec cette version. L’AE-9PE et le pilote Linux natif CA0132 sont hors périmètre. Un pilote Sound Core3D dédié compatible s’installe séparément.
- GNOME et Xfce sont des environnements cibles, pas des environnements intégralement qualifiés. Le bureau et le matériel sous Ubuntu restent à qualifier séparément des tests de construction isolés. Voir la [compatibilité](README.fr.md#compatibilité).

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
