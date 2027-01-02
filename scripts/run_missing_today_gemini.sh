#!/usr/bin/env bash
# Run missing Gemini reports through CLIProxyAPI (default), Google directly, or Vertex AI.
# Usage:
#   bash scripts/run_missing_today_gemini.sh --check-only
#   bash scripts/run_missing_today_gemini.sh NVDA AMD
#   TRADINGAGENTS_MODE=direct bash scripts/run_missing_today_gemini.sh
#   TRADINGAGENTS_GEMINI_MODE=vertex bash scripts/run_missing_today_gemini.sh
# --check-only verifies model access with a small Gemini request.
# vertex signs in with gcloud Application Default Credentials and bills
# GOOGLE_CLOUD_PROJECT (environment, then .env, then gcloud's current project).
# Gemini 4 is served only from GOOGLE_CLOUD_LOCATION=global, the default.
# TODO: gemini 4 not work yet, use cmd following:
#  TRADINGAGENTS_DEEP_MODEL=gemini-4-neon-xhigh TRADINGAGENTS_QUICK_MODEL=gemini-4-hydrogen-xhigh GOOGLE_API_KEY={YOUR_API_KEY} TRADINGAGENTS_GEMINI_MODE=direct \
#   bash scripts/run_missing_today_gemini.sh

# Parse the complete body before running; edits during a batch must not shift
# the file positions Bash reads after workers finish. Exit inside this block.
{
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"

# Save where this launcher checks for completed reports, overriding .env.
export TRADINGAGENTS_REPORTS_DIR="$ROOT/docs"

DATE="${TRADINGAGENTS_DATE:-$(date +%F)}"
case "$DATE" in  # cli.main only accepts YYYY-MM-DD; also allow 20261109
  [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) DATE="${DATE:0:4}-${DATE:4:2}-${DATE:6:2}" ;;
  [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
  *) echo "TRADINGAGENTS_DATE must be YYYY-MM-DD or YYYYMMDD, got: $DATE" >&2; exit 1 ;;
esac
DATE_SLUG="${DATE//-/}"                       # 2026-06-01 -> 20260601 (folder prefix)
PROVIDER="google"
MODE="${TRADINGAGENTS_GEMINI_MODE:-${TRADINGAGENTS_MODE:-proxy}}"
case "$MODE" in
  proxy)
    BACKEND_URL="${TRADINGAGENTS_LLM_BACKEND_URL:-http://127.0.0.1:8317}"
    DEFAULT_CONCURRENCY=2  # Proxy workers share the upstream model quota.
    DEFAULT_MODEL="gemini-4-neon" ;;
  direct)
    BACKEND_URL="${TRADINGAGENTS_LLM_BACKEND_URL:-https://generativelanguage.googleapis.com}"
    DEFAULT_CONCURRENCY=10
    DEFAULT_MODEL="gemini-4-neon" ;;
  vertex)
    BACKEND_URL="${TRADINGAGENTS_LLM_BACKEND_URL:-}"  # empty: the SDK's Vertex endpoint
    DEFAULT_CONCURRENCY=10
    DEFAULT_MODEL="gemini-4-neon" ;;
  *) echo "TRADINGAGENTS_GEMINI_MODE/TRADINGAGENTS_MODE must be proxy, direct or vertex" >&2; exit 1 ;;
esac
PYTHON="${TRADINGAGENTS_PYTHON:-$ROOT/.venv/bin/python}"
if [ "$MODE" = vertex ]; then
  export GOOGLE_GENAI_USE_VERTEXAI=true
else
  export GOOGLE_GENAI_USE_VERTEXAI=false
fi
CHECK_ONLY=0
if [ "${1:-}" = "--check-only" ]; then
  CHECK_ONLY=1
  shift
fi
dotenv_get() {  # dotenv_get NAME: NAME's value in .env, empty when unset
  "$PYTHON" -c 'import sys; from dotenv import dotenv_values; print(dotenv_values(".env").get(sys.argv[1]) or "")' "$1" 2>/dev/null
}
model_preflight() {
  if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "Python not found: $PYTHON; set TRADINGAGENTS_PYTHON." >&2
    return 1
  fi
  if [ "$MODE" = proxy ]; then
    local service_output
    if ! service_output="$(brew services start cliproxyapi 2>&1)"; then
      echo "Could not start CLIProxyAPI with Homebrew; proxy preflight aborted." >&2
      echo "$service_output" >&2
      return 1
    fi
    CLIPROXY_API_KEY="$("$PYTHON" scripts/claude_proxy.py --key)" || return 1
    export CLIPROXY_API_KEY
    export GOOGLE_API_KEY="$CLIPROXY_API_KEY"
    "$PYTHON" scripts/claude_proxy.py --provider gemini --base-url "$BACKEND_URL" "${MODELS[@]}" || return 1
  elif [ "$MODE" = vertex ]; then
    # Environment first, then .env (the workers would read it too), then gcloud.
    : "${GOOGLE_CLOUD_PROJECT:=$(dotenv_get GOOGLE_CLOUD_PROJECT)}"
    : "${GOOGLE_CLOUD_PROJECT:=$(gcloud config get-value project 2>/dev/null)}"
    : "${GOOGLE_CLOUD_LOCATION:=$(dotenv_get GOOGLE_CLOUD_LOCATION)}"
    export GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-global}"
    if [ -z "${GOOGLE_CLOUD_PROJECT:-}" ]; then
      echo "Vertex AI needs a project: set GOOGLE_CLOUD_PROJECT (environment or .env) or run: gcloud config set project <id>" >&2
      return 1
    fi
    export GOOGLE_CLOUD_PROJECT
    echo "Vertex AI selected: project ${GOOGLE_CLOUD_PROJECT}, location ${GOOGLE_CLOUD_LOCATION}."
  else
    echo "Direct Google API selected."
  fi
  unset GEMINI_API_KEY
  if ! "$PYTHON" -m scripts.gemini_model_probe --mode "$MODE" --base-url "$BACKEND_URL" \
    --thinking-level "$GOOGLE_THINKING_LEVEL" "${MODELS[@]}"; then
    if [ "$MODE" = proxy ]; then
      echo "To check your direct Google key: TRADINGAGENTS_GEMINI_MODE=direct bash scripts/run_missing_today_gemini.sh --check-only" >&2
    fi
    return 1
  fi
}
DEEP_MODEL="${TRADINGAGENTS_DEEP_MODEL:-$DEFAULT_MODEL}"
QUICK_MODEL="${TRADINGAGENTS_QUICK_MODEL:-$DEFAULT_MODEL}"
MODELS=("$DEEP_MODEL")
if [ "$QUICK_MODEL" != "$DEEP_MODEL" ]; then
  MODELS+=("$QUICK_MODEL")
fi
GOOGLE_THINKING_LEVEL="${TRADINGAGENTS_GOOGLE_THINKING_LEVEL:-high}"
# Thinking counts against max_output_tokens: a small .env cap (e.g. 8192) lets
# it consume the budget and cut the decision off (stop reason: MAX_TOKENS).
# An empty export keeps .env from filling it, so the model maximum applies.
export TRADINGAGENTS_MAX_TOKENS="${TRADINGAGENTS_MAX_TOKENS-}"
ANALYSTS="${TRADINGAGENTS_ANALYSTS:-market,social,news,fundamentals}"
DEPTH="${TRADINGAGENTS_DEPTH:-5}"  # the main graph must fit max_recur_limit (100)
model_slug() {
  local slug="$1"
  slug="${slug//\//-}"
  slug="${slug//:/-}"
  slug="${slug//./-}"
  printf '%s\n' "$slug"
}
MODEL_SLUG="$(model_slug "$DEEP_MODEL")"
REPORT_GLOB="${DATE_SLUG}_${MODEL_SLUG}_*"
CONCURRENCY="${CONCURRENCY:-$DEFAULT_CONCURRENCY}"
case "$CONCURRENCY" in
  ''|*[!0-9]*) echo "CONCURRENCY must be a positive integer" >&2; exit 1 ;;
esac
if ! [ "$CONCURRENCY" -gt 0 ] 2>/dev/null; then
  echo "CONCURRENCY must be a positive integer" >&2
  exit 1
fi
if [ "$CHECK_ONLY" -eq 1 ]; then
  model_preflight
  exit $?
fi
source "$ROOT/scripts/track_record.sh"
LOGDIR="${TA_LOGDIR:-/tmp/ta_runlogs/gemini/$DATE_SLUG/$MODEL_SLUG}"
mkdir -p "$LOGDIR" || exit 1

source "$ROOT/scripts/default_tickers.sh"
ALL_TICKERS=()
if [ "$#" -gt 0 ]; then
  for t in "$@"; do
    ALL_TICKERS+=("$(printf '%s' "$t" | tr '[:lower:]' '[:upper:]')")
  done
else
  ALL_TICKERS=("${DEFAULT_TICKERS[@]}")
fi

# --- a ticker is "missing" if it has no docs/<T>/<DATESLUG>_<MODEL_SLUG>_*/ folder ------
missing_tickers() {
  python3 "$ROOT/scripts/report_guard.py" missing --reports-dir "$ROOT/docs" \
    --date "$DATE" --model "$DEEP_MODEL" -- "${ALL_TICKERS[@]}"
}

# --- run one heavy-run pass over a list of tickers ------------------------
# Mirrors the skill.md "heavy run" one-liner, using the native Google provider.
run_pass() {
  local conc="$1"; shift
  printf '%s\n' "$@" | xargs -P"$conc" -I{} bash -c '
      t="$1"; DATE="$2"; LOGDIR="$3"; PROVIDER="$4"; DEEP_MODEL="$5"; QUICK_MODEL="$6"; GOOGLE_THINKING_LEVEL="$7"; ANALYSTS="$8"; DEPTH="$9"; BACKEND_URL="${10}"
      TRADINGAGENTS_SENTIMENT_INCLUDE_REDDIT="${TRADINGAGENTS_SENTIMENT_INCLUDE_REDDIT:-0}" \
      TRADINGAGENTS_LLM_PROVIDER="$PROVIDER" \
      TRADINGAGENTS_LLM_BACKEND_URL="$BACKEND_URL" \
      TRADINGAGENTS_DEEP_THINK_LLM="$DEEP_MODEL" \
      TRADINGAGENTS_QUICK_THINK_LLM="$QUICK_MODEL" \
      TRADINGAGENTS_GOOGLE_THINKING_LEVEL="$GOOGLE_THINKING_LEVEL" \
      python3 "$PWD/scripts/report_guard.py" run --reports-dir "$TRADINGAGENTS_REPORTS_DIR" \
        --date "$DATE" --model "$DEEP_MODEL" --ticker "$t" --log "${LOGDIR}/${t}.log" -- \
        uv run python -m cli.main run \
        --ticker "$t" --date "$DATE" \
        --analysts "$ANALYSTS" \
        --depth "$DEPTH" --language English \
        --provider "$PROVIDER" \
        --deep-model "$DEEP_MODEL" --quick-model "$QUICK_MODEL" \
        --google-thinking-level "$GOOGLE_THINKING_LEVEL" \
        --checkpoint \
        && echo "[OK $t] $(date +%T)" || echo "[FAIL $t] $(date +%T)"
    ' _ {} "$DATE" "$LOGDIR" "$PROVIDER" "$DEEP_MODEL" "$QUICK_MODEL" "$GOOGLE_THINKING_LEVEL" "$ANALYSTS" "$DEPTH" "$BACKEND_URL"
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

# --- pass 1: everything missing, at the safe concurrency ------------------
collect_missing TODO || exit 1
if [ "${#TODO[@]}" -eq 0 ]; then
  echo "Nothing to run — all ${#ALL_TICKERS[@]} tickers already have a ${REPORT_GLOB} report."
  exit 0
fi
model_preflight || exit 1
echo "Logs: $LOGDIR"
echo "Pass 1: ${#TODO[@]} ticker(s) missing for ${DATE} ${MODEL_SLUG}, concurrency=${CONCURRENCY}"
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
