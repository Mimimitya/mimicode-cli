$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/Mimimitya/mimicode-cli.git"

Write-Host "Installing MimiCode CLI (MimiAI Graphite 2.3 — Node.js + Rust + C++)..."

if (-not (Get-Command node -ErrorAction SilentlyContinue) -or -not (Get-Command npm -ErrorAction SilentlyContinue)) {
    Write-Error "Node.js 18+ and npm are required. Install from https://nodejs.org/ and re-run."
    exit 1
}

npm install -g "git+$RepoUrl"

Write-Host ""
Write-Host "MimiCode CLI installed."
if (Get-Command mimi -ErrorAction SilentlyContinue) {
    mimi --version
} else {
    Write-Host "Restart PowerShell and run: mimi"
}
