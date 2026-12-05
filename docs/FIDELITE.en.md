[Français](FIDELITE.md) | English | [中文](FIDELITE.zh.md)

# Fidelity of the Renode simulation (agent 04)

Everything that is **stubbed, approximated or absent** compared with the real board (AK-E7-AIML, AE722F80F55D5).
Legend: **V** verified in emulation · **S** stub · **A** approximation · **X** absent.
Rule: an "OK in simulation" result only proves what is marked **V**.

## Cores and execution
| Item | State | Detail |
|---|---|---|
| Cortex-A32 ×2 | **X** | No model in Renode; inert in v1. The A32 images of an ATOC are ignored (`parse_atoc`). |
| M55-HP / M55-HE | **V** | tlib `cortex-m55`. MVE/FPU instructions tested on a sample (SPIKE_RENODE § 3). |
| Time / performance | **A** | No cycle-accurate simulation. `PerformanceInMips` = frequency in MHz (CPI = 1). No pipeline, caches, MRAM/XIP wait states, or bus contention. Virtual time advances in quanta of 100 µs; a busy loop makes virtual time run faster than real time. Load/MIPS measurements will be estimates. |
| I/D caches | **X** | "not supported" (Renode); maintenance operations have no effect. No cache/DMA coherency problem will be visible. |
| MPU | **A** | Armed by the loader: a **complete** map derived from the board model (`sim.mpu_spans`: memories visible to the core, peripheral windows widened to 256 MiB, PPB `0xE0000000`), RWX everywhere, limited to 8 regions (the tlib MPU reports `MPU_TYPE` = 0x800, not 16); the closest ranges are merged beyond that. Why: tlib forbids execution ≥ 0x80000000 without an MPU region, and the SDK's `platform_init` rewrites `MPU_CTRL = ENABLE\|HFNMIENA` (PRIVDEFENA at 0): without a complete table, MemManage on the first DTCM access. The SDK's `MPU_Setup()` stays **short-circuited** (1st instruction → `bx lr`): its table (attributes, XN, per-zone regions) is not loaded; an access fault that the SDK's MPU would have raised on the board **will not be seen**. Letting the SDK load its table (neutralizing only `ARM_MPU_Disable`) has not been tried: open lead. |
| SDK delays (`sys_busy_loop_us`) | **A** | Short-circuited by default (`Session(skip_busy_loops=True)`): returns 0 immediately, so driver delays (CDC, DSI, panel, I2C...) no longer last in virtual time. Reason: it polls the 32 kHz counter (Python stub), 11 real seconds of boot for `display_hp`. `skip_busy_loops=False` restores the previous behavior. See `SPIKE_ECRAN.md` §6. |
| TrustZone / IDAU | **X** | Disabled in the tlib M55 model (consistent: the M55 has no TrustZone). |
| M55 implementation-defined registers (0xE001E000…) | **X** | Writes/reads are logged, with no effect (ITCM/DTCM control, MSCR…). |
| Reset | **A** | `Session.reset()` = `machine Reset` + image reload. No watchdog / SE reset. |

## Memory
| Item | State | Detail |
|---|---|---|
| Local HP/HE TCMs (0x0, 0x20000000) | **V** | Same address, core-specific content, global aliases (SRAM2-5). |
| SRAM0/1/6-9, MRAM, OSPI XIP | **A** | Plain RAM memories. MRAM is writable (the real one is read-only/programmed by SETOOLS); OSPI XIP = RAM, with no flash or latency. No protection, ECC, or retention. |
| ATOC loading | **A** | Segments at their load addresses; no signature check and no check of the real ATOC table written by SETOOLS; `.bin` loaded at `mramAddress`/`loadAddress`. |
| Unmapped access | **A** (heuristic detection) | Renode does **not** raise a BusFault: it logs "non existing peripheral", returns 0 on read, and loses the write. `Session` reads this log (incrementally): `unmapped_events()` returns every access (`unmapped` timeline); `faults()` reports one as an `unmapped` fault **only if it lies outside the spaces where registers exist without being modeled**: ARM system area (≥ 0xE0000000), the "Peripheral" region of the Armv8-M memory map (0x40000000-0x5FFFFFFF), 16 MiB blocks containing a peripheral of the model (e.g. 0x1A…). Verified: the stack overflow of `stack_overflow` (first access below the DTCM, 0x1FFFFEFC) gives `FAULT`, and `e7twin run` exits with 1. **Limits**: (1) an access to a real board peripheral located outside these spaces and not modeled would wrongly be classified as a fault (no case seen: `hello` only touches the PPB and 0x1A…); (2) an unmapped access INSIDE a peripheral space is never a fault (the board might raise a BusFault); (3) no precise CFSR/BFAR/PC: the fault is detected from the log, after the fact, and the firmware keeps running until stopped; (4) execution outside memory remains a Renode `abort` (the machine stops). |

## Peripherals
| Item | State | Detail |
|---|---|---|
| NVIC, SysTick, DWT | **V** (Renode) | One per core. SysTick at the core frequency. DWT: Renode cycle counter (= instructions), not real cycles. |
| UART0-7, LPUART | **A** | Renode NS16550 (0x00-0x3F, stride 4) + DW stub (0x40-0xFF). No baud rate, FIFO, DMA, or **reception** (RFNE always 0). Instant TX. The SDK console (UART4) works in polling mode; the LPUART is only used by the spike firmwares. **DMA UART driver** (`RTE_UARTx_DMA_ENABLE`, the case of `mobilenetv2.axf` on UART2): the DMA-330 (DMA0, `0x49080000`/`0x490A0000`, EVTRTR0 `0x49035000`) is not modeled, the end of transfer never arrives and `uart_send` stays in `__WFE`. Opt-in workaround `Session(uart_tx_bypass="uart_send", console_uart="uart2")` / `e7twin run --uart-tx-bypass uart_send --console-uart uart2`: the function is replaced (in the MRAM image, before the copy to ITCM) by a loop that writes each byte to THR. The firmware no longer measures transmission time or UART errors. |
| HWSEM0 | **A** | `hwsem` stub (e7_stub.py): REQ = takes the lock if free, REQ read = owner, REL (read) = counter, REL (write) = release, RST = reset. No arbitration between cores (the first to arrive is the owner); behavior deduced from `hwsem.h`/`platform_drivers.c`, not from the HRM. |
| GPIO4/6/7, LPGPIO, DMA0_SEC | **A** | Regfile (last written value): the SDK's direction configuration goes through; no pin, no DMA channel. GPIO8/9/12/13/14 (written by `board_gpios_config`) are **not** modeled (unmapped accesses logged, to be added by agent 01). |
| Secure Enclave | **A** | Opt-in `Session(se_mock=True)` / `--se-mock`: the MHU links `<core>_secpu_n` (TX) and `secpu_<core>_n` (RX) are merged into an echo link: the request comes back as the response (ack + RX IRQ), the buffer is not modified. The `SERVICES_*` (power profiles, clocks) therefore end "successfully" without doing anything; the packet's error field stays as left by the firmware. Without the option: no response, `set_power_profiles` fails (timeout) and `platform_init` returns an error. |
| S32K counters (32,768 Hz), REFCLK (100 MHz) | **S** | `CNTCV` = virtual time × frequency, whether `CNTCR.EN` is set or not; `CNTSR` mirrors `CNTCR.EN`. No compare IRQ (CNTBASE0/1). |
| CLKCTL_SYS, CGU, PINMUX, AON, VBAT, ANA, LPGPIO_CTRL, M55HE_CFG, CLKCTL_PER_* | **S** | "Register file": read = last written value. **No** behavior (PLL lock, clock ready, pin mux). First access to each offset is logged (WARNING). No ready/locked bit was needed for `hello`; the `stubs.READY` table is ready to receive some. Code that waits for a status bit that the hardware would raise on its own will loop forever. |
| M55HP_CFG (local window 0x400F0000) | **X** | Not modeled (outside the global `sysctrl`). |
| MHU (24 windows, 20 links) | **S** (functional HP<->HE) | Arm MHUv2 following the Alif pack 2.2.1 driver: `drivers/include/mhu_driver.h` L67-147 (`MHU_sender/receiver_frame_register_t`, channels with stride 0x20, frame at 0xF80), `drivers/source/mhu_sender.c` L100-300 (ACCESS_REQUEST/READY, INT_ST/CLR/EN, CH_SET, CH_INT_*) and `mhu_receiver.c` L60-120 (CH_INT_ST0, CH_ST, CH_CLR). One Python peripheral **per link**, registered at both local windows (TX on one core, RX on the other); `CH_SET` -> RX `CH_ST` -> RX IRQ (if `INT_EN.CHCOMB`); `CH_CLR` down to 0 -> acknowledgment -> TX IRQ (CHCOMB). Validated by `mhu_pingpong` (100 round trips, 400 events). **Approximations**: ACCESS_READY = ACCESS_REQUEST (the receiver always grants, so `RECEIVER_BUSY` never happens); NR2R/R2NR modeled, but no fine masking (CH_MSK_*) tested; identification registers (IIDR/PID/CID) = 0; **links to the A32 and the SE: only one end simulated** (a sent message is never acknowledged, logged with `dst=none`); no latency. Messages are logged (`MHU_EVT`) and exposed by `Session.mhu_events()`. |
| Ethos-U55 (HP 256 MAC, HE 128 MAC) | **X** | No model; an NPU inference cannot run. The estimate goes through Vela (agent 08), not through Renode. |
| SE services (Secure Enclave), SERVICES_* | **X** | No SE: by default the SDK's service calls get no response. `hello` does not depend on them. Opt-in echo: "Secure Enclave" line above. |
| Display: CDC200 (`0x49031000`) + DSI (`0x49032000`) | **S** (regfile, no pixels) | Python regfile that stores the writes of the SDK driver (`cdc.c`, no wait loop); `CDC_HW_VER` = **invented** value (0x10000, unsourced), `CDC_LCNT` = 2; `DSI_PHY_STATUS` (0xB0) OR 0x95 for `DSI_DPHY_Init`. `Session.read_framebuffer()` copies the framebuffer of the first active layer. **Not emulated**: CDC scan/VSYNC/IRQ, layer blending, window, the ILI9806E panel and its DCS commands (accepted with no effect), memory bandwidth; shadow reload ignored (registers read live). Details: `docs/SPIKE_ECRAN.md`. |
| GPIO, I2C, SPI, OSPI controller, DMA, camera, Ethernet, USB, timers (UTIMER/LPTIMER), WDT, RTC | **X** | Not modeled (accesses logged, read returns 0). |
| Power consumption, real clocks, DVFS | **X** | — |

## Measurements (`Session`)
| Measurement | State | Detail |
|---|---|---|
| `cpu_stats.instructions` | **A** | Renode's `ExecutedInstructions`: instructions executed (not cycles); does not grow in WFI. MIPS = instructions / virtual time, assuming CPI = 1. |
| `cpu_stats.halted_or_wfi` | **A** | Heuristic: core `IsHalted`, or PC on/just after a `WFI`/`WFE` (Renode 1.17 does not expose the sleep state). |
| `stack_watermark` | **A** | Stack painted 0xDEADBEEF from `__StackLimit` to the initial SP (ELF symbols; absent from the spike firmwares -> `None`). Measures the highest depth reached, including exception stacks; a firmware that writes 0xDEADBEEF into its stack skews the measurement. |
| `faults` | **V** | HardFault via CFSR/HFSR (verified: `udf` -> CFSR 0x10000, HFSR 0x40000000), lockup / Renode abort via the log. A fault that was caught and then "repaired" by the firmware stays visible as long as CFSR is not cleared. |
| `virtual_time` | **A** | Renode virtual time since the un-halt (the machine runs idle while the MPU is being armed: that time is excluded). Advances in 100 µs quanta. |

## Robustness of the control layer (cycle 4)
- **Cause of the "monitor connection lost" errors** (reproduced: 4 parallel sessions, 7 sessions out of 12 failing):
  Renode rewrites the whole command history in `%APPDATA%\renode\history`, **shared between instances**; two concurrent
  Renode instances collide (IOException) and one dies. Fix: a dedicated `--config` per session
  (`history-path` in the working folder). With the fix: 12/12 then 6/6 sessions OK, 0 orphan processes; 3 simultaneous `test_sim.py` pytest runs: 3 × 21 passed.
- Ports: never the same one twice within a process; the monitor startup is retried (3 times) if the port is
  taken by another process, and the creation of each UART terminal is retried (5 times); Renode's prompt is
  awaited before any command. **Only the startup is replayed**: a command that fails afterwards is never replayed,
  and a missing `expect` always gives 1.
- Cleanup: `close()` stops Renode (`quit`, then kill); `atexit` kills any Renode launched by the process if `close()` did not happen.
- Proof: `e7twin/renode/spike/stress_sessions.py -n 3 -k 2`; `--shared-history` restores the original bug.

## Known performance
- The SDK `hello` boot takes ~8.2 real seconds (agent 04 measurements: ~2.8 s of Renode and platform startup, ~0.15 s of `load_elf`,
  ~0.2 s of `start`, ~5 s of `start` to the first UART byte, of which ~4.5 s of idle time with **frozen virtual time**). Measurement details,
  ruled-out causes and open lead: `docs/SPIKE_RENODE.md`, "Palier de boot" section. **Cause not identified.** Consequence: during this plateau `Session.virtual_time()` does not move (a sampler
  must tolerate `dt = 0`) and the burst of boot instructions arrives all at once; tests that wait for a load > 0 during
  boot are fragile (case of `tests/test_simsource.py::test_real_hello_hp`).

## Simulation tooling
- Renode **1.17.0** (IronPython 2.7 for the stubs; .NET 8 embedded). Updating Renode = revalidate (MPU, `LoadELF`).
- `t_virtual_s` of `UartLine`: last sampled virtual time (queried on demand), **not** the exact emission instant.
- Attribution of a UART line to a core: heuristic (LPUART → HE; otherwise HP if HP is started, otherwise the only started core). If HP and HE both write to UART4 (like the SDK), the output is interleaved as on the board, and attributed to HP.
- The stubbed blocks are generated from `board/ensemble_e7.yaml` (`e7twin/renode/stubs.py`): no duplicated constant.

## I2C1, CSI-2, CPI (agent 04, cycle 4)

| Block | Faithful | Workaround / approximation |
|---|---|---|
| I2C1 DesignWare (`0x49011000`, `e7_i2c.py`) | Offsets and bits from `soc.h`/`i2c.h`; `IC_ENABLE_STATUS` = `IC_ENABLE`; `INTR_STAT` = raw & mask; `CLR_*`; NACK for an unknown address (`TX_ABRT`, source 1) | Instant transfer (no SCL clock, no activation latency); TX FIFO always empty, so `TX_EMPTY` is always raised while `IC_ENABLE`=1; no slave mode, no DMA; timing registers (`SS/FS/HS_*CNT`, `SPKLEN`) read back as written; `COMP_PARAM_1/VERSION/TYPE` = 0 (real values unsourced) |
| ARX3A0 sensor (address `0x36`) | Address and chip ID `0x0353` @`0x3000` from the SDK driver | Byte store: exposure, streaming, soft reset have no effect; registers never written read back 0 |
| Live camera (Advanced options: PC screen or webcam) | Image sent to the simulator from the PC screen or webcam | No optics, no noise, no color response of the ARX3A0 sensor: the image is not that of a real capture |
| CSI-2 host (`0x49033000`) | Offsets of `CSI_Type` | regfile; `PHY_STOPSTATE` forced to `0x10003` (no D-PHY); no CSI IRQ, no error state |
| CPI (`0x49030000`, `e7_cpi.py`) | Registers `CAM_CTRL/INTR/INTR_ENA/VIDEO_FCFG/FRAME_ADDR` from `cpi.h` | Frame written instantly and in full; **bytes per pixel assumed = 1 (RAW8), unsourced**; the supplied image (gray) serves as the Bayer mosaic: colors are lost; acknowledgment of `CAM_INTR` by writing 1 is assumed; no HSYNC, no FIFO, no ISP port, no clocked continuous mode (a single frame per `START`) |

## Function neutralization (`--stub-fn`, agent 04, cycle 6)

| Item | Faithful | Workaround / approximation |
|---|---|---|
| `--stub-fn <fn>[,…]` (opt-in) | None: the function's 1st instruction becomes `bx lr` (LMA, before un-halt), warning displayed | The function is **not executed**; its outputs (registers, buffers) stay unwritten. Intended use: a function that Renode 1.17 cannot emulate (VCVT MVE FP16). Never apply it to an NPU/TFLM path |
| `white_balance` (mobilenetv2, `color_correction.c`) neutralized | — | **The image seen by the NPU is not the board's image**: white balance/color correction skipped, so the top-5 obtained in simulation does not predict the board's. With the gray `0x80` frame of the simulated CPI, it is in any case only an end-to-end demonstration |
| Duration of an NPU job | Cycles estimated by the worker (`PMCCNTR`) | The job runs instantly in virtual time: the firmware measures `npu 0 ms` and unrealistic fps |
| Camera: orientation | Observed on the board | On the real board (mobilenetv2, text in front of the camera, display rotated by 180°) the text reads correctly; an upright image injected as is appeared horizontally mirrored in simulation. `scripts/make_bayer_npy.py` therefore mirrors the scene before GRBG mosaicing (`--no-mirror` to disable); the CPI/I2C model flips nothing. The SDK's READ_MODE register (0x3040 = 0x41) enables neither mirror nor flip: hardware cause not elucidated. *(Shared file.)* |
| Recap: duration of NPU jobs | Not faithful | Jobs are synchronous: `t_end - t_start` ≈ 0. The `duree_virtuelle_fidele` field is `false`. `cycles_placeholder` is 2000 per operation (plus 1 per 8 bytes of DMA): it is **not a measurement**. Do not derive a board duration from it |
| Recap: findings | Heuristics | The thresholds (stack, memory, saturation, idle core) are choices made in `e7twin/recap.py`, not measurements. A finding is a lead to check, not a verdict |
| Recap: screen | Partial | At most 300 images (one per virtual second, at least 2 real seconds between two images). Between two images, the screen is not known |
| Recap: nature | Emulation | The recap replays measurements made in Renode. It is **not a measurement on the board** |
| Display: orientation | Observed on the board | The framebuffer is displayed rotated by 180° (dashboard, adjustable); the upright orientation was observed on the real board by the user, and the hardware mechanism (panel/DSI) is not modeled. `/api/display.png` returns the raw buffer. |
