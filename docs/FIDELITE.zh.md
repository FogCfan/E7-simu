[Français](FIDELITE.md) | [English](FIDELITE.en.md) | 中文

# Renode 仿真的保真度（agent 04）

与真实开发板（AK-E7-AIML，AE722F80F55D5）相比，所有**被桩化（stub）、近似或缺失**的内容。
图例：**V** 已在仿真中验证 · **S** 桩（stub） · **A** 近似 · **X** 缺失。
规则：“仿真中 OK”的结果只能证明标记为 **V** 的部分。

## 内核与执行
| 项目 | 状态 | 说明 |
|---|---|---|
| Cortex-A32 ×2 | **X** | Renode 中没有模型；v1 中处于惰性状态。ATOC 中的 A32 镜像会被忽略（`parse_atoc`）。 |
| M55-HP / M55-HE | **V** | tlib 的 `cortex-m55`。MVE/FPU 指令已抽样测试（SPIKE_RENODE § 3）。 |
| 时间 / 性能 | **A** | 不是周期精确仿真。`PerformanceInMips` = 以 MHz 表示的频率（CPI = 1）。没有流水线、缓存、MRAM/XIP 等待周期，也没有总线争用。虚拟时间以 100 µs 为量子推进；忙循环会使虚拟时间比真实时间走得更快。负载/MIPS 的测量值只是估计。 |
| I/D 缓存 | **X** | “not supported”（Renode）；缓存维护操作没有任何效果。不会出现任何缓存/DMA 一致性问题。 |
| MPU | **A** | 由加载器启用：根据板级模型生成的**完整**映射（`sim.mpu_spans`：该核可见的存储器、扩大到 256 MiB 的外设窗口、PPB `0xE0000000`），处处 RWX，限制为 8 个区域（tlib 的 MPU 报告 `MPU_TYPE` = 0x800，而不是 16）；超出时合并最接近的区间。原因：tlib 在没有 MPU 区域时禁止在 ≥ 0x80000000 处执行，而 SDK 的 `platform_init` 会把 `MPU_CTRL` 重写为 `ENABLE\|HFNMIENA`（PRIVDEFENA 为 0）：没有完整的表，第一次访问 DTCM 就会触发 MemManage。SDK 的 `MPU_Setup()` 仍被**短路**（第一条指令 → `bx lr`）：它的表（属性、XN、各区域设置）没有被加载；SDK 的 MPU 在开发板上会触发的访问错误，**在这里不会被看到**。让 SDK 加载自己的表（只屏蔽 `ARM_MPU_Disable`）尚未尝试：这是一条未探索的思路。 |
| SDK 延时（`sys_busy_loop_us`） | **A** | 默认被短路（`Session(skip_busy_loops=True)`）：立即返回 0，因此驱动的延时（CDC、DSI、面板、I2C...）在虚拟时间中不再持续。原因：它会轮询 32 kHz 计数器（Python 桩），`display_hp` 的启动会耗费 11 个真实秒。`skip_busy_loops=False` 可恢复之前的行为。见 `SPIKE_ECRAN.md` §6。 |
| TrustZone / IDAU | **X** | 在 tlib 的 M55 模型中被禁用（符合实际：M55 没有 TrustZone）。 |
| M55 实现定义寄存器（0xE001E000…） | **X** | 读写会被记录日志，没有任何效果（ITCM/DTCM 控制、MSCR…）。 |
| 复位 | **A** | `Session.reset()` = `machine Reset` + 重新加载镜像。没有看门狗 / SE 复位。 |

## 存储器
| 项目 | 状态 | 说明 |
|---|---|---|
| HP/HE 本地 TCM（0x0、0x20000000） | **V** | 地址相同，内容属于各自的核，全局别名（SRAM2-5）。 |
| SRAM0/1/6-9、MRAM、OSPI XIP | **A** | 简单的 RAM 存储器。MRAM 可写（真实的 MRAM 是只读的，由 SETOOLS 编程）；OSPI XIP = RAM，没有 flash，也没有延迟。没有保护、ECC 或数据保持。 |
| ATOC 加载 | **A** | 各段按加载地址加载；不验证签名，也不检查 SETOOLS 写入的真实 ATOC 表；`.bin` 加载到 `mramAddress`/`loadAddress`。 |
| 未映射访问 | **A**（启发式检测） | Renode **不会**触发 BusFault：它只记录 “non existing peripheral”，读取返回 0，写入丢失。`Session` 会增量读取这份日志：`unmapped_events()` 返回所有访问（`unmapped` 时间线）；`faults()` 仅当访问位于**存在寄存器但未建模的空间之外**时，才把它作为 `unmapped` 错误上报：ARM 系统区（≥ 0xE0000000）、Armv8-M 内存映射中的 “Peripheral” 区域（0x40000000-0x5FFFFFFF）、包含模型中某个外设的 16 MiB 块（例如 0x1A…）。已验证：`stack_overflow` 的栈溢出（第一次访问 DTCM 以下，0x1FFFFEFC）给出 `FAULT`，`e7twin run` 以 1 退出。**局限**：(1) 对开发板上真实存在、位于这些空间之外且未建模的外设的访问，会被错误地归为错误（尚未见到此类情况：`hello` 只访问 PPB 和 0x1A…）；(2) 位于外设空间内部的未映射访问永远不会被当作错误（而开发板上可能会触发 BusFault）；(3) 没有精确的 CFSR/BFAR/PC：错误是事后通过日志发现的，固件会继续运行直到被停止；(4) 在内存之外执行仍然是 Renode 的 `abort`（机器停止）。 |

## 外设
| 项目 | 状态 | 说明 |
|---|---|---|
| NVIC、SysTick、DWT | **V**（Renode） | 每个核一套。SysTick 使用内核频率。DWT：Renode 的周期计数器（= 指令数），不是真实周期。 |
| UART0-7、LPUART | **A** | Renode 的 NS16550（0x00-0x3F，步长 4）+ DW 桩（0x40-0xFF）。没有波特率、FIFO、DMA，也没有**接收**（RFNE 始终为 0）。TX 是瞬时的。SDK 控制台（UART4）以轮询方式工作；LPUART 仅被 spike 固件使用。**基于 DMA 的 UART 驱动**（`RTE_UARTx_DMA_ENABLE`，即 UART2 上的 `mobilenetv2.axf`）：DMA-330（DMA0，`0x49080000`/`0x490A0000`，EVTRTR0 `0x49035000`）未建模，传输完成事件永远不会到来，`uart_send` 会一直停在 `__WFE`。可选的变通方案 `Session(uart_tx_bypass="uart_send", console_uart="uart2")` / `e7twin run --uart-tx-bypass uart_send --console-uart uart2`：该函数（在复制到 ITCM 之前的 MRAM 镜像中）被替换为一个把每个字节写入 THR 的循环。固件不再测量发送时间或 UART 错误。 |
| HWSEM0 | **A** | `hwsem` 桩（e7_stub.py）：REQ = 锁空闲时获取锁，读 REQ = 持有者，REL（读）= 计数器，REL（写）= 释放，RST = 清零。核之间没有仲裁（先到者成为持有者）；行为是从 `hwsem.h`/`platform_drivers.c` 推断的，而不是来自 HRM。 |
| GPIO4/6/7、LPGPIO、DMA0_SEC | **A** | 寄存器堆（最后一次写入的值）：SDK 的方向配置可以通过；没有引脚，没有 DMA 通道。GPIO8/9/12/13/14（由 `board_gpios_config` 写入）**未**建模（未映射访问会被记录日志，需由 agent 01 添加）。 |
| Secure Enclave | **A** | 可选 `Session(se_mock=True)` / `--se-mock`：MHU 链路 `<核>_secpu_n`（TX）和 `secpu_<核>_n`（RX）被合并成一条回显链路：请求原样作为响应返回（应答 + RX 中断），缓冲区不会被修改。因此 `SERVICES_*`（电源配置、时钟）会“成功”结束，但什么都没做；数据包的错误字段保持固件留下的值。不加该选项：没有响应，`set_power_profiles` 失败（超时），`platform_init` 返回错误。 |
| S32K 计数器（32 768 Hz）、REFCLK（100 MHz） | **S** | `CNTCV` = 虚拟时间 × 频率，无论 `CNTCR.EN` 是否置位；`CNTSR` 反映 `CNTCR.EN`。没有比较中断（CNTBASE0/1）。 |
| CLKCTL_SYS、CGU、PINMUX、AON、VBAT、ANA、LPGPIO_CTRL、M55HE_CFG、CLKCTL_PER_* | **S** | “寄存器文件”：读取 = 最后一次写入的值。**没有**任何行为（PLL 锁定、时钟就绪、引脚复用）。每个偏移的第一次访问会被记录（WARNING）。`hello` 不需要任何 ready/locked 位；`stubs.READY` 表已准备好接收这类位。等待硬件自行置位的状态位的代码会一直循环。 |
| M55HP_CFG（本地窗口 0x400F0000） | **X** | 未建模（不在全局 `sysctrl` 中）。 |
| MHU（24 个窗口，20 条链路） | **S**（HP<->HE 功能可用） | 依据 Alif 包 2.2.1 驱动实现的 Arm MHUv2：`drivers/include/mhu_driver.h` L67-147（`MHU_sender/receiver_frame_register_t`，通道步长 0x20，帧位于 0xF80）、`drivers/source/mhu_sender.c` L100-300（ACCESS_REQUEST/READY、INT_ST/CLR/EN、CH_SET、CH_INT_*）和 `mhu_receiver.c` L60-120（CH_INT_ST0、CH_ST、CH_CLR）。**每条链路**对应一个 Python 外设，在两个本地窗口中注册（一个核为 TX，另一个核为 RX）；`CH_SET` -> RX 的 `CH_ST` -> RX 中断（若 `INT_EN.CHCOMB`）；`CH_CLR` 清到 0 -> 应答 -> TX 中断（CHCOMB）。已通过 `mhu_pingpong` 验证（100 次往返，400 个事件）。**近似**：ACCESS_READY = ACCESS_REQUEST（接收方总是授权，因此 `RECEIVER_BUSY` 永远不会出现）；NR2R/R2NR 已建模，但未测试精细的屏蔽（CH_MSK_*）；识别寄存器（IIDR/PID/CID）= 0；**通往 A32 和 SE 的链路：只仿真了一端**（发送的消息永远得不到应答，日志中记为 `dst=none`）；没有延迟。消息会被记录（`MHU_EVT`），并通过 `Session.mhu_events()` 提供。 |
| Ethos-U55（HP 256 MAC，HE 128 MAC） | **X** | 没有模型；NPU 推理无法运行。估算通过 Vela（agent 08）完成，而不是通过 Renode。 |
| SE 服务（Secure Enclave）、SERVICES_* | **X** | 没有 SE：默认情况下 SDK 的服务调用得不到响应。`hello` 不依赖它们。可选的回显：见上面的 “Secure Enclave” 一行。 |
| 显示：CDC200（`0x49031000`）+ DSI（`0x49032000`） | **S**（寄存器堆，无像素） | Python 寄存器堆，记录 SDK 驱动的写入（`cdc.c`，没有等待循环）；`CDC_HW_VER` = **编造**的值（0x10000，无来源），`CDC_LCNT` = 2；`DSI_PHY_STATUS`（0xB0）按位或 0x95，以通过 `DSI_DPHY_Init`。`Session.read_framebuffer()` 复制第一个活动图层的帧缓冲。**未仿真**：CDC 扫描/VSYNC/中断、图层混合、窗口、ILI9806E 面板及其 DCS 命令（被接受但没有效果）、内存带宽；shadow reload 被忽略（寄存器直接读取）。详情：`docs/SPIKE_ECRAN.md`。 |
| GPIO、I2C、SPI、OSPI 控制器、DMA、摄像头、以太网、USB、定时器（UTIMER/LPTIMER）、WDT、RTC | **X** | 未建模（访问会被记录，读取返回 0）。 |
| 功耗、真实时钟、DVFS | **X** | — |

## 测量（`Session`）
| 测量项 | 状态 | 说明 |
|---|---|---|
| `cpu_stats.instructions` | **A** | Renode 的 `ExecutedInstructions`：已执行的指令数（不是周期数）；在 WFI 期间不增长。MIPS = 指令数 / 虚拟时间，假设 CPI = 1。 |
| `cpu_stats.halted_or_wfi` | **A** | 启发式：内核 `IsHalted`，或 PC 位于 `WFI`/`WFE` 上或紧随其后（Renode 1.17 不提供睡眠状态）。 |
| `stack_watermark` | **A** | 栈从 `__StackLimit` 到初始 SP 被涂成 0xDEADBEEF（来自 ELF 符号；spike 固件中没有这些符号 -> `None`）。测量的是达到过的最大深度，包括异常栈；如果固件把 0xDEADBEEF 写进自己的栈，测量就会失真。 |
| `faults` | **V** | 通过 CFSR/HFSR 检测 HardFault（已验证：`udf` -> CFSR 0x10000，HFSR 0x40000000），通过日志检测 lockup / Renode abort。被捕获后又被固件“修复”的错误，只要 CFSR 没有被清除，就仍然可见。 |
| `virtual_time` | **A** | 自解除 halt 起算的 Renode 虚拟时间（在启用 MPU 期间机器空转：这段时间被排除在外）。以 100 µs 的量子推进。 |

## 控制层的健壮性（周期 4）
- **“monitor 连接丢失”的原因**（已复现：4 个并行会话，12 个会话中有 7 个失败）：
  Renode 会把全部命令历史重写到 `%APPDATA%\renode\history`，该文件在**各实例之间共享**；两个并发的
  Renode 会发生冲突（IOException），其中一个会死掉。修复：每个会话使用独立的 `--config`
  （`history-path` 位于工作目录中）。修复后：12/12 然后 6/6 个会话正常，0 个孤儿进程；3 个同时运行的 `test_sim.py` pytest：3 × 21 passed。
- 端口：同一进程内绝不重复使用同一个端口；如果端口被其他进程占用，会重试 monitor 的启动（3 次）；
  每个 UART 终端的创建也会重试（5 次）；在执行任何命令之前都会等待 Renode 的提示符。**只有启动会被重放**：
  之后失败的命令绝不会被重放，缺少 `expect` 时始终返回 1。
- 清理：`close()` 会停止 Renode（先 `quit`，再 kill）；如果没有调用 `close()`，`atexit` 会杀掉该进程启动的所有 Renode。
- 证明：`e7twin/renode/spike/stress_sessions.py -n 3 -k 2`；`--shared-history` 会重现最初的问题。

## 已知性能
- SDK `hello` 的启动约需 8.2 个真实秒（agent 04 的测量：Renode 和平台启动约 2.8 s，`load_elf` 约 0.15 s，
  `start` 约 0.2 s，从 `start` 到第一个 UART 字节约 5 s，其中约 4.5 s 空闲且**虚拟时间冻结**）。测量详情、
  已排除的原因和尚未解决的思路：`docs/SPIKE_RENODE.md`，“Palier de boot” 一节。**原因尚未找到。**后果：在这个平台期内 `Session.virtual_time()` 不会前进（采样器
  必须容忍 `dt = 0`），而启动阶段的大量指令会一次性到来；在启动期间等待负载 > 0 的测试很脆弱
  （例如 `tests/test_simsource.py::test_real_hello_hp`）。

## 仿真工具链
- Renode **1.17.0**（桩使用 IronPython 2.7；内置 .NET 8）。升级 Renode = 需要重新验证（MPU、`LoadELF`）。
- `UartLine` 的 `t_virtual_s`：最后一次采样的虚拟时间（按需查询），**不是**精确的发送时刻。
- 将 UART 行归属到某个核：启发式（LPUART → HE；否则，若 HP 已启动则归 HP，否则归唯一已启动的核）。如果 HP 和 HE 都写 UART4（如同 SDK），输出会像在开发板上一样交错，并归属到 HP。
- 被桩化的模块由 `board/ensemble_e7.yaml` 生成（`e7twin/renode/stubs.py`）：没有重复的常量。

## I2C1、CSI-2、CPI（agent 04，周期 4）

| 模块 | 保真之处 | 变通 / 近似 |
|---|---|---|
| I2C1 DesignWare（`0x49011000`，`e7_i2c.py`） | 偏移和位来自 `soc.h`/`i2c.h`；`IC_ENABLE_STATUS` = `IC_ENABLE`；`INTR_STAT` = raw & 掩码；`CLR_*`；未知地址返回 NACK（`TX_ABRT`，源 1） | 瞬时传输（没有 SCL 时钟，也没有激活延迟）；TX FIFO 始终为空，因此只要 `IC_ENABLE`=1，`TX_EMPTY` 就始终置位；没有从机模式，没有 DMA；时序寄存器（`SS/FS/HS_*CNT`、`SPKLEN`）按写入值读回；`COMP_PARAM_1/VERSION/TYPE` = 0（真实值无来源） |
| ARX3A0 传感器（地址 `0x36`） | 地址和芯片 ID `0x0353` @`0x3000` 来自 SDK 驱动 | 字节存储：曝光、流式输出、软复位没有任何效果；未写过的寄存器读回 0 |
| 实时摄像头（高级选项：PC 屏幕或摄像头） | 图像来自 PC 屏幕或摄像头，发送给仿真器 | 没有光学特性，没有噪声，也没有 ARX3A0 传感器的色彩响应：图像不是真实拍摄的画面 |
| CSI-2 主机（`0x49033000`） | `CSI_Type` 的偏移 | 寄存器堆；`PHY_STOPSTATE` 强制为 `0x10003`（没有 D-PHY）；没有 CSI 中断，没有错误状态 |
| CPI（`0x49030000`，`e7_cpi.py`） | `cpi.h` 中的寄存器 `CAM_CTRL/INTR/INTR_ENA/VIDEO_FCFG/FRAME_ADDR` | 帧被瞬时、完整地写入；**每像素字节数假设为 1（RAW8），无来源**；所提供的图像（灰度）用作 Bayer 马赛克：颜色丢失；假设通过写 1 来应答 `CAM_INTR`；没有 HSYNC、没有 FIFO、没有 ISP 端口、没有按时钟节拍的连续模式（每次 `START` 只有一帧） |

## 函数屏蔽（`--stub-fn`，agent 04，周期 6）

| 项目 | 保真之处 | 变通 / 近似 |
|---|---|---|
| `--stub-fn <fn>[,…]`（可选） | 无：函数的第一条指令变成 `bx lr`（LMA，在解除 halt 之前），并显示警告 | 该函数**不会被执行**；它的输出（寄存器、缓冲区）保持未写入。预期用途：Renode 1.17 无法仿真的函数（VCVT MVE FP16）。切勿用于 NPU/TFLM 路径 |
| 被屏蔽的 `white_balance`（mobilenetv2，`color_correction.c`） | — | **NPU 看到的图像不是开发板上的图像**：白平衡/色彩校正被跳过，因此仿真得到的 top-5 无法预测开发板上的结果。配合仿真 CPI 提供的灰色 `0x80` 帧，它本来也只是端到端的演示 |
| NPU 任务的持续时间 | 周期数由 worker 估算（`PMCCNTR`） | 任务在虚拟时间中瞬时执行：固件测得 `npu 0 ms` 和不切实际的 fps |
| 摄像头：方向 | 在开发板上观察到 | 在真实开发板上（mobilenetv2，文字放在摄像头前，显示旋转了 180°），文字读起来是正的；而在仿真中，直接注入的正立图像会显示为水平镜像。因此 `scripts/make_bayer_npy.py` 在 GRBG 马赛克之前先对场景做镜像（`--no-mirror` 可禁用）；CPI/I2C 模型本身不做任何翻转。SDK 的 READ_MODE 寄存器（0x3040 = 0x41）既不启用镜像也不启用翻转：硬件原因尚未查明。*（共享文件。）* |
| 回顾：NPU 任务时长 | 不保真 | 任务是同步的：`t_end - t_start` ≈ 0。字段 `duree_virtuelle_fidele` 为 `false`。`cycles_placeholder` 为每个操作 2000（外加每 8 字节 DMA 加 1）：这**不是测量值**。不要据此推断开发板上的时长 |
| 回顾：发现 | 启发式 | 阈值（栈、内存、饱和、空闲核）是 `e7twin/recap.py` 中的选择，不是测量值。一条发现只是需要核实的线索，不是结论 |
| 回顾：屏幕 | 部分 | 最多 300 张图像（每个虚拟秒一张，且两张之间至少相隔 2 个真实秒）。两张图像之间，屏幕内容是未知的 |
| 回顾：性质 | 仿真 | 回顾回放的是在 Renode 中得到的测量值。它**不是在开发板上的测量** |
| 显示：方向 | 在开发板上观察到 | 帧缓冲以旋转 180° 的方式显示（仪表盘中，可调）；正立的方向是用户在真实开发板上观察到的，其硬件机理（面板/DSI）没有建模。`/api/display.png` 返回原始缓冲。 |
