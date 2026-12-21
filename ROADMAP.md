# Roadmap · Feuille de route

[English](#english) · [Français](#français) · [README](README.md)

## English

- **Release alpha.3:** local software qualification and targeted AE-9 checks are complete; qualify the exact public candidate on GitHub Actions before release. Document partial hardware coverage. Private security reporting remains subject to activation.
- **Stabilize the three supported models:** prioritize the standard AE-9 and requalify AE-7 and ZxR on physical hardware. Resume deferred AE-9 functionality and qualify remaining capture, surround, optical, DBpro and processing paths where supported. No commitment to a specific date or full coverage yet.
- **Desktop integration:** keep native GTK4 and the existing themes, prioritizing Cinnamon while validating GNOME and Xfce separately. Improve responsiveness, accessibility, layout and synchronization with the desktop.
- **Architecture and distribution:** maintain Meson/Ninja, reproducible generic builds, Python/GTK4 coordination and targeted C components. Optimize only where measurements demonstrate a useful benefit. Expand distribution qualification independently of hardware and desktop validation.
- **Additional models:** assess later when driver support, exposed controls and test hardware can be matched. The native Linux CA0132 driver is outside the project scope.

## Français

- **Publication de l’alpha 3 :** qualification logicielle locale et essais ciblés AE-9 terminés ; qualifier le candidat public exact sur GitHub Actions avant publication. Documenter la couverture matérielle partielle. Le canal privé de sécurité reste soumis à activation.
- **Stabiliser les trois modèles pris en charge :** priorité à l’AE-9 standard et requalification matérielle de l’AE-7 et de la ZxR. Reprendre les fonctionnalités AE-9 reportées et qualifier les trajets de capture, multicanaux, optiques, DBpro et de traitement restants selon les capacités. Aucun engagement de date ni de couverture intégrale à ce stade.
- **Intégration au bureau :** conserver GTK4 natif et les thèmes actuels, en privilégiant Cinnamon et en validant séparément GNOME et Xfce. Améliorer la réactivité, l’accessibilité, la disposition et la synchronisation avec le bureau.
- **Architecture et distribution :** maintenir Meson/Ninja, les builds génériques reproductibles, la coordination Python/GTK4 et les composants C ciblés. Optimiser uniquement lorsque les mesures démontrent un bénéfice utile. Élargir la qualification des distributions indépendamment du matériel et du bureau.
- **Autres modèles :** les évaluer ultérieurement lorsque le pilote, les contrôles exposés et le matériel d’essai le permettent. Le pilote Linux natif CA0132 est hors périmètre du projet.
