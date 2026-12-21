# Sources and credits · Sources et crédits

[English](#english) · [Français](#français) · [README](README.md)

## English

### Code and catalogs

- Open Blaster's GPL-2.0-only code is distributed under [GNU GPL version 2](LICENSE). The four modules integrated from [SbAe9-Kit 0.7.2](https://github.com/3xHelix/SbAe9-Kit/tree/b4f1b6e909c3279c65f7634a9c1c6545774b5bae), the [GPL license text](python/sbae9kit/COPYING), the selected 0.6.0 behavior references and the ALSA/PipeWire adaptations are described in the [Kit provenance](python/sbae9kit/PROVENANCE.md).
- The port started from [SbAe9-SBC 0.25.0, `faf42c39c53c3520092e24ad32e6e75e6aab837c`](https://github.com/3xHelix/SbAe9-SBC/tree/faf42c39c53c3520092e24ad32e6e75e6aab837c). `python/sbx_profiles.py` carries presets from `sbcommand/profiles.py`. `python/recording_meter.py` adapts the SBC `pw-record` meter to GTK/GLib. The French section records the ZxR fork and driver revisions and the AE-9 references. The port's native C transport and the isolated probes from lots 1A/1B are included as source.
- The [French Python PO](po/openblaster-python-fr.po) and [POT](po/openblaster-python.pot) are the active gettext sources. The French PO credits Open Blaster contributors. Its source references point to Python. A local comparison with the earlier Rust `po/fr.po` found 22 shared compiled keys, 21 with identical French text. The historical Rust catalog credited “Open Blaster” as Last-Translator. The checked catalogs establish collective credits and textual matches. The local records do not identify individual translators for those entries.

### Artwork

| Files under `data/playback-icons/` | Local source evidence | Attribution status |
| --- | --- | --- |
| `guides.svg`, `headphone.svg`, `listener.svg`, `screen.svg`, `speaker.svg`, `sub.svg` | Speaker plan in Open Blaster V19.5, `speaker-plan.js`. The paths or shape coordinates match the local kit and HTML. | Project source identified. The checked local source carries no individual credit or inherited notice. |
| `scout-v19.5.svg` | Radar in Open Blaster V19.5, `treatment-modes.js`. The four paths and dial structure match. | Project source identified. The checked local source carries no individual credit or inherited notice. |
| `signal-graph.svg`, `signal-pcm.svg`, `signal-speakers.svg` | Three original Open Blaster pictograms drawn for this candidate. They retain the existing view box and theme accent. | The replacement SVGs carry SPDX GPL-2.0-only identifiers. |

The card, ACM and connector illustrations and the official Open Blaster icon (`assets/icons/open-blaster.svg`) were generated with the assistant during the project. Connector markers use the Creative guides as reference. These credits describe provenance. Any third-party rights or trademarks require their own verification. The Creative PDFs, original app logos and full mockups are outside the candidate. Running-app icons and fonts come from the installed desktop and applications.

Python, GTK4, PyGObject, Pillow, Cairo, ALSA, PipeWire, WirePlumber and the compatible driver are installed separately.

## Français

### Code et catalogues

- Open Blaster et les adaptations indiquées `GPL-2.0-only` sont distribués sous la [GNU GPL version 2 uniquement](LICENSE).
- Le répertoire [`python/sbae9kit/`](python/sbae9kit/PROVENANCE.md) intègre quatre modules issus de [SbAe9-Kit 0.7.2](https://github.com/3xHelix/SbAe9-Kit/tree/b4f1b6e909c3279c65f7634a9c1c6545774b5bae) sous GPL-2.0-only. Le portage initial utilisait le Kit 0.4.2 livré par [SbAe9-SBC 0.25.0](https://github.com/3xHelix/SbAe9-SBC/tree/faf42c39c53c3520092e24ad32e6e75e6aab837c). La révision initiale du Kit était [`32d38dc86c91ba8ffd409962dfff34adb459347d`](https://github.com/3xHelix/SbAe9-Kit/tree/32d38dc86c91ba8ffd409962dfff34adb459347d). Le texte [`COPYING`](python/sbae9kit/COPYING) est conservé depuis le portage initial. La provenance du Kit décrit les adaptations ALSA et PipeWire. La version 0.6.0 (`41218b04e87c831c42a3d759ffb0cc1312c7e26d`) a servi de référence de comportement.
- `python/peq.py` conserve les formats locaux et les coefficients de `sbcommand/peq.py`, SbAe9-SBC 0.27.0, GPL-2.0-only. Open Blaster adapte le calcul de réponse en double précision dans `python/peq.c`. La version de référence reste dans `python/tests/peq_b3.py` pour les tests uniquement.
- `python/sbx_profiles.py` reprend des préréglages de `sbcommand/profiles.py`. `python/recording_meter.py` adapte le vumètre stéréo `pw-record` à GTK et à GLib. Les contrôles et les règles audio s’appuient aussi sur le [fork SBC ZxR `93b8cd8cb0a7b03d84f47de9adf349fa0998f33b`](https://github.com/DarkNikGr/SbAe9-SBC/tree/93b8cd8cb0a7b03d84f47de9adf349fa0998f33b) et le [pilote ZxR `22ded3d0fd204a3c28c73df3fa0631c79519ace7`](https://github.com/s3boun3t/SbAe9-Drv/tree/22ded3d0fd204a3c28c73df3fa0631c79519ace7). Le module AE‑9 s’appuie sur SBC 0.27.0, le Kit 0.7.2 et les sources DKMS 0.14.1-zxr examinées pour les contrôles et les PCM.
- `python/pipewire_writer.c` est le transport natif du portage. Les sources des sondes et leurs configurations fictives proviennent des bancs Open Blaster des lots 1A et 1B. Leur code et le script de compilation accompagnent le candidat source.
- Le [PO français](po/openblaster-python-fr.po) et le [POT](po/openblaster-python.pot) sont les sources gettext actives. Le PO français crédite les contributeurs d’Open Blaster et ses références pointent vers Python. Le rapprochement local avec l’ancien `po/fr.po` du portage Rust donne 22 clés compilées communes, dont 21 avec le même texte français. L’ancien catalogue Rust indiquait « Open Blaster » dans Last-Translator. Les catalogues vérifiés établissent les crédits collectifs et les correspondances de texte. Les références locales ne donnent pas le nom des traducteurs de ces entrées.

### Ressources

- Les illustrations des cartes AE‑7, AE‑9 et ZxR, des modules ACM et de la connectique, ainsi que l’icône officielle Open Blaster (`assets/icons/open-blaster.svg`), ont été générées avec l’assistant pendant le projet. La sélection des visuels appartient au projet. Les repères des prises s’appuient sur les guides Creative. Le candidat ne distribue pas ces guides.
- La variante native `assets/connectique-v18/ae7-fixation.png` reprend le WebP AE-7 de la maquette V19.5. Le projet en a retouché la languette supérieure repliée de face sur les 290 premières lignes. Les prises et leurs repères gardent les pixels et coordonnées d’origine.
- Les crédits indiquent l’origine des images et le rôle des guides. Ils ne constituent pas une vérification des droits tiers ou des marques.
- Les icônes des applications en lecture proviennent des applications ou du thème installés. Les copies de logos et les visuels de jeux restent hors du candidat. GTK utilise les polices installées.

| Fichiers sous `data/playback-icons/` | Preuve locale | État de l’attribution |
| --- | --- | --- |
| `guides.svg`, `headphone.svg`, `listener.svg`, `screen.svg`, `speaker.svg`, `sub.svg` | Plan d’écoute Open Blaster V19.5, `speaker-plan.js`. Les tracés ou les coordonnées des formes concordent avec le kit local et le HTML. | Source du projet identifiée. La source locale consultée ne porte pas de crédit individuel ni de mention héritée. |
| `scout-v19.5.svg` | Radar Open Blaster V19.5, `treatment-modes.js`. Les quatre tracés et la structure du cadran concordent. | Source du projet identifiée. La source locale consultée ne porte pas de crédit individuel ni de mention héritée. |
| `signal-graph.svg`, `signal-pcm.svg`, `signal-speakers.svg` | Trois pictogrammes Open Blaster originaux dessinés pour ce candidat. Ils gardent le cadrage et la couleur des thèmes. | Les SVG de remplacement portent l’identifiant SPDX GPL-2.0-only. |

Python, GTK4, PyGObject, Pillow, Cairo, ALSA, PipeWire, WirePlumber et le pilote compatible sont des dépendances installées séparément.
