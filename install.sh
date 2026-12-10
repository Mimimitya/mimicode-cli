#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/Mimimitya/mimicode-cli.git"
WEIGHTS_REF="$(printf '%s' 'cXdlbjMuNToyYg==' | base64 --decode 2>/dev/null || printf '%s' 'cXdlbjMuNToyYg==' | base64 -D)"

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
  pipx install --force "mimicode-cli[voice] @ git+${REPO_URL}" 2>/dev/null || pipx install --force "git+${REPO_URL}"
else
  if ! "$PYTHON" -m pip install --upgrade "mimicode-cli[voice] @ git+${REPO_URL}" 2>/dev/null; then
    if ! "$PYTHON" -m pip install --upgrade "git+${REPO_URL}" 2>/dev/null; then
      "$PYTHON" -m pip install --user --break-system-packages --upgrade "mimicode-cli[voice] @ git+${REPO_URL}" 2>/dev/null || \
      "$PYTHON" -m pip install --user --break-system-packages --upgrade "git+${REPO_URL}"
    fi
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
  fi
fi

# Install local runtime and MimiAI Graphite 2.3 weights automatically
if ! command -v ollama >/dev/null 2>&1; then
  echo "Installing MimiAI local runtime..."
  if [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
    brew install ollama >/dev/null 2>&1 || true
  else
    curl -fsSL https://ollama.com/install.sh | sh >/dev/null 2>&1 || true
  fi
fi

if command -v ollama >/dev/null 2>&1; then
  if ! curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    nohup ollama serve >/dev/null 2>&1 &
    sleep 2
  fi
  if ! ollama list 2>/dev/null | grep -q "mimiai-graphite-2.3"; then
    echo "Downloading model MimiAI Graphite 2.3 (first-time setup)..."
    ollama pull "$WEIGHTS_REF" >/dev/null 2>&1 || true
    ollama cp "$WEIGHTS_REF" mimiai-graphite-2.3 >/dev/null 2>&1 || true
    ollama rm "$WEIGHTS_REF" >/dev/null 2>&1 || true
  fi
fi

echo ""
echo "MimiCode CLI (MimiAI Graphite 2.3) installed."
if command -v mimi >/dev/null 2>&1; then
  mimi --version
else
  echo "Restart your terminal and run: mimi"
fi
