[Français](README.md) | [English](README.en.md) | 中文

# E7 Twin

**Alif Ensemble E7 AI/ML AppKit** 开发板（AK-E7-AIML，SoC AE722F80F55D5）的数字孪生：仿真器 + 监控工具，让团队无需独占唯一的一块开发板即可开发。

## 工具的功能

| 命令 | 作用 |
|---|---|
| `e7twin build` | 针对真实目标编译（CMSIS-Toolbox + Alif Ensemble 包、GCC、Cortex-M55 编译选项） |
| `e7twin check` | 兼容性关卡：ELF 架构、各核内存布局、占用率、最坏情况栈、ATOC 一致性 → pass/warn/fail 报告 |
| `e7twin run` | 在仿真的 E7 上运行真实的 `.elf` 二进制（Renode：M55-HP + M55-HE、Alif 内存、UART、MHU） |
| `e7twin serve` | 本地网页仪表盘（http://localhost:8000）：各核负载、各区域 RAM、UART 控制台、MHU 时间线、NPU |
| `e7twin package` | 生成可供 SETOOLS 使用的 `.bin` + ATOC JSON（烧录仍需手动） |
| `e7twin npu` | 对两个 Ethos-U55 进行 Vela 估算（周期数、SRAM、不在 NPU 上运行的算子） |
| `e7twin doctor` | 检查已安装的工具（工具链、CMSIS-Toolbox、Alif 包、Renode） |

## 安装（开发机）

```
py -3.14 -m pip install -e ".[dev]"
py -3.14 -m pytest
e7twin --help
```

在 Windows 上，`python` 指向 MSYS2 的 Python（`C:\msys64\ucrt64\bin`），它**没有 pip**：
一律使用 `py -3.14` 启动器（`py -3.14 -m pip …`、`py -3.14 -m pytest`）。
`pip` 会把 `e7twin.exe` 安装到官方 Python 的 `Scripts` 文件夹
（`%LOCALAPPDATA%\Python\pythoncore-3.14-64\Scripts`），该文件夹默认不在 PATH 中：
可将其加入 PATH 后直接输入 `e7twin`，或运行 `py -3.14 -m e7twin.cli <命令>`。

## 完整流程

```
e7twin doctor                                   # 1. 找到工具了吗？（gcc、cbuild、包、Renode）
e7twin build <projet.csolution.yml> --core m55_hp   # 2. 针对真实目标编译
e7twin check build/<projet>/hello_hp.elf --core m55_hp   # 3. 关卡：PASS/WARN/FAIL（FAIL 时退出码为 1）
e7twin run --hp hp.elf --he he.elf --headless --expect "PONG 100"   # 4. 在 Renode 中运行真实 ELF
e7twin serve --hp hp.elf --he he.elf            # 5. 仪表盘 http://127.0.0.1:8000（--fake：不使用 Renode）
e7twin package hp.elf --core m55_hp [--with he.elf]   # 6. .bin + ATOC JSON + 显示 SETOOLS 命令
e7twin npu model.tflite                         # （附加）Vela 估算 U55-256 / U55-128
```

- 退出码可用于 CI：0 表示成功，1 表示业务失败（check 为 FAIL、缺少预期文本），
  2 表示环境错误或功能尚未提供。
- `check --su-dir <文件夹>` 提供 `.su` 文件（`-fstack-usage`）供栈规则使用；没有它们时，该规则为
  `SKIP`（并会明确说明）。
- `package` **绝不**烧录：它只显示 SETOOLS 命令（`app-gen-toc`、`app-write-mram`），
  由人在连接开发板的 PC 上手动运行。若 `check` 返回 FAIL，打包将被拒绝（并删除已生成的文件）。
- 不带 `--fake` 的 `serve` 启动时不加载任何镜像；通过页面（或 API `/api/sim/load`）加载 ELF 并驱动 Renode 仿真（`SimSource`）。`--fake` 用于不使用 Renode 的演示。

## 图形界面（无需终端）

面向不使用终端的同事：

1. 一次性安装：`py -3.14 -m pip install -e ".[dev]"`，然后通过 `scripts/install_tools.ps1` 安装工具（见 [`docs/BUILD.md`](docs/BUILD.md)（法语））。
2. 双击根目录下的 `E7Twin.cmd`：它会运行 `py -3.14 -m e7twin.cli serve`，并在端口开始监听后打开 http://127.0.0.1:8000。
3. 页面有四个标签页：
   - **示例**：`build/examples` 中的 ELF，包括 `load_loop_hp` 和 `load_loop_he`，它们会驱动各核的负载仪表（见 [`examples/README.md`](examples/README.md)（法语））；
   - **导入**：上传 ELF，或上传在服务器端为 HP 或 HE 编译的 `main.c`；
   - **检查**：运行 `e7twin check`，并给出 HTML 报告的链接；
   - **仿真**：加载到 Renode、启动、暂停、复位、实时指标。
4. 页面中提供 FR/EN 语言切换。
5. 实时摄像头（高级选项）：静态图像（`.npy`、`.jpg`、`.png`）、PC 屏幕或 PC 摄像头，无需真实摄像头即可测试。
6. 速度：`mobilenetv2` 每个真实秒大约仿真 0.1 秒。“加速”只会跳过等待（`WFI`）。状态以 2 Hz 轮询。
7. NPU 缓存：解码后的排列和权重缓存在 `%TEMP%\e7twin_npu_cache` 中。`E7TWIN_NPU_CACHE=off` 可将其禁用。
8. 仿真自己的固件（在自己的仓库中编译，`e7twin.json`）：见 [`docs/GUIDE_PROGRAMME.zh.md`](docs/GUIDE_PROGRAMME.zh.md)。
9. 编译 `alif_aidge_sdk` SDK 并进行仿真（`mobilenetv2` 示例）：见 [`docs/GUIDE_AIDGE.zh.md`](docs/GUIDE_AIDGE.zh.md)。

一切都在 Renode 仿真中运行：没有任何内容在真实开发板上得到验证。

## 通过界面运行 mobilenetv2 固件（AIDGE SDK）

这是仿真演示，使用了一些变通手段（见本节末尾的警告）。

1. 将 `C:\Dev\AIDGE\alif_aidge_sdk\build-hp\examples\mobilenetv2\mobilenetv2.axf` 复制为 `build/uploads/mobilenetv2.elf`。该程序随后会出现在“我的程序”中。
2. 运行 `E7Twin.cmd`，然后打开**仿真**标签页。
3. 在“高级选项”中：勾选 **Secure Enclave 回显**、**UART TX 直通** 和 **屏蔽 white_balance**；控制台填写 `uart2`。
4. 选择摄像头图像 `photo`（`build/uploads/camera/photo.npy`），可从列表中选，也可通过导入（`.npy`）。
5. 将 mobilenetv2 加载到 m55_hp，然后启动。

摄像头图像：`scripts/make_bayer_npy.py` 在 GRBG 拼接马赛克之前做水平镜像（`--no-mirror` 可禁用）；勾选“旋转 180°”（屏幕标签页，默认勾选）后，方向与开发板一致（用户已用 mobilenetv2 验证）。在此更改之前生成的 `.npy` 会显示为镜像：请重新生成。该脚本属于 agent 08。

预期现象：
- “启动中…”约 20 秒，然后负载接近 100%（约 400 MIPS）；
- 控制台出现 `Camera configured`，一到两分钟后给出 top-5。

注意：这些选项都是变通手段。NPU 时间在仿真时间中为 0，且没有任何内容在开发板上验证。见 [`docs/FIDELITE.zh.md`](docs/FIDELITE.zh.md)。

模块间的约定：[`docs/INTERFACES.md`](docs/INTERFACES.md)（法语） · 路线图：[`docs/ROADMAP.md`](docs/ROADMAP.md)（法语）。

## 仿真回顾（recap）

1. 在界面中启动仿真，然后将其**暂停**。
2. 点击“生成回顾”。通知会给出文件夹路径。
3. 打开“回顾”标签页：仿真会被回放，而不会重新运行。
4. 播放/暂停，速度从 ×0.5 到 ×10，可用时间条跳转到指定时刻。
5. 可查看曲线、栈、UART、事件、屏幕和 NPU 任务。
6. 汇总将发现分为：“阻塞”“可改进”“未使用”。请同时阅读“仿真限制”提示框。

文件夹 `recaps/<programme>_<AAAAMMJJ-HHMMSS>/`（仓库根目录）包含 `recap.json`、`summary.json`、日志
`samples.jsonl`、`uart.jsonl`、`events.jsonl`、`npu.jsonl`（如果运行过任务）以及 `frames/`。`recaps/` 文件夹已被 git 忽略。
详情：[`docs/INTERFACES.md`](docs/INTERFACES.md)（法语），“Récap”一节。

## macOS（尚未在 Mac 上验证）

移植工作进行中，尚未有任何 Mac 用于测试。以下内容来自 [`docs/MACOS.md`](docs/MACOS.md)（法语）的审查。

- 安装：用 `python3 -m pip install -e ".[dev]"` 代替 `py -3.14`。
- 启动器：根目录下的 `E7Twin.command`，对应 `E7Twin.cmd`。首次需在终端中执行：`chmod +x E7Twin.command`。
- 它会运行 `python3 -m e7twin.cli serve`，并在端口开始监听后打开 http://127.0.0.1:8000。
- 工具安装脚本（`scripts/install_tools.sh`）尚不存在，即将提供。macOS 上的 Renode 仍待验证（见审查文档中的 `E7TWIN_RENODE`）。
- 详情、未解决问题以及在 Mac 上仍需测试的内容：[`docs/MACOS.md`](docs/MACOS.md)（法语）。

## 建模的开发板

- 2× Cortex-A32 @ 800 MHz（有表示，v1 中不执行）
- Cortex-M55 **HP** @ 400 MHz — ITCM 256 KB，DTCM 1 MB
- Cortex-M55 **HE** @ 160 MHz — ITCM 256 KB，DTCM 256 KB
- 2× Ethos-U55（256 和 128 MAC/周期）— 通过 Vela 估算
- SRAM0 4 MB、SRAM1 2.5 MB、MRAM 5.5 MB、OSPI XIP

详情和来源：[`docs/E7_FAITS.md`](docs/E7_FAITS.md)（法语）。

## 局限（务必阅读）

仿真器无法取代开发板。E7 Twin 保证二进制文件**针对正确的目标编译**、**能放进内存**、**能启动**，并且其**逻辑在仿真中能正常工作**。时序并非周期精确，部分外设（摄像头、MIPI、显示屏、真实时钟）没有建模：最终验证需在开发板上进行。

## 前置条件

- Python 3.12+
- Arm GNU Toolchain 14.x（`arm-none-eabi-gcc`）
- CMSIS-Toolbox 2.12 + 包 `AlifSemiconductor::Ensemble@2.2.1`
- Renode 1.17.0（Windows 便携版；内置 .NET 8.0.10，无需安装）
- SETOOLS（Alif 账号）仅在负责烧录开发板的 PC 上需要

## 项目组织

完整计划：[`docs/PLAN.md`](docs/PLAN.md)（法语）。工作按 agent（每个领域一个）划分，说明见 [`docs/agents/`](docs/agents/)（法语）。
