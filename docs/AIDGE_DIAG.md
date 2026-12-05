# Diagnostic — `mobilenetv2.axf` (alif_aidge_sdk) dans E7 Twin

Date : 2026-12-04. §1-§6 : diagnostic seul, aucun fichier du dépôt ni du SDK modifié (§2 bis : état après implémentation) (scripts jetables dans `build/aidge/`, non versionné).
Binaire : `C:\Dev\AIDGE\alif_aidge_sdk\build-hp\examples\mobilenetv2\mobilenetv2.axf` (copie dans `build/aidge/`), M55-HP, GCC, Renode 1.17.0.
Console du firmware : `CONSOLE_UART=2` (UART2, 0x4901A000, IRQ 126), **pas UART4** (printf du YAML). Le firmware utilise le pilote USART CMSIS en mode interruption (pas de DMA, `RTE_UART2_DMA_ENABLE 0`).

## 1. `e7twin check --core m55_hp` : FAIL

| règle | verdict | détail |
|---|---|---|
| arch | PASS | v8.1-M, compatible m55_hp |
| placement | **FAIL** | image liée à `0x80008000` (≠ slot `hp_app_mram` `0x80200000–0x80400000`) ; segments ITCM à VMA `0x01000000` « non mappés » |
| usage | **FAIL** | MRAM 3 325 968 o = 158,6 % du slot de 2 Mio (`.readonly.at_mram` 3,1 Mio : modèle + données) ; SRAM0 48 %, SRAM1 80 %, DTCM 2,3 % |
| boot | PASS | vecteurs en tête, SP `0x20100000`, reset `0x800087C1` |
| stack, atoc, npu | SKIP | pas de `.su`, pas d'ATOC, pas de `--npu-report` |

Deux faux positifs du modèle de carte (pas de défauts du firmware, qui tourne sur la vraie carte) :
- **ITCM à `0x01000000`** : le SDK AIDGE utilise cet alias (« ITCM (alias) at 01000000 », `mlek/platform/source/platform_drivers.c` ~l.665, `linker/*-HP.ld` l.41). `board/ensemble_e7.yaml` ne connaît que l'ITCM en `0x0` (local) et `0x50000000`. À sourcer et ajouter (agent 01).
- **Slot MRAM** : le firmware est lié à `0x80008000` (début de MRAM, tel que flashé par l'utilisateur via son ATOC), alors que le YAML met HP à `0x80200000` et HE à `0x80000000`. `sim.assign_core` l'assigne donc à **m55_he** et `Session.load_elf("m55_hp", …)` refuse (`SimError … lié pour m55_he`). Il faut un moyen de forcer le cœur/la base (option de `load_image`, ou slot ATOC lu depuis le JSON de l'utilisateur). Pour le diagnostic j'ai contourné en patchant `sim.assign_core` dans mon script.
- L'image (3,3 Mio) dépasse le slot HP de 2 Mio du YAML : sur la vraie carte l'ATOC de l'utilisateur doit donner plus (à vérifier avec lui).

## 2. Exécution dans Renode : ce qui se passe, dans l'ordre

Le `Reset_Handler` → `SystemInit` → copie des tables → `_mainCRTStartup` → `main` → `board::init` → `platform_init` fonctionne (le cœur atteint `main` à t≈0,1 s virtuel). Il y a ensuite 4 blocages successifs. Chaque correctif n'a été testé que par injection monitor dans mon script de diagnostic ; rien n'est dans le dépôt.

### Blocage 1 — ITCM non mappée à `0x01000000` (arrêt immédiat)
- Symptôme : `unmapped write32 PC=0x800087f6 addr=0x010007c0` (copie de `.text.itcm` par `Reset_Handler_C`), puis fault.
- Cause : aucune mémoire à `0x01000000` pour m55_hp.
- Correctif simulateur : alias local HP/HE de l'ITCM à `0x01000000` (256 Kio, même stockage que `itcm_*`), généré par le YAML. Testé avec `Memory.MappedMemory` séparée à `0x01000000` (suffit pour la suite).

### Blocage 2 — MemManage dans `platform_init` (`0x80009290`, écriture `0x8000929c`)
- Symptôme : `Entering function MemManage_Handler` juste après `platform_init`, CFSR `0x92` (DACCVIOL+MSTKERR), MMFAR `0x200055A0` (`.bss` DTCM, `regs`/`fault_dump_enabled`), puis HardFault/lockup, PC `0xeffffffe`. À l'accès suivant, MMFAR `0xE000ED08` (VTOR lu par le gestionnaire de faute).
- Cause : `platform_init` (`platform_drivers.c:309`, « Turn off PRIVDEFENA ») réécrit `MPU_CTRL = ENABLE|HFNMIENA` (valeur 3). Le firmware compte sur sa table `MPU_Load_Regions` (« complete map » : ITCM alias `0x01000000–0x0FFFFFFF`, périph hôte `0x1A…`, DTCM, `0x40000000–0x4FFFFFFF`, MRAM, OSPI, PPB `0xE0000000`). Or `sim._boot` **court-circuite `MPU_Setup`** (`bx lr`) pour contourner la limite tlib (exécution ≥ `0x80000000` sans région MPU), donc cette table n'est jamais chargée et seules les 2 régions MRAM/OSPI de `mpu_prime` existent : tout le reste est refusé une fois PRIVDEFENA retiré.
- Correctif simulateur (testé) : faire que `mpu_prime` arme une carte complète équivalente (ITCM alias, `0x1A000000–0x1FFFFFFF`, DTCM, `0x40000000–0x5FFFFFFF`, PPB `0xE0000000–0xE00FFFFF`, + MRAM/OSPI existants) — 7 régions suffisent avec le CTRL final à 3. Mieux : ne plus court-circuiter `MPU_Setup` mais neutraliser seulement `ARM_MPU_Disable` et laisser le SDK charger sa table (fidélité MPU, voir FIDELITE.md ; le modèle MPU de tlib doit alors être exercé). NB : `_elf_symbol("MPU_Setup")` trouve bien le symbole `0x80008fe4` ici (faible, surchargé par le SDK).

### Blocage 3 — HWSEM0 non modélisé (boucle à 800 000 lectures)
- Symptôme : `platform_init` boucle sur `Hwsem0_GetCount` (`hwsem.h:46`), 800 k lectures de `0x4902E000` « non existing peripheral » (`TryLock` échoue donc le chemin `else` attend `GetCount() >= 2` indéfiniment, PC `0x8000bbcc`/`0x8000bbd6`).
- Cause : HWSEM0 (`HWSEM0_BASE 0x4902E000`, `HWSEM_REQ_REG` @0, `HWSEM_REL_REG` @4) absent du modèle ; une lecture à 0 ne peut pas valoir `master_id`.
- Correctif : périphérique HWSEM minimal : écriture REQ = prise du verrou si libre, lecture REQ = identifiant du propriétaire, REL (lecture) = compteur, REL (écriture) = relâche/décrémente. Testé avec une simple `MappedMemory` de 4 Kio (le REQ relu égale le `master_id` écrit) : passe, `platform_init` continue.

### Blocage 4 — `uart_send` bloquée sur `__WFE` (UART2) — **hypothèse THRE réfutée, voir §2 bis (cause : pilote UART par DMA)**
- Symptôme : après `platform_init`, le firmware tourne indéfiniment (t virtuel 60 s en 70 s réelles, SysTick à 10 ms OK : ~121 000 `SysTick_Handler`, `lv_tick_handler`), PC dans `uart_send` (`uart_tracelib.c:94`, boucle `while(!uart_event) __WFE();`). **Aucune sortie UART.** Aucune écriture dans THR de UART2 (journal `sysbus.uart2` : seulement « IRQ false »). Aucun HardFault.
- Cause probable : `USARTdrv->Send` ne fait que `IER |= ETBEI` (`uart.h:519`) et attend l'IRQ UART2 (126). Sur le DW APB UART réel, activer ETBEI avec THR vide lève l'IRQ aussitôt ; le NS16550 de Renode ne lève l'IRQ qu'après une transmission. Pas de THR écrit → pas d'événement. (Non vérifié : `NVIC_ISER3` lu à 0 au moment du blocage, ce qui contredit `NVIC_EnableIRQ` de `Driver_USART.c:489` ; à recontrôler.)
- Correctif : étendre le stub `uartdw` / un wrapper : sur écriture IER avec ETBEI et THRE vrai, lever la ligne d'IRQ (niveau) tant que THR est vide ; le gestionnaire du pilote écrit alors THR (Renode sort l'octet vers le terminal). Même chose pour `uart_getchar` en réception si utilisée.
- Remarque : le firmware affiche donc sur **UART2**, que le dashboard ne désigne pas comme console (`printf_uart: uart4`) ; prévoir dans la config de simulation une UART console par image (ou un `--console uart2`).

## 2 bis. État après le cycle d'implémentation (2026-12-04, agent 04)

Lancement : `Session(uart_tx_bypass="uart_send", console_uart="uart2", se_mock=True)` + `load_elf("m55_hp", axf, force_core=True)` (ou `e7twin run --hp mobilenetv2.axf --uart-tx-bypass uart_send --console-uart uart2 --se-mock`). Un run, non répété.

| blocage | état | détail |
|---|---|---|
| 1 ITCM `0x01000000` | **résolu** (agent 01) | alias `itcm_hp_alias` / `itcm_he_alias` dans le `.repl` |
| 2 MemManage `platform_init` | **résolu** | `mpu_prime` arme une carte complète dérivée du YAML (8 régions max : `MPU_TYPE` = 0x800), MPU_CTRL final = 3 ; `MPU_Setup` toujours court-circuité (voir FIDELITE.md) |
| 3 HWSEM0 | **résolu** | stub `hwsem` ; `Hwsem0_GetCount` ne boucle plus |
| 4 `uart_send` en `__WFE` | **cause corrigée, contourné** | **L'hypothèse « IRQ THRE » du §2 est fausse** : IER n'est jamais écrit. `UART2_RES` a `dma_enable = 1` (octet `+0x49`) : `ARM_USART_Send` part en DMA (`UART_DMA_Start`, DMA0 + EVTRTR0 `0x49035000`, non modélisés ; accès non mappé `0x49035080` dans `DMA_PowerControl`). `ISER3` = `0x40000000` : l'IRQ 126 est bien activée. Contournement opt-in `uart_tx_bypass` : la console s'affiche |
| 5 (nouveau) SE | **contourné** | sans réponse du SE, `set_power_profiles` échoue : `Failed to set power profiles!` puis `board init failed`. `se_mock` (écho MHU) le fait passer |
| 6 NPU | **résolu (cycle 3, agent 08)** — historique : | `ethosu_dev_soft_reset` (`ethosu_device_u55_u65.c:266`) : « Failed to switch security state and privilege level », puis `Failed to initialise Ethos-U device` / `board init failed`. Accès non mappés : écriture `0x400E1000` (PC `0x1009d40`), lectures `0x400E1000` (PC `0x1009d48`, `0x1009d4e`), `0x400E1020` (PC `0x1009d54`, `0x1009d76`, `0x1009dc4`). Le bloc NPU n'est pas mappé dans le `.repl` : modèle à écrire par l'agent 08 (registres RESET/STATUS/PROTECT de l'Ethos-U55) |

Sortie console obtenue (UART2) : `INFO - Processor internal clock: 400000000Hz`, `platform_init: complete`, `Initialising Ethos-U device@0x400e1000`, `Using Sram_Only/Shared_Sram memory mode`, puis les erreurs du blocage 6.

Autres accès non mappés restants : PPB `0xE001E000/4` (MSCR), GPIO8/9/12/13/14 (`board_gpios_config`, `0x800151b8…`), `0x4900C034` (`GPIO_PowerControl`), EVTRTR0 `0x49035080`. Aucun ne bloque.

Reste hors périmètre de ce cycle : caméra/CPI/I2C/CDC200 (atteints après `ethosu_init`), DMA-330 réel (si l'on veut un pilote UART fidèle), `assign_core` par défaut (le forçage `force_core` / `--hp` suffit).

## 3. Accès non mappés (périphériques absents), par ordre d'apparition

| adresse | PC / symbole | périphérique réel | action |
|---|---|---|---|
| `0xE001E000/4` | `0x80008938` SystemInit, `0x8000886c` | registre PPB M55 (MSCR) | lecture/écriture bénignes, ajouter au stub PPB ou ignorer |
| `0x4902E000` | `Hwsem0_GetCount`/`hwsem_request` | HWSEM0 | **blocage 3** |
| `0x49004000/40/30/60`, `0x49006000…`, `0x49007000…` | `0x800151b8…` `board_gpios_config` (`board_config.c:91`) | GPIO4/6/7 | écritures de config direction ; regfile suffit |
| `0x42002000`, `0x42002030` | `0x80018158` `gpio_set_direction_input`, `0x8001875a` `gpio_mask_interrupt` | LPGPIO | regfile |
| `0x49080000` | `0x8000d02c` `dma_manager_is_nonsecure` (`dma.h:213`) | DMA0_SEC | lecture ; renvoyer une valeur « non sécurisé » cohérente |

Non encore atteints (blocage 4 devant) : caméra, CPI, I2C, NPU (`NPU_HP_BASE 0x400E1000`), PMU, CDC200/DSI. Le trafic MHU vers le Secure Enclave (`SERVICES_*`, `MHU_send_message`, ~1 600 `SERVICES_send_msg`) est vu mais ne bloque pas : `SERVICES_synchronize_with_se` aboutit en simulation sans SE (à confirmer : valeur de retour des services, ex. `set_power_profiles` ; un échec ferait sortir `platform_init` avant l'init NPU).

## 4. Ce qui fonctionne déjà

- Chargement de l'ELF (LMA), boot, `SystemInit`, `sau_tcm_ns_setup`, copie des tables vers ITCM/DTCM, `__libc_init_array`, constructeurs C++, `main`.
- SysTick (10 ms), NVIC, WFI/WFE, `lv_tick_handler`.
- MHU vers SE : l'émission part et l'IRQ TX est servie (`MHU_M55HP_SECPU_0_TX_IRQHandler`), la synchronisation avec le SE ne bloque pas.
- `memcpy`, `printf` formaté en RAM (`_vfprintf_r`), horloges (`_clock_init`), services init.

## 5. Suite proposée (ordre)

1. Agent 01 : alias ITCM `0x01000000` dans le YAML (à sourcer : `linker/*.ld`, `platform_drivers.c`) ; slot ATOC configurable (ou ELF forcé sur un cœur).
2. Agent 04 : `mpu_prime` « carte complète » (ou ne neutraliser que `ARM_MPU_Disable`) ; HWSEM0 ; IRQ THRE sur écriture IER (DW UART) ; regfile GPIO4/6/7 + LPGPIO + DMA0_SEC.
3. Relancer ce diagnostic (`build/aidge/diag.py`, 60–90 s) : la prochaine étape attendue est `ethosu_init` (NPU), caméra (capteur I2C + CPI) et CDC200 — l'agent 08 pour le NPU.
4. Côté `check` : `usage` doit s'appliquer sur la taille réelle de MRAM de l'ATOC de l'utilisateur plutôt que sur 2 Mio fixes.

## 6. Limites de ce diagnostic

- Un seul run par variante (pas de répétition) ; les correctifs sont testés par injection monitor, pas implémentés.
- Rien vérifié sur carte. L'hypothèse du blocage 4 (IRQ THRE) n'est pas démontrée.
- Les `renode.exe` lancés ont été arrêtés (aucun résiduel à la fin).

## 2 ter. État après le branchement de l'Ethos-U55 (cycle 3, agent 08)

- **Blocage 6 résolu** : le NPU (`e7_ethosu.py` + worker) est mappé à `0x400E1000`. Console UART2 : `Initialising Ethos-U device@0x400e1000`, `Using Sram_Only/Shared_Sram memory mode`, `Ethos-U device initialised`, `Arch: v1.0.6`, `MACs/cc: 256`, `Cmd stream: v0`, `Target system design: Alif`, puis `MobileNetV2 runner on Alif (HP core, ethos-u55-256), input 224x224x3, model 3130512 bytes`, `TFLM arena: 1510000 / 2097152 bytes used`, `Initialising camera interface: Alif camera`.
- **Blocage 7 (actuel) : I2C1 (`0x49011000`, DesignWare I2C), init de la caméra.** `i2c_master_init` (PC `0x800172ea`) scrute en boucle le registre `0x4901109c` (IC_ENABLE_STATUS) : > 2 800 lectures journalisées « non mappé », lecture = 0, la boucle ne se termine jamais (≈ 93 M d'instructions en 45 s). Écritures préalables non mappées (PC `0x800157f6…0x80015864`, `ARM_I2C_PowerControl`) : `0x49011030/38/3c/6c/04/00`. Piste : stub `regfile` I2C1 dont IC_ENABLE_STATUS (`+0x9C`) recopie le bit 0 de IC_ENABLE (`+0x6C`) ; non fait (hors périmètre).
- Ensuite probables : CPI/caméra, CDC200. **Aucune inférence n'a encore été lancée par le firmware** (bloqué avant `Invoke()`).

## 2 quater. État après I2C1, CSI-2 et CPI (cycle 4, agent 04)

Commande : `py -3.14 -m e7twin.cli run --hp mobilenetv2.axf --se-mock --uart-tx-bypass uart_send --console-uart uart2 --headless [--camera-image img.npy]`.

- **Blocage 7 résolu (I2C1)** : `e7_i2c.py` modélise le maître DesignWare (`IC_ENABLE_STATUS` recopie `IC_ENABLE`, FIFO RX, `RAW_INTR_STAT`/`INTR_STAT` = raw & masque, `CLR_*`, `TX_ABRT` + source `7B_ADDR_NOACK`, IRQ 133 sur niveau). Le capteur ARX3A0 (adresse 7 bits `0x36`, `arx3A0_camera_sensor.c` L42) est un magasin d'octets 16 bits grand-boutiste ; le pilote exige `0x0353` au registre `0x3000` (L45-46, lu L1821-1827) : fourni. Toute autre adresse reçoit un NACK. Bases et IRQ sourcées dans `board/ensemble_e7.yaml` (`i2c1`, `cpi`, `csi2` : `soc.h` L3272, L3315, L3324).
- **Blocage 8 résolu (CSI-2)** : le pilote `DPHY_CSI2.c` L97-107 scrute `CSI_PHY_STOPSTATE` (`0x49033000 + 0x4C`, ~100 000 lectures, puis erreur -1 « Failed to initialise camera driver »). `csi2` = regfile avec `0x10003` forcé en lecture (horloge + 2 lanes en état stop). **Contournement** : aucune liaison D-PHY n'existe.
- **CPI** : `e7_cpi.py`. À l'écriture de `CAM_CTRL.START`, il écrit d'un coup une trame complète à `CAM_FRAME_ADDR` (largeur et lignes lues dans `CAM_VIDEO_FCFG`, gris `0x80` ou `--camera-image`), puis lève `CAM_INTR.STOP` (snapshot) ou `VSYNC` sur l'IRQ 345.
- **Console nouvelle** : `Initialising camera interface: Alif camera` puis **`Camera configured`** (le chip ID est donc accepté).
- **Blocage 9 (actuel) : `white_balance`** (`color_correction.c:107/208`, appelé après la capture) : `abort m55_hp PC=0x1005b9a Half-precision not yet supported for instruction VCVT between float and integer with opcode: 0xffb746c4`. C'est Renode 1.17 (TLib M55 : `VCVT` MVE demi-précision non implémenté), **pas un stub**. Aucun `Invoke()` ni top-5 atteint. Pistes : contourner `white_balance` par hook (comme `uart_send`, opt-in), recompiler le SDK sans FP16 pour ce fichier, ou tester une version de Renode plus récente.
- Non atteints : CDC200/écran (non vu), top-5.

## 2 quinquies. `--stub-fn white_balance` : top-5 atteint (cycle 6, agent 04)

Commande (CLI, exit 0, 107 lignes de console en 120 s max) :
`py -3.14 -m e7twin.cli run --hp mobilenetv2.axf --se-mock --uart-tx-bypass uart_send --console-uart uart2 --stub-fn white_balance --headless --timeout 120`
(`--hp` prend le chemin comme valeur : un ELF positionnel en plus donne « deux images pour m55_hp »).

- **Option `--stub-fn nom[,nom…]`** (`Session(stub_fn=…)`, `e7twin run`) : écrit `bx lr` (`0x4770`) à la LMA de chaque fonction nommée avant le dé-halt ; avertissement sur stderr (`AVERTISSEMENT : fonctions neutralisées (bx lr) : …`) ; nom absent de toutes les images → `SimError` (« fonction(s) introuvable(s) »). Opt-in, jamais par défaut.
- **Fonction neutralisée : `white_balance` uniquement** (`color_correction.c:208`, VCVT MVE FP16 non géré par Renode 1.17 → abort PC=`0x1005b9a`). Elle ne sert qu'à l'image (traitement couleur de la caméra) ; rien sur le chemin NPU/TFLM. Aucune autre fonction FP16 n'a bloqué ensuite : ISP/debayer et CDC200 (`lcd_init`, dessin) passent sans stub supplémentaire (pas de « LCD init failed »).
- **Console obtenue** : `Ethos-U device initialised` (Arch v1.0.6, 256 MACs/cc) → `MobileNetV2 runner on Alif (HP core, ethos-u55-256), input 224x224x3, model 3130512 bytes` → `TFLM arena: 1510000 / 2097152 bytes used` → `Initialising camera interface: Alif camera` → `Camera configured` → `frame 0: 47.4 fps, capture wait 7 ms, preprocess 1 ms, npu 0 ms, draw 12 ms` puis top-5 toutes les 16 trames (image grise 0x80) : `8% wall clock`, `2% paintbrush`, `2% refrigerator`, `2% switch`, `2% dishwasher` (identique à chaque trame : l'entrée est constante). Dernière trame vue : 224.
- **Le calcul NPU est réel** : trace temporaire du worker (retirée) sur 45 s : 48 jobs `RUN`, flux de commandes de 8 452 o, poids 5 538 128 o en RO (BASEP0 `0x80037eb0`), arène RW 2 Mio, réponse `OK 450676` (cycles estimés) à chaque job, sans erreur.
- **Non vérifié** : la justesse du top-5 (pas de référence TFLite exécutée sur la même entrée) ; l'entrée n'est pas l'image de la carte (cf. FIDELITE.md). `npu 0 ms` et `47 fps` ne sont pas représentatifs : le job NPU est instantané en temps virtuel (le worker n'avance pas l'horloge), seuls les cycles estimés remontent via `PMCCNTR`.
- **Blocage restant** : aucun jusqu'au top-5. Reste : validation de la justesse (entrée connue → classe attendue), image caméra réelle (`--camera-image`), format RAW8 du CPI.
