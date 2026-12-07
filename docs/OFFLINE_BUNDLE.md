# About optional offline bundles / 关于完整离线包

当前公开 Release 是 MCP 源码包，不包含原厂软件或系统依赖二进制。请从项目根目录的 `README.zh-CN.md`、`README.en.md` 和 `README_AI.md` 按源码方式安装。完整原厂离线包不在公开仓库分发。

An independently assembled offline bundle requires lawfully obtained inputs and appropriate redistribution rights. `Install.ps1` supports an optional `bundle/manifest.json` when such a bundle is provided separately; its existence must not be assumed for the public source download. Maintainer-only build details are in `BUNDLE_BUILD.md`.

仅当使用者另外收到合法提供的完整离线包时，安装器才会自动使用其中的 Python、驱动、.NET、wheel 和原厂组件。公开源码用户应遵循语言 README 的 `-VendorRoot` 安装流程。硬件控制仍默认关闭，安装不启动仪器。
