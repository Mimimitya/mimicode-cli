$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor 3072
} catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
}

$ZipUrl = "https://github.com/Mimimitya/mimicode-cli/archive/refs/heads/main.zip"
$PyInstallerUrl = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
$GetPipUrl = "https://bootstrap.pypa.io/get-pip.py"

function Download-Safe([string]$url, [string]$dest) {
    $curlExe = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curlExe) {
        try {
            & $curlExe.Source -fL --retry 3 --progress-bar -o $dest $url
            if (($LASTEXITCODE -eq 0) -and (Test-Path $dest) -and ((Get-Item $dest).Length -gt 0)) { return $true }
        } catch {}
    }
    try {
        Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing -TimeoutSec 600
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
        if ($c -and $c.Source -and ($c.Source -notlike "*WindowsApps*")) {
            $candidates += $c.Source
        }
    }
    $localRoots = @(
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
    )
    foreach ($p in $localRoots) {
        if (Test-Path $p) { $candidates += $p }
    }
    foreach ($exe in ($candidates | Select-Object -Unique)) {
        try {
            $ver = & $exe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($ver -match "^(\d+)\.(\d+)$") {
                $maj = [int]$Matches[1]; $min = [int]$Matches[2]
                if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 10)) {
                    return $exe
                }
            }
        } catch {}
    }
    return $null
}

Write-Host ""
Write-Host "=== MimiCode CLI (MimiAI Graphite 2.3) Installer ==="
Write-Host ""

# [1/3] Ensure Python 3.10+ WITHOUT admin rights
Write-Host "[1/3] Checking Python environment..."
$pyExe = Find-ValidPython
if (-not $pyExe) {
    Write-Host "      Python 3.10+ not found. Installing user-local Python 3.12 (no admin required)..."
    $pySetup = Join-Path $env:TEMP "mimi_python_setup.exe"
    if (-not (Download-Safe $PyInstallerUrl $pySetup)) {
        Write-Error "Failed to download Python installer."
        exit 1
    }
    $pyTarget = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"
    Start-Process -FilePath $pySetup -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 TargetDir=`"$pyTarget`"" -Wait -PassThru | Out-Null
    Remove-Item $pySetup -Force -ErrorAction SilentlyContinue
    $env:Path = "$pyTarget;$pyTarget\Scripts;$env:Path"
    $pyExe = Find-ValidPython
    if (-not $pyExe -and (Test-Path "$pyTarget\python.exe")) { $pyExe = "$pyTarget\python.exe" }
    if (-not $pyExe) { Write-Error "User-local Python installation did not complete."; exit 1 }
}
Write-Host "      Python OK: $pyExe"

# [2/3] Install MimiCode CLI into isolated venv (no git, no admin required)
Write-Host "[2/3] Installing MimiCode CLI..."
$venvDir = Join-Path $env:LOCALAPPDATA "MimiCode\venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$venvScripts = Join-Path $venvDir "Scripts"
$installZip = Join-Path $env:TEMP "mimicode-cli-main.zip"

if (-not (Download-Safe $ZipUrl $installZip)) {
    Write-Error "Failed to download MimiCode CLI package from GitHub."
    exit 1
}

if (-not (Test-Path $venvPy)) { & $pyExe -m venv $venvDir 2>$null }
$targetPy = if (Test-Path $venvPy) { $venvPy } else { $pyExe }

& $targetPy -m pip --version 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    & $targetPy -m ensurepip --upgrade 2>$null | Out-Null
    & $targetPy -m pip --version 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        $gp = Join-Path $env:TEMP "mimi_get_pip.py"
        if (Download-Safe $GetPipUrl $gp) {
            & $targetPy $gp --user --no-warn-script-location 2>$null | Out-Null
            Remove-Item $gp -Force -ErrorAction SilentlyContinue
        }
    }
}

& $targetPy -m pip install --upgrade pip setuptools wheel --quiet 2>$null | Out-Null
& $targetPy -m pip install --upgrade --prefer-binary "$installZip[voice]" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    & $targetPy -m pip install --upgrade --prefer-binary "$installZip"
    if ($LASTEXITCODE -ne 0) { & $targetPy -m pip install --upgrade --user "$installZip" }
}
Remove-Item $installZip -Force -ErrorAction SilentlyContinue

$scriptsDir = & $targetPy -c "import sysconfig; print(sysconfig.get_path('scripts'))" 2>$null
$userScriptsDir = & $targetPy -c "import site, pathlib; print(pathlib.Path(site.getuserbase()) / 'Scripts')" 2>$null
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
foreach ($dir in @($venvScripts, $scriptsDir, $userScriptsDir)) {
    if ($dir -and (Test-Path $dir) -and ($userPath -notlike "*$dir*")) {
        $userPath = if ($userPath) { "$userPath;$dir" } else { $dir }
        [Environment]::SetEnvironmentVariable("Path", $userPath, "User")
        $env:Path = "$dir;$env:Path"
    }
}

# [3/3] Install native built-in MimiAI Engine (~35 MB) + MimiAI Graphite 2.3 (~1.2 GB, resumable, 100% offline)
Write-Host "[3/3] Installing built-in MimiAI Engine and MimiAI Graphite 2.3 (offline-ready)..."
& $targetPy -c "
from mimicode._rt_codec import ensure_graphite_weights_sync, is_vision_installed_local
res = ensure_graphite_weights_sync(on_status=lambda s: print('     ', s, flush=True))
if res.get('ok'):
    print('      MimiAI Graphite 2.3 ready (100% offline)!')
else:
    print('      Warning:', res.get('error'))
"

$indEligible = & $targetPy -c "from mimicode._rt_codec import is_indium_eligible, is_indium_installed_local, get_system_ram_gb; print(f'{int(get_system_ram_gb())}' if (is_indium_eligible() and not is_indium_installed_local()) else '0')" 2>$null
if ($indEligible -and ($indEligible -ne "0")) {
    $wantIndium = ""
    try {
        $wantIndium = Read-Host "Detected ${indEligible} GB RAM! Install optional flagship MimiAI Indium 2.5 (SSD-mmap + KV q8_0 + MTP)? [y/N]"
    } catch {}
    if ($wantIndium -match "^[yYdD]") {
        & $targetPy -c "
from mimicode._rt_codec import INDIUM_DISPLAY_NAME, INDIUM_TAG, install_indium_weights_sync
from mimicode.config import load_config, save_config
res = install_indium_weights_sync(on_status=lambda s: print('     ', s, flush=True))
if res.get('ok'):
    c = load_config(); c.runtime_model = INDIUM_TAG; c.model_display_name = INDIUM_DISPLAY_NAME; c.indium_prompted = True; save_config(c)
    print('      MimiAI Indium 2.5 ready and activated!')
else:
    print('      Warning:', res.get('error'))
"
    } else {
        Write-Host "      Skipped MimiAI Indium 2.5 (install later anytime via /update indium)."
    }
}

$visInstalled = & $targetPy -c "from mimicode._rt_codec import is_vision_installed_local; print('1' if is_vision_installed_local() else '0')" 2>$null
if ($visInstalled -ne "1") {
    $wantVision = ""
    try {
        $wantVision = Read-Host "Install optional MimiAI Vision 1-o (3D/UI visual checks & `$computer, ~2.8 GB)? [y/N]"
    } catch {}
    if ($wantVision -match "^[yYdD]") {
        & $targetPy -c "
from mimicode._rt_codec import install_vision_weights_sync
res = install_vision_weights_sync(on_status=lambda s: print('     ', s, flush=True))
print('      MimiAI Vision 1-o ready.' if res.get('ok') else f'      Warning: {res.get(\"error\")}')
"
    } else {
        Write-Host "      Skipped MimiAI Vision 1-o (memory saved; install later via /vision install)."
    }
}

Write-Host ""
Write-Host "MimiCode CLI (MimiAI Graphite 2.3) installed!"
if (Get-Command mimi -ErrorAction SilentlyContinue) {
    mimi --version
    Write-Host "Run: mimi"
} else {
    Write-Host "Restart PowerShell and run: mimi"
}
