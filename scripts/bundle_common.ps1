$ErrorActionPreference = 'Stop'

function Test-BundleIntegrity([string]$Root) {
    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
    $manifest = Get-Content -LiteralPath (Join-Path $Root 'bundle\manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.format_version -ne 1 -or $manifest.files.Count -lt 1) { throw 'Unsupported or empty bundle manifest.' }
    $seen = @{}
    foreach ($file in $manifest.files) {
        if ([IO.Path]::IsPathRooted($file.path) -or $file.path -match '(^|[/\\])\.\.([/\\]|$)' -or $file.path -match ':') {
            throw 'Invalid bundle file path.'
        }
        $path = [IO.Path]::GetFullPath((Join-Path $Root $file.path))
        if (-not $path.StartsWith($rootPath, [StringComparison]::OrdinalIgnoreCase) -or $seen.ContainsKey($path)) { throw 'Invalid or duplicate bundle file path.' }
        $seen[$path] = $true
        $item = Get-Item -LiteralPath $path -Force
        for ($entryPath = $path; $entryPath.Length -ge $rootPath.Length; $entryPath = Split-Path $entryPath -Parent) {
            $entry = Get-Item -LiteralPath $entryPath -Force
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Linked bundle path: $($file.path)" }
        }
        if ($item.PSIsContainer -or $item.Length -ne $file.bytes -or (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $file.sha256) {
            throw "Bundle integrity check failed: $($file.path)"
        }
    }
    return $manifest
}

function Test-FrameworkReady {
    $framework = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' -ErrorAction SilentlyContinue
    return ($framework -and $framework.Release -ge 528040 -and (Test-Path -LiteralPath (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe')))
}

function Test-CP210xReady([version]$MinimumVersion) {
    $store = Join-Path $env:WINDIR 'System32\DriverStore\FileRepository'
    foreach ($directory in (Get-ChildItem -LiteralPath $store -Directory -Filter 'silabser.inf_amd64_*' -ErrorAction SilentlyContinue)) {
        $inf = Join-Path $directory.FullName 'silabser.inf'
        $catalog = Join-Path $directory.FullName 'silabser.cat'
        if (-not (Test-Path -LiteralPath $inf) -or -not (Test-Path -LiteralPath $catalog)) { continue }
        $text = Get-Content -LiteralPath $inf -Raw
        $match = [regex]::Match($text, '(?im)^DriverVer\s*=\s*[^,]+,\s*([0-9.]+)')
        if ($match.Success -and [version]$match.Groups[1].Value -ge $MinimumVersion -and $text -match 'VID_10C4&PID_EA60') {
            $signature = Get-AuthenticodeSignature -LiteralPath $catalog
            if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Subject -match 'Microsoft Windows Hardware Compatibility Publisher') { return $true }
        }
    }
    return $false
}
