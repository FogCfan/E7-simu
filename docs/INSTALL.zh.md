[Français](INSTALL.md) | [English](INSTALL.en.md) | 中文

# E7 Twin 安装指南

验证状态：**Windows 11 = 日常使用。macOS 和 Linux = 从未测试**（见 `docs/MACOS.md`）。
必须使用 Python **3.12 或更高版本**（不能是 3.9，也不能是 3.10）。

## 按用途所需的工具

| 用途 | 所需工具 |
|---|---|
| 使用模拟数据的仪表盘 | 仅需 Python 3.12+（`serve --fake`） |
| 编译示例 / `check` | + GCC Arm 14.3、CMSIS-Toolbox、Alif/CMSIS 包 |
| 仿真（Renode） | + Renode 1.17.0 |

## Windows 11

```powershell
py -3.14 -m pip install -e ".[dev]"          # ou py -3.12
powershell -ExecutionPolicy Bypass -File scripts\install_tools.ps1 -AcceptPackLicenses
py -3.14 examples\build_all.py
E7Twin.cmd                                   # double-clic possible
```

不带 `-AcceptPackLicenses` 时，脚本会解压各包的许可证然后停止：请先阅读许可证，再加上该选项重新运行。
`e7twin.exe` 不在 PATH 中：请使用 `py -3.14 -m e7twin.cli ...`。

## macOS（推荐 Apple Silicon）

```bash
brew install python@3.12                      # si python3.12 absent
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install -e ".[dev]"             # guillemets obligatoires sous zsh
bash scripts/install_tools.sh --accept-pack-licenses
python examples/build_all.py
chmod +x E7Twin.command && ./E7Twin.command
```

**Renode**（没有 Homebrew cask）：1.17.0 版本，仅提供 arm64 的 `.dmg`（没有 Intel 安装包）。
```bash
curl -L -o renode.dmg https://github.com/renode/renode/releases/download/v1.17.0/renode-1.17.0.osx-arm64-portable.dmg
hdiutil attach renode.dmg && ls /Volumes/*enode*     # copier le contenu où vous voulez
xattr -dr com.apple.quarantine <dossier_copié>
export E7TWIN_RENODE=<chemin du binaire renode>
```
Intel Mac：没有原生的 Renode 1.17.0；仍可编译和运行 `check`，但无法仿真。
未验证：`install_tools.sh` 中 macOS 的 URL/SHA，以及 `sim.py` 中对 `E7TWIN_RENODE` 的接入。

## Linux（x86_64）

```bash
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install -e ".[dev]"
bash scripts/install_tools.sh --accept-pack-licenses
python examples/build_all.py
python -m e7twin.cli serve
```
Renode：从 https://github.com/renode/renode/releases/tag/v1.17.0 下载 `renode-1.17.0.linux-portable.tar.gz`（或 `.deb`），若不在 PATH 中，再设置 `E7TWIN_RENODE=<可执行文件>`。Linux arm64：存在 `linux-arm64-portable` 压缩包，但脚本未处理。

## 故障排查

| 信息 | 原因 / 解决办法 |
|---|---|
| `zsh: no matches found: .[dev]` | 给 `".[dev]"` 加上引号 |
| 要求 Python 3.9 / 版本错误 | `python3` 指向旧版本（conda `(base)`？）：请使用 `python3.12 -m venv` |
| `externally-managed-environment` | 使用虚拟环境 venv（见上文） |
| Alif/CMSIS 包提示“工具缺失” | `install_tools` 在安装包之前就停止了：加上 `--accept-pack-licenses` 重新运行 |
| Renode 提示“工具缺失” | 安装 Renode 1.17.0 和/或设置 `E7TWIN_RENODE`；仅编译时不需要 |
| 工具不在 `tools/` 中 | `E7TWIN_TOOLS_DIR=<文件夹>` |

该工具绝不烧录开发板：`e7twin package` 只显示 SETOOLS 命令，需手动运行。
