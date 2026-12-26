# EveryTime 源码构建

EveryTime 应用按 GNU General Public License 第 3 版（SPDX 标识 GPL-3.0-only）提供，许可全文见 [LICENSE](LICENSE)。本程序不提供担保。第三方组件使用各自的许可。

## 运行与测试

在 Windows x64 安装 Python 3.13 并打开 PowerShell，进入源码目录。命令只在本地创建虚拟环境。启动前两步需要联网安装依赖。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller==6.22.3
.\.venv\Scripts\python.exe -X utf8 -m unittest discover
.\.venv\Scripts\python.exe -X utf8 app.py
```

源码运行默认在当前项目的 data 目录创建本地数据库。打包版默认使用当前 Windows 用户的本地应用数据目录。测试版本请将 EVERYTIME_DB 环境变量指向单独的测试数据库。Codex 是可选的外部客户端，登录方法与日报设置见 [使用说明](EveryTime-Codex.md)。

## 自行构建 Windows 版

以下命令在干净的工作目录中生成可运行的便携版。原发布者的签名私钥不参与构建和运行。

```powershell
.\.venv\Scripts\python.exe -m PyInstaller EveryTime.spec
Copy-Item -LiteralPath .\dist\EveryTimeUpdate.exe -Destination .\dist\EveryTime\EveryTimeUpdate.exe
Copy-Item -LiteralPath .\EveryTime-Codex.md -Destination .\dist\EveryTime\使用说明.txt
Copy-Item -LiteralPath .\update-channel.json -Destination .\dist\EveryTime\update-channel.json
.\.venv\Scripts\python.exe -c "from pathlib import Path; from release_channel import VERSION; Path('dist/EveryTime/version.txt').write_text(VERSION, encoding='ascii')"
& .\dist\EveryTime\EveryTime.exe
```

若自行修改或分发，建议将 update-channel.json 的 base_url 设为空字符串以禁用原发布渠道，避免本地改动被官方更新覆盖。自建渠道需改用自己的发布地址、签名密钥及对应的验证公钥，并调整 release.py 的发布目标。请遵守许可，标明修改内容和日期，提供相应源码。不要将个人资料或私钥加入软件包。

## 依赖

版本见 [requirements.txt](requirements.txt)。Windows 包的第三方许可在 _internal/licenses 目录。相关源码与许可可从 [Python](https://www.python.org/downloads/source/)、[Qt for Python](https://code.qt.io/cgit/pyside/pyside-setup.git/)、[Qt](https://download.qt.io/archive/qt/)、[PySide6-Fluent-Widgets](https://pypi.org/project/PySide6-Fluent-Widgets/1.11.3/#files)、[FramelessWindow](https://pypi.org/project/PySideSix-Frameless-Window/0.8.2/)、[darkdetect](https://pypi.org/project/darkdetect/0.8.0/)、[pywin32](https://github.com/mhammond/pywin32)、[cryptography](https://pypi.org/project/cryptography/51.0.1/)、[cffi](https://pypi.org/project/cffi/2.1.1/) 和 [PyInstaller](https://github.com/pyinstaller/pyinstaller) 获取。
