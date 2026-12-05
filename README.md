Français | [English](README.en.md) | [中文](README.zh.md)

# E7 Twin

Jumeau numérique de la carte **Alif Ensemble E7 AI/ML AppKit** (AK-E7-AIML, SoC AE722F80F55D5) : simulateur + monitoring pour développer sans monopoliser l'unique carte de l'équipe.

## Ce que fait l'outil

| Commande | Rôle |
|---|---|
| `e7twin build` | Compile pour la vraie cible (CMSIS-Toolbox + pack Alif Ensemble, GCC, flags Cortex-M55) |
| `e7twin check` | Barrière de compatibilité : architecture ELF, placement mémoire par cœur, taux d'occupation, pile pire cas, cohérence ATOC → rapport pass/warn/fail |
| `e7twin run` | Exécute les vrais binaires `.elf` sur une E7 émulée (Renode : M55-HP + M55-HE, mémoire Alif, UART, MHU) |
| `e7twin serve` | Dashboard web local (http://localhost:8000) : charge par cœur, RAM par région, consoles UART, timeline MHU, NPU |
| `e7twin package` | Produit `.bin` + JSON ATOC prêts pour SETOOLS (le flash reste manuel) |
| `e7twin npu` | Estimation Vela sur les deux Ethos-U55 (cycles, SRAM, opérateurs hors NPU) |
| `e7twin doctor` | Diagnostic des outils installés (toolchain, CMSIS-Toolbox, pack Alif, Renode) |

## Installation (poste de dev)

```
py -3.14 -m pip install -e ".[dev]"
py -3.14 -m pytest
e7twin --help
```

Sous Windows, `python` pointe vers le Python de MSYS2 (`C:\msys64\ucrt64\bin`), qui n'a **pas pip** :
utiliser le lanceur `py -3.14` pour tout (`py -3.14 -m pip …`, `py -3.14 -m pytest`).
`pip` installe `e7twin.exe` dans le dossier `Scripts` du Python officiel
(`%LOCALAPPDATA%\Python\pythoncore-3.14-64\Scripts`), qui n'est pas dans le PATH par défaut :
l'ajouter au PATH pour taper `e7twin`, ou lancer `py -3.14 -m e7twin.cli <commande>`.

## Parcours complet

```
e7twin doctor                                   # 1. outils trouvés ? (gcc, cbuild, packs, Renode)
e7twin build <projet.csolution.yml> --core m55_hp   # 2. compile pour la vraie cible
e7twin check build/<projet>/hello_hp.elf --core m55_hp   # 3. barrière : PASS/WARN/FAIL (code 1 si FAIL)
e7twin run --hp hp.elf --he he.elf --headless --expect "PONG 100"   # 4. exécute les vrais ELF dans Renode
e7twin serve --hp hp.elf --he he.elf            # 5. dashboard http://127.0.0.1:8000 (--fake : sans Renode)
e7twin package hp.elf --core m55_hp [--with he.elf]   # 6. .bin + JSON ATOC + commande SETOOLS affichée
e7twin npu model.tflite                         # (en plus) estimation Vela U55-256 / U55-128
```

- Les codes de sortie sont exploitables en CI : 0 succès, 1 échec métier (check FAIL, texte attendu absent),
  2 erreur d'environnement ou fonction pas encore livrée.
- `check --su-dir <dossier>` donne les `.su` (`-fstack-usage`) pour la règle de pile ; sans eux, la règle est
  `SKIP` (et le dit).
- `package` ne flashe **jamais** : il affiche les commandes SETOOLS (`app-gen-toc`, `app-write-mram`) que
  l'humain lance sur le PC relié à la carte. Le package refuse (et supprime ses fichiers) si `check` rend FAIL.
- `serve` sans `--fake` démarre sans image chargée ; la page (ou l'API `/api/sim/load`) charge un ELF et pilote la simulation Renode (`SimSource`). `--fake` sert de démonstration sans Renode.

## Interface graphique (sans terminal)

Pour les collègues qui n'utilisent pas de terminal :

1. Installation unique : `py -3.14 -m pip install -e ".[dev]"`, puis les outils via `scripts/install_tools.ps1` (voir [`docs/BUILD.md`](docs/BUILD.md)).
2. Double-clic sur `E7Twin.cmd` à la racine : il lance `py -3.14 -m e7twin.cli serve` et ouvre http://127.0.0.1:8000 dès que le port écoute.
3. La page a quatre onglets :
   - **Exemples** : ELF de `build/examples`, dont `load_loop_hp` et `load_loop_he`, qui animent les jauges de charge des cœurs (voir [`examples/README.md`](examples/README.md)) ;
   - **Importer** : envoi d'un ELF, ou d'un `main.c` compilé côté serveur pour HP ou HE ;
   - **Vérification** : lance `e7twin check` et donne un lien vers le rapport HTML ;
   - **Simulation** : chargement dans Renode, démarrage, pause, reset, métriques en direct.
4. Une bascule FR/EN est disponible dans la page.
5. Caméra en direct (Options avancées) : image fixe (`.npy`, `.jpg`, `.png`), écran du PC ou webcam du PC, pour tester sans caméra.
6. Vitesse : `mobilenetv2` tourne à environ 0,1 s simulée par seconde réelle. « Accéléré » ne saute que les attentes (`WFI`). Le suivi de l'état est sondé à 2 Hz.
7. Cache NPU : les permutations et poids décodés sont mis en cache dans `%TEMP%\e7twin_npu_cache`. `E7TWIN_NPU_CACHE=off` le désactive.
8. Simuler son propre firmware (compilé dans son dépôt, `e7twin.json`) : voir [`docs/GUIDE_PROGRAMME.md`](docs/GUIDE_PROGRAMME.md).
9. Compiler le SDK `alif_aidge_sdk` et le simuler (exemple `mobilenetv2`) : voir [`docs/GUIDE_AIDGE.md`](docs/GUIDE_AIDGE.md).

Tout tourne en émulation Renode : rien n'est vérifié sur la carte réelle.

## Lancer le firmware mobilenetv2 (SDK AIDGE) depuis l'interface

Démonstration en émulation, avec des contournements (voir l'avertissement en fin de section).

1. Copier `C:\Dev\AIDGE\alif_aidge_sdk\build-hp\examples\mobilenetv2\mobilenetv2.axf` en `build/uploads/mobilenetv2.elf`. Le programme apparaît alors dans « Mes programmes ».
2. Lancer `E7Twin.cmd`, puis ouvrir l'onglet **Simulation**.
3. Dans « Options avancées » : cocher **Écho Secure Enclave**, **UART TX direct** et **Neutraliser white_balance** ; saisir `uart2` comme console.
4. Choisir l'image caméra `photo` (`build/uploads/camera/photo.npy`), dans la liste ou par import (`.npy`).
5. Charger mobilenetv2 sur m55_hp, puis démarrer.

Image caméra : `scripts/make_bayer_npy.py` applique un miroir horizontal avant le mosaïquage GRBG (`--no-mirror` pour le désactiver) ; avec « Pivoter 180° » (onglet Écran, coché par défaut), l'orientation correspond à la carte (vérifié par l'utilisateur avec mobilenetv2). Les `.npy` générés avant ce changement s'affichent en miroir : les régénérer. Script de l'agent 08.

À attendre :
- « démarrage… » pendant environ 20 s, puis une charge proche de 100 % (~400 MIPS) ;
- `Camera configured` dans la console, puis le top-5 au bout d'une à deux minutes.

Attention : ces options sont des contournements. Le temps NPU vaut 0 dans le temps simulé, et rien n'est vérifié sur la carte. Voir [`docs/FIDELITE.md`](docs/FIDELITE.md).

Contrats entre modules : [`docs/INTERFACES.md`](docs/INTERFACES.md) · feuille de route : [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Récap de simulation

1. Lancer une simulation depuis l'interface, puis la mettre en **pause**.
2. Cliquer sur « Générer un récap ». Une notification donne le chemin du dossier.
3. Ouvrir l'onglet « Récap » : la simulation est rejouée, sans être relancée.
4. Lecture/pause, vitesse de ×0,5 à ×10, barre de temps pour sauter à un instant.
5. Courbes, pile, UART, événements, écran et jobs NPU sont consultables.
6. Le bilan classe les constats : « Bloquant », « Améliorable », « Non utilisé ». Lire aussi l'encart « Limites de l'émulation ».

Le dossier `recaps/<programme>_<AAAAMMJJ-HHMMSS>/` (racine du dépôt) contient `recap.json`, `summary.json`, les journaux
`samples.jsonl`, `uart.jsonl`, `events.jsonl`, `npu.jsonl` (si des jobs ont tourné) et `frames/`. Le dossier `recaps/` est ignoré par git.
Détail : [`docs/INTERFACES.md`](docs/INTERFACES.md), section « Récap ».

## macOS (non vérifié sur Mac)

Portage en cours, aucun Mac n'a encore servi à le tester. Ce qui suit vient de l'audit de [`docs/MACOS.md`](docs/MACOS.md).

- Installation : `python3 -m pip install -e ".[dev]"` à la place de `py -3.14`.
- Lanceur : `E7Twin.command` à la racine, pendant de `E7Twin.cmd`. Une fois, dans le Terminal : `chmod +x E7Twin.command`.
- Il lance `python3 -m e7twin.cli serve` et ouvre http://127.0.0.1:8000 dès que le port écoute.
- L'installation des outils (`scripts/install_tools.sh`) n'existe pas encore ; elle arrive bientôt. Renode sous macOS reste à valider (voir `E7TWIN_RENODE` dans l'audit).
- Détails, points ouverts et ce qui reste à tester sur Mac : [`docs/MACOS.md`](docs/MACOS.md).

## La carte modélisée

- 2× Cortex-A32 @ 800 MHz (représentés, non exécutés en v1)
- Cortex-M55 **HP** @ 400 MHz — ITCM 256 Ko, DTCM 1 Mo
- Cortex-M55 **HE** @ 160 MHz — ITCM 256 Ko, DTCM 256 Ko
- 2× Ethos-U55 (256 et 128 MAC/cycle) — estimés via Vela
- SRAM0 4 Mo, SRAM1 2,5 Mo, MRAM 5,5 Mo, OSPI XIP

Détails et sources : [`docs/E7_FAITS.md`](docs/E7_FAITS.md).

## Limites (à lire)

Un simulateur ne remplace pas la carte. E7 Twin garantit que le binaire est **compilé pour la bonne cible**, **tient en mémoire**, **démarre** et que sa **logique fonctionne** en émulation. Le timing n'est pas au cycle près et certains périphériques (caméra, MIPI, display, horloges réelles) ne sont pas modélisés : la validation finale se fait sur la carte.

## Prérequis

- Python 3.12+
- Arm GNU Toolchain 14.x (`arm-none-eabi-gcc`)
- CMSIS-Toolbox 2.12 + pack `AlifSemiconductor::Ensemble@2.2.1`
- Renode 1.17.0 (Windows portable ; .NET 8.0.10 embarqué, rien à installer)
- SETOOLS (compte Alif) uniquement sur le poste qui flashe la carte

## Organisation

Plan complet : [`docs/PLAN.md`](docs/PLAN.md). Le travail est découpé en agents (un par domaine), décrits dans [`docs/agents/`](docs/agents/).
