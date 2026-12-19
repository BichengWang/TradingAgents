#!/usr/bin/env bash
# Shared default ticker groups for the run_missing_today and batch launchers.
INDEX_TICKERS=(SPY QQQ SOXX XBI)
AI_TICKERS=(NVDA AMD ANET ARM MU INTC AVGO SMCI SNDK MRVL QCOM BE GEV CRDO NBIS LITE COHR AMAT ORCL DELL)
BIG_TICKERS=(CRM MSFT META AAPL GOOGL AMZN TSLA NFLX)
ALPHA_TICKERS=(STRL MKSI KGC LLY UBER TEAM NOW INTU)
CANDIDATES_TICKERS=(TCEHY PDD BABA JD MCD NFLX NKE ADBE TLT UNH NVO U RBLX PYPL LEN LULU TMUS PFE SPGI ZM KKR)

# Saturdays run every group, other days only INDEX_TICKERS. The day is the
# launcher's DATE (YYYY-MM-DD), so a retry of a Saturday run keeps every group.
# Weekday 6 is Saturday; BSD date (macOS) is tried first, then GNU date.
DEFAULT_TICKERS=("${INDEX_TICKERS[@]}")
if [ "$(d="${DATE:-$(date +%F)}"; date -j -f %F "$d" +%u 2>/dev/null || date -d "$d" +%u 2>/dev/null)" = 6 ]; then
  DEFAULT_TICKERS+=("${AI_TICKERS[@]}" "${BIG_TICKERS[@]}" "${ALPHA_TICKERS[@]}" "${CANDIDATES_TICKERS[@]}")
fi
