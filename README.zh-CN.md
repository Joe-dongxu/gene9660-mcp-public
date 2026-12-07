# Gene-9660 96 孔 PCR MCP：公开源码预览

[English](README.en.md) · [AI 安装指南](README_AI.md)

这是运行在接收者电脑上的本地 stdio MCP。AI 客户端通过 MCP 和接收者本机合法取得的匹配原厂组件，与接在该电脑上的同型号 Gene-9660 仪器通信。

## 下载与准备

从 [公开 Release](https://github.com/Joe-dongxu/gene9660-mcp-public/releases/tag/v0.4.0-public.1) 下载 `gene9660-mcp-v0.4.0-public-source.zip` 和同名 `.sha256`。公开包包含 MCP 源码、配置、安装脚本及测试；不含原厂软件、驱动二进制或完整离线依赖包。[公开范围](docs/PUBLIC_RELEASE.md)。

```powershell
Get-FileHash .\gene9660-mcp-v0.4.0-public-source.zip -Algorithm SHA256
```

核对校验值，把整个 ZIP 解压到本机可写目录，例如 `C:\PCR\gene9660`。接收者需要准备：

- Windows 10/11 x64、64 位 Python 3.11+（建议 3.11），以及完整 .NET Framework 4.x 的 x64 C# 编译器。
- 自行合法取得的匹配原厂软件根目录，包含 `bin` 和 `config`。九个核心 EXE/DLL 必须与支持构建的 SHA-256 一致；同型号的其他软件构建也可能不匹配。
- Silicon Labs CP210x Windows 驱动，以及支持本地 stdio MCP 的 AI 客户端。
- 接收方实际 COM 口和 PCR 仪器标签上的序列号。

Python 与绘图依赖由安装脚本通过包索引下载；源码安装需要联网。原厂软件不由此仓库提供下载，也不自动从私有完整包获取。

## 接线与驱动

按设备要求断电，将仪器原先连接原配屏幕的通信线，通过原机线材和连接件改接电脑，再按设备要求开机。关闭占用串口的原厂控制软件。

已确认的串口桥为 CP2102，硬件 ID 是 `VID_10C4 / PID_EA60`。驱动缺失时，Windows 可能识别 USB 设备但没有 COM 口，并显示错误代码 28。从 [Silicon Labs 官方页面](https://www.silabs.com/software-and-tools/usb-to-uart-bridge-vcp-drivers)取得 CP210x Universal Windows Driver，按驱动说明通过设备管理器安装；需要管理员确认时由使用者完成。

成功后应看到状态正常的 `Silicon Labs CP210x USB to UART Bridge (COMx)`。COM 号取自该条目，仪器序列号取自 PCR 仪器标签，不能用 USB 桥序列号代替。更换 USB 插口后重新核对端口。

## 安装与 AI 客户端配置

让具备本机文件和终端权限的 AI 阅读 `README_AI.md`，或在项目目录用 Windows PowerShell 执行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -VendorRoot 'C:\PCR\Vendor\Gene-9660' -Port COM7 -SerialNumber YOUR_INSTRUMENT_SERIAL
```

把路径和两个设备值替换为实际值。`VendorRoot` 指向匹配原厂软件根目录。指定 Python 时增加 `-PythonExe 'C:\Python311\python.exe'`；需要离线结果绘图功能时增加 `-WithReports`。

脚本创建 `.venv`、安装依赖、编译桥接程序、在 `runtime/vendor_trials` 建立原厂组件隔离副本和指纹清单，并只在副本中设置原厂本地串口模式 `is_single_mode=true`。本机配置保存到被 Git 忽略的 `configs/local.json`；原厂 EXE/DLL 不会被打补丁，原厂 GUI/在线登录逻辑不会被移除。

把生成的 `runtime/client-config/codex.toml` 或 `runtime/client-config/mcpServers.json` 中的 `gene9660` 项合并进 AI 客户端现有 MCP 配置，保留其他服务，再重新连接。

```powershell
.\.venv\Scripts\python.exe scripts\doctor.py --require-sdk --deployment --list-ports
```

Doctor 只核对本机文件与 Windows 端口元数据，不打开串口。AI 可调用 `get_project_info` 和 `get_status` 检查服务。安装后 `hardware_enabled=false`、`xml_launch_enabled=false`。

## 操作与验证范围

实机控制限定 Gene-9660、Pt96、96 孔、6 通道、仪器版本代码 5。实际连接后仍会核对仪器返回的序列号。接收者需要完成自己仪器的实机验收。

`configs/programs` 中两个固定空载程序均为 95℃ 60 秒，再进行 40 次“95℃ 10 秒、55℃ 10 秒”，热盖 105℃、原厂模型体积字段 20μL；一个关闭采集，一个仅在 55℃采集 FAM 原始通道 0。这不代表样本扩增、Ct/HRM、其他通道或计量校准已验证。实际荧光分析必须使用接收方仪器自己的校准资料。

使用者明确授权实机预检，并核对接线、型号、COM 和序列号后，才将 `configs/local.json` 中的 `hardware_enabled` 改为 `true`，再运行下列会连接仪器的命令：

```powershell
.\.venv\Scripts\python.exe scripts\run_functional_trial.py --phase preflight --confirm
```

温控使用 `prepare_thermal_run`、`start_thermal_run`、`get_thermal_run_status` 和 `request_thermal_run_stop`。启动另需 `confirm=true` 和幂等键。安装不会自动预检或启动仪器。改变设备配置后应重新准备运行；移动项目目录后需重新生成绝对客户端路径。

离线回归：`python -m unittest discover -s tests -q`，报告绘图测试需要 `requirements.reports.lock.txt`。真实样本和原厂文件相关测试在缺少输入时会跳过，不能据此宣称实机通过。

公开源码与开源授权不同：拥有者尚未为此 MCP 快照指定开源许可证；第三方软件仍遵循各自许可。
