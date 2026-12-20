# Open Blaster

[English](README.md) · [Compilation et tests](BUILD.md#français) · [Contribuer](CONTRIBUTING.md#français) · [Sécurité](SECURITY.md#français) · [Feuille de route](ROADMAP.md#français) · [Notes de version provisoires](CHANGELOG.md#français)

Open Blaster est un portage natif Python et GTK4 de [SbAe9-SBC](https://github.com/3xHelix/SbAe9-SBC) pour les cartes Creative Sound Blaster sous Linux. Il réunit lecture, enregistrement, mélangeur, effets et diagnostic matériel dans une seule interface. Le portage est parti de SBC 0.25.0 et de SbAe9-Kit 0.4.2.

**Candidat alpha.** `0.1.0-alpha.2` met à jour la première alpha publique.

## Captures d’écran

Mode démonstration isolé, sans accès à la carte ni au bureau réel.

<a href="assets/screenshots/overview.png"><img src="assets/screenshots/overview.png" alt="Vue d’ensemble" width="30%"></a>
<a href="assets/screenshots/mixer.png"><img src="assets/screenshots/mixer.png" alt="Mélangeur" width="30%"></a>
<a href="assets/screenshots/sbx.png"><img src="assets/screenshots/sbx.png" alt="Effets SBX" width="30%"></a>

## Compatibilité

Les essais matériels ont été menés sous **Linux Mint 27 Cinnamon**. La compilation et les tests logiciels isolés ont utilisé Python 3.14.4, GTK 4.22.4 et PipeWire 1.6.2. Le paquet alpha.1 a été installé par APT dans une machine virtuelle **Ubuntu 26.04.1 LTS** amd64 propre. La construction Meson et quatre suites GTK4 de 524 tests chacune ont été vérifiées localement sur Mint 27 et dans une racine isolée Ubuntu 26.04.1, avec Noto Sans et DejaVu Sans. La qualification GitHub Actions reste à effectuer. Le bureau et le matériel sous Ubuntu restent à qualifier séparément.

| Carte | Lecture et mélangeur | Capture et vumètres | Traitement et limites |
| --- | --- | --- | --- |
| **Sound Blaster ZxR** | **Essais matériels.** Les parcours analogiques Enceintes et casque ACM sur PCM 0, RCA Direct stéréo sur PCM 1 et S/PDIF PCM stéréo sur PCM 4 ont été exercés au fil des séances matérielles. L’optique et les dernières corrections de bascule de profil disposent aussi d’essais isolés. | Le micro ACM et What U Hear ont été exercés. La mesure exige un trajet identifié. Les entrées DBpro, le multicanal, le passthrough et la lecture via l’encodeur restent à qualifier séparément. | Les bascules DSP, SBX et Direct sur PCM 0 et certains effets sont couverts sur matériel ou en isolation selon l’opération. Les effets et dispositions d’enceintes dépendent du pilote et du profil. |
| **Sound Blaster AE-7** | **Validation matérielle partielle.** Le maître analogique stéréo, la sourdine et les commandes de mixage par flux ont été essayés sous Cinnamon. | Certains gains et sourdines d’entrée ont été testés sur la session réelle. Les vumètres de lecture et de capture disposent aussi de tests isolés. | Les transitions DSP, SBX et Direct disposent de régressions. La validation se limite aux trajets et réglages essayés. |
| **Sound Blaster AE-9** | **Validation partielle.** Sur l’AE-9 standard 0071, le maître analogique et la sourdine ont été essayés sur Cinnamon dans les profils stéréo et 5.1 qualifiés. | Les chemins de capture PCM 0 et PCM 3 et le moniteur analogique ont fait l’objet d’observations sur la carte. Les autres trajets et états sont couverts par des tests isolés selon leur périmètre. | Les commandes exigent une identité et un trajet qualifiés. La validation matérielle des autres réglages, du multicanal à l’écoute et des transitions reste à poursuivre. L’AE-9PE est hors périmètre. |
| **Autres modèles** | Aucune commande prise en charge pour cette alpha. | Aucune qualification. | Voir la [feuille de route](ROADMAP.md#français). |

Les pilotes observés lors des essais matériels étaient **0.14.1-zxr** sur ZxR et **0.13.1** sur AE-7. L’analyse AE-9 s’appuie sur les sources locales du pilote 0.14.1-zxr. Ces références décrivent des essais précis. Un pilote Sound Core3D compatible, les contrôles ALSA exposés et une route PipeWire/WirePlumber concordante déterminent les fonctions disponibles. Le pilote s’installe séparément.

## Démarrer

Construisez avec Meson ≥ 1.10 et ninja-build. Utilisez Python système 3.14 ou ultérieur avec PyGObject, les typelibs GTK4, Pillow, les liaisons Cairo et libasound. Les outils clients PipeWire (`pw-dump`, `pw-config`, `pw-record`) et WirePlumber (`wpctl`) servent à l’observation et à la mesure. Voir les [instructions de compilation](BUILD.md#français) pour le transport C, le catalogue français et les tests.

```sh
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
meson compile -C work/meson-release
./open-blaster --version
./open-blaster --demo
./open-blaster --demo --releve
./open-blaster
```

Le lanceur du checkout vérifie le stage release avant démarrage. Utilisez `OPENBLASTER_BUILD_DIR` pour sélectionner un autre build Meson. `--version` donne la version applicative sans carte ni affichage. Le panneau Informations de la fiche carte la distingue de la version du module chargé. `--releve` produit du JSON sans ouvrir de fenêtre. `--debug` active les journaux de diagnostic détaillés. Sans le transport compilé, l’application fonctionne en observation. Le français et l’anglais sont disponibles dans Paramètres. Le changement de langue prend effet au prochain lancement. Certains noms observés et messages de diagnostic conservent leur texte source.

`--demo` démarre sur une AE-9 simulée. Dans **Paramètres → Carte et routage → Carte simulée**, choisissez ZxR, AE-7 ou AE-9 pour mettre à jour toute l’interface immédiatement. Le choix reste actif jusqu’à la fermeture de la fenêtre. La démo laisse intacts le matériel audio, la session audio et les préférences enregistrées. `--demo --releve` décrit toujours le scénario initial AE-9.

Utilisez les [scripts d’installation et de désinstallation utilisateur](BUILD.md#installation-et-désinstallation-utilisateur) pour installer sans droits administrateur. La [construction Debian](BUILD.md#paquet-debian) produit un `.deb` natif hors de l’instantané source.

## Commandes et signalements

- L’interface distingue la sortie par défaut, la destination réelle des flux et le PCM observé sur la carte. Les flux épinglés conservent leur route. Une identité incertaine ou la présence de plusieurs cartes Creative désarme les commandes matérielles.
- DSP utilise le trajet traité avec le maître SBX arrêté. SBX active les effets pris en charge. Direct contourne les traitements qui nécessitent le DSP. Le mode demandé peut différer du mode confirmé par relecture.
- Vérifiez la portée de chaque confirmation. La fréquence et le quantum peuvent affecter **tout le graphe PipeWire**. Une demande en attente peut être refusée si la cible ou la propriété du réglage change. Une route ambiguë laisse les commandes associées désarmées.
- Contactez le mainteneur via [GitHub Issues](https://github.com/s3boun3t/OpenBlaster/issues) pour vos questions et les bugs. Pour un bug, partez d’une reproduction simulée et ne partagez que des extraits expurgés des relevés réels. Voir les [éléments à fournir](CONTRIBUTING.md#poser-une-question-ou-signaler-un-bug).
- Utilisez le [canal privé de signalement des vulnérabilités](SECURITY.md#français) lorsque le mainteneur l’aura activé pour le dépôt.

[GPL-2.0-only](LICENSE) · [Sources et crédits](THIRD_PARTY_NOTICES.md)
