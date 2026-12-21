# Open Blaster

[English](README.md) · [Compilation et tests](BUILD.md#français) · [Contribuer](CONTRIBUTING.md#français) · [Sécurité](SECURITY.md#français) · [Feuille de route](ROADMAP.md#français) · [Notes de version](CHANGELOG.md#français)

Open Blaster est un gestionnaire audio libre pour les cartes Creative Sound Blaster sous Linux. Il reprend la logique éprouvée de [SbAe9-SBC](https://github.com/3xHelix/SbAe9-SBC) et de [SbAe9-Kit](https://github.com/3xHelix/SbAe9-Kit), avec une interface GTK4 native et des adaptations pour le bureau Linux.

**0.1.0-alpha.3 — candidat à la publication.** Les commandes de l’AE-9 standard sont désormais disponibles selon la route et le mode confirmés. La validation matérielle reste partielle pour les trois cartes.

## Notre vision

- Une interface audio native, claire et réactive, conçue en priorité pour Cinnamon, avec GNOME et Xfce comme autres cibles GTK. Les thèmes clair et sombre d’Open Blaster sont conservés. GTK4 reste notre choix, sans dépendance à Libadwaita ni Libadapta.
- Un fonctionnement cohérent avec le bureau : sélectionner casque ou enceintes, régler le volume et utiliser les effets sans avoir à jongler entre les outils. Les flux explicitement routés conservent leur destination.
- Des commandes fiables et adaptées à chaque carte : l’interface distingue les réglages demandés de ceux effectivement confirmés par le pilote. Un panneau peut rester visible mais inactif si la fonction n’est pas disponible.
- Une application légère : Python et GTK4 pour l’interface et la coordination, C pour le transport audio, la réduction des crêtes et le calcul des courbes de l’égaliseur paramétrique. La compilation Meson/Ninja reste générique et reproductible.

## Fonctionnalités

- Vue d’ensemble de la carte, de la connectique, des niveaux en direct et des applications qui jouent du son.
- Lecture : casque ou enceintes, configurations stéréo et multicanales selon le modèle, réglages audio, calibration et test des voies disponibles.
- Enregistrement : sélection des entrées, niveaux, vumètres et effets microphone selon les capacités de la carte.
- Mélangeur : volumes et sourdines des applications et des trajets confirmés. Les sons système identifiés comme notifications ne sont pas affichés comme applications de lecture.
- Égaliseur, effets SBX, Scout Mode et encodeur optique selon le pilote et le mode actif. Les réglages non disponibles sont désarmés.
- Diagnostic, mode démonstration sans accès au matériel, interface française et anglaise, thèmes clair et sombre. Voir les [nouveautés de l’alpha 3](CHANGELOG.md#français).

## Captures d’écran

Mode démonstration isolé, sans accès à la carte ni au bureau réel.

<a href="assets/screenshots/overview.png"><img src="assets/screenshots/overview.png" alt="Vue d’ensemble" width="30%"></a>
<a href="assets/screenshots/mixer.png"><img src="assets/screenshots/mixer.png" alt="Mélangeur" width="30%"></a>
<a href="assets/screenshots/sbx.png"><img src="assets/screenshots/sbx.png" alt="Effets SBX" width="30%"></a>

## Compatibilité

Linux Mint 27 Cinnamon est l’environnement de référence pour les essais matériels. Ubuntu 26.04 LTS est également ciblé : l’alpha.3 a été construite et testée en environnement isolé Ubuntu 26.04.1, mais le bureau et le matériel restent à qualifier. Les quatre suites GTK4 (français/anglais, Noto Sans/DejaVu Sans) de 547 tests chacune sont passées sur Mint et Ubuntu. Les paquets locaux sont identiques à outils constants. La qualification GitHub Actions de ce candidat reste à effectuer.

| Carte | Lecture et mélangeur | Capture et vumètres | Traitement et limites |
| --- | --- | --- | --- |
| **Sound Blaster ZxR** | **Essais matériels.** Les parcours analogiques Enceintes et casque ACM sur PCM 0, RCA Direct stéréo sur PCM 1 et S/PDIF PCM stéréo sur PCM 4 ont été exercés au fil des séances matérielles. L’optique et les dernières corrections de bascule de profil disposent aussi d’essais isolés. | Le micro ACM et What U Hear ont été exercés. La mesure exige un trajet identifié. Les entrées DBpro, le multicanal, le passthrough et la lecture via l’encodeur restent à qualifier séparément. | Les bascules DSP, SBX et Direct sur PCM 0 et certains effets sont couverts sur matériel ou en isolation selon l’opération. Les effets et dispositions d’enceintes dépendent du pilote et du profil. |
| **Sound Blaster AE-7** | **Validation matérielle partielle.** Le maître analogique stéréo, la sourdine et les commandes de mixage par flux ont été essayés sous Cinnamon. | Certains gains et sourdines d’entrée ont été testés sur la session réelle. Les vumètres de lecture et de capture disposent aussi de tests isolés. | Les transitions DSP, SBX et Direct disposent de régressions. La validation se limite aux trajets et réglages essayés. |
| **Sound Blaster AE-9** | **Validation partielle.** Sur l’AE-9 standard 0071, le maître analogique et la sourdine ont été essayés sur Cinnamon dans les profils stéréo et 5.1 qualifiés. La stabilisation alpha.3 a aussi exercé les bascules casque/enceintes, la synchronisation du volume dans les deux sens et les trois modes à 48 kHz sur le témoin matériel M6E. | Les chemins de capture PCM 0 et PCM 3 et le moniteur analogique ont fait l’objet d’observations sur la carte. Les autres trajets et états sont couverts par des tests isolés selon leur périmètre. | Les commandes exigent une identité et un trajet qualifiés. La validation matérielle des autres réglages, du multicanal à l’écoute et des transitions reste à poursuivre. L’AE-9PE est hors périmètre. |
| **Autres modèles** | Aucune commande prise en charge pour cette alpha. | Aucune qualification. | Voir la [feuille de route](ROADMAP.md#français). |

Les pilotes observés lors des essais matériels étaient **0.14.1-zxr** sur ZxR et **0.13.1** sur AE-7. L’analyse AE-9 s’appuie sur les sources locales du pilote 0.14.1-zxr. Ces références décrivent des essais précis. Un pilote Sound Core3D compatible, les contrôles ALSA exposés et une route PipeWire/WirePlumber concordante déterminent les fonctions disponibles. Le pilote s’installe séparément. Le pilote Linux natif CA0132 est hors périmètre. Les essais matériels historiques ne constituent pas une qualification complète de ce candidat. Sur l’AE-9, DSP et SBX nécessitent un PCM compatible à 48 ou 96 kHz. Un PCM ouvert à 44,1 kHz en Direct peut devoir être libéré et rouvert avant confirmation du traitement. Toute modification d’horloge exige une demande confirmée séparément.

## Installer ou essayer

Sur une distribution compatible, lorsqu’un paquet alpha.3 est disponible, installez-le avec APT depuis son dossier de téléchargement :

```sh
sudo apt install ./open-blaster_0.1.0~alpha.3_amd64.deb
open-blaster --version
open-blaster --demo
```

Le pilote Sound Core3D compatible s’installe séparément. La démo ne nécessite aucune carte. Pour retirer le paquet, utilisez `sudo apt remove open-blaster`.

### Construire depuis les sources

Construisez avec Meson ≥ 1.10 et ninja-build. Utilisez Python système 3.14 ou ultérieur avec PyGObject, les typelibs GTK4, Pillow, les liaisons Cairo et libasound. Les outils clients PipeWire (`pw-dump`, `pw-config`, `pw-record`) et WirePlumber (`wpctl`) servent à l’observation et à la mesure. Voir les [instructions de compilation](BUILD.md#français) pour le transport C, le catalogue français et les tests.

```sh
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
meson compile -C work/meson-release
./open-blaster --version
./open-blaster --demo
./open-blaster --demo --releve
./open-blaster
```

Le lanceur du checkout vérifie le stage release avant démarrage. Utilisez `OPENBLASTER_BUILD_DIR` pour sélectionner un autre build Meson. `--version` donne la version applicative sans carte ni affichage. Les informations de diagnostic distinguent la version applicative de celle du module chargé. `--releve` produit du JSON sans ouvrir de fenêtre. `--debug` active les journaux de diagnostic détaillés. Le module natif contient le moteur PEQ obligatoire en double précision. S’il est absent, altéré ou incompatible, reconstruisez le stage vérifié ou réinstallez le paquet complet. Le français et l’anglais sont disponibles dans Paramètres. Le changement de langue prend effet au prochain lancement. Certains noms observés et messages de diagnostic conservent leur texte source.

`--demo` démarre sur une AE-9 simulée. Dans **Paramètres → Carte et routage → Carte simulée**, choisissez ZxR, AE-7 ou AE-9 pour mettre à jour toute l’interface immédiatement. Le choix reste actif jusqu’à la fermeture de la fenêtre. La démo laisse intacts le matériel audio, la session audio et les préférences enregistrées. `--demo --releve` décrit toujours le scénario initial AE-9.

Utilisez les [scripts d’installation et de désinstallation utilisateur](BUILD.md#installation-et-désinstallation-utilisateur) pour installer sans droits administrateur. La [construction Debian](BUILD.md#paquet-debian) produit un `.deb` natif hors de l’instantané source.

## Commandes et signalements

- L’interface distingue la sortie par défaut, la destination réelle des flux et le PCM observé sur la carte. Les flux épinglés conservent leur route. Une identité incertaine ou la présence de plusieurs cartes Creative désarme les commandes matérielles.
- DSP utilise le trajet traité avec le maître SBX arrêté. SBX active les effets pris en charge. Direct contourne les traitements qui nécessitent le DSP. Le mode demandé peut différer du mode confirmé par relecture.
- Vérifiez la portée de chaque confirmation. La fréquence et le quantum peuvent affecter **tout le graphe PipeWire**. Une demande en attente peut être refusée si la cible ou la propriété du réglage change. Une route ambiguë laisse les commandes associées désarmées.
- Contactez le mainteneur via [GitHub Issues](https://github.com/s3boun3t/OpenBlaster/issues) pour vos questions et les bugs. Pour un bug, partez d’une reproduction simulée et ne partagez que des extraits expurgés des relevés réels. Voir les [éléments à fournir](CONTRIBUTING.md#poser-une-question-ou-signaler-un-bug).
- Utilisez le [canal privé de signalement des vulnérabilités](SECURITY.md#français) lorsque le mainteneur l’aura activé pour le dépôt.

[GPL-2.0-only](LICENSE) · [Sources et crédits](THIRD_PARTY_NOTICES.md)
