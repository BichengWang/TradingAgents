#!/usr/bin/env bash
# Run missing reports through CLIProxyAPI or the direct Anthropic API.
# Usage:
#   bash scripts/run_missing_today_claude.sh --check-only
#   bash scripts/run_missing_today_claude.sh NVDA AMD
#   CONCURRENCY=2 bash scripts/run_missing_today_claude.sh
#
# CLIPROXY_API_KEY overrides the client key read from CLIPROXY_CONFIG
# (default: /opt/homebrew/etc/cliproxyapi.conf). This is the proxy client key,
# not the upstream OAuth token. TRADINGAGENTS_LLM_BACKEND_URL overrides the
# default http://127.0.0.1:8317 server root.
# TRADINGAGENTS_DEEP_MODEL / TRADINGAGENTS_QUICK_MODEL must be advertised by
# the proxy. INDEX_TICKERS from default_tickers.sh (SPY, QQQ, ...) run with
# TRADINGAGENTS_INDEX_DEEP_MODEL (default claude-fable-5-2) as their deep model;
# every other setting is shared. --check-only [TICKER ...] probes the selected
# models without generating reports. Direct probes request one output token.
# For the public Anthropic API, set TRADINGAGENTS_MODE=direct and
# ANTHROPIC_API_KEY. The direct API key may also come from the project's .env.
# TRADINGAGENTS_MODE defaults to proxy; TRADINGAGENTS_CLAUDE_MODE overrides it.
# TRADINGAGENTS_OPENAI_REASONING_EFFORT also sets Claude effort (default max).
# TRADINGAGENTS_LLM_RPM controls per-worker request pacing.
# TRADINGAGENTS_MAX_TOKENS overrides the output/reasoning budget. Unset, each
# model gets its SDK maximum (128000 for Claude 5.5) and .env is ignored. IDs
# the SDK does not list borrow their family's limit (claude-fable-5-2 uses
# claude-fable-5); set it only for a new family, which falls back to 4096.
# TRADINGAGENTS_LLM_TIMEOUT sets the per-request timeout (1800s for Claude 5.5).

# Parse the complete body before running; edits during a batch must not shift
# the file positions Bash reads after workers finish. Exit inside this block.
{
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"

# These launchers discover completed runs under this repository's docs/.
# Override stale .env paths so saving and completion checks use the same root.
export TRADINGAGENTS_REPORTS_DIR="$ROOT/docs"

DATE="${TRADINGAGENTS_DATE:-$(date +%F)}"
case "$DATE" in  # cli.main only accepts YYYY-MM-DD; also allow 20261109
  [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) DATE="${DATE:0:4}-${DATE:4:2}-${DATE:6:2}" ;;
  [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
  *) echo "TRADINGAGENTS_DATE must be YYYY-MM-DD or YYYYMMDD, got: $DATE" >&2; exit 1 ;;
esac
DATE_SLUG="${DATE//-/}"                       # 2026-06-01 -> 20260601 (folder prefix)
PROVIDER="anthropic"
MODE="${TRADINGAGENTS_CLAUDE_MODE:-${TRADINGAGENTS_MODE:-proxy}}"
case "$MODE" in
  proxy) BACKEND_URL="${TRADINGAGENTS_LLM_BACKEND_URL:-http://127.0.0.1:8317}" ;;
  direct) BACKEND_URL="${TRADINGAGENTS_LLM_BACKEND_URL:-https://api.anthropic.com}" ;;
  *) echo "TRADINGAGENTS_CLAUDE_MODE/TRADINGAGENTS_MODE must be proxy or direct" >&2; exit 1 ;;
esac
PYTHON=("${TRADINGAGENTS_PYTHON:-$ROOT/.venv/bin/python}")
if ! command -v "${PYTHON[0]}" >/dev/null; then
  if [ "$MODE" = direct ]; then
    PYTHON=(uv run python)
  else
    PYTHON=(python3)
  fi
fi
CHECK_ONLY=0
if [ "${1:-}" = "--check-only" ]; then
  CHECK_ONLY=1
  shift
fi
model_preflight() {
  if [ "$MODE" = proxy ]; then
    # Homebrew leaves an already-running service in place.
    if ! brew services start cliproxyapi; then
      echo "Could not start CLIProxyAPI with Homebrew; proxy preflight aborted." >&2
      return 1
    fi
    # Keep credentials out of worker command-line arguments and log output.
    CLIPROXY_API_KEY="$("${PYTHON[@]}" scripts/claude_proxy.py --key)" || return 1
    export CLIPROXY_API_KEY
    export ANTHROPIC_API_KEY="$CLIPROXY_API_KEY"
    unset ANTHROPIC_AUTH_TOKEN
    # --probe catches an expired Claude login (503 auth_unavailable) or quota
    # cooldown before every worker hits it; /v1/models still lists models then.
    "${PYTHON[@]}" scripts/claude_proxy.py --probe --base-url "$BACKEND_URL" "$@"
  else
    echo "Direct Anthropic API selected."
    "${PYTHON[@]}" -m scripts.anthropic_model_probe --base-url "$BACKEND_URL" "$@"
  fi
}
DEEP_MODEL="${TRADINGAGENTS_DEEP_MODEL:-claude-opus-5-6}"
INDEX_DEEP_MODEL="${TRADINGAGENTS_INDEX_DEEP_MODEL:-claude-opus-5-6}"
QUICK_MODEL="${TRADINGAGENTS_QUICK_MODEL:-claude-sonnet-5-6}"
# xhigh thinking counts against max_tokens: a small .env cap (e.g. 8192) lets
# thinking consume it and return no answer (stop reason: max_tokens). An empty
# export keeps .env from filling it, so the SDK uses each model's maximum.
export TRADINGAGENTS_MAX_TOKENS="${TRADINGAGENTS_MAX_TOKENS-}"
export TRADINGAGENTS_LLM_TIMEOUT="${TRADINGAGENTS_LLM_TIMEOUT:-1800}"

REASONING_EFFORT="${TRADINGAGENTS_OPENAI_REASONING_EFFORT:-xhigh}"
ANALYSTS="${TRADINGAGENTS_ANALYSTS:-market,social,news,fundamentals}"
DEPTH="${TRADINGAGENTS_DEPTH:-5}"
model_slug() {
  local slug="$1"
  slug="${slug//\//-}"
  slug="${slug//:/-}"
  slug="${slug//./-}"
  printf '%s\n' "$slug"
}
MODEL_SLUG="$(model_slug "$DEEP_MODEL")"
INDEX_MODEL_SLUG="$(model_slug "$INDEX_DEEP_MODEL")"
CONCURRENCY="${CONCURRENCY:-100}"
case "$CONCURRENCY" in
  ''|*[!0-9]*|0) echo "CONCURRENCY must be a positive integer" >&2; exit 1 ;;
esac
LOGDIR="${TA_LOGDIR:-/tmp/ta_runlogs}"

source "$ROOT/scripts/default_tickers.sh" || exit 1
ALL_TICKERS=()
if [ "$#" -gt 0 ]; then
  for t in "$@"; do
    ALL_TICKERS+=("$(printf '%s' "$t" | tr '[:lower:]' '[:upper:]')")
  done
else
  ALL_TICKERS=("${DEFAULT_TICKERS[@]}")
fi

# Report identity follows the deep model, so index tickers are checked, locked
# and generated under INDEX_DEEP_MODEL. The custom list may omit INDEX_TICKERS.
is_index_ticker() {
  case " ${INDEX_TICKERS[*]:-} " in
    *" $1 "*) return 0 ;;
  esac
  return 1
}

# --- a ticker is "missing" if it has no docs/<T>/<DATESLUG>_<MODEL_SLUG>_*/ folder ------
missing_tickers() {
  if [ "${#INDEX_RUN[@]}" -gt 0 ]; then
    python3 "$ROOT/scripts/report_guard.py" missing --reports-dir "$ROOT/docs" \
      --date "$DATE" --model "$INDEX_DEEP_MODEL" -- "${INDEX_RUN[@]}" || return 1
  fi
  if [ "${#OTHER_RUN[@]}" -gt 0 ]; then
    python3 "$ROOT/scripts/report_guard.py" missing --reports-dir "$ROOT/docs" \
      --date "$DATE" --model "$DEEP_MODEL" -- "${OTHER_RUN[@]}" || return 1
  fi
}

worker_models() {
  local t
  # One "<TICKER> <DEEP_MODEL>" line per worker; model IDs contain no spaces.
  for t in "$@"; do
    if is_index_ticker "$t"; then
      printf '%s %s\n' "$t" "$INDEX_DEEP_MODEL"
    else
      printf '%s %s\n' "$t" "$DEEP_MODEL"
    fi
  done
}

run_pass() {
  local conc="$1"; shift
  worker_models "$@" | xargs -P"$conc" -I{} bash -c '
      t="${1%% *}"; DEEP_MODEL="${1#* }"; DATE="$2"; LOGDIR="$3"; PROVIDER="$4"; BACKEND_URL="$5"; QUICK_MODEL="$6"; ANALYSTS="$7"; DEPTH="$8"; REASONING_EFFORT="$9"
      TRADINGAGENTS_SENTIMENT_INCLUDE_REDDIT="${TRADINGAGENTS_SENTIMENT_INCLUDE_REDDIT:-0}" \
      TRADINGAGENTS_ANTHROPIC_CACHE=1 \
      TRADINGAGENTS_LLM_PROVIDER="$PROVIDER" \
      TRADINGAGENTS_LLM_BACKEND_URL="$BACKEND_URL" \
      TRADINGAGENTS_DEEP_THINK_LLM="$DEEP_MODEL" \
      TRADINGAGENTS_QUICK_THINK_LLM="$QUICK_MODEL" \
      python3 "$PWD/scripts/report_guard.py" run --reports-dir "$TRADINGAGENTS_REPORTS_DIR" \
        --date "$DATE" --model "$DEEP_MODEL" --ticker "$t" --log "${LOGDIR}/${t}.log" -- \
        uv run python -m cli.main run \
        --ticker "$t" --date "$DATE" \
        --analysts "$ANALYSTS" \
        --depth "$DEPTH" --language English \
        --provider "$PROVIDER" \
        --deep-model "$DEEP_MODEL" --quick-model "$QUICK_MODEL" \
        --anthropic-effort "$REASONING_EFFORT" \
        --checkpoint \
        && echo "[OK $t] $(date +%T)" || echo "[FAIL $t] $(date +%T)"
    ' _ {} "$DATE" "$LOGDIR" "$PROVIDER" "$BACKEND_URL" "$QUICK_MODEL" "$ANALYSTS" "$DEPTH" "$REASONING_EFFORT"
}

# Portable (bash 3.2 / macOS) array-from-lines; sets the named global array.
read_into() {  # read_into ARRAYNAME < input
  local __name="$1" __line
  eval "$__name=()"
  while IFS= read -r __line; do
    [ -n "$__line" ] && eval "$__name+=(\"\$__line\")"
  done
}

# Propagate discovery errors rather than treating a failed check as no work.
collect_missing() {
  local missing
  missing="$(missing_tickers)" || return 1
  read_into "$1" <<< "$missing"
  return 0
}

# Normalize and deduplicate arguments before scheduling parallel workers.
read_into ALL_TICKERS < <(printf '%s\n' "${ALL_TICKERS[@]}" | awk 'NF {t=toupper($0); if (!seen[t]++) print t}')
INDEX_RUN=()
OTHER_RUN=()
for t in "${ALL_TICKERS[@]}"; do
  if is_index_ticker "$t"; then INDEX_RUN+=("$t"); else OTHER_RUN+=("$t"); fi
done
REPORT_GLOB="${DATE_SLUG}_${MODEL_SLUG}_*"
MODEL_LABEL="$MODEL_SLUG"
if [ "${#INDEX_RUN[@]}" -gt 0 ]; then
  REPORT_GLOB="$REPORT_GLOB (index: ${DATE_SLUG}_${INDEX_MODEL_SLUG}_*)"
  MODEL_LABEL="$MODEL_LABEL (index: $INDEX_MODEL_SLUG)"
fi

# --- pass 1: everything missing, at the safe concurrency ------------------
if [ "$CHECK_ONLY" -eq 1 ]; then
  TODO=("${ALL_TICKERS[@]}")
else
  collect_missing TODO || exit 1
fi
if [ "${#TODO[@]}" -eq 0 ]; then
  echo "Nothing to run — all ${#ALL_TICKERS[@]} tickers already have a ${REPORT_GLOB} report."
  exit 0
fi
read_into DEEP_MODELS < <(worker_models "${TODO[@]}" | awk '!seen[$2]++ { print $2 }')
model_preflight "$QUICK_MODEL" "${DEEP_MODELS[@]}" || exit 1
if [ "$CHECK_ONLY" -eq 1 ]; then exit 0; fi
source "$ROOT/scripts/track_record.sh"
mkdir -p "$LOGDIR" || exit 1
echo "Pass 1: ${#TODO[@]} ticker(s) missing for ${DATE} ${MODEL_LABEL}, concurrency=${CONCURRENCY}"
echo "  ${TODO[*]}"
run_pass "$CONCURRENCY" "${TODO[@]}"

# --- final report ---------------------------------------------------------
collect_missing FAILED || exit 1
DONE=$(( ${#ALL_TICKERS[@]} - ${#FAILED[@]} ))
echo "=== DONE: ${DONE}/${#ALL_TICKERS[@]} have a ${REPORT_GLOB} report ==="
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "STILL FAILING (check ${LOGDIR}/<TICKER>.log): ${FAILED[*]}"
  exit 1
fi
exit 0
}
