#!/usr/bin/env bash

set -euo pipefail

###############################################################################
# Configuration
###############################################################################

VERBOSE=0
QUIET=0
JOBS=1
AUTO_FIX=0
STRICT=0
FAST=0
ONLY_CHECKS=""
SKIP_CHECKS=""
KEEP_LOGS=0
# Temporary waiver: Pillow 13.0.0 is latest on PyPI; no fixed wheel yet (review after 2027-01-15).
IGNORE_VULNS="${PIP_AUDIT_IGNORE_VULNS:-CVE-2026-137940,GHSA-rr9w-vmjp-9cg9}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="${AUDIT_LOG_DIR:-${TMPDIR:-/tmp}/clipgrid-audit}"

cd "$REPO_ROOT"

###############################################################################
# Colors
###############################################################################

if [[ -t 1 ]] && [[ -z "${NO_COLOR:-}" ]]; then
    C_RESET=$'\033[0m'
    C_RED=$'\033[31m'
    C_GREEN=$'\033[32m'
    C_YELLOW=$'\033[33m'
    C_BOLD=$'\033[1m'
else
    C_RESET=""
    C_RED=""
    C_GREEN=""
    C_YELLOW=""
    C_BOLD=""
fi

###############################################################################
# Logging & Tracking
###############################################################################

PASSED_LIST=()
WAIVED_LIST=()
WARNED_LIST=()
CURRENT_STEP="initialization"
CURRENT_LOG=""

log() {
    [[ "$QUIET" -eq 1 ]] && return
    echo "$@"
}

verbose() {
    [[ "$VERBOSE" -eq 1 ]] && echo "$@"
}

ok() {
    PASSED_LIST+=("$1")
    [[ "$QUIET" -eq 1 ]] && return
    printf "%s✓%s %s\n" "$C_GREEN" "$C_RESET" "$1"
}

waived() {
    WAIVED_LIST+=("$1")
    [[ "$QUIET" -eq 1 ]] && return
    printf "%s~%s %s\n" "$C_YELLOW" "$C_RESET" "$1"
}

warn() {
    WARNED_LIST+=("$1")
    [[ "$QUIET" -eq 1 ]] && return
    printf "%s!%s %s\n" "$C_YELLOW" "$C_RESET" "$1"
}

fail() {
    printf "%s✗%s %s\n" "$C_RED" "$C_RESET" "$1" >&2
}

on_err() {
    local code=$?
    fail "Audit failed during ${CURRENT_STEP} (exit code ${code})"
    if [[ -n "$CURRENT_LOG" && -f "$CURRENT_LOG" ]]; then
        echo "Saved step log: $CURRENT_LOG" >&2
        if [[ "$CURRENT_STEP" == "Backend Tests" ]]; then
            echo "--- Last 40 lines of Backend Tests log ---" >&2
            tail -n 40 "$CURRENT_LOG" >&2 || true
        fi
    fi
}
trap on_err ERR

###############################################################################
# Help
###############################################################################

print_help() {
cat <<'EOF'
ClipGrid Repository Audit Script

Usage:
  bash scripts/audit.sh [OPTIONS]

Options:
  -v, --verbose             Show commands
  -q, --quiet               Minimal output
  -j, --jobs N              Parallel workers
  --fix                     Apply Ruff & ESLint auto-fixes
  --fast                    Run fast static checks only (ruff,format,mypy,typecheck,lint,test)
  --strict                  Fail if optional tools (bandit, pip-audit, shellcheck) are missing
  --keep-logs               Keep per-step logs even when all checks pass
  --ignore-vuln LIST        Comma-separated CVE/GHSA/PYSEC IDs for pip-audit (or PIP_AUDIT_IGNORE_VULNS)
  --only LIST               Comma-separated checks to run (e.g. ruff,mypy,bandit)
  --skip LIST               Comma-separated checks to skip (e.g. backend,build)
  -h, --help                Show help

Checks:
  secrets       Scan tracked files for accidental API keys / credentials
  ruff          Python linting (ruff check)
  format        Python formatting (ruff format --check)
  mypy          Python static type checking (mypy)
  bandit        Python security static analysis (CWE-312, CWE-918, etc.)
  pip-audit     Python dependency CVE audit
  backend       Backend test suite (tests/run.py)
  typecheck     Frontend TypeScript type check (npm run typecheck)
  lint          Frontend ESLint check (npm run lint)
  test          Frontend unit tests (npm run test — vitest, ui/src/**/*.test.*)
  npm-audit     Frontend dependency vulnerability audit
  build         Frontend production build (npm run build)
  routes        Frontend route smoke test (npm run test:routes; needs Chromium, builds ui/dist if missing)
  shell         Shell script syntax (bash -n) & ShellCheck
  config        Validate JSON and YAML syntax

Examples:
  bash scripts/audit.sh
  bash scripts/audit.sh --fast
  bash scripts/audit.sh --fix
  PIP_AUDIT_IGNORE_VULNS=CVE-2026-137940 bash scripts/audit.sh
  bash scripts/audit.sh --ignore-vuln CVE-2026-137940 --skip backend,build
  bash scripts/audit.sh --only ruff,mypy,bandit,secrets
EOF
}

###############################################################################
# Parse args
###############################################################################

while [[ $# -gt 0 ]]; do
    case "$1" in
        -v|--verbose)
            VERBOSE=1
            shift
            ;;
        -q|--quiet)
            QUIET=1
            shift
            ;;
        -j|--jobs)
            shift
            if [[ $# -eq 0 || ! "$1" =~ ^[1-9][0-9]*$ ]]; then
                echo "--jobs requires positive integer" >&2
                exit 1
            fi
            JOBS="$1"
            shift
            ;;
        --fix)
            AUTO_FIX=1
            shift
            ;;
        --fast)
            FAST=1
            shift
            ;;
        --strict)
            STRICT=1
            shift
            ;;
        --keep-logs)
            KEEP_LOGS=1
            shift
            ;;
        --ignore-vuln)
            shift
            if [[ $# -eq 0 || -z "${1:-}" ]]; then
                echo "--ignore-vuln requires a comma-separated list of advisory IDs" >&2
                exit 1
            fi
            if [[ -n "$IGNORE_VULNS" ]]; then
                IGNORE_VULNS="$IGNORE_VULNS,$1"
            else
                IGNORE_VULNS="$1"
            fi
            shift
            ;;
        --only)
            shift
            ONLY_CHECKS="${1:-}"
            shift
            ;;
        --skip)
            shift
            SKIP_CHECKS="${1:-}"
            shift
            ;;
        -h|--help)
            print_help
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

if [[ "$FAST" -eq 1 && -z "$ONLY_CHECKS" ]]; then
    ONLY_CHECKS="ruff,format,mypy,typecheck,lint,test"
fi

normalize_ignore_vulns() {
    local raw="${1:-}"
    local -a seen=()
    local -a out=()
    local -a _items=()
    local item trimmed existing dup

    IFS=',' read -ra _items <<< "$raw"
    for item in "${_items[@]+"${_items[@]}"}"; do
        trimmed="${item//[[:space:]]/}"
        [[ -n "$trimmed" ]] || continue
        dup=0
        for existing in "${seen[@]+"${seen[@]}"}"; do
            if [[ "$existing" == "$trimmed" ]]; then
                dup=1
                break
            fi
        done
        if [[ "$dup" -eq 0 ]]; then
            seen+=("$trimmed")
            out+=("$trimmed")
        fi
    done

    local IFS=','
    echo "${out[*]+"${out[*]}"}"
}

IGNORE_VULNS="$(normalize_ignore_vulns "$IGNORE_VULNS")"

should_run() {
    local name="$1"
    if [[ -n "$ONLY_CHECKS" ]]; then
        [[ ",$ONLY_CHECKS," == *",$name,"* ]] || return 1
    fi
    if [[ -n "$SKIP_CHECKS" ]]; then
        [[ ",$SKIP_CHECKS," == *",$name,"* ]] && return 1
    fi
    return 0
}

###############################################################################
# Detect Python
###############################################################################

detect_python() {
    local candidates=(
        "$REPO_ROOT/.venv/Scripts/python.exe"
        "$REPO_ROOT/.venv/bin/python"
        python3
        python
    )

    for py in "${candidates[@]}"; do
        if [[ "$py" == */* ]]; then
            [[ -x "$py" ]] || continue
        else
            command -v "$py" >/dev/null 2>&1 || continue
        fi

        if "$py" -c "import sys; exit(0 if sys.version_info >= (3,10) else 1)" >/dev/null 2>&1; then
            echo "$py"
            return 0
        fi
    done

    return 1
}

PYTHON_BIN="$(detect_python)" || {
    echo "Python 3.10+ required" >&2
    exit 1
}

log "Using $($PYTHON_BIN --version) ($PYTHON_BIN)"

has_py_mod() {
    "$PYTHON_BIN" -c "import $1" >/dev/null 2>&1
}

require_or_warn() {
    local label="$1"
    if [[ "$STRICT" -eq 1 ]]; then
        fail "$label (missing in --strict mode)"
        exit 1
    else
        warn "$label (tool not installed, skipped)"
    fi
}

###############################################################################
# Targets
###############################################################################

PY_TARGETS=()
for d in app src tests alembic; do
    [[ -d "$d" ]] && PY_TARGETS+=("$d")
done

MYPY_TARGETS=()
for d in app src; do
    [[ -d "$d" ]] && MYPY_TARGETS+=("$d")
done

has_npm_script() {
    [[ -f ui/package.json ]] && "$PYTHON_BIN" -c "
import json, sys
data = json.load(open('ui/package.json', encoding='utf-8'))
sys.exit(0 if '$1' in data.get('scripts', {}) else 1)
"
}

SHELL_FILES=()
if command -v mapfile >/dev/null 2>&1; then
    mapfile -t SHELL_FILES < <(
        find "$REPO_ROOT" -type f -name "*.sh" -not -path "*/node_modules/*" -not -path "*/.venv/*" 2>/dev/null || true
    )
else
    while IFS= read -r _sh_file; do
        [[ -n "$_sh_file" ]] && SHELL_FILES+=("$_sh_file")
    done < <(
        find "$REPO_ROOT" -type f -name "*.sh" -not -path "*/node_modules/*" -not -path "*/.venv/*" 2>/dev/null || true
    )
fi

###############################################################################
# Helpers
###############################################################################

mkdir -p "$LOG_DIR"
RUN_ID="$(date +%Y%m%d-%H%M%S)-$$"

cleanup_logs() {
    local rc=$?
    if [[ "$rc" -eq 0 && "$KEEP_LOGS" -eq 0 ]]; then
        rm -rf "${LOG_DIR:?}/${RUN_ID}" 2>/dev/null || true
    fi
}
trap cleanup_logs EXIT

run() {
    local title="$1"
    shift
    local slug
    slug="$(printf '%s' "$title" | tr '[:upper:] ' '[:lower:]_' | tr -cs 'a-z0-9_-' '_')"
    local step_dir="${LOG_DIR}/${RUN_ID}"
    mkdir -p "$step_dir"
    CURRENT_LOG="${step_dir}/${slug}.log"
    CURRENT_STEP="$title"

    log ""
    log "${C_BOLD}=== $title ===${C_RESET}"

    if [[ "$VERBOSE" -eq 1 ]]; then
        printf 'CMD: '
        printf '%q ' "$@"
        echo
    fi

    # Tee stdout/stderr so failures preserve full context without losing exit status.
    set +e
    "$@" > >(tee "$CURRENT_LOG") 2> >(tee -a "$CURRENT_LOG" >&2)
    local rc=$?
    set -e
    wait || true

    if [[ "$rc" -ne 0 ]]; then
        return "$rc"
    fi

    ok "$title"
}

###############################################################################
# 1. Secret & Credential Hygiene Scan
###############################################################################

check_secrets() {
    CURRENT_STEP="Secret & Credential Scan"
    log ""
    log "${C_BOLD}=== Secret & Credential Scan ===${C_RESET}"

    if ! command -v git >/dev/null 2>&1 || ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        warn "Secret & Credential Scan (not a git repo, skipped)"
        return
    fi

    local untracked
    untracked="$(git ls-files --others --exclude-standard)"

    local tracked_sensitive
    tracked_sensitive="$({ git ls-files; printf '%s\n' "$untracked"; } | grep -E '(^|/)\.env($|\.)|\.pem$|\.key$|\.secrets\.enc$' | grep -vE '\.env\.(example|sample|template)$' || true)"
    if [[ -n "$tracked_sensitive" ]]; then
        fail "Sensitive files detected (tracked or uncommitted):"
        echo "$tracked_sensitive" >&2
        exit 1
    fi

    local key_pattern='(sk-[a-zA-Z0-9]{20,}|sk-ant-[a-zA-Z0-9\-]{20,}|AIza[0-9A-Za-z\-_]{35}|xai-[a-zA-Z0-9]{20,}|gsk_[a-zA-Z0-9]{20,}|ghp_[a-zA-Z0-9]{36}|AKIA[0-9A-Z]{16})'
    local hits
    hits="$(git grep -nE "$key_pattern" -- ':!tests/*' ':!*.md' || true)"

    local untracked_hits=""
    local file hit
    while IFS= read -r file; do
        [[ -n "$file" ]] || continue
        case "$file" in
            tests/*|*.md) continue ;;
        esac
        hit="$(grep -nEI "$key_pattern" -- "$file" 2>/dev/null || true)"
        [[ -n "$hit" ]] && untracked_hits+="$hit"$'\n'
    done <<< "$untracked"

    if [[ -n "$hits$untracked_hits" ]]; then
        fail "Potential hardcoded API keys found in tracked or uncommitted files:"
        printf '%s%s' "$hits" "$untracked_hits" >&2
        exit 1
    fi

    ok "Secret & Credential Scan"
}

###############################################################################
# 2. Python Lint, Format, Typecheck & Security
###############################################################################

check_fix() {
    if has_py_mod ruff && [[ ${#PY_TARGETS[@]} -gt 0 ]]; then
        run "Ruff Auto Fix" "$PYTHON_BIN" -m ruff check --fix "${PY_TARGETS[@]}"
        run "Ruff Format" "$PYTHON_BIN" -m ruff format "${PY_TARGETS[@]}"
    fi
    if [[ -d ui ]] && has_npm_script "lint:fix"; then
        run "Frontend Lint Fix" npm --prefix ui run lint:fix
    fi
}

check_ruff() {
    if [[ ${#PY_TARGETS[@]} -eq 0 ]]; then
        warn "Ruff Lint (no targets found)"
        return
    fi
    if ! has_py_mod ruff; then
        require_or_warn "Ruff Lint"
        return
    fi
    run "Ruff Lint" "$PYTHON_BIN" -m ruff check "${PY_TARGETS[@]}"
}

check_format() {
    if [[ ${#PY_TARGETS[@]} -eq 0 ]]; then
        warn "Ruff Format Check (no targets found)"
        return
    fi
    if ! has_py_mod ruff; then
        require_or_warn "Ruff Format Check"
        return
    fi
    run "Ruff Format Check" "$PYTHON_BIN" -m ruff format --check "${PY_TARGETS[@]}"
}

check_mypy() {
    if [[ ${#MYPY_TARGETS[@]} -eq 0 ]]; then
        warn "Mypy (no targets found)"
        return
    fi
    if ! has_py_mod mypy; then
        require_or_warn "Mypy"
        return
    fi
    run "Mypy" "$PYTHON_BIN" -m mypy "${MYPY_TARGETS[@]}"
}

check_bandit() {
    if [[ ! -d app ]]; then
        warn "Bandit Security Scan (app/ not found)"
        return
    fi
    if ! has_py_mod bandit; then
        require_or_warn "Bandit Security Scan"
        return
    fi
    run "Bandit Security Scan" "$PYTHON_BIN" -m bandit -r app/ -ll -q
}

check_pip_audit() {
    if ! has_py_mod pip_audit; then
        require_or_warn "Python Dependency Audit (pip-audit)"
        return
    fi

    local -a args=(-m pip_audit)
    if [[ -f requirements.txt ]]; then
        args+=(-r requirements.txt)
    fi

    if [[ -n "$IGNORE_VULNS" ]]; then
        local vuln
        local -a _vulns=()
        IFS=',' read -ra _vulns <<< "$IGNORE_VULNS"
        for vuln in "${_vulns[@]+"${_vulns[@]}"}"; do
            [[ -n "$vuln" ]] && args+=(--ignore-vuln "$vuln")
        done
        waived "pip-audit ignoring: $IGNORE_VULNS"
    fi

    run "Python Dependency Audit (pip-audit)" "$PYTHON_BIN" "${args[@]}"
}

###############################################################################
# 3. Backend Tests
###############################################################################

check_backend() {
    if [[ -f tests/run.py ]]; then
        CLIPGRID_TEST_JOBS="$JOBS" PYTHONUTF8=1 run "Backend Tests" "$PYTHON_BIN" -X utf8 tests/run.py
    else
        warn "Backend Tests (tests/run.py not found)"
    fi
}

###############################################################################
# 4. Frontend Checks
###############################################################################

check_typecheck() {
    [[ -d ui ]] || return 0
    if has_npm_script "typecheck"; then
        run "Frontend Typecheck" npm --prefix ui run typecheck
    elif [[ -f ui/tsconfig.app.json ]]; then
        run "Frontend Typecheck" npm --prefix ui exec -- tsc -b --noEmit
    else
        run "Frontend Typecheck" npm --prefix ui exec -- tsc -p tsconfig.json --noEmit
    fi
}

check_lint() {
    [[ -d ui ]] || return 0
    run "Frontend Lint" npm --prefix ui run lint
}

check_npm_audit() {
    [[ -d ui ]] || return 0
    CURRENT_STEP="Frontend Dependency Audit (npm audit)"
    if npm --prefix ui audit --audit-level=high; then
        ok "Frontend Dependency Audit (npm audit)"
    elif [[ "$STRICT" -eq 1 ]]; then
        fail "Frontend Dependency Audit (npm audit) failed in --strict mode"
        exit 1
    else
        warn "Frontend Dependency Audit (npm audit reported issues or offline, skipped)"
    fi
}

check_build() {
    [[ -d ui ]] || return 0
    run "Frontend Build" npm --prefix ui run build
}

check_test() {
    [[ -d ui ]] || return 0
    if has_npm_script "test"; then
        run "Frontend Unit Tests" npm --prefix ui run test
    else
        warn "Frontend Unit Tests (no test script in ui/package.json)"
    fi
}

check_routes() {
    [[ -d ui ]] || return 0
    if ! has_npm_script "test:routes"; then
        warn "Frontend Route Smoke (no test:routes script in ui/package.json)"
        return
    fi

    local browser="${CHROMIUM_PATH:-}"
    if [[ -z "$browser" ]]; then
        local candidate found
        for candidate in google-chrome-stable google-chrome chromium chrome msedge microsoft-edge chromium-browser \
            /usr/bin/google-chrome /usr/bin/google-chrome-stable /usr/bin/chromium /usr/bin/chromium-browser \
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
            "/c/Program Files/Google/Chrome/Application/chrome.exe" \
            "/c/Program Files (x86)/Google/Chrome/Application/chrome.exe" \
            "/c/Program Files/Microsoft/Edge/Application/msedge.exe" \
            "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"; do
            if [[ "$candidate" == */* ]]; then
                found="$candidate"
                [[ -x "$found" ]] || found=""
            else
                found="$(command -v "$candidate" 2>/dev/null || true)"
            fi
            if [[ -n "$found" ]]; then
                browser="$found"
                break
            fi
        done
    fi
    if [[ -z "$browser" ]]; then
        require_or_warn "Frontend Route Smoke (no Chromium browser found)"
        return
    fi
    export CHROMIUM_PATH="$browser"

    if [[ ! -f ui/dist/index.html ]]; then
        run "Frontend Build (for route smoke)" npm --prefix ui run build
    fi
    run "Frontend Route Smoke" npm --prefix ui run test:routes
}

###############################################################################
# 5. Shell & Config File Syntax Checks
###############################################################################

check_shell() {
    if [[ ${#SHELL_FILES[@]} -eq 0 ]]; then
        warn "Shell Syntax (no .sh files found)"
        return
    fi
    run "Shell Syntax (bash -n)" bash -n "${SHELL_FILES[@]}"

    if command -v shellcheck >/dev/null 2>&1; then
        run "ShellCheck" shellcheck -S warning "${SHELL_FILES[@]}"
    else
        require_or_warn "ShellCheck"
    fi
}

check_config() {
    CURRENT_STEP="Config Syntax (JSON / YAML)"
    log ""
    log "${C_BOLD}=== Config Syntax (JSON / YAML) ===${C_RESET}"

    "$PYTHON_BIN" -c '
import json, pathlib, sys

root = pathlib.Path(".")
skip_dirs = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__"}

bad = []
for p in root.rglob("*.json"):
    if any(part in skip_dirs for part in p.parts):
        continue
    if p.name.startswith("tsconfig"):
        continue
    try:
        json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        bad.append(f"{p}: {e}")

try:
    import yaml
except ImportError:
    yaml = None

if yaml is not None:
    for ext in ("*.yml", "*.yaml"):
        for p in root.rglob(ext):
            if any(part in skip_dirs for part in p.parts):
                continue
            try:
                list(yaml.safe_load_all(p.read_text(encoding="utf-8")))
            except Exception as e:
                bad.append(f"{p}: {e}")

if bad:
    print("\n".join(bad), file=sys.stderr)
    sys.exit(1)
'
    ok "Config Syntax (JSON / YAML)"
}

###############################################################################
# Execute
###############################################################################

START_TIME=$(date +%s)

if [[ "$AUTO_FIX" -eq 1 ]]; then
    check_fix
fi

should_run "secrets"   && check_secrets
should_run "ruff"      && check_ruff
should_run "format"    && check_format
should_run "mypy"      && check_mypy
should_run "bandit"    && check_bandit
should_run "pip-audit" && check_pip_audit
should_run "backend"   && check_backend
should_run "typecheck" && check_typecheck
should_run "lint"      && check_lint
should_run "test"      && check_test
should_run "npm-audit" && check_npm_audit
should_run "build"     && check_build
should_run "routes"    && check_routes
should_run "shell"     && check_shell
should_run "config"    && check_config

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))

###############################################################################
# Summary
###############################################################################

echo
echo "================================================="
echo "${C_GREEN}Audit completed successfully${C_RESET}"
echo "Passed : ${#PASSED_LIST[@]}"
echo "Waived : ${#WAIVED_LIST[@]}"
echo "Skipped: ${#WARNED_LIST[@]}"
echo "Duration: ${DURATION}s"
echo "================================================="
