#!/usr/bin/env bash
set -euo pipefail

# ClipGrid one-time local setup script (Windows Git Bash / Linux / macOS)
# Usage: bash scripts/script.sh [--model-url <url>] [--model-sha256 <hex>] [--skip-model]

MODEL_URL="${CLIPGRID_MODEL_URL:-}"
MODEL_SHA256="${CLIPGRID_MODEL_SHA256:-}"
SKIP_MODEL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --model-url)
      MODEL_URL="${2:-}"
      shift 2
      ;;
    --model-sha256)
      MODEL_SHA256="${2:-}"
      shift 2
      ;;
    --skip-model)
      SKIP_MODEL=1
      shift
      ;;
    -h|--help)
      echo "Usage: bash scripts/script.sh [--model-url <url>] [--model-sha256 <hex>] [--skip-model]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

DATA_DIR="${CLIPGRID_DATA_DIR:-$REPO_ROOT/data}"
MODELS_DIR="${CLIPGRID_MODELS_DIR:-$DATA_DIR/models}"
MIN_FREE_GB="${CLIPGRID_MIN_FREE_GB:-10}"
MAX_PATH_LEN=200

log_info() { printf "[setup] %s\n" "$*"; }
log_warn() { printf "[setup][warn] %s\n" "$*" >&2; }
log_err()  { printf "[setup][error] %s\n" "$*" >&2; }

# 1. Path length check (Windows MAX_PATH is 260 chars; keep repo path well below)
path_len="${#REPO_ROOT}"
if [[ "$path_len" -gt "$MAX_PATH_LEN" ]]; then
  log_warn "Repository path length is $path_len chars ('$REPO_ROOT'). Consider moving to a short path like C:/clipgrid."
fi

# 2. Check Python 3.10+
PYTHON_BIN=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  log_err "Python 3.10+ is required. Install Python 3.11 and re-run."
  exit 1
fi
log_info "Using $PYTHON_BIN ($("$PYTHON_BIN" --version))"

# 3. Check FFmpeg and optional NVENC support
if ! command -v ffmpeg >/dev/null 2>&1; then
  log_err "FFmpeg was not found in PATH. Install FFmpeg (e.g., 'winget install Gyan.FFmpeg') and restart your shell."
  exit 1
fi
log_info "Found FFmpeg: $(ffmpeg -version 2>/dev/null | head -n 1)"

if ffmpeg -hide_banner -encoders 2>/dev/null | grep -q "h264_nvenc"; then
  log_info "NVENC hardware encoder detected (h264_nvenc)."
else
  log_warn "NVENC not detected; CPU rendering will be used unless a compatible GPU/FFmpeg build is installed."
fi

# 4. Check free disk space on data volume
mkdir -p "$DATA_DIR" "$MODELS_DIR" "$REPO_ROOT/secrets"
if [[ ! -w "$DATA_DIR" ]]; then
  log_err "Data directory is not writable: $DATA_DIR"
  exit 1
fi

free_kb="$("$PYTHON_BIN" -c '
import shutil, sys
usage = shutil.disk_usage(sys.argv[1])
print(usage.free // 1024)
' "$DATA_DIR" 2>/dev/null || echo "0")"

free_gb="$((free_kb / 1024 / 1024))"
if [[ "$free_kb" -gt 0 && "$free_gb" -lt "$MIN_FREE_GB" ]]; then
  log_warn "Low free disk space at '$DATA_DIR': ~${free_gb} GB free (recommended minimum: ${MIN_FREE_GB} GB)."
else
  log_info "Disk check passed (~${free_gb} GB free at '$DATA_DIR')."
fi

# 5. Create virtual environment and install dependencies
VENV_DIR="$REPO_ROOT/.venv"
if [[ ! -d "$VENV_DIR" ]]; then
  log_info "Creating virtual environment at $VENV_DIR..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

if [[ -x "$VENV_DIR/Scripts/python.exe" ]]; then
  VENV_PY="$VENV_DIR/Scripts/python.exe"
elif [[ -x "$VENV_DIR/bin/python" ]]; then
  VENV_PY="$VENV_DIR/bin/python"
else
  log_err "Virtual environment python binary not found in $VENV_DIR"
  exit 1
fi

log_info "Upgrading pip and installing dependencies..."
"$VENV_PY" -m pip install --upgrade pip >/dev/null

if [[ -f "$REPO_ROOT/pyproject.toml" ]]; then
  if ! "$VENV_PY" -m pip install -e ".[dev]"; then
    log_warn "Editable install with dev extras failed; falling back to requirements.txt."
    "$VENV_PY" -m pip install -r "$REPO_ROOT/requirements.txt"
  fi
elif [[ -f "$REPO_ROOT/requirements.txt" ]]; then
  "$VENV_PY" -m pip install -r "$REPO_ROOT/requirements.txt"
else
  log_warn "No pyproject.toml or requirements.txt found; skipping package installation."
fi

# 6. Create .env from .env.example if missing
if [[ ! -f "$REPO_ROOT/.env" && -f "$REPO_ROOT/.env.example" ]]; then
  cp "$REPO_ROOT/.env.example" "$REPO_ROOT/.env"
  log_info "Created .env from .env.example."
fi

# 7. Download English speech model (~480 MB) with optional SHA-256 check
verify_sha256() {
  local file_path="$1"
  local expected_hash="$2"
  [[ -z "$expected_hash" ]] && return 0

  local actual_hash
  if command -v sha256sum >/dev/null 2>&1; then
    actual_hash="$(sha256sum "$file_path" | awk '{print tolower($1)}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual_hash="$(shasum -a 256 "$file_path" | awk '{print tolower($1)}')"
  else
    actual_hash="$("$VENV_PY" -c '
import hashlib, sys
h = hashlib.sha256()
with open(sys.argv[1], "rb") as f:
    for chunk in iter(lambda: f.read(1048576), b""):
        h.update(chunk)
print(h.hexdigest())
' "$file_path")"
  fi

  expected_hash="$(printf "%s" "$expected_hash" | tr '[:upper:]' '[:lower:]')"
  if [[ "$actual_hash" != "$expected_hash" ]]; then
    log_err "SHA-256 mismatch for $file_path"
    log_err "  expected: $expected_hash"
    log_err "  actual:   $actual_hash"
    return 1
  fi
  log_info "Verified SHA-256 checksum for $(basename "$file_path")."
}

if [[ "$SKIP_MODEL" -eq 0 ]]; then
  if [[ -n "$MODEL_URL" ]]; then
    model_filename="$(basename "${MODEL_URL%%\?*}")"
    [[ -z "$model_filename" ]] && model_filename="speech-model.bin"
    model_dest="$MODELS_DIR/$model_filename"

    if [[ -f "$model_dest" && -n "$MODEL_SHA256" ]] && verify_sha256 "$model_dest" "$MODEL_SHA256" 2>/dev/null; then
      log_info "Speech model already present and verified at $model_dest."
    else
      log_info "Downloading speech model (~480 MB) to $model_dest..."
      if command -v curl >/dev/null 2>&1; then
        curl -fL --progress-bar "$MODEL_URL" -o "${model_dest}.part"
      elif command -v wget >/dev/null 2>&1; then
        wget -q --show-progress "$MODEL_URL" -O "${model_dest}.part"
      else
        "$VENV_PY" -c '
import sys, urllib.request
urllib.request.urlretrieve(sys.argv[1], sys.argv[2])
' "$MODEL_URL" "${model_dest}.part"
      fi
      mv "${model_dest}.part" "$model_dest"
      verify_sha256 "$model_dest" "$MODEL_SHA256"
    fi
  else
    log_info "No CLIPGRID_MODEL_URL provided; first run of 'python -m app.server' will download the ~480 MB speech model if not cached."
  fi
fi

# 8. Final self-check
"$VENV_PY" -c '
import sqlite3, platform
print(f"[setup] Self-check OK: Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}")
'

cat <<EOF

[setup] ClipGrid setup complete.

Next steps:
  1. Activate the virtual environment:
       Windows (Git Bash): source .venv/Scripts/activate
       Linux / macOS:      source .venv/bin/activate
  2. Review .env and place local credentials/certs in secrets/ (never commit secrets).
  3. Start ClipGrid:
        python -m app.server
  4. Open http://127.0.0.1:8090 in your browser.
EOF