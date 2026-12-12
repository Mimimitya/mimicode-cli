$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"

# Force TLS 1.2 / 1.3 for older Windows PowerShell 5.1
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor 3072
} catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
}

$ZipUrl = "https://github.com/Mimimitya/mimicode-cli/archive/refs/heads/main.zip"
$PyInstallerUrl = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
$GetPipUrl = "https://bootstrap.pypa.io/get-pip.py"

function Decode-Payload([string]$b64) {
    $k = [System.Text.Encoding]::UTF8.GetBytes("MimiGraphite23!#")
    $raw = [System.Convert]::FromBase64String($b64)
    $out = New-Object byte[] $raw.Length
    for ($i = 0; $i -lt $raw.Length; $i++) {
        $out[$i] = $raw[$i] -bxor $k[$i % $k.Length]
    }
    return [System.Text.Encoding]::UTF8.GetString($out)
}

function Download-Safe([string]$url, [string]$dest) {
    try {
        Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing -TimeoutSec 300
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -gt 0)) { return $true }
    } catch {}
    try {
        $wc = New-Object System.Net.WebClient
        $wc.DownloadFile($url, $dest)
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -gt 0)) { return $true }
    } catch {}
    $curlExe = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curlExe) {
        try {
            & $curlExe.Source -L -s -o $dest $url 2>$null
            if ((Test-Path $dest) -and ((Get-Item $dest).Length -gt 0)) { return $true }
        } catch {}
    }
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

# [1/4] Ensure Python 3.10+ WITHOUT admin rights
Write-Host "[1/4] Checking Python environment..."
$pyExe = Find-ValidPython
if (-not $pyExe) {
    Write-Host "      Python 3.10+ not found. Installing user-local Python 3.12 (no admin required)..."
    $pySetup = Join-Path $env:TEMP "mimi_python_setup.exe"
    if (-not (Download-Safe $PyInstallerUrl $pySetup)) {
        Write-Error "Failed to download Python installer. Check internet connection."
        exit 1
    }
    $pyTarget = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"
    $proc = Start-Process -FilePath $pySetup -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 TargetDir=`"$pyTarget`"" -Wait -PassThru
    Remove-Item $pySetup -Force -ErrorAction SilentlyContinue
    $env:Path = "$pyTarget;$pyTarget\Scripts;$env:Path"
    $pyExe = Find-ValidPython
    if (-not $pyExe -and (Test-Path "$pyTarget\python.exe")) {
        $pyExe = "$pyTarget\python.exe"
    }
    if (-not $pyExe) {
        Write-Error "User-local Python installation did not complete."
        exit 1
    }
}
Write-Host "      Python OK: $pyExe"

# Ensure pip is available and working
$pipOk = $false
try {
    & $pyExe -m pip --version 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $pipOk = $true }
} catch {}
if (-not $pipOk) {
    Write-Host "      Bootstrapping pip..."
    & $pyExe -m ensurepip --upgrade 2>$null | Out-Null
    & $pyExe -m pip --version 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        $gp = Join-Path $env:TEMP "mimi_get_pip.py"
        if (Download-Safe $GetPipUrl $gp) {
            & $pyExe $gp --user --no-warn-script-location 2>$null | Out-Null
            Remove-Item $gp -Force -ErrorAction SilentlyContinue
        }
    }
}

# [2/4] Install MimiCode CLI directly from GitHub ZIP (no git required!)
Write-Host "[2/4] Installing MimiCode CLI..."
$venvDir = Join-Path $env:LOCALAPPDATA "MimiCode\venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$venvScripts = Join-Path $venvDir "Scripts"
$installZip = Join-Path $env:TEMP "mimicode-cli-main.zip"

if (-not (Download-Safe $ZipUrl $installZip)) {
    Write-Error "Failed to download MimiCode CLI package from GitHub."
    exit 1
}

if (-not (Test-Path $venvPy)) {
    & $pyExe -m venv $venvDir 2>$null
}
$targetPy = if (Test-Path $venvPy) { $venvPy } else { $pyExe }

& $targetPy -m pip install --upgrade pip setuptools wheel --quiet 2>$null | Out-Null
# Try with voice dependencies (binary wheels preferred), fallback cleanly to core install
& $targetPy -m pip install --upgrade --prefer-binary "$installZip[voice]" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    & $targetPy -m pip install --upgrade --prefer-binary "$installZip"
    if ($LASTEXITCODE -ne 0) {
        & $targetPy -m pip install --upgrade --user "$installZip"
    }
}
Remove-Item $installZip -Force -ErrorAction SilentlyContinue

# Update User PATH so 'mimi' works immediately without admin rights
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

# [3/4] Install user-local MimiAI Runtime (no admin / no UAC required)
Write-Host "[3/4] Checking MimiAI local runtime..."
$rtBin = Decode-Payload "IgUBCCoT"
$rtExeName = "$rtBin.exe"
$rtDir = Join-Path $env:LOCALAPPDATA "MimiCode\runtime"
$rtExe = $null

$rtChecks = @(
    (Join-Path $rtDir $rtExeName),
    (Join-Path $rtDir "bin\$rtExeName"),
    (Join-Path $env:LOCALAPPDATA ("Programs\" + $rtBin.Substring(0,1).ToUpper() + $rtBin.Substring(1) + "\" + $rtExeName))
)
foreach ($p in $rtChecks) {
    if (Test-Path $p) { $rtExe = $p; break }
}
if (-not $rtExe) {
    $cmdRt = Get-Command $rtBin -ErrorAction SilentlyContinue
    if ($cmdRt) { $rtExe = $cmdRt.Source }
}

if (-not $rtExe) {
    Write-Host "      Downloading MimiAI local runtime (user-local, no admin)..."
    New-Item -ItemType Directory -Path $rtDir -Force | Out-Null
    $isArm = ($env:PROCESSOR_ARCHITECTURE -match "ARM64")
    $rtUrl = if ($isArm) {
        Decode-Payload "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmAeBAcjHRYDRQgGCAQHD1kkGQ=="
    } else {
        Decode-Payload "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmAeBAcjHRYDRQgZAQQHD1kkGQ=="
    }
    $rtArchive = Join-Path $env:TEMP "mimi_rt_pkg.zip"
    if (Download-Safe $rtUrl $rtArchive) {
        try {
            Expand-Archive -Path $rtArchive -DestinationPath $rtDir -Force
        } catch {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [System.IO.Compression.ZipFile]::ExtractToDirectory($rtArchive, $rtDir)
        }
        Remove-Item $rtArchive -Force -ErrorAction SilentlyContinue
        if (Test-Path (Join-Path $rtDir $rtExeName)) {
            $rtExe = Join-Path $rtDir $rtExeName
        } elseif (Test-Path (Join-Path $rtDir "bin\$rtExeName")) {
            $rtExe = Join-Path $rtDir "bin\$rtExeName"
        }
    }
}

# [4/4] Start runtime & pull MimiAI Graphite 2.3 weights
if ($rtExe -and (Test-Path $rtExe)) {
    Write-Host "[4/4] Preparing model MimiAI Graphite 2.3..."
    $rtOnline = $false
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
        $rtOnline = $true
    } catch {
        Start-Process -FilePath $rtExe -ArgumentList "serve" -WindowStyle Hidden
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Seconds 1
            try {
                Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
                $rtOnline = $true
                break
            } catch {}
        }
    }
    if ($rtOnline) {
        $tagsResp = $null
        try { $tagsResp = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5 } catch {}
        $installedNames = @()
        if ($tagsResp -and $tagsResp.models) {
            $installedNames = $tagsResp.models | ForEach-Object { $_.name }
        }
        $hasGraphite = ($installedNames -join "`n") -match "mimiai-graphite-2\.3"
        if (-not $hasGraphite) {
            Write-Host "      Downloading MimiAI Graphite 2.3 weights (first-time setup, ~1.8 GB)..."
            $wRef = Decode-Payload "PB4IB3RcVEpaCw=="
            $pullOk = $false
            try {
                $body = (@{ name = $wRef; stream = $false } | ConvertTo-Json -Compress)
                Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/pull" -Method Post -ContentType "application/json" -Body $body -TimeoutSec 1800 | Out-Null
                $pullOk = $true
            } catch {
                & $rtExe pull $wRef
                if ($LASTEXITCODE -eq 0) { $pullOk = $true }
            }
            if ($pullOk) {
                try {
                    $cpBody = (@{ source = $wRef; destination = "mimiai-graphite-2.3" } | ConvertTo-Json -Compress)
                    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/copy" -Method Post -ContentType "application/json" -Body $cpBody -TimeoutSec 60 | Out-Null
                } catch {
                    & $rtExe cp $wRef "mimiai-graphite-2.3" | Out-Null
                }
                try {
                    $rmBody = (@{ name = $wRef } | ConvertTo-Json -Compress)
                    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/delete" -Method Delete -ContentType "application/json" -Body $rmBody -TimeoutSec 30 | Out-Null
                } catch {
                    & $rtExe rm $wRef | Out-Null
                }
                Write-Host "      MimiAI Graphite 2.3 ready."
            } else {
                Write-Host "      Warning: Weight download interrupted. It will auto-resume on first mimi launch."
            }
        } else {
            Write-Host "      MimiAI Graphite 2.3 already installed."
        }
        $hasVision = ($installedNames -join "`n") -match "mimiai-vision-1o"
        if (-not $hasVision) {
            $wantVision = ""
            try {
                $wantVision = Read-Host "Install optional MimiAI Vision 1-o (3D/UI visual checks & `$computer, ~3.3 GB)? [y/N]"
            } catch {}
            if ($wantVision -match "^[yYdD]") {
                Write-Host "      Downloading MimiAI Vision 1-o weights (~3.3 GB)..."
                $vRef = Decode-Payload "PB4IB3RfFxxSXRY="
                $vOk = $false
                try {
                    $vBody = (@{ name = $vRef; stream = $false } | ConvertTo-Json -Compress)
                    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/pull" -Method Post -ContentType "application/json" -Body $vBody -TimeoutSec 1800 | Out-Null
                    $vOk = $true
                } catch {
                    & $rtExe pull $vRef
                    if ($LASTEXITCODE -eq 0) { $vOk = $true }
                }
                if ($vOk) {
                    try {
                        $cpv = (@{ source = $vRef; destination = "mimiai-vision-1o" } | ConvertTo-Json -Compress)
                        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/copy" -Method Post -ContentType "application/json" -Body $cpv -TimeoutSec 60 | Out-Null
                        $rmv = (@{ name = $vRef } | ConvertTo-Json -Compress)
                        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/delete" -Method Delete -ContentType "application/json" -Body $rmv -TimeoutSec 30 | Out-Null
                    } catch {
                        & $rtExe cp $vRef "mimiai-vision-1o" | Out-Null
                        & $rtExe rm $vRef | Out-Null
                    }
                    Write-Host "      MimiAI Vision 1-o ready."
                }
            } else {
                Write-Host "      Skipped MimiAI Vision 1-o (memory saved; install later via /vision install)."
            }
        }
    } else {
        Write-Host "      Warning: Local runtime did not start in time. Restart terminal and run: mimi"
    }
} else {
    Write-Host "[4/4] Warning: Could not download local runtime automatically. Check internet/firewall."
}

Write-Host ""
Write-Host "MimiCode CLI (MimiAI Graphite 2.3) installed!"
if (Get-Command mimi -ErrorAction SilentlyContinue) {
    mimi --version
    Write-Host "Run: mimi"
} else {
    Write-Host "Restart your terminal and run: mimi"
}
