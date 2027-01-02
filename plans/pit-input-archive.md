# Archive what the agents saw

**A replay of a past forecast is only honest if the agents see exactly what they saw that day.** Data vendors revise figures, drop old news and edit articles, so a past date can't be re-run in full today. This design records every outside answer when a forecast is made, keeps the record where nobody who edits the pipeline can change it, and replays from that record alone. One run's inputs measured about 60 KB, or 22 KB compressed, so storage cost is not a constraint.

Status: design only. Nothing here is built.

```mermaid
flowchart LR
  A[Forecast run] -->|every outside answer| B[Recorder, local folder]
  A --> C[Published report with a hash of its inputs]
  B --> D[Uploader outside this repo, add-only key]
  D --> E[(Write-once storage)]
  E --> F[Replay from saved answers, no network]
  F --> G[New version]
  G --> H[Evaluator checks hash, dates and model]
  C --> H
```

## What has to be recorded

Most data passes one router, but five sources do not go through it.

| Source | Where it enters | Through `dataflows/router.py` |
|---|---|---|
| Prices, indicators, statements, insider trades, news, macro, prediction markets | `tradingagents/agents/tools.py` | Yes |
| The same tools in batch mode | `tradingagents/agents/utils/*_tools.py` | No, a second copy of the router in `dataflows/interface.py` |
| StockTwits and Reddit posts | `agents/analysts/sentiment_analyst.py:71-81` | No |
| Company name and sector | `agents/context.py:85-88` | No |
| Prices that settle past decisions | `memory/settlement.py:93-94` | No |
| Post screening, when it is switched on | `agents/post_screen.py:87` | No |

- **Caches sit in front of the vendors:** 15 minutes for prices (`dataflows/vendors/yahoo/ohlcv.py:24`), a day for SEC filings (`sec_edgar.py:42`) and the whole process for company identity. A cached answer is still an input of the run that read it, so the recorder must save what the agent received, not what the vendor sent.
- **No model searches the web by itself today.** The prompts forbid it (`agents/structured.py:46-49`) and no search tool is bound.

## The pieces

1. **Recorder.** A small switch in this repo, off by default (`TRADINGAGENTS_PIT_SPOOL=<folder>`). For each answer it saves a sequence number, the tool, vendor and arguments, the analysis date, the fetch time in UTC, the status, the size, a sha256 hash and the text.
2. **Manifest.** One file per run with the run id, git commit, all settings, tool definitions, a hash of every prompt, the ordered list of answers and the final decision. A root hash covers all of it. Settings must come from the full configuration (`graph/trading_graph.py:186-187`), because the report's own list leaves out effort, temperature and token limits. The model name the provider returned must be added: nothing saves it today.
3. **Published hash.** The report header gains `- Inputs: sha256:<root>`. The published page and its git history then prove on what date these inputs existed. The report index does not read the header, so the line is safe there. The HTML page (`report_html.py:228-249`) and `scripts/reassemble_complete_reports.py` write their own headers and need the line too.
4. **Storage, outside this repo.** Each answer is stored once under its hash, so news and macro data shared by many tickers take no extra space:
   - `pit/v1/blobs/sha256/<aa>/<hash>.zst`
   - `pit/v1/runs/<TICKER>/<run>/manifest.json`
   - `pit/v1/days/<YYYY-MM-DD>/index.jsonl`

   The bucket is write-once: S3 with versioning and Object Lock in compliance mode, or Cloudflare R2 with a bucket lock rule. A separate uploader in a private repo runs after publishing, holds a key that can only add objects, checks the hashes and then clears the local folder.
5. **Replay.** With `TRADINGAGENTS_PIT_REPLAY=<manifest>`, every tool answers from the record, looked up by tool and normalized arguments. A missing answer fails the replay and never reaches the network. Only the LLM endpoint stays reachable.
6. **Evaluator rules, in the scoring repo.** A replay counts only if the model was published on or before the date, every answer was fetched no later than the next day, and the root hash matches the one on the published report.

Build them in this order. The recorder is useful alone, because every day without it is a day that can never be replayed in full.

## Size

Measured on January 1, 2027 for NVDA: one call per tool, compressed with zstandard at level 3.

| Inputs | Raw bytes | Compressed bytes |
|---|---:|---:|
| Statements, profile and insider trades | 24,530 | 7,751 |
| Prices, one indicator and the market snapshot | 18,538 | 7,013 |
| Company identity | 8,945 | 3,677 |
| Company news | 4,593 | 2,195 |
| Global news and prediction markets | 2,834 | 1,309 |
| StockTwits, with no posts in the window | 131 | 122 |
| **Total** | **59,571** | **22,067** |

Not measured: macro series (no API key on the test machine), Reddit (rate-limited) and a StockTwits window with posts.

By arithmetic, a year at 168 runs a week comes to 250–520 MB raw, or 90–190 MB compressed. The range depends on how much is shared between models and how many indicators an analyst asks for. Repeated calls with other arguments add to it.

## What it fixes and what it doesn't

It fixes revised figures, expired news feeds, edited articles, the gap between what a live run and a replay can see, and later edits to the record itself.

It doesn't fix what a model already knows about the period it is asked to forecast, or hindsight in choosing which version to test. The first needs models that existed on the date, or runs on today's date. The second needs pass rules written down before the test.

## Open issues

1. **Storage owner.** S3 or Cloudflare R2, in an account Altair owns. Nobody has set one up.
2. **Vendor terms.** Yahoo, Alpha Vantage, StockTwits, Reddit, FRED and the prediction market may limit storing their data. The bucket stays private; some may allow only derived text.
3. **Personal data.** StockTwits posts carry usernames (`dataflows/vendors/stocktwits.py:151`). Drop or hash them before upload, and decide whether the hash covers the text before or after that.
4. **Model drift.** A model can be retrained or retired under the same name. Saving the returned name shows some changes, but a retired model can't be replayed.
5. **Requests that were never recorded.** An agent picks its own date ranges, indicators and topics, so a new version may ask for something the old one didn't. Failing the run is the safe default. How many failures are acceptable, and whether tools need fixed windows first, is undecided.
6. **Later additions.** Any web search or new data source must go through the recorder, or the leak reopens. A test should fail when one doesn't.
7. **Two routers.** The batch-mode copy should be merged into the main one before the recorder is built, so there is one place to record.
8. **Retention.** Size allows keeping everything. Vendor terms or personal data may not.
9. **No backfill.** The inputs of the 3,432 forecasts made so far were never saved. Only their stage files exist, so for those dates only the final decision can be replayed.
10. **Separation of duty.** The uploader, the bucket rules and the keys must stay outside what agents that edit this pipeline can write. How scheduled jobs hold the key is open.
