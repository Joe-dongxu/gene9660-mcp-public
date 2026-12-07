param(
    [string]$PythonExe,
    [string]$VendorRoot,
    [string]$Port,
    [string]$SerialNumber,
    [switch]$WithReports
)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$projectDirectory = $PSScriptRoot
if (Test-Path -LiteralPath (Join-Path $projectDirectory 'bundle\manifest.json')) {
    if ($PythonExe -or $VendorRoot) { throw 'The complete bundle provides Python and vendor components. Supply only -Port and -SerialNumber.' }
    & (Join-Path $projectDirectory 'scripts\install_offline.ps1') -Port $Port -SerialNumber $SerialNumber
    return
}
$suppliedDeviceFields = @($VendorRoot, $Port, $SerialNumber | Where-Object { $_ })
if ($suppliedDeviceFields.Count -ne 0 -and $suppliedDeviceFields.Count -ne 3) {
    throw 'Provide VendorRoot, Port and SerialNumber together.'
}
$pythonArguments = @()
if (-not $PythonExe) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $PythonExe = 'py'
        $pythonArguments = @('-3.11')
    } else {
        $PythonExe = 'python'
    }
}
& $PythonExe @pythonArguments -c 'import sys; assert sys.version_info >= (3,11) and sys.maxsize > 2**32'
if ($LASTEXITCODE -ne 0) { throw 'Install 64-bit Python 3.11, or supply its path with -PythonExe.' }
$pythonEnvironment = Join-Path $projectDirectory '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonEnvironment)) {
    & $PythonExe @pythonArguments -m venv (Join-Path $projectDirectory '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python environment creation failed.' }
}
& $pythonEnvironment -c 'import sys; assert sys.version_info >= (3,11) and sys.maxsize > 2**32'
if ($LASTEXITCODE -ne 0) { throw 'The existing .venv must use 64-bit Python 3.11 or later.' }
& $pythonEnvironment -m ensurepip --upgrade
if ($LASTEXITCODE -ne 0) { throw 'Could not initialize pip in the project environment.' }
& $pythonEnvironment -m pip install --no-deps -r (Join-Path $projectDirectory 'requirements.lock.txt')
if ($LASTEXITCODE -ne 0) { throw 'MCP dependency installation failed.' }
& $pythonEnvironment -m pip install --no-deps -e $projectDirectory
if ($LASTEXITCODE -ne 0) { throw 'MCP package installation failed.' }
if ($WithReports) {
    & $pythonEnvironment -m pip install --no-deps -r (Join-Path $projectDirectory 'requirements.reports.lock.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Report dependency installation failed.' }
}
& $pythonEnvironment -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Installed dependencies are inconsistent.' }
& (Join-Path $projectDirectory 'integrations\dotnet_bridge\build.ps1')
& (Join-Path $projectDirectory 'integrations\dotnet_bridge\build_trial.ps1')
$configureArguments = @((Join-Path $projectDirectory 'scripts\configure_device.py'))
if ($suppliedDeviceFields.Count -eq 3) {
    $configureArguments += @('--vendor-root', $VendorRoot, '--port', $Port, '--serial-number', $SerialNumber)
}
& $pythonEnvironment @configureArguments
if ($LASTEXITCODE -ne 0) { throw 'Device configuration failed.' }
& $pythonEnvironment (Join-Path $projectDirectory 'scripts\doctor.py') --require-sdk
if ($LASTEXITCODE -ne 0) { throw 'Offline MCP installation check failed.' }
Write-Output 'Installation complete. Import the generated runtime\client-config settings into your MCP client.'
