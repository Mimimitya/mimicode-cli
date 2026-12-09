$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/Mimimitya/mimicode-cli.git"

Write-Host "Installing MimiCode CLI (MimiAI Graphite 2.3)..."

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    $pythonCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $pythonCmd) {
    Write-Error "Python 3.10+ is required. Install Python from https://www.python.org/downloads/ and re-run."
    exit 1
}

& $pythonCmd.Source -m pip install --upgrade "git+$RepoUrl"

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

Write-Host ""
Write-Host "MimiCode CLI installed."
if (Get-Command mimi -ErrorAction SilentlyContinue) {
    mimi --version
} else {
    Write-Host "Restart PowerShell and run: mimi"
}
