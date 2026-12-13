#!/usr/bin/env bash
set -u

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
echo "=== MimiCode CLI (MimiAI Graphite 2.3) Installer ==="
echo ""

echo "[1/3] Checking Python environment..."
PYTHON_BIN="$(find_valid_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "      Python 3.10+ not found. Installing standalone Python 3.12 (no sudo required)..."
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
  echo "Error: Could not install Python 3.10+ automatically. Please install Python 3.10+ and re-run."
  exit 1
fi
echo "      Python OK: $PYTHON_BIN"

echo "[2/3] Installing MimiCode CLI..."
VENV_DIR="$HOME/.mimicode/venv"
BIN_DIR="$HOME/.local/bin"
mkdir -p "$HOME/.mimicode" "$BIN_DIR"

if [ ! -x "$VENV_DIR/bin/python" ]; then
  if ! "$PYTHON_BIN" -m venv "$VENV_DIR" 2>/dev/null; then
    command -v uv >/dev/null 2>&1 && uv venv "$VENV_DIR" --python "$PYTHON_BIN" >/dev/null 2>&1 || true
  fi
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

PKG_ZIP="$(mktemp 2>/dev/null || echo /tmp/mimicode-cli-main.zip)"
mv "$PKG_ZIP" "${PKG_ZIP}.zip" 2>/dev/null || true
PKG_ZIP="${PKG_ZIP}.zip"
if ! dl_file "$ZIP_URL" "$PKG_ZIP"; then
  echo "Error: Failed to download MimiCode CLI archive from GitHub."
  exit 1
fi

"$TARGET_PY" -m pip install --upgrade pip setuptools wheel >/dev/null 2>&1 || true
if ! "$TARGET_PY" -m pip install --upgrade --prefer-binary "${PKG_ZIP}[voice]" >/dev/null 2>&1; then
  if ! "$TARGET_PY" -m pip install --upgrade --prefer-binary "$PKG_ZIP" >/dev/null 2>&1; then
    "$TARGET_PY" -m pip install --user --break-system-packages --upgrade --prefer-binary "$PKG_ZIP" || {
      rm -f "$PKG_ZIP"
      echo "Error: pip installation failed."
      exit 1
    }
  fi
fi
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

echo "[3/3] Installing built-in MimiAI Engine and MimiAI Graphite 2.3 (offline-ready)..."
"$TARGET_PY" -c "
from mimicode._rt_codec import ensure_graphite_weights_sync
res = ensure_graphite_weights_sync(on_status=lambda s: print('     ', s, flush=True))
if res.get('ok'):
    print('      MimiAI Graphite 2.3 ready (100% offline)!')
else:
    print('      Warning:', res.get('error'))
"

IND_RAM="$("$TARGET_PY" -c "from mimicode._rt_codec import is_indium_eligible, is_indium_installed_local, get_system_ram_gb; print(int(get_system_ram_gb()) if (is_indium_eligible() and not is_indium_installed_local()) else 0)" 2>/dev/null || echo 0)"
if [ "$IND_RAM" != "0" ] && [ -n "$IND_RAM" ]; then
  WANT_IND="n"
  if [ -r /dev/tty ]; then
    printf "Detected %s GB RAM! Install optional flagship MimiAI Indium 2.5 (SSD-mmap + KV q8_0 + MTP)? [y/N]: " "$IND_RAM" > /dev/tty
    read -r WANT_IND < /dev/tty || WANT_IND="n"
  fi
  case "$WANT_IND" in
    [yY]|[yY][eE][sS]|[dD])
      "$TARGET_PY" -c "
from mimicode._rt_codec import INDIUM_DISPLAY_NAME, INDIUM_TAG, install_indium_weights_sync
from mimicode.config import load_config, save_config
res = install_indium_weights_sync(on_status=lambda s: print('     ', s, flush=True))
if res.get('ok'):
    c = load_config(); c.runtime_model = INDIUM_TAG; c.model_display_name = INDIUM_DISPLAY_NAME; c.indium_prompted = True; save_config(c)
    print('      MimiAI Indium 2.5 ready and activated!')
else:
    print('      Warning:', res.get('error'))
"
      ;;
    *)
      echo "      Skipped MimiAI Indium 2.5 (install later anytime via /update indium)."
      ;;
  esac
fi

VIS_OK="$("$TARGET_PY" -c "from mimicode._rt_codec import is_vision_installed_local; print('1' if is_vision_installed_local() else '0')" 2>/dev/null || echo 0)"
if [ "$VIS_OK" != "1" ]; then
  WANT_VIS="n"
  if [ -r /dev/tty ]; then
    printf "Install optional MimiAI Vision 1-o (3D/UI visual checks & \$computer, ~2.8 GB)? [y/N]: " > /dev/tty
    read -r WANT_VIS < /dev/tty || WANT_VIS="n"
  fi
  case "$WANT_VIS" in
    [yY]|[yY][eE][sS]|[dD])
      "$TARGET_PY" -c "
from mimicode._rt_codec import install_vision_weights_sync
res = install_vision_weights_sync(on_status=lambda s: print('     ', s, flush=True))
print('      MimiAI Vision 1-o ready.' if res.get('ok') else f'      Warning: {res.get(\"error\")}')
"
      ;;
    *)
      echo "      Skipped MimiAI Vision 1-o (memory saved; install later via /vision install)."
      ;;
  esac
fi

echo ""
echo "MimiCode CLI (MimiAI Graphite 2.3) installed!"
if command -v mimi >/dev/null 2>&1; then
  mimi --version
  echo "Run: mimi"
else
  echo "Restart your terminal and run: mimi"
fi
