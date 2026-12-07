param([string]$OutputDirectory = (Join-Path $PSScriptRoot 'bin'))
$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw 'The x64 .NET Framework compiler is required.' }
$target = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Path $target -Force | Out-Null
& $compiler /nologo /target:exe /platform:x64 /optimize+ /reference:System.Web.Extensions.dll /reference:System.Core.dll "/out:$target\FunctionalTrialHost.exe" (Join-Path $PSScriptRoot 'FunctionalTrialHost.cs')
if ($LASTEXITCODE -ne 0) { throw 'Functional trial host compilation failed.' }
Write-Output (Join-Path $target 'FunctionalTrialHost.exe')
