# Contributing · Contribuer

[English](#english) · [Français](#français) · [README](README.md)

## English

Keep changes focused and preserve the behavior of unrelated cards. Prefer a deterministic reproduction with the simulated graph and add a regression test when changing behavior. Include the relevant [isolated test results](BUILD.md), and label any observation from a physical card separately. Preserve the existing license and credits, and identify reused code or artwork by source and revision.

Before changing an audio feature, examine SBC, the Kit and the dedicated driver. Reuse tested mechanisms where possible, document intentional differences and preserve Open Blaster’s desktop routing and hardware admission safeguards. Keep GTK4 native; use C selectively for measured hot paths, with a generic build and independent numerical or functional regression checks. Report hardware, simulation and software-build evidence separately.

For a translation change, update the active catalog under `po/openblaster-python*`, preserve placeholders and plural forms, and build the catalog with Meson (which runs `msgfmt --check`) as shown in the [build instructions](BUILD.md).

Build and test the Meson release stage using BUILD.md. Run the separate distribution suite and keep its results. Update the reviewed public inclusion list when adding shipped files. Private Kit/SBC ZIPs remain local.

### Ask a question or report a bug

Use [Open Blaster’s GitHub Issues](https://github.com/s3boun3t/OpenBlaster/issues) to contact the maintainer with usage questions and bug reports. Search existing issues first. For a vulnerability or possible exposure of private data, use the private reporting channel after it is enabled. See [Security](SECURITY.md).

For a bug report, include the following details.

1. Provide the Open Blaster revision, distribution, GTK4 and PipeWire versions, card model, driver version and whether the problem was observed in simulation or on hardware.
2. Describe the starting profile, default output, actual stream destination if relevant, requested operation and readback. Include steps, the expected result and the result observed.
3. Use `./open-blaster --demo --releve` for a simulated JSON report. If the problem requires hardware observation, capture `./open-blaster --releve` and, when needed, debug output from `./open-blaster --debug` locally.
4. Share a small redacted excerpt. Replace user and host names, personal paths, track titles, device or application identifiers that identify a person, and any credentials with placeholders. Keep model names, driver versions, PCM numbers, rates and relevant states. For sensitive problems, follow [Security](SECURITY.md).

## Français

Gardez des changements ciblés et préservez le comportement des autres cartes. Préférez une reproduction déterministe avec le graphe simulé et ajoutez une régression quand le comportement change. Indiquez les [résultats des tests isolés](BUILD.md#français) pertinents et distinguez les observations sur une carte réelle. Préservez la licence et les crédits existants, et identifiez la source et la révision du code ou des visuels repris.

Avant de modifier une fonction audio, examinez SBC, le Kit et le pilote dédié. Réutilisez les mécanismes éprouvés autant que possible, documentez les divergences volontaires et préservez le routage du bureau et les protections d’admission matérielle d’Open Blaster. Conservez GTK4 natif ; utilisez C pour les chemins ciblés par des mesures, avec compilation générique et tests de régression numériques ou fonctionnels indépendants. Distinguez les preuves matérielles, simulées et de construction logicielle.

Pour une traduction, mettez à jour le catalogue actif sous `po/openblaster-python*`, préservez les paramètres et pluriels et construisez le catalogue avec Meson (qui lance `msgfmt --check`) comme indiqué dans les [instructions de compilation](BUILD.md#français).

Construisez et testez le stage release Meson selon BUILD.md. Exécutez la suite de distribution séparée et conservez ses résultats. Actualisez la liste publique approuvée lors d’un ajout de fichier distribué. Les ZIP privés Kit/SBC restent locaux.

### Poser une question ou signaler un bug

Utilisez [GitHub Issues pour Open Blaster](https://github.com/s3boun3t/OpenBlaster/issues) pour poser vos questions d’utilisation ou signaler un bug au mainteneur. Consultez d’abord les tickets existants. Pour une vulnérabilité ou une possible exposition de données privées, utilisez le canal privé dès son activation. Voir [Sécurité](SECURITY.md#français).

Pour un bug, indiquez les éléments suivants.

1. Indiquez la révision d’Open Blaster, la distribution, les versions GTK4 et PipeWire, le modèle, la version du pilote et le contexte simulé ou matériel.
2. Décrivez le profil initial, la sortie par défaut, la destination réelle des flux si elle intervient, la commande demandée et la valeur relue. Ajoutez les étapes, le résultat attendu et le résultat observé.
3. Utilisez `./open-blaster --demo --releve` pour un relevé JSON simulé. Si le défaut demande une observation matérielle, conservez localement le résultat de `./open-blaster --releve` et, si nécessaire, les journaux de `./open-blaster --debug`.
4. Partagez un court extrait expurgé. Remplacez les noms d’utilisateur et de machine, chemins personnels, titres de pistes, identifiants de périphériques ou d’applications identifiant une personne et tout secret par des valeurs fictives. Conservez les modèles, versions de pilotes, numéros de PCM, fréquences et états utiles. Pour un problème sensible, suivez [Sécurité](SECURITY.md#français).
