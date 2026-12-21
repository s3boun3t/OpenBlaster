# Code repris de SbAe9-SBC

Le [lot 5](#19-décembre-2026--lot-5-mixeur-et-protections-décriture) décrit
les quatre modules embarqués actuels et leurs écarts au Kit 0.7.2.

À l’origine, `__init__.py` et `mixer.py` provenaient de la copie installée de
SbAe9-SBC 0.25.0, qui embarque SbAe9-Kit 0.4.2. Ils conservent leur licence
GPL-2.0-only et intègrent les adaptations locales décrites ci-dessous.

[Sources de SbAe9-SBC 0.25.0](https://github.com/3xHelix/SbAe9-SBC/tree/faf42c39c53c3520092e24ad32e6e75e6aab837c/sbae9kit)

Open Blaster conserve la préparation des contrôles de `Mixer.set` et ajoute
le paramètre facultatif `write`. Le portage l’utilise pour ordonner la
fermeture avec l’appel `snd_ctl_elem_write`. Les autres appels gardent le
point d’écriture ALSA fourni par le kit.

`Mixer.get(..., channels=True)` relit tous les canaux d’un contrôle avec
le même appel ALSA. L'appel ordinaire conserve sa valeur scalaire.
`Mixer.set` accepte aussi un tuple d’entiers de la taille et de la plage
du contrôle. Le maître et la capture ACM de la ZxR s’appuient sur ces
adaptations pour préserver les deux canaux dans un seul envoi protégé.

Open Blaster libère les objets ALSA possédés par `Mixer`, y compris si
la construction échoue en cours de route. `rescan()` libère l’espace
d’énumération avant son conteneur, même après un échec de lecture.

Avant le lot 2, `boards.py` reconnaissait les noms ALSA ZxR quelle que soit leur casse et
le sous-système Creative `0033`. Open Blaster recoupe cette détection
avec PCI, ALSA et PipeWire avant d’admettre les commandes. La table de
capacités du kit conserve les références AE-7 et AE-9.

Depuis la correction de l’audit du 16 décembre, la détection locale
recoupe l’identifiant ALSA, les noms dans `/proc/asound/cards`, le PCI et
le contrôle `Card Model` lorsque le pilote l’expose. L’inventaire conserve
les cartes contradictoires pour bloquer la sélection automatique en
présence de plusieurs candidates. Le sous-système partagé `0010` reste
sans attribution de modèle. Ce recoupement est une adaptation locale.

Les contrôles et les conversions ZxR sont adaptés dans le backend GTK à
partir du SBC installé `93b8cd8` et du pilote `22ded3d`. Le pas du
maître est de 1 dB et celui de l’égaliseur de 0,1 dB. Le pilote choisit
RCA à l’entrée dans Direct et expose ensuite le choix du casque.
[SBC `93b8cd8`](https://github.com/DarkNikGr/SbAe9-SBC/tree/93b8cd8cb0a7b03d84f47de9adf349fa0998f33b) ·
[Pilote `22ded3d`](https://github.com/s3boun3t/SbAe9-Drv/tree/22ded3d0fd204a3c28c73df3fa0631c79519ace7)

## Intégration sélective étudiée le 16 décembre 2026

La référence du mandat est SbAe9-Kit 0.6.0, révision
`41218b04e87c831c42a3d759ffb0cc1312c7e26d`. Les dix objets amont
étaient absents du dépôt local. Les références ci-dessous indiquent
l’origine des comportements décrits dans le mandat. L’implémentation
est une adaptation locale de la base embarquée 0.4.2, déjà modifiée.
Aucun emprunt textuel à 0.6.0 n’a été vérifié.

| Références du mandat | Adaptation dans Open Blaster |
| --- | --- |
| `7b45acf` | Le code local possédait déjà les libérations du mixeur et de la liste de contrôles, y compris après un échec. |
| `fea5d98`, `060ff76` | Copie et libération du nom ALSA, erreur ENOMEM à double compatibilité, verrou par mixeur et protection des valeurs scalaires et IEC958. Le verrou couvre la préparation et l’envoi. Le rappel garde l’ordre mixeur, liaison PipeWire, admission de l’envoi. La fermeture GTK demande l’arrêt au travailleur. |
| `7a0939c`, `e1f92ba` | Inventaire par numid et identité ALSA complète. Une requête par nom exige un seul contrôle. Un identifiant de carte contradictoire élimine la liaison PipeWire. Le champ `alsa.id` peut aussi décrire un PCM, auquel cas son `info` ALSA doit confirmer le même PCM et sa direction. |
| `8199c94`, `9f61ddd` | Un échec compatible avec une disparition déclenche une vérification de la carte sur le handle courant. La perte confirmée ferme ce handle, invalide sa génération côté application et conserve les événements déjà lus. |
| `b86eb6f` | L’état EQ relu, son activité en DSP et l’admission des commandes sont traités séparément. La disponibilité avec SBX arrêté dépend de ce qu’expose le pilote. |
| `41218b0`, `801486f` | Régressions adaptées aux doubles ALSA et aux bancs Open Blaster. La synchronisation automatique est destinée aux copies identiques du Kit. |

[Comparaison du mandat](https://github.com/3xHelix/SbAe9-Kit/compare/32d38dc86c91ba8ffd409962dfff34adb459347d...41218b04e87c831c42a3d759ffb0cc1312c7e26d)

## Audit du 19 décembre 2026, lots 0 et 1

La base de comparaison d’Open Blaster utilisait encore le Kit 0.4.2
adapté. Les empreintes des modules initiaux et des archives de référence
amont permettent de rattacher les adaptations à leur origine. Les deux
archives ont servi aux contrôles locaux et sont exclues de la distribution.

| Fichier | SHA-256 avant et après |
| --- | --- |
| SbAe9-Kit-main.zip | `769f2b52438fb80a481906fb45ded69dea4b32e4476dcde38cde248bbe35b0ef` |
| SbAe9-SBC-main.zip | `cef6df4c1cfab28debd1532a1b768f92d3ddabe86956238bcf3744b82ad0f42d` |
| `__init__.py` | `3e0ac477e5dc25d573566ef121d5aaabbce7996fb6d48f55056af519e0ee42fb` |
| ae9.py | `ed7ee8164a3161857ed5feaab19ff3aa70ef87849896d5fec30526647b32ed42` |
| boards.py | `78b3642b2e56004635240524f665729a124fbc5d4dc99dd90de43b34b3802d45` |
| mixer.py | `2dffa589440423d1baba12d86a6601b1cc33ac328078b975f54b6e8427c13202` |

Les commentaires des ZIP donnent respectivement Kit 0.7.2
`b4f1b6e909c3279c65f7634a9c1c6545774b5bae` et SBC 0.27.0
`254636cd9ba93c0e1cf9e8dab4b0317c3562934c`. Les 18 fichiers de
`sbae9kit/` concordent entre archives et avec le MANIFEST de SBC.

Les trois premiers modules de la base initiale concordaient avec
SbAe9-SBC 0.25.0. Outre les adaptations décrites plus haut, `ae9.py`
tolérait les octets UTF-8 invalides et reconnaissait les préfixes et
suffixes de version du pilote.

Les comparaisons isolées du Kit brut ont confirmé les écarts de détection
Creative ZxR, de lecture multicanal, de qualification des homonymes et de
traitement des erreurs ALSA. Les tests de non-régression du Kit intégré
exercent la préparation, les valeurs multicanal, le refus après erreur, les
identités, le format, la plage et les droits des contrôles. Les graphes
PipeWire de ces tests sont simulés. Pour rejouer les suites livrées,
consulter BUILD.md dans l'archive source. Les journaux, les scripts de
diagnostic et les procédures locales de retour sont conservés dans le
suivi interne du projet.

## 19 décembre 2026 · Lot 2, adaptateur de cartes et familles

Seul [boards.py](boards.py) vient du [Kit 0.7.2](https://github.com/3xHelix/SbAe9-Kit/blob/b4f1b6e909c3279c65f7634a9c1c6545774b5bae/sbae9kit/boards.py).
Copie exacte du ZIP local vérifié ci-dessus, sous GPL-2.0-only, SHA-256
`2480654d6b41d2c763a843c028aeac7b74ae4f699c0eb52bd407ad9a28681ccd`.
Le marqueur `KIT_VERSION` reste 0.4.2. Les empreintes de `__init__.py`,
`ae9.py` et `mixer.py` restent celles du tableau des lots 0 et 1.

[L’adaptateur](../kit_boards.py) reprend le détecteur 0.4.2 adapté
(empreinte initiale de `boards.py` ci-dessus), sous la même licence.
Il ajoute la ZxR Creative au catalogue AE local sans modifier les tables
amont. Toutes les valeurs des modèles précédents sont conservées, dont
les 23 capacités AE-7. La famille AE exige la liaison PCI au module
`snd_hda_codec_creative_ae9`. Une ZxR ou AE-7 CA0132 sur `snd_hda_intel`
reste hors de cet inventaire. Le sous-système ZxR dédié est 0033.
0010 exige une identification indépendante par le pilote, avec les mêmes
vérifications PCI, ALSA et de route. Un identifiant ALSA absent bloque
la cible même si un nom par défaut existe.

Les alias de `sbae9kit.ae9` restent ceux du Kit brut. Ne pas les utiliser
pour sélectionner une cible Open Blaster. L’application interroge
`kit_boards`, y compris pour le repli par nom PipeWire. Les conflits
restent dans le décompte. La sélection exige une seule carte confirmée,
sans cache ni priorité à une préférence. Dans la sous-classe locale de
`Card`, `codec_subsystem` et `identity_conflict` exigent leur nom.

La sonde du lot 1 est adaptée. L’import et les trois démos passent avec
l’archive. Les défauts du mixeur brut restent attendus sous doubles.
Les mesures et la procédure de retour de ce lot sont conservées dans le suivi interne.

## 19 décembre 2026 · Lot 3, détection et observation

Sous GPL-2.0-only, [ae9.py](ae9.py) reprend le Kit 0.7.2
`b4f1b6e909c3279c65f7634a9c1c6545774b5bae`, identique dans SBC 0.27.0
`254636cd9ba93c0e1cf9e8dab4b0317c3562934c`.
SHA-256 amont `0df35e21894adabd82c5dd6c04e7f1e5b7bcd7e90cff2befcbb7ee1c9999b20a`,
adapté `22c42328a5e5fac984d14a6ca966a7bdaa290056c9c28926d35fcc9c3ebfcbea`.
Le delta par rapport à l’amont est conservé dans le suivi interne.

Deux écarts restent dans le module car les appelants directs et les tests
locaux utilisent ces API. Pour la famille AE, `is_our_card` refuse un
identifiant étranger et un identifiant seul ne suffit pas. `version_tuple`
exige une chaîne complète et conserve la précision fournie, sans ajouter
de correctif à « 0.14 ». `driver_at_least` distingue désormais l’argument
omis (lecture du module) de `None` explicite (version inconnue).
La comparaison numérique ne décide d’aucune permission.

Dans SBC, voir `sbcommand/card.py` (sélection et version),
`pipewire.py` (nœuds, types d’entrée et de sortie) et `ctl.py` (PCM).
Open Blaster conserve [son inventaire](../kit_boards.py) et
[ses recoupements](../audio.py) dans `observe_audio`, `matches_card`,
`observe_session` et `pcm_format_at`. La reconnaissance CA0132 du Kit
reste séparée de la sélection Creative. Le nouveau `card_present`
n’est pas appelé. Chaque relevé vérifie de nouveau la cible.
`boards.py` reste intact. `KIT_VERSION` reste 0.4.2 et le mixeur conserve
ses adaptations antérieures.

## 19 décembre 2026 · Lot 4, ressources ALSA et cycle de vie

Sous GPL-2.0-only, la base reste le mixeur 0.4.2 adapté. Référence
[Kit 0.7.2, mixer.py](https://github.com/3xHelix/SbAe9-Kit/blob/b4f1b6e909c3279c65f7634a9c1c6545774b5bae/sbae9kit/mixer.py),
identique dans SBC 0.27.0, révision `254636cd9ba93c0e1cf9e8dab4b0317c3562934c`.
SHA-256 du mixeur amont `dfef3ce8e678d90427c3d777b3f773928a47637237c8e448b47a6b26c0e43714`.
Mixeur local avant `2dffa589440423d1baba12d86a6601b1cc33ac328078b975f54b6e8427c13202`,
après `8c2e546106fb4e0b7b1d3e255efc1feedabcb018944bea03fb735978f62ea3c8`.

Les mécanismes communs déjà portés restent en place, dont la copie du
nom long, les libérations appariées, le verrou par instance et la sonde
de carte. L’adaptation locale ne prend possession qu’après succès et
pointeur valide. Elle dépile les ressources en ordre inverse, poursuit
après exception de nettoyage et préserve l’erreur initiale. La perte
confirmée laisse sortir le scan avant de fermer le handle.

Le rappel synchrone de `set` emprunte le handle et la valeur jusqu’à son
retour. Il ne doit ni les conserver ni attendre un autre utilisateur du
même mixeur. Une opération native imbriquée échoue avec EBUSY. Une
fermeture demandée depuis le rappel prend effet immédiatement pour les
nouveaux appels et libère à la sortie, même sur exception. Un autre fil
attend le verrou. Après fermeture, les métadonnées en mémoire restent
consultables. Les opérations natives lèvent EBADF, ou CardLost après
perte confirmée. Aucune réouverture automatique.

Le descripteur est emprunté jusqu’à fermeture. Une lecture non bloquante
interrompue rend les événements acquis ou remonte EINTR si le lot est
vide. SBC désactive son QSocketNotifier avant fermeture dans
`sbcommand/card.py`. Open Blaster ne reprend ni cette boucle Qt ni sa
politique de reconnexion. La qualification de la perte reste locale,
notamment pour EIO. Aucun changement de signature, de cible, de contrat
d’écriture ou de KIT_VERSION (0.4.2). L’inventaire et les preuves restent dans le suivi interne.

## 19 décembre 2026 · Lot 5, mixeur et protections d’écriture

Base fonctionnelle [SbAe9-Kit 0.7.2](https://github.com/3xHelix/SbAe9-Kit/tree/b4f1b6e909c3279c65f7634a9c1c6545774b5bae/sbae9kit),
identique à la [copie SBC 0.27.0](https://github.com/3xHelix/SbAe9-SBC/tree/254636cd9ba93c0e1cf9e8dab4b0317c3562934c/sbae9kit).
Licence GPL-2.0-only. Les archives épinglées des lots 0 et 1 concordent
sur les 18 fichiers du manifeste. Open Blaster en embarque quatre modules
Python. `KIT_VERSION = "0.7.2"` désigne la base de ce sous-ensemble adapté.

| Module | SHA-256 livré | Origine et écarts |
| --- | --- | --- |
| `__init__.py` | `b03d86cac1d3b8882ee8620c0041192123d1ba3d4bbc59c981aeb8fd988ce4fb` | Identique au Kit. Seule la constante change par rapport au lot 4. |
| `boards.py` | `2480654d6b41d2c763a843c028aeac7b74ae4f699c0eb52bd407ad9a28681ccd` | Identique au Kit. Adaptateur applicatif du lot 2 conservé. |
| `ae9.py` | `22c42328a5e5fac984d14a6ca966a7bdaa290056c9c28926d35fcc9c3ebfcbea` | Deux adaptations du lot 3 inchangées. |
| `mixer.py` | `f8395850217cbad8708f927eac12ebc4e2b022d70bbef6382c002b154b1a795e` | Port incrémental depuis le lot 4. Empreintes du point de départ et de l’amont dans la section précédente. |

Le port conserve le cycle de vie du lot 4 et reprend les constantes
d’interface, les dictionnaires stables et les conventions d’exception du
Kit. Les variantes locales de `by_name` et `resolve` écartent les homonymes
non qualifiés, les numéros seuls et les anciennes références. Lecture
multicanal, validation stricte des valeurs et rappel synchrone restent
dans le mixeur pour partager le même verrou et les mêmes tampons ALSA.
Une erreur de lecture interdit l’envoi. Les identifiants sont vérifiés
avant d’adresser la valeur par son identité complète. Les voies protégées
de [audio.py](../audio.py) contrôlent la cible, la route et les capacités.
Le rappel `write_prepared` vérifie la carte ouverte et les métadonnées
vivantes, puis l’application vérifie la génération et la fermeture.
Aucun nouveau droit d’écriture, y compris pour IEC958 et l’AE-9.

Les comparaisons de provenance ont vérifié que les deux deltas inversés
des modules adaptés reproduisent les octets amont. La qualification de
l’archive brute et les relevés locaux restent dans le suivi interne.

## 19 décembre 2026 · Correctif de lecture des métadonnées ALSA

Sur l'AE-9 standard et le DKMS 0.14.1-zxr, `hu_vol_info` renseigne
la cardinalité et les bornes du Master sans écrire le champ entier
`step`. La réutilisation du tampon d'information du Kit adapté
transportait un pas résiduel, observé à 29541. Le contrôle terminal
refusait alors la relecture avec ESTALE. Le tampon est désormais
effacé par `snd_ctl_elem_info_clear` avant chaque requête, avant
l'identité et l'item. Le comparateur de descripteur conserve ses
contrôles de type, pas, bornes, cardinalité, accès et identité.
Référence ALSA 1.2.15.3, `include/control.h:559` du poste et
[control.c:2595-2602](https://github.com/alsa-project/alsa-lib/blob/75ed5f05babcae7515aff5277e038ffd854c7669/src/control/control.c#L2595-L2602).
La lecture réelle retrouve le pas 0 et la valeur du Master.

La base Kit 0.7.2 reste la même. Empreinte du `mixer.py` corrigé
`840a002a6b529e82ea66a2d1c5dcdb3ad8bbc5fbbbca4f2be5f8e3f0fb9ac769`.
Sonde 50/50, manifeste amont 18/18. Les preuves et le diff restent dans le suivi interne.

## 20 décembre 2026 · M6D, observation du mixeur

La base reste Kit 0.7.2 (`b4f1b6e909c3279c65f7634a9c1c6545774b5bae`),
identique au mixeur de SBC 0.27.0 (`254636cd9ba93c0e1cf9e8dab4b0317c3562934c`).
SBC (`sbcommand/card.py`, classe `AE9`) utilise `subscribe`, `read_events`,
`refresh_info` et `rescan`, et libère son lecteur au signal d'`ae9-reload`.
Open Blaster reprend ces primitives dans `python/audio_observer.py`, avec
un seul propriétaire sérialisé, une vérification d'identité du descripteur
(`Mixer.verify_card`), une limite facultative de lecture d'événements et
une réconciliation périodique des valeurs et métadonnées. Le cache sert à
l'observation graphique. Les observations et relectures des commandes
continuent d'utiliser le mixeur frais et ses protections `write_prepared`.
La fermeture et l'avis de rechargement libèrent le descripteur observateur.
