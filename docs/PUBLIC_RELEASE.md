# Public source release scope / 公开源码范围

This repository starts from a new, parentless source snapshot. It does not contain the earlier private repository's Git objects, pull requests, issues or release assets.

公开内容为 Gene-9660 MCP 的 Python/C# 源码、安装与配置脚本、固定程序模板、中文/英文/AI 指南、配置清单和离线测试。版本基线为 MCP 0.4.0；公开发布标签使用 `v0.4.0-public.1`。

公开 ZIP 不包含原厂 EXE/DLL、原厂安装目录、串口驱动二进制、Python 运行时、离线 wheel、.NET 安装器、账号配置、真实仪器校准、历史实验数据或逆向报告。公开下载是源码包，原厂完整离线包不在本仓库分发。

用户需要自行合法取得指纹匹配的原厂软件，准备 Windows x64、Python 3.11+ x64、完整 .NET Framework 4.x 和 CP210x 驱动。安装命令及依赖下载方式见语言 README。仪器 COM 号和序列号由接收方设备确定。

Publishing this source does not grant a license to vendor software. Third-party components remain subject to their respective terms. The repository owner has not selected an open-source license for this MCP snapshot; no MIT/Apache license is implied.

Validation is limited to offline tests and the documented fixed empty-block profiles. A public source release is not recipient hardware acceptance, assay validation or calibration certification. Setup leaves hardware disabled; connecting or starting an instrument requires separate explicit authorization.
