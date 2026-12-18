# Code repris de SbAe9-SBC

Les fichiers Python de ce dossier sont issus de la copie installée de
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

`boards.py` reconnaît les noms ALSA ZxR quelle que soit leur casse et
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
