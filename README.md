# EveryTime

一张可以贴在 Windows 桌面上的工作便签。任务可按步骤拆分，完成一步再填写实际用时。每天通过 Codex 回看成果、未完成工作和卡点。

**[下载 Windows x64 最新版](https://github.com/RRC777/EveryTime/releases/latest)**

1. 下载名为 EveryTime-v版本号-Windows-x64.zip 的附件，完整解压到自己的可写目录。保留文件夹内全部内容，双击 EveryTime.exe。
2. 添加任务，每行写一个步骤。点左侧圆圈记录实际分钟数。清单与统计可离线使用。
3. 需要智能协作时，在自己的电脑上安装并登录 Codex。打开「计划助手」确认登录状态，可选择是否附带清单。
4. 在「工作日报 → 设置定时日报」中复制指令，发送给自己的 Codex 桌面对话并确认已启用。默认北京时间早上 8 点汇总前一天的记录。

## 更新和数据

从 4.0.0 开始支持在线更新。便签「⋯ → 检查更新」可手动检查或关闭每日自动检查。只在用户确认后安装。更早的试用版需要手动下载一次。

工作记录保存在当前 Windows 用户的 %LOCALAPPDATA%\EveryTime\data 目录。升级前建议备份。不同 Codex 登录共用同一 Windows 用户下的本地清单。多人共用电脑时请使用独立的 Windows 用户。

检查更新会访问 GitHub。日常任务不会随更新请求发送。启用 Codex 助手或日报时，相应资料会发送至你的 Codex 账号。请勿在任务里填写密钥和登录信息。

发布清单和安装包由应用内置的公钥校验。Windows 可执行文件暂未使用 Authenticode 证书签名。请从此仓库的 Releases 页面获取首次安装包。

## 源码与许可

EveryTime 应用源码按 GNU GPL 第 3 版（GPL-3.0-only）发布，详见 [LICENSE](LICENSE)。第三方组件保留各自的许可。各版本对应的源码在 [Releases](https://github.com/RRC777/EveryTime/releases) 的 EveryTime-v版本号-source.zip 附件中。重建、测试和修改步骤见 [BUILD.md](BUILD.md)。
