# 编译 `alif_aidge_sdk` SDK 并在 E7 Twin 中仿真

本指南带你从零开始，直到在仿真器的串口（UART）控制台中看到 ImageNet top-5 结果。示例：`mobilenetv2`。

**已验证**的内容（Windows 11，PowerShell/Git Bash，2026 年 12 月）：编译（§3）、在 E7 Twin 中链接 `.axf`、自动预设，以及加速仿真直至出现 top-5（§4 至 §6）。**未验证**的内容：从零安装 venv 和 AIDGE 包（§2 bis）、导出新模型（§9）、macOS/Linux，以及真实开发板上的一切。

`<dossier_sdk>` = 你克隆 SDK 的文件夹。示例：`C:\Dev\AIDGE\alif_aidge_sdk`。

## 1. 前提条件

| 工具 | 所见版本 | 作用 |
|---|---|---|
| Git | 较新版本 | 克隆及子模块（约 500 MB） |
| Python | 3.12（SDK 的 README 要求 3.11 或 3.12） | SDK 的 venv、导出工具 |
| CMake | 至少 3.21（所见 3.28.3，安装在 venv 中） | 配置 |
| Ninja | 安装在 venv 中 | 构建生成器 |
| Arm GNU Toolchain `arm-none-eabi` | README 提到 13.x；此处使用 **15.3.1** | 编译器；`arm-none-eabi-gcc` 必须在 `PATH` 中 |
| E7 Twin | 本仓库，使用 `py -3.14` | 仿真 |
| Renode | 1.17（见 E7 Twin 的 README） | 仿真器内核 |

Alif 的 SETOOLS（专有软件）仅用于烧录开发板（§8）。仿真不需要它。

## 2. 获取 SDK

```powershell
git clone --recurse-submodules https://gitlab.eclipse.org/olivierpds/alif_aidge_sdk.git <dossier_sdk>
cd <dossier_sdk>
```

如果克隆时没有加 `--recurse-submodules`：

```powershell
git submodule update --init
```

SDK 自带已生成的模型，位于 `examples/mobilenetv2/generated/`（`model_data.cc`、`model_io.hpp`）：**重新编译** `mobilenetv2` 时无需重做模型导出。

### 2 bis. Python 环境（本指南未重新验证）

所见的构建使用 `.venv` 虚拟环境中的 CMake 和 Ninja。以下命令来自 SDK 的 README（`aidge-*` 0.10.x 版本）：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install "aidge-core>=0.10.1,<0.11" "aidge-backend-cpu>=0.10.1,<0.11" "aidge-onnx>=0.10.1,<0.11" "aidge-quantization>=0.10.1,<0.11" onnx onnxruntime pillow numpy cmake ninja
pip install -e .
```

`cmake` 和 `ninja` 不在 README 的这个列表中：现有的 `.venv` 已包含它们（来自 PyPI）。你还需要 `aidge_tosa` 和 `aidge_export_arm_ethos`（见 §9）。如果只想编译，`cmake`、`ninja` 和 ARM 编译器就足够了。

## 3. 编译 `mobilenetv2`

已验证：在全新文件夹中，完整的配置 + 编译耗时 **66 秒**（8 个并行任务）。

```powershell
cd <dossier_sdk>
$env:PATH = "<dossier_sdk>\.venv\Scripts;$env:PATH"      # venv 中的 cmake 和 ninja
arm-none-eabi-gcc --version                                # 必须有输出

cmake -S . -B build-hp -G Ninja -DALIF_SUBSYSTEM=HP -DALIF_CAMERA_MODULE=ARX3A0 -DTARGET_BOARD=AppKit-e7 -DALIF_EXAMPLE=mobilenetv2
cmake --build build-hp -j8
```

- `ALIF_SUBSYSTEM=HP`：M55-HP 内核，配 Ethos-U55-256。M55-HE 则用 `HE`。
- `ALIF_CAMERA_MODULE=ARX3A0`：AppKit 的传感器。SDK 的 README 在示例中给出 `MT9M114`，那是另一种模块。
- `TARGET_BOARD=AppKit-e7`：AE722F80F55D5。如果模型是为另一个子系统导出的，构建会拒绝。
- 其他选项：`LCD_ROTATE_180`、`LCD_MIRROR`、`CAMERA_FLIP_VERTICAL`、`ACTIVATION_BUF_SZ`。

产物：

- **`.axf`**（交给仿真器）：`build-hp\examples\mobilenetv2\mobilenetv2.axf`（约 9.6 MB）。
- **`.mram.bin`**（用于烧录）：`build-hp\mobilenetv2.mram.bin`。

所见大小：text 3.3 MB、data 9 KB、bss 4.2 MB。“LOAD segment with RWX permissions”警告属正常现象。

**陷阱：构建文件夹的路径中不能有空格。** SDK 在链接时传入未加引号的 `-Map=<文件夹>/mobilenetv2.map`。若使用 `-B "C:\Dev\E7 Twin\build\x"`，链接会失败（`cannot find Twin/build/...mobilenetv2.map`）。所见的变通方法：使用无空格的目录联接（`New-Item -ItemType Junction -Path C:\Dev\e7tj -Target "C:\Dev\E7 Twin"`，然后 `-B C:/Dev/e7tj/build/x`）。最简单的做法：把 `build-hp` 留在 SDK 内，或使用不含空格的路径。

不要为了仿真而修改 SDK 的文件。仿真器只读取 `.axf`。

## 4. 交给仿真器

启动 E7 Twin：双击 `E7Twin.cmd`，或

```powershell
py -3.14 -m e7twin.cli serve
```

然后打开 http://127.0.0.1:8000（使用其他端口：`--port 8765`）。

**导入标签页**：

- **拖放** `.axf`：文件会被复制到 E7 Twin 中。重新编译后需要再次拖入。
- **“链接我项目中的文件”（推荐）**：粘贴 `<dossier_sdk>\build-hp\examples\mobilenetv2\mobilenetv2.axf`（或 `build-hp` 文件夹，此时使用最新的 `.axf`）。不复制任何内容。重新编译即可：然后点击**“立即仿真”**。

命令行等价方式，已验证（服务器在 8765 端口）：

```powershell
curl.exe -X POST http://localhost:8765/api/links -H "content-type: application/json" -d '{\"path\":\"<dossier_sdk>\\build-hp\\examples\\mobilenetv2\\mobilenetv2.axf\",\"name\":\"mobilenetv2\"}'
```

### 自动预设

如果 ELF 中包含符号 `white_balance` 和 `uart_send`（本固件即如此），E7 Twin 会自动给出下面的设置。已验证：`GET /api/programs/<nom>/preset` 返回 `source: "auto"`。

```json
{"se_mock": true, "uart_tx_bypass": "uart_send", "console_uart": "uart2",
 "stub_fn": "white_balance", "camera_image": "photo"}
```

（仅当 `build/uploads/camera/photo.npy` 存在时才有 `camera_image: "photo"`。）

### `e7twin.json`（通过 git 共享设置）

放在固件仓库的根目录（或 `.axf` 旁边）：E7 Twin 会先在 ELF 所在文件夹查找，再逐级向上到包含 `.git` 的文件夹。按钮“将这些设置保存到项目 (e7twin.json)”会替你写入该文件。

```json
{
  "core": "m55_hp",
  "options": {
    "se_mock": true,
    "uart_tx_bypass": "uart_send",
    "console_uart": "uart2",
    "stub_fn": "white_balance",
    "camera_image": "e7twin_camera/photo.npy"
  }
}
```

`camera_image` 相对于 json 文件。另见 [`GUIDE_PROGRAMME.zh.md`](GUIDE_PROGRAMME.zh.md)。

## 5. 每个变通选项的作用

需要它们，是因为 SoC 的某些部分没有被 Renode 仿真。**每一个都会使仿真偏离开发板。** 详情：[`FIDELITE.md`](FIDELITE.md)（仅法语）。

| 选项 | 原因 | 保真度差距 |
|---|---|---|
| `uart_tx_bypass=uart_send` | 固件通过 **DMA**（UART2）发送控制台输出。DMA-330 没有建模：没有此设置，文本永远不会输出。`uart_send` 函数被替换为直接写入。 | 不模拟真实的串口速率和 DMA。文本相同，时序不同。 |
| `console_uart=uart2` | 本固件写入 UART2，而仪表盘默认是 UART4。 | 内容上没有差距：只是显示哪个串口。 |
| `se_mock` | 固件向 **Secure Enclave** 请求服务（时钟、电源）。它没有被仿真：得不到应答，固件会无限等待。该模拟把请求原样作为应答返回。 | 这些服务什么也不做。时钟和电源配置不会生效。 |
| `stub_fn=white_balance` | 白平衡使用 MVE 的 `VCVT`（FP16）指令，**Renode 1.17 不支持**。该函数被改为 `bx lr`。 | **NPU 看到的图像与开发板上的不同**（跳过了白平衡）。仿真得到的 top-5 不能预测开发板的 top-5。 |

没有 `stub_fn=white_balance` 时，仿真会停在约 2 秒虚拟时间（测试中所见：等待 240 秒，0 个 NPU 任务）。

## 6. 摄像头

仿真的 CPI 提供一张**固定图像**：一个 `.npy`（二维 GRBG Bayer 帧，uint8，ARX3A0 为 560×560），或由界面转换的 `.png` / `.jpg` 图像。在界面中：高级选项（变通方案）→ 摄像头来源：

- **固定图像**：导入 `.png` / `.jpg`（或 `.npy`）。
- **电脑屏幕** / **电脑摄像头**：实时图像，持续发送给仿真器。

通过 API（`camera_image` 已验证）：在 `POST /api/sim/load` 的 `camera_image` 中填入 `build/uploads/camera/` 下某个文件的名称（不含 `.npy`）。RAW8 格式（每像素 1 字节）是未找到出处的假设。

## 7. 读取结果

已验证：固件在 **UART2** 上循环打印 top-5（启动后约 10 秒虚拟时间，实时模式下需数分钟真实时间）：

```
   60%  web site
    9%  refrigerator
    7%  menu
    3%  cash machine
    1%  packet
frame 928: 45.2 fps, capture wait 6 ms, preprocess 1 ms, npu 0 ms, draw 12 ms
```

- **UART 控制台**：仿真标签页。API：`GET /api/uart`。
- **加速**：“加速”按钮（`POST /api/sim/speed {"accelerated": true}`）。它只加快等待（`WFI`），不加快计算。文本中的 “fps” 和 “npu 0 ms” 是**虚拟时间**：对开发板没有意义。
- **显示屏标签页**：固件在 LCD 上绘制的图像。
- **回顾**：暂停后点击“生成回顾”。其中包含负载、内存、串口（UART）和 NPU 任务（一个任务 = 一次推理；NPU 耗时不可靠，见 `GUIDE_PROGRAMME.zh.md` §7）。

全部停止：点击重置按钮（或 `POST /api/sim/reset`），然后在服务器窗口按 `Ctrl+C`。确认没有残留的 `renode.exe`：`Get-Process renode`。

## 8. 上板之前先检查，然后自己烧录

```powershell
py -3.14 -m e7twin.cli check <dossier_sdk>\build-hp\examples\mobilenetv2\mobilenetv2.axf --core m55_hp
```

此固件所见结果：`arch` PASS，`boot` PASS，但 **`placement` FAIL**（段位于 `0x80008000`，超出 ATOC 槽 `hp_app_mram` `[0x80200000, 0x80400000)`）以及 **`usage` FAIL**（MRAM 溢出）。这两个失败都源自 SDK 的内存布局，不妨碍仿真。该固件应使用 SDK 自带的工具烧录，而不是 `e7twin package`：其内存放置与检查器预期的不同。我没有验证两者中哪一个在开发板上是对的。

烧录真实开发板（绝不自动执行，由你自己运行命令）：

```bash
tools/flash_mram.sh --cpu HP build-hp/mobilenetv2.mram.bin
```

这是 SDK 的脚本（bash，已用 `tools-config` 配置 SETOOLS，SE UART 波特率 55000，见 SDK 的 README）。对于内存放置能通过检查器的固件，`py -3.14 -m e7twin.cli package <axf>` 只会**显示** SETOOLS 命令，不会执行。

## 9. 使用你自己的模型

流程：ONNX → int8 TOSA → Vela → 固件。SDK 命令（本指南未重新运行）：

```bash
cd examples/mobilenetv2
python -m model.fetch_model
python -m model.prepare_onnx
python -m model.export --target hp --calib-dir <images> --verify
alif-aidge-export --onnx model.onnx --calib-dir calib_npy/ --out export_hp --target hp --verify
alif-aidge-gen-model --export-dir export_hp --out generated
cd ../.. && cmake --build build-hp -j8
```

你还需要 `aidge_tosa` 和 `aidge_export_arm_ethos`（不在 PyPI 上；克隆并 `pip install`：见 SDK README 第 2 步）。

**未发布的本地修改**：对于含 sigmoid 的模型（wildlife 检测器），E7 Twin 在 `aidge_export_arm_ethos/export.py` 中添加了参数 `ethos_be: bool = False`，并将其传给 `aidge_tosa.export`。它不在公开仓库中：没有它，这些模型无法导出。详情：[`SPIKE_NPU.md`](SPIKE_NPU.md)（“Cycle 19”）。完整的导出示例：`scripts/export_wildlife.py`（AIDGE 的 venv，输出在 `build/wildlife/` 下）。

无需开发板即可估算 NPU 耗时：`py -3.14 -m e7twin.cli npu <model.tflite>`（Vela 估算，不是实测）。

## 10. 常见问题

- **启动卡住 10 到 20 秒**：启动时的正常现象，该停顿的原因尚未查明（`SPIKE_RENODE.md`）。请等待。
- **停在约 2 秒虚拟时间，没有 top-5 行**：缺少 `stub_fn=white_balance`。使用预设重新加载。
- **控制台没有任何文本**：检查 `uart_tx_bypass=uart_send` 和 `console_uart=uart2`。
- **加载链接失败，提示 “.bin sans adresse de chargement”**（“.bin 没有加载地址”）：加载 `.axf`（或通过界面），不要加载 `.link.json` 或 `.mram.bin`。
- **链接“找不到”**：路径已更改，或尚未编译。
- **链接错误 `cannot find ...mobilenetv2.map`**：构建路径中有空格（§3）。
- **`check` 为 FAIL**：见 §8，它不阻碍仿真。
- **找不到 `e7twin`**：使用 `py -3.14 -m e7twin.cli ...`。
- **粗暴停止后 `renode.exe` 仍在运行**：`Stop-Process -Name renode`。
