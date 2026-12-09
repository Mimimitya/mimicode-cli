#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/Mimimitya/mimicode-cli.git"

echo "Installing MimiCode CLI (MimiAI Graphite 2.3 — Node.js + Rust + C++)..."

if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  echo "Error: Node.js 18+ and npm are required. Install from https://nodejs.org/"
  exit 1
fi

npm install -g "git+${REPO_URL}"

echo ""
echo "MimiCode CLI installed."
if command -v mimi >/dev/null 2>&1; then
  mimi --version
else
  echo "Restart your terminal and run: mimi"
fi
