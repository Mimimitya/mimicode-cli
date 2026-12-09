#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/Mimimitya/mimicode-cli.git"

echo "Installing MimiCode CLI (MimiAI Graphite 2.3)..."

if command -v python3 >/dev/null 2>&1; then
  PYTHON="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON="python"
else
  echo "Error: Python 3.10+ is required. Install Python first."
  exit 1
fi

if command -v pipx >/dev/null 2>&1; then
  pipx install --force "git+${REPO_URL}"
else
  if ! "$PYTHON" -m pip install --upgrade "git+${REPO_URL}" 2>/dev/null; then
    "$PYTHON" -m pip install --user --break-system-packages --upgrade "git+${REPO_URL}"
  fi
fi

USER_BIN="$("$PYTHON" -m site --user-base 2>/dev/null)/bin"
if [ -d "$USER_BIN" ] && [[ ":$PATH:" != *":$USER_BIN:"* ]]; then
  export PATH="$USER_BIN:$PATH"
  SHELL_RC=""
  if [ -n "${ZSH_VERSION:-}" ] || [ "${SHELL:-}" = "/bin/zsh" ]; then
    SHELL_RC="$HOME/.zshrc"
  else
    SHELL_RC="$HOME/.bashrc"
  fi
  if [ -n "$SHELL_RC" ] && ! grep -q "$USER_BIN" "$SHELL_RC" 2>/dev/null; then
    echo "export PATH=\"$USER_BIN:\$PATH\"" >> "$SHELL_RC"
    echo "Added $USER_BIN to $SHELL_RC"
  fi
fi

echo ""
echo "MimiCode CLI installed."
if command -v mimi >/dev/null 2>&1; then
  mimi --version
else
  echo "Restart your terminal and run: mimi"
fi
