# Gene-9660 PCR MCP

[中文使用说明](README.zh-CN.md) · [English instructions](README.en.md) · [AI installation guide](README_AI.md)

Public source preview of the local stdio MCP for Gene-9660 96-well PCR instruments. The repository contains MCP source, configuration, Windows bridge source, installation helpers and offline tests.

Download the named **public source ZIP** and its SHA-256 file from [Releases](https://github.com/Joe-dongxu/gene9660-mcp-public/releases/tag/v0.4.0-public.1). Vendor software and the complete private offline bundle are not distributed here. Each recipient must separately obtain the matching vendor software and prepare Windows x64, Python 3.11+ x64, full .NET Framework 4.x and a CP210x driver.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -VendorRoot 'C:\PCR\Vendor\Gene-9660' -Port COM7 -SerialNumber YOUR_INSTRUMENT_SERIAL
```

Use actual recipient values. An AI with local file/terminal access can follow `README_AI.md` to assist setup. Installation creates device/client settings and leaves hardware control disabled. [Public release scope](docs/PUBLIC_RELEASE.md) describes exclusions and validation limits.

This is a public source snapshot. The owner has not selected an open-source license for it; vendor software is governed by its own terms.
