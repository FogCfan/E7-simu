Français | [English](FIDELITE.en.md) | [中文](FIDELITE.zh.md)

# Fidélité de la simulation Renode (agent 04)

Tout ce qui est **stubbé, approximé ou absent** par rapport à la carte réelle (AK-E7-AIML, AE722F80F55D5).
Légende : **V** vérifié en émulation · **S** stub · **A** approximation · **X** absent.
Règle : un résultat « OK en simulation » ne prouve que ce qui est en **V**.

## Cœurs et exécution
| Élément | État | Détail |
|---|---|---|
| Cortex-A32 ×2 | **X** | Pas de modèle dans Renode ; inertes en v1. Les images A32 d'un ATOC sont ignorées (`parse_atoc`). |
| M55-HP / M55-HE | **V** | `cortex-m55` de tlib. Instructions MVE/FPU testées sur un échantillon (SPIKE_RENODE § 3). |
| Temps / performance | **A** | Pas de simulation cycle-exacte. `PerformanceInMips` = fréquence en MHz (CPI = 1). Pas de pipeline, caches, wait states MRAM/XIP, contention de bus. Le temps virtuel avance par quantum de 100 µs ; une boucle active fait courir le temps virtuel plus vite que le temps réel. Les mesures de charge/MIPS seront des estimations. |
| Caches I/D | **X** | « not supported » (Renode) ; opérations de maintenance sans effet. Aucun problème de cohérence cache/DMA ne sera visible. |
| MPU | **A** | Armé par le loader : une carte **complète** dérivée du modèle de carte (`sim.mpu_spans` : mémoires visibles du cœur, fenêtres de périphériques élargies à 256 Mio, PPB `0xE0000000`), RWX partout, limitée à 8 régions (le MPU de tlib annonce `MPU_TYPE` = 0x800, pas 16) ; fusion des plages les plus proches au-delà. Pourquoi : tlib interdit l'exécution ≥ 0x80000000 sans région MPU, et `platform_init` du SDK réécrit `MPU_CTRL = ENABLE\|HFNMIENA` (PRIVDEFENA à 0) : sans table complète, MemManage au 1er accès DTCM. `MPU_Setup()` du SDK reste **court-circuité** (1re instruction → `bx lr`) : sa table (attributs, XN, régions par zone) n'est pas chargée ; une faute d'accès que le MPU du SDK aurait levée sur la carte **ne sera pas vue**. Laisser le SDK charger sa table (ne neutraliser que `ARM_MPU_Disable`) n'a pas été essayé : piste ouverte. |
| Délais du SDK (`sys_busy_loop_us`) | **A** | Court-circuitée par défaut (`Session(skip_busy_loops=True)`) : retourne 0 aussitôt, les délais des pilotes (CDC, DSI, panneau, I2C...) ne durent plus en temps virtuel. Raison : elle scrute le compteur 32 kHz (stub Python), 11 s réelles de boot pour `display_hp`. `skip_busy_loops=False` restaure le comportement précédent. Voir `SPIKE_ECRAN.md` §6. |
| TrustZone / IDAU | **X** | Désactivés dans le modèle tlib du M55 (cohérent : le M55 n'a pas TrustZone). |
| Registre impl.-defined M55 (0xE001E000…) | **X** | Écritures/lectures journalisées, sans effet (ITCM/DTCM control, MSCR…). |
| Reset | **A** | `Session.reset()` = `machine Reset` + rechargement des images. Pas de reset par watchdog / SE. |

## Mémoire
| Élément | État | Détail |
|---|---|---|
| TCM locales HP/HE (0x0, 0x20000000) | **V** | Même adresse, contenu propre au cœur, alias globaux (SRAM2-5). |
| SRAM0/1/6-9, MRAM, OSPI XIP | **A** | Mémoires RAM simples. MRAM accessible en écriture (la vraie est en lecture seule/programmée par SETOOLS) ; XIP OSPI = RAM, sans flash ni latence. Aucune protection, ECC, ni retention. |
| Chargement ATOC | **A** | Segments aux adresses de chargement ; pas de vérification de signature ni de la table ATOC réelle écrite par SETOOLS ; `.bin` chargé à `mramAddress`/`loadAddress`. |
| Accès non mappé | **A** (détection heuristique) | Renode ne lève **pas** de BusFault : il journalise « non existing peripheral », renvoie 0 en lecture, perd l'écriture. `Session` lit ce journal (incrémentalement) : `unmapped_events()` renvoie tous les accès (timeline `unmapped`) ; `faults()` en remonte un comme faute `unmapped` **seulement s'il est hors des espaces où des registres existent sans être modélisés** : zone système ARM (≥ 0xE0000000), région « Peripheral » du plan mémoire Armv8-M (0x40000000-0x5FFFFFFF), blocs de 16 Mio contenant un périphérique du modèle (ex. 0x1A…). Vérifié : le débordement de pile de `stack_overflow` (premier accès sous la DTCM, 0x1FFFFEFC) donne `FAULT`, `e7twin run` sort en 1. **Limites** : (1) un accès à un vrai périphérique de la carte situé hors de ces espaces et non modélisé serait classé faute à tort (aucun cas vu : `hello` ne touche que le PPB et 0x1A…) ; (2) un accès non mappé DANS un espace périphérique n'est jamais une faute (la carte pourrait lever un BusFault) ; (3) pas de CFSR/BFAR/PC précis : le fault est constaté par le log, après coup, le firmware continue de tourner jusqu'à l'arrêt ; (4) l'exécution hors mémoire reste un `abort` Renode (arrêt de la machine). |

## Périphériques
| Élément | État | Détail |
|---|---|---|
| NVIC, SysTick, DWT | **V** (Renode) | Un par cœur. SysTick à la fréquence du cœur. DWT : compteur de cycles de Renode (= instructions), pas de cycles réels. |
| UART0-7, LPUART | **A** | NS16550 de Renode (0x00-0x3F, stride 4) + stub DW (0x40-0xFF). Pas de baud rate, FIFO, DMA, ni **réception** (RFNE toujours 0). TX instantané. La console du SDK (UART4) fonctionne en polling ; le LPUART n'est utilisé que par les firmwares du spike. **Pilote UART par DMA** (`RTE_UARTx_DMA_ENABLE`, cas de `mobilenetv2.axf` sur UART2) : le DMA-330 (DMA0, `0x49080000`/`0x490A0000`, EVTRTR0 `0x49035000`) n'est pas modélisé, la fin de transfert n'arrive jamais et `uart_send` reste en `__WFE`. Contournement opt-in `Session(uart_tx_bypass="uart_send", console_uart="uart2")` / `e7twin run --uart-tx-bypass uart_send --console-uart uart2` : la fonction est remplacée (dans l'image MRAM, avant la copie en ITCM) par une boucle qui écrit chaque octet dans THR. Le firmware ne mesure plus ni durée d'émission ni erreur d'UART. |
| HWSEM0 | **A** | Stub `hwsem` (e7_stub.py) : REQ = prise du verrou si libre, lecture REQ = propriétaire, REL (lecture) = compteur, REL (écriture) = relâche, RST = remise à zéro. Pas d'arbitrage entre cœurs (le premier arrivé est propriétaire) ; comportement déduit de `hwsem.h`/`platform_drivers.c`, pas du HRM. |
| GPIO4/6/7, LPGPIO, DMA0_SEC | **A** | Regfile (dernière valeur écrite) : la config de direction du SDK passe ; aucune broche, aucun canal DMA. GPIO8/9/12/13/14 (écrits par `board_gpios_config`) ne sont **pas** modélisés (accès non mappés journalisés, à ajouter par l'agent 01). |
| Secure Enclave | **A** | Opt-in `Session(se_mock=True)` / `--se-mock` : les liens MHU `<cœur>_secpu_n` (TX) et `secpu_<cœur>_n` (RX) sont fusionnés en un lien écho : la requête revient comme réponse (acquit + IRQ RX), le tampon n'est pas modifié. Les `SERVICES_*` (profils d'alimentation, horloges) aboutissent donc « avec succès » sans rien faire ; le champ d'erreur du paquet reste celui laissé par le firmware. Sans l'option : pas de réponse, `set_power_profiles` échoue (timeout) et `platform_init` renvoie une erreur. |
| Compteurs S32K (32 768 Hz), REFCLK (100 MHz) | **S** | `CNTCV` = temps virtuel × fréquence, que `CNTCR.EN` soit levé ou non ; `CNTSR` reflète `CNTCR.EN`. Pas d'IRQ de comparaison (CNTBASE0/1). |
| CLKCTL_SYS, CGU, PINMUX, AON, VBAT, ANA, LPGPIO_CTRL, M55HE_CFG, CLKCTL_PER_* | **S** | « Fichier de registres » : lecture = dernière valeur écrite. **Aucun** comportement (PLL lock, horloge prête, mux pins). Premier accès à chaque offset journalisé (WARNING). Aucun bit ready/locked n'a été nécessaire pour `hello` ; la table `stubs.READY` est prête à en recevoir. Le code qui attend un bit de statut que le matériel lèverait seul bouclera. |
| M55HP_CFG (fenêtre locale 0x400F0000) | **X** | Non modélisé (hors `sysctrl` global). |
| MHU (24 fenêtres, 20 liens) | **S** (fonctionnel HP<->HE) | Arm MHUv2 d'après le pilote du pack Alif 2.2.1 : `drivers/include/mhu_driver.h` L67-147 (`MHU_sender/receiver_frame_register_t`, canaux de stride 0x20, trame à 0xF80), `drivers/source/mhu_sender.c` L100-300 (ACCESS_REQUEST/READY, INT_ST/CLR/EN, CH_SET, CH_INT_*) et `mhu_receiver.c` L60-120 (CH_INT_ST0, CH_ST, CH_CLR). Un périphérique Python **par lien**, enregistré aux deux fenêtres locales (TX sur un cœur, RX sur l'autre) ; `CH_SET` -> `CH_ST` du RX -> IRQ RX (si `INT_EN.CHCOMB`) ; `CH_CLR` jusqu'à 0 -> acquittement -> IRQ TX (CHCOMB). Validé par `mhu_pingpong` (100 allers-retours, 400 événements). **Approximations** : ACCESS_READY = ACCESS_REQUEST (le récepteur accorde toujours, donc `RECEIVER_BUSY` n'arrive jamais) ; NR2R/R2NR modélisés, mais pas de masquage fin (CH_MSK_*) testé ; registres d'identification (IIDR/PID/CID) = 0 ; **liens vers les A32 et le SE : une seule extrémité simulée** (un message envoyé n'est jamais acquitté, journalisé avec `dst=none`) ; aucune latence. Les messages sont journalisés (`MHU_EVT`) et exposés par `Session.mhu_events()`. |
| Ethos-U55 (HP 256 MAC, HE 128 MAC) | **X** | Aucun modèle ; une inférence NPU ne peut pas s'exécuter. L'estimation passe par Vela (agent 08), pas par Renode. |
| Services SE (Secure Enclave), SERVICES_* | **X** | Pas de SE : par défaut les appels de services du SDK ne reçoivent pas de réponse. `hello` n'en dépend pas. Écho opt-in : ligne « Secure Enclave » ci-dessus. |
| Écran : CDC200 (`0x49031000`) + DSI (`0x49032000`) | **S** (regfile, sans pixel) | Regfile Python qui mémorise les écritures du pilote SDK (`cdc.c` sans boucle d'attente) ; `CDC_HW_VER` = valeur **inventée** (0x10000, non sourcée), `CDC_LCNT` = 2 ; `DSI_PHY_STATUS` (0xB0) OR 0x95 pour `DSI_DPHY_Init`. `Session.read_framebuffer()` copie le framebuffer du premier calque actif. **Non émulés** : balayage/VSYNC/IRQ CDC, mélange de calques, fenêtre, panneau ILI9806E et ses commandes DCS (acceptées sans effet), bande passante mémoire ; shadow reload ignoré (registres lus en direct). Détail : `docs/SPIKE_ECRAN.md`. |
| GPIO, I2C, SPI, OSPI contrôleur, DMA, caméra, Ethernet, USB, timers (UTIMER/LPTIMER), WDT, RTC | **X** | Non modélisés (accès journalisés, lecture 0). |
| Consommation, horloges réelles, DVFS | **X** | — |

## Mesures (`Session`)
| Mesure | État | Détail |
|---|---|---|
| `cpu_stats.instructions` | **A** | `ExecutedInstructions` de Renode : instructions exécutées (pas de cycles) ; ne croît pas en WFI. MIPS = instructions / temps virtuel, avec CPI = 1 supposé. |
| `cpu_stats.halted_or_wfi` | **A** | Heuristique : cœur `IsHalted`, ou PC sur/juste après un `WFI`/`WFE` (Renode 1.17 n'expose pas l'état de veille). |
| `stack_watermark` | **A** | Pile peinte 0xDEADBEEF de `__StackLimit` au SP initial (symboles de l'ELF ; absents des firmwares du spike -> `None`). Mesure la plus haute profondeur atteinte, y compris les piles d'exception ; un firmware qui écrit 0xDEADBEEF dans sa pile fausse la mesure. |
| `faults` | **V** | HardFault via CFSR/HFSR (vérifié : `udf` -> CFSR 0x10000, HFSR 0x40000000), lockup / abort Renode via le log. Une faute interceptée puis « réparée » par le firmware reste visible tant que CFSR n'est pas effacé. |
| `virtual_time` | **A** | Temps virtuel Renode depuis le dé-halt (la machine tourne à vide pendant l'armement du MPU : ce temps-là est exclu). Avance au quantum de 100 µs. |

## Robustesse du pilotage (cycle 4)
- **Cause des « connexion au monitor perdue »** (reproduite : 4 sessions parallèles, 7 sessions sur 12 en échec) :
  Renode réécrit tout l'historique des commandes dans `%APPDATA%\renode\history`, **partagé entre instances** ; deux Renode
  concurrents entrent en collision (IOException) et l'un meurt. Correctif : `--config` propre à chaque session
  (`history-path` dans le dossier de travail). Avec le correctif : 12/12 puis 6/6 sessions OK, 0 processus orphelin ; 3 pytest `test_sim.py` simultanés : 3 × 21 passed.
- Ports : jamais deux fois le même dans un processus ; nouvel essai (3 fois) du démarrage du monitor si le port est
  pris par un autre processus, nouvel essai (5 fois) de la création de chaque terminal UART ; le prompt de Renode est
  attendu avant toute commande. **Seul le démarrage est rejoué** : une commande qui échoue ensuite n'est jamais rejouée,
  un `expect` absent donne toujours 1.
- Nettoyage : `close()` arrête Renode (`quit`, puis kill) ; `atexit` tue tout Renode lancé par le processus si `close()` n'a pas eu lieu.
- Preuve : `e7twin/renode/spike/stress_sessions.py -n 3 -k 2` ; `--shared-history` rétablit le bug d'origine.

## Performance connue
- Le boot du `hello` SDK prend ~8,2 s réelles (mesures 04 : ~2,8 s de démarrage Renode et plateforme, ~0,15 s de `load_elf`,
  ~0,2 s de `start`, ~5 s de `start` au premier octet UART dont ~4,5 s d'inactivité à **temps virtuel figé**). Détail des mesures,
  causes écartées et piste ouverte : `docs/SPIKE_RENODE.md`, section « Palier de boot ». **Cause non identifiée.** Conséquence : pendant ce palier `Session.virtual_time()` ne bouge pas (un échantillonneur
  doit tolérer `dt = 0`) et la rafale d'instructions du boot arrive d'un coup ; les tests qui attendent une charge > 0 pendant
  le boot sont fragiles (cas de `tests/test_simsource.py::test_real_hello_hp`).

## Outillage de simulation
- Renode **1.17.0** (IronPython 2.7 pour les stubs ; .NET 8 embarqué). Mise à jour de Renode = revalider (MPU, `LoadELF`).
- `t_virtual_s` des `UartLine` : dernier temps virtuel échantillonné (interrogé à la demande), **pas** l'instant d'émission exact.
- Attribution d'une ligne UART à un cœur : heuristique (LPUART → HE ; sinon HP si HP démarré, sinon le seul cœur démarré). Si HP et HE écrivent sur UART4 (comme le SDK), la sortie est entrelacée comme sur la carte, et attribuée à HP.
- Les blocs stubbés sont générés depuis `board/ensemble_e7.yaml` (`e7twin/renode/stubs.py`) : pas de constante dupliquée.

## I2C1, CSI-2, CPI (agent 04, cycle 4)

| Bloc | Fidèle | Contournement / approximation |
|---|---|---|
| I2C1 DesignWare (`0x49011000`, `e7_i2c.py`) | Offsets et bits de `soc.h`/`i2c.h` ; `IC_ENABLE_STATUS` = `IC_ENABLE` ; `INTR_STAT` = raw & masque ; `CLR_*` ; NACK d'une adresse inconnue (`TX_ABRT`, source 1) | Transfert instantané (pas d'horloge SCL, ni de latence d'activation) ; FIFO TX toujours vide, donc `TX_EMPTY` toujours levé tant que `IC_ENABLE`=1 ; pas de mode esclave, pas de DMA ; registres de timing (`SS/FS/HS_*CNT`, `SPKLEN`) relus tels qu'écrits ; `COMP_PARAM_1/VERSION/TYPE` = 0 (valeurs réelles non sourcées) |
| Capteur ARX3A0 (adresse `0x36`) | Adresse et chip ID `0x0353` @`0x3000` du pilote SDK | Magasin d'octets : exposition, streaming, soft reset n'ont aucun effet ; les registres non écrits relisent 0 |
| Caméra en direct (Options avancées : écran ou webcam du PC) | Image envoyée au simulateur à partir de l'écran ou de la webcam du PC | Ni optique, ni bruit, ni réponse couleur du capteur ARX3A0 : l'image n'est pas celle d'une vraie prise de vue |
| CSI-2 hôte (`0x49033000`) | Offsets du `CSI_Type` | regfile ; `PHY_STOPSTATE` forcé à `0x10003` (aucun D-PHY) ; aucune IRQ CSI, aucun état d'erreur |
| CPI (`0x49030000`, `e7_cpi.py`) | Registres `CAM_CTRL/INTR/INTR_ENA/VIDEO_FCFG/FRAME_ADDR` de `cpi.h` | Trame écrite instantanément et en entier ; **octets par pixel supposés = 1 (RAW8), non sourcé** ; l'image fournie (gris) sert de mosaïque Bayer : les couleurs sont perdues ; acquittement de `CAM_INTR` par écriture de 1 supposé ; pas de HSYNC, de FIFO, de port ISP ni de mode continu cadencé (une seule trame par `START`) |

## Neutralisation de fonctions (`--stub-fn`, agent 04, cycle 6)

| Élément | Fidèle | Contournement / approximation |
|---|---|---|
| `--stub-fn <fn>[,…]` (opt-in) | Aucun : la 1re instruction de la fonction devient `bx lr` (LMA, avant dé-halt), avertissement affiché | La fonction n'est **pas exécutée** ; ses sorties (registres, tampons) restent non écrites. Usage prévu : fonction que Renode 1.17 ne sait pas émuler (VCVT MVE FP16). Ne jamais l'appliquer à un chemin NPU/TFLM |
| `white_balance` (mobilenetv2, `color_correction.c`) neutralisée | — | **L'image vue par le NPU n'est pas celle de la carte** : balance des blancs/correction couleur sautées, donc le top-5 obtenu en simulation ne prédit pas celui de la carte. Avec la trame grise `0x80` du CPI simulé, il n'est de toute façon qu'une démonstration de bout en bout |
| Durée d'un job NPU | Cycles estimés par le worker (`PMCCNTR`) | Le job s'exécute instantanément en temps virtuel : le firmware mesure `npu 0 ms` et des fps irréalistes |
| Caméra : orientation | Constatée sur carte | Sur la carte réelle (mobilenetv2, texte devant la caméra, affichage pivoté de 180°) le texte se lit à l'endroit ; une image à l'endroit injectée telle quelle apparaissait en miroir horizontal en simulation. `scripts/make_bayer_npy.py` miroite donc la scène avant mosaïquage GRBG (`--no-mirror` pour désactiver) ; le modèle CPI/I2C ne retourne rien. Le registre READ_MODE (0x3040 = 0x41) du SDK n'active ni miroir ni flip : cause matérielle non élucidée. *(Fichier partagé.)* |
| Récap : durée des jobs NPU | Non fidèle | Les jobs sont synchrones : `t_end - t_start` ≈ 0. Le champ `duree_virtuelle_fidele` vaut `false`. `cycles_placeholder` vaut 2000 par opération (plus 1 par 8 octets de DMA) : ce n'est **pas une mesure**. Ne pas en tirer de durée sur carte |
| Récap : constats | Heuristiques | Les seuils (pile, mémoire, saturation, cœur inactif) sont des choix de `e7twin/recap.py`, pas des mesures. Un constat est une piste à vérifier, pas un verdict |
| Récap : écran | Partiel | Au plus 300 images (une par seconde virtuelle, au moins 2 s réelles entre deux images). Entre deux images, l'écran n'est pas connu |
| Récap : nature | Émulation | Le récap rejoue des mesures faites en Renode. Ce n'est **pas une mesure sur la carte** |
| Écran : orientation | Constatée sur carte | Le framebuffer est affiché pivoté de 180° (dashboard, réglable) ; l'orientation à l'endroit a été constatée sur la carte réelle par l'utilisateur, le mécanisme matériel (panneau/DSI) n'est pas modélisé. `/api/display.png` rend le tampon brut. |
