param([string]$Port, [string]$SerialNumber)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PIP_NO_INDEX = '1'
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'bundle_common.ps1')
$systemArchitecture = Get-ItemPropertyValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment' -Name PROCESSOR_ARCHITECTURE
if (-not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess -or $systemArchitecture -ne 'AMD64') { throw 'Use Windows x64 and 64-bit PowerShell.' }
if (([bool]$Port) -ne ([bool]$SerialNumber)) { throw 'Supply both -Port and -SerialNumber, or omit both for interactive setup.' }
if ($Port -and $Port -notmatch '^COM[1-9][0-9]*$') { throw 'Port must be a Windows COM port, for example COM7.' }
if ($SerialNumber -and $SerialNumber -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$') { throw 'Supply the PCR instrument serial number from its label.' }
Write-Output 'Verifying complete bundle...'
$manifest = Test-BundleIntegrity $root
Write-Output 'Bundle verified. Checking Windows components...'
$needsFramework = -not (Test-FrameworkReady)
$needsDriver = -not (Test-CP210xReady ([version]$manifest.components.cp210x.version))
if ($needsFramework -or $needsDriver) {
    Write-Output 'Windows administrator confirmation is needed to install the bundled system components.'
    $helper = Join-Path $PSScriptRoot 'install_system_dependencies.ps1'
    $arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$helper`" -BundleRoot `"$root`""
    if ($needsFramework) { $arguments += ' -InstallFramework' }
    if ($needsDriver) { $arguments += ' -InstallDriver' }
    $process = Start-Process -FilePath (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') -ArgumentList $arguments -Verb RunAs -PassThru -Wait -WindowStyle Hidden
    if ($process.ExitCode -eq 3010) { throw 'Restart Windows, reconnect the cable, and run Install.ps1 again. No instrument command was sent.' }
    if ($process.ExitCode -ne 0) { throw "System dependency installation failed ($($process.ExitCode))." }
    if (-not (Test-FrameworkReady) -or -not (Test-CP210xReady ([version]$manifest.components.cp210x.version))) { throw 'System components are not ready. Restart Windows and recheck the driver installation.' }
}
$pythonRoot = Join-Path $root '.python'
$python = Join-Path $pythonRoot 'python\python.exe'
Write-Output 'Preparing bundled Python...'
if (-not (Test-Path -LiteralPath $python)) {
    if (Test-Path -LiteralPath $pythonRoot) { throw 'Incomplete .python directory. Move it aside and rerun installation.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $root 'bundle\python\runtime.zip'), $pythonRoot)
}
& $python -c 'import sys; assert sys.version_info[:3] == (3,11,18) and sys.maxsize > 2**32'
if ($LASTEXITCODE -ne 0) { throw 'Bundled Python runtime check failed.' }
$environmentPython = Join-Path $root '.venv\Scripts\python.exe'
Write-Output 'Preparing local Python environment...'
if (Test-Path -LiteralPath $environmentPython) {
    & $environmentPython -c 'import pathlib,sys; assert pathlib.Path(sys.base_prefix).resolve() == pathlib.Path(sys.argv[1]).parent.resolve()' $python
    if ($LASTEXITCODE -ne 0) { throw 'This environment was installed in another directory. Move .venv aside and rerun Install.ps1.' }
} else {
    & $python -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the local Python environment.' }
}
$wheels = Join-Path $root 'bundle\wheels'
& $environmentPython -m pip install --no-index --find-links $wheels --no-deps -r (Join-Path $root 'requirements.lock.txt') -r (Join-Path $root 'requirements.reports.lock.txt') -r (Join-Path $root 'bundle\build-requirements.lock.txt')
if ($LASTEXITCODE -ne 0) { throw 'Offline dependency installation failed.' }
& $environmentPython -m pip install --no-index --find-links $wheels --no-deps --no-build-isolation -e $root
if ($LASTEXITCODE -ne 0) { throw 'Offline MCP package installation failed.' }
& $environmentPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Installed Python dependencies are inconsistent.' }
& (Join-Path $root 'integrations\dotnet_bridge\build.ps1')
& (Join-Path $root 'integrations\dotnet_bridge\build_trial.ps1')
if (-not $Port) {
    & $environmentPython (Join-Path $root 'scripts\doctor.py') --require-sdk --list-ports
    if ($LASTEXITCODE -ne 0) { throw 'COM metadata enumeration failed.' }
    $Port = Read-Host 'COM port shown for the CP210x bridge (example COM7)'
    $SerialNumber = Read-Host 'PCR instrument serial number from its label'
}
& $environmentPython (Join-Path $root 'scripts\configure_device.py') --vendor-root (Join-Path $root 'bundle\vendor\Gene-9660') --port $Port --serial-number $SerialNumber
if ($LASTEXITCODE -ne 0) { throw 'Device configuration failed.' }
& $environmentPython (Join-Path $root 'scripts\doctor.py') --require-sdk --deployment --list-ports
if ($LASTEXITCODE -ne 0) { throw 'Offline deployment check failed.' }
Write-Output 'Installation complete. Merge runtime\client-config into your AI client. Hardware control remains disabled; no COM port was opened.'
