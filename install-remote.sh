#!/usr/bin/env bash
set -u

# MimiCode CLI — Lightweight REMOTE Installer for VPS / VDS
# Installs ONLY the remote host agent (NO local AI models, NO heavy runtime, 0% GPU/CPU AI load on server).

ZIP_URL="https://github.com/Mimimitya/mimicode-cli/archive/refs/heads/main.zip"
GET_PIP_URL="https://bootstrap.pypa.io/get-pip.py"
UV_SH_URL="https://astral.sh/uv/install.sh"

dl_file() {
  local url="$1"
  local out="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --tlsv1.2 "$url" -o "$out" 2>/dev/null && [ -s "$out" ] && return 0
    curl -fL -s "$url" -o "$out" 2>/dev/null && [ -s "$out" ] && return 0
  fi
  if command -v wget >/dev/null 2>&1; then
    wget -qO "$out" "$url" 2>/dev/null && [ -s "$out" ] && return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    python3 -c "import urllib.request, sys; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" "$url" "$out" 2>/dev/null && [ -s "$out" ] && return 0
  fi
  return 1
}

find_valid_python() {
  for cand in "$HOME/.mimicode/python/bin/python3" "$HOME/.local/bin/python3.12" python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$cand" >/dev/null 2>&1 || [ -x "$cand" ]; then
      if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
        command -v "$cand" 2>/dev/null || printf '%s' "$cand"
        return 0
      fi
    fi
  done
  return 1
}

echo ""
echo "=== MimiCode CLI — REMOTE Edition (VPS / VDS, no models downloaded) ==="
echo ""

echo "[1/2] Checking Python environment..."
PYTHON_BIN="$(find_valid_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "      Installing standalone Python 3.12 (no sudo required)..."
  UV_TMP="$(mktemp 2>/dev/null || echo /tmp/mimi_uv_install.sh)"
  if dl_file "$UV_SH_URL" "$UV_TMP"; then
    sh "$UV_TMP" >/dev/null 2>&1 || true
    rm -f "$UV_TMP"
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    if command -v uv >/dev/null 2>&1; then
      uv python install 3.12 >/dev/null 2>&1 || true
      PYTHON_BIN="$(uv python find 3.12 2>/dev/null || true)"
    fi
  fi
fi

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.10+ could not be installed automatically."
  exit 1
fi
echo "      Python OK: $PYTHON_BIN"

echo "[2/2] Installing MimiCode Remote Agent (lightweight, zero AI weights)..."
VENV_DIR="$HOME/.mimicode/venv"
BIN_DIR="$HOME/.local/bin"
mkdir -p "$HOME/.mimicode" "$BIN_DIR"

if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR" 2>/dev/null || true
fi
TARGET_PY="$VENV_DIR/bin/python"
[ ! -x "$TARGET_PY" ] && TARGET_PY="$PYTHON_BIN"

if ! "$TARGET_PY" -m pip --version >/dev/null 2>&1; then
  "$TARGET_PY" -m ensurepip --upgrade >/dev/null 2>&1 || true
  if ! "$TARGET_PY" -m pip --version >/dev/null 2>&1; then
    GP_TMP="$(mktemp 2>/dev/null || echo /tmp/mimi_get_pip.py)"
    if dl_file "$GET_PIP_URL" "$GP_TMP"; then
      "$TARGET_PY" "$GP_TMP" >/dev/null 2>&1 || "$TARGET_PY" "$GP_TMP" --user >/dev/null 2>&1 || true
      rm -f "$GP_TMP"
    fi
  fi
fi

PKG_ZIP="$(mktemp 2>/dev/null || echo /tmp/mimicode-remote.zip)"
mv "$PKG_ZIP" "${PKG_ZIP}.zip" 2>/dev/null || true
PKG_ZIP="${PKG_ZIP}.zip"
if ! dl_file "$ZIP_URL" "$PKG_ZIP"; then
  echo "Error: Failed to download MimiCode package."
  exit 1
fi

"$TARGET_PY" -m pip install --upgrade --prefer-binary "$PKG_ZIP" >/dev/null 2>&1 || \
"$TARGET_PY" -m pip install --user --break-system-packages --upgrade --prefer-binary "$PKG_ZIP"
rm -f "$PKG_ZIP"

[ -x "$VENV_DIR/bin/mimi" ] && ln -sf "$VENV_DIR/bin/mimi" "$BIN_DIR/mimi"

if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
  export PATH="$BIN_DIR:$PATH"
  for rc in "$HOME/.zshrc" "$HOME/.bashrc" "$HOME/.profile"; do
    if [ -f "$rc" ] && ! grep -q "$BIN_DIR" "$rc" 2>/dev/null; then
      echo "export PATH=\"$BIN_DIR:\$PATH\"" >> "$rc"
    fi
  done
fi

echo ""
echo "MimiCode REMOTE Edition installed (0 MB models on server)!"
echo "Start remote host on this VPS with:"
echo "  mimi remote"
echo ""
echo "Then copy the generated MIMI-RMT-... code into your main PC's mimi:"
echo "  /remote MIMI-RMT-..."
