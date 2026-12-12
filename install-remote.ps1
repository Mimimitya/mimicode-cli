$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"

# MimiCode CLI — Lightweight REMOTE Installer for Windows VPS / VDS
# Installs ONLY the remote host agent (NO local AI models, NO heavy runtime).

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor 3072
} catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
}

$ZipUrl = "https://github.com/Mimimitya/mimicode-cli/archive/refs/heads/main.zip"
$PyInstallerUrl = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
$GetPipUrl = "https://bootstrap.pypa.io/get-pip.py"

function Download-Safe([string]$url, [string]$dest) {
    try {
        Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing -TimeoutSec 180
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -gt 0)) { return $true }
    } catch {}
    try {
        $wc = New-Object System.Net.WebClient
        $wc.DownloadFile($url, $dest)
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -gt 0)) { return $true }
    } catch {}
    return $false
}

function Find-ValidPython {
    $candidates = @()
    foreach ($name in @("python", "python3", "py")) {
        $c = Get-Command $name -ErrorAction SilentlyContinue
        if ($c -and $c.Source -and ($c.Source -notlike "*WindowsApps*")) { $candidates += $c.Source }
    }
    foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe")) {
        if (Test-Path $p) { $candidates += $p }
    }
    foreach ($exe in ($candidates | Select-Object -Unique)) {
        try {
            $ver = & $exe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($ver -match "^(\d+)\.(\d+)$" -and (([int]$Matches[1] -gt 3) -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -ge 10))) { return $exe }
        } catch {}
    }
    return $null
}

Write-Host ""
Write-Host "=== MimiCode CLI — REMOTE Edition (VPS / VDS, no models downloaded) ==="
Write-Host ""

Write-Host "[1/2] Checking Python environment..."
$pyExe = Find-ValidPython
if (-not $pyExe) {
    Write-Host "      Installing user-local Python 3.12 (no admin required)..."
    $pySetup = Join-Path $env:TEMP "mimi_python_setup.exe"
    if (-not (Download-Safe $PyInstallerUrl $pySetup)) { Write-Error "Failed to download Python."; exit 1 }
    $pyTarget = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"
    Start-Process -FilePath $pySetup -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 TargetDir=`"$pyTarget`"" -Wait -PassThru | Out-Null
    Remove-Item $pySetup -Force -ErrorAction SilentlyContinue
    $env:Path = "$pyTarget;$pyTarget\Scripts;$env:Path"
    $pyExe = "$pyTarget\python.exe"
}

Write-Host "[2/2] Installing MimiCode Remote Agent (lightweight, zero AI weights)..."
$venvDir = Join-Path $env:LOCALAPPDATA "MimiCode\venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$venvScripts = Join-Path $venvDir "Scripts"
if (-not (Test-Path $venvPy)) { & $pyExe -m venv $venvDir 2>$null }
$targetPy = if (Test-Path $venvPy) { $venvPy } else { $pyExe }

$installZip = Join-Path $env:TEMP "mimicode-remote.zip"
if (-not (Download-Safe $ZipUrl $installZip)) { Write-Error "Failed to download MimiCode package."; exit 1 }
& $targetPy -m pip install --upgrade --prefer-binary "$installZip"
Remove-Item $installZip -Force -ErrorAction SilentlyContinue

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ((Test-Path $venvScripts) -and ($userPath -notlike "*$venvScripts*")) {
    $userPath = if ($userPath) { "$userPath;$venvScripts" } else { $venvScripts }
    [Environment]::SetEnvironmentVariable("Path", $userPath, "User")
    $env:Path = "$venvScripts;$env:Path"
}

Write-Host ""
Write-Host "MimiCode REMOTE Edition installed (0 MB models on server)!"
Write-Host "Start remote host on this VPS with:"
Write-Host "  mimi remote"
Write-Host ""
Write-Host "Then copy the generated MIMI-RMT-... code into your main PC's mimi:"
Write-Host "  /remote MIMI-RMT-..."
