#!/usr/bin/env bash
# Source once before workers; replace the cached file only after a full download.
# A value set in the environment or in .env wins, an empty one included.
if [ "${TRADINGAGENTS_TRACK_RECORD+x}" != x ] && ! grep -qs "^TRADINGAGENTS_TRACK_RECORD=" "$ROOT/.env"; then
  record_dir="$ROOT/.tradingagents"
  record_path="$record_dir/track-record.json"
  record_tmp=""
  if mkdir -p "$record_dir" && record_tmp="$(mktemp "$record_path.XXXXXX")" &&
     curl --fail --silent --show-error --location --connect-timeout 5 --max-time 30 \
       "${TRADINGAGENTS_TRACK_RECORD_URL:-https://bichengwang.github.io/quant-research/research/forecast-evaluation/track-record.json}" \
       --output "$record_tmp" && mv -f "$record_tmp" "$record_path"; then
    :
  else
    echo "Warning: could not download track record; using the last copy if available." >&2
  fi
  if [ -n "$record_tmp" ]; then rm -f "$record_tmp"; fi
  export TRADINGAGENTS_TRACK_RECORD=""
  if [ -r "$record_path" ]; then export TRADINGAGENTS_TRACK_RECORD="$record_path"; fi
fi
