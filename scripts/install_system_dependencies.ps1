param([Parameter(Mandatory=$true)][string]$BundleRoot, [switch]$InstallDriver, [switch]$InstallFramework)
$ErrorActionPreference = 'Stop'
try {
    . (Join-Path $PSScriptRoot 'bundle_common.ps1')
    $manifest = Test-BundleIntegrity $BundleRoot
    $restartRequired = $false
    if ($InstallFramework) {
        $installer = Join-Path $BundleRoot 'bundle\system\NDP48-x86-x64-AllOS-ENU.exe'
        $signature = Get-AuthenticodeSignature -LiteralPath $installer
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation,') { throw 'Invalid .NET installer signature.' }
        $process = Start-Process -FilePath $installer -ArgumentList '/q /norestart' -PassThru -Wait -WindowStyle Hidden
        if ($process.ExitCode -notin @(0, 3010, 1641)) { throw ".NET installer returned $($process.ExitCode)." }
        $restartRequired = $process.ExitCode -in @(3010, 1641)
    }
    if ($InstallDriver) {
        $catalog = Join-Path $BundleRoot 'bundle\drivers\CP210x\silabser.cat'
        $signature = Get-AuthenticodeSignature -LiteralPath $catalog
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Microsoft Windows Hardware Compatibility Publisher') { throw 'Invalid CP210x catalog signature.' }
        & (Join-Path $env:WINDIR 'System32\pnputil.exe') /add-driver (Join-Path $BundleRoot 'bundle\drivers\CP210x\silabser.inf') /install
        if ($LASTEXITCODE -notin @(0, 3010, 1641)) { throw "Driver installer returned $LASTEXITCODE." }
        $restartRequired = $restartRequired -or $LASTEXITCODE -in @(3010, 1641)
    }
    if ($restartRequired) { exit 3010 }
    exit 0
} catch {
    Write-Error $_
    exit 1
}
