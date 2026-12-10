$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/Mimimitya/mimicode-cli.git"
$WeightsRef = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String("cXdlbjMuNToyYg=="))

Write-Host "Installing MimiCode CLI (MimiAI Graphite 2.3)..."

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    $pythonCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $pythonCmd) {
    Write-Error "Python 3.10+ is required. Install Python from https://www.python.org/downloads/ and re-run."
    exit 1
}

& $pythonCmd.Source -m pip install --upgrade "mimicode-cli[voice] @ git+$RepoUrl" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $pythonCmd.Source -m pip install --upgrade "git+$RepoUrl"
}

$scriptsDir = & $pythonCmd.Source -c "import sysconfig; print(sysconfig.get_path('scripts'))"
$userScriptsDir = & $pythonCmd.Source -c "import site, pathlib; print(pathlib.Path(site.getuserbase()) / 'Scripts')"

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
foreach ($dir in @($scriptsDir, $userScriptsDir)) {
    if ($dir -and (Test-Path $dir) -and ($userPath -notlike "*$dir*")) {
        $userPath = "$userPath;$dir"
        [Environment]::SetEnvironmentVariable("Path", $userPath, "User")
        $env:Path = "$env:Path;$dir"
    }
}

# Install local runtime and MimiAI Graphite 2.3 weights automatically
$ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollamaCmd) {
    Write-Host "Installing MimiAI local runtime..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements 2>$null | Out-Null
        $env:Path = "$env:Path;$env:LOCALAPPDATA\Programs\Ollama"
        $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
    }
}

if ($ollamaCmd) {
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
    } catch {
        Start-Process -FilePath $ollamaCmd.Source -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 2
    }
    $installed = (& $ollamaCmd.Source list 2>$null) -join "`n"
    if ($installed -notmatch "mimiai-graphite-2\.3") {
        Write-Host "Downloading model MimiAI Graphite 2.3 (first-time setup)..."
        & $ollamaCmd.Source pull $WeightsRef 2>$null | Out-Null
        & $ollamaCmd.Source cp $WeightsRef mimiai-graphite-2.3 2>$null | Out-Null
        & $ollamaCmd.Source rm $WeightsRef 2>$null | Out-Null
    }
}

Write-Host ""
Write-Host "MimiCode CLI (MimiAI Graphite 2.3) installed."
if (Get-Command mimi -ErrorAction SilentlyContinue) {
    mimi --version
} else {
    Write-Host "Restart PowerShell and run: mimi"
}
