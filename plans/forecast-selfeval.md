# Improve forecast accuracy by scoring our own history

![Build, gate, fix, test and decide, with the pass rules and the run budget](forecast-selfeval.svg)

**This session fixes two reasons our forecasts can't be judged, tests both fixes without leaking the future, and starts the one test that can show better accuracy.** It won't prove a gain by itself: new forecasts take one to three months to settle.

## What the history shows

From [the daily evaluation](https://altairworld.com/evaluation) on January 1, 2027:

- **No proven skill.** 550 of 3,432 forecasts have ended. None of the six measures differs clearly from chance.
- **Ratings stopped separating stocks in October.** From October 1 to 29, `gpt-6-astra` rated 98% of its 246 forecasts Underweight or Sell and 1% Buy or Overweight. For `claude-opus-5-5` it was 61% and 5% of 277.
- **The prompt and the score ask different questions.** Agents are asked whether to add to or reduce a position. The evaluation asks whether the stock beat the market. When prices fall, almost everything becomes Underweight.
- **Most forecasts can't be scored yet.** 2,651 are still open and 202 name no horizon. 46% look further ahead than three months.
- **Agents get no scored track record.** The memory log they read holds five entries.

## Who does what

The lead sets the goal, the pass rules and the budget, joins the work and makes the calls. Sub-agents take spikes A to F. Each gets a short brief and its own clone, and returns a one-page finding and a branch. A reviewer reads every branch before it is pushed.

Nobody may change these rules:

1. **The evaluator in `quant-research` is the yardstick.** Agents that change the forecasting pipeline can't change how it scores.
2. **No past date is re-run in full.** News and data vendors now answer differently than they did then. Paid work is either a replay of the final decision, from files saved that day and with the same models, or a full run on today's date.
3. **Pass rules are committed before the first paid run.**
4. **At most 120 runs.** Paid work waits while production is running.
5. **Nothing merges and no PR opens.** Production in `~/my-code/TradingAgents` stays untouched.

## Steps

| Step | Delivers | Done when |
|---|---|---|
| A. Compare tool | Branch Q1 in `quant-research`: scores any forecasts at 5, 10, 21, 42 and 63 sessions, compares two versions on the same forecasts, and exports the track record | It matches the published scorecard, and finds 1,843 rated forecasts at 21 sessions with prices through December 31 |
| B. Replay harness | Branch B1: re-runs Research Manager, Trader, risk debate and Portfolio Manager from saved files | A replay with fake models runs end to end, and a test fails on any data-vendor call |
| C. October collapse | One page: was it the prompt merge, the model switch or the market? `gpt-6-astra` ran before and after the merge | The cause is named with evidence, or the three can't be separated |
| D. Input archive | `plans/pit-input-archive.md`, from the design below | Design and open issues are written, and the size is measured or marked unmeasured |
| Gate | The rating wording, settled from C; the pass rules and the list of 32 forecasts, committed; then a pilot of 2 forecasts | Both October models answer |
| E. Forecast contract | Branch B2: ratings mean "beats or trails the market", and a horizon of 1–3 months is required, with one retry | Tests pass, and a "3-6 months" answer is corrected once |
| F. Track record | Branch B3: the Portfolio Manager sees how ratings did 42 sessions later, cut off at the run date | It is empty when there is too little history, and never uses a result from after the run date |
| G. Replay test | 32 October forecasts in versions K0, K1 and K2 | Every pass rule reads pass or fail |
| H. Forward test | The winning version against production, 24 tickers on the same Saturday. Production's prompts match `main`, so its Saturday reports are the K0 side. A weekly job repeats this, and stays off until the owner turns it on | One run of the job by hand has saved 24 pairs |

A to D run side by side. E and F follow the gate. Every branch must pass the full test suite and the linter.

## Pass rules for the replay test

- **Horizon:** at most 1 of 32 is missing or outside 1–3 months.
- **Two-sided:** the larger side is at most 60% of ratings, or at least 15 points below K0.
- **No harm:** the change in market-adjusted return after 42 sessions, with the sample's average removed, is not below zero by more than noise. This only catches losses of about 5.5 points or more.

If K1 fails, it gets one wording fix written in advance, then the test stops. The recommendation is K2 if K1 and K2 both pass, K1 if only K1 passes, and otherwise no change.

## Runs and time

| Work | Runs | Longest expected time |
|---|---:|---|
| Pilot and replay test | 38.4 | 3 hours |
| Wording retry, if needed | 12.8 | 1 hour |
| Forward test | 24 | 1 hour |
| Unspent | 44.8 | |

A replay counts as 0.4 of a run. The times assume a replay takes no longer than a full run, which took 48–55 minutes on December 28, and that wide batches work as they did on December 26, when all 60 runs per model finished within about 27 minutes of each other. Coding time is not estimated.

## Sub-design: an archive of what agents saw

Future replays should use exactly what the agents saw that day, from a record that no pipeline-editing agent can alter.

```mermaid
flowchart LR
  A[Daily forecast run] -->|every outside answer| B[Recorder, local folder]
  A --> C[Published report with a hash of its inputs]
  B --> D[Uploader outside this repo, can only add]
  D --> E[(Write-once storage)]
  E --> F[Replay from saved answers, no network]
  F --> G[New version]
  G --> H[Evaluator checks hash, dates and model]
  C --> H
```

- **Recorder:** a small switch in this repo, off by default. It saves every data-vendor answer with its arguments, time and hash.
- **Published hash:** each report prints one hash of its inputs, which makes the page a dated public record of them.
- **Storage:** write-once, outside this repo. A separate uploader holds a key that can add files but not change or delete them.
- **Replay:** reads saved answers only. A missing answer fails the replay instead of reaching the network.
- **Evaluator:** accepts a replay only if the model existed on that date, the data was fetched by then, and the hash matches the published one.

This fixes revised vendor data, missing old news and edited records. It does not fix what a model already knows about the period, or hindsight when choosing what to test.

Open issues:

1. **Storage owner.** S3 or Cloudflare R2, in an account Altair owns.
2. Whether Yahoo, Alpha Vantage, StockTwits and Reddit allow storing their data. The storage must stay private.
3. Names in social posts: drop or hash them.
4. Models get retrained or retired, so old forecasts can't always be replayed.
5. A replayed agent may ask for data that was never saved. What to do then is undecided.
6. Any web search added later must be recorded too.
7. Size, cost and how long to keep files are unmeasured.
8. The extra hash line must not break the site's report parser.
9. The 3,432 existing forecasts have no saved inputs, so for them only the final decision can be replayed.
10. The uploader, storage rules and keys must stay out of reach of agents that edit the pipeline.

## Left for the owner

- **Merging:** which of Q1, B1, B2 and B3 to merge. Q1 changes no published score and B1 changes no forecast.
- **Weekly test:** keep it or not. It costs 24 runs a week and needs about six more Saturdays to reach the 150 pairs a first read takes.
- **Product rules:** a stock expected to fall, but by less than its market exposure implies, becomes Overweight. Views longer than three months go away.
- **Archive storage:** who owns it.

## When to stop or change course

- Spike A can't match the published scorecard: stop.
- The budget is used up, or two login or usage-limit errors come in a row: stop paid work and list what did not run.
- Only one October model still answers: take all 32 forecasts from it. If neither does, skip G and let the forward test carry the evidence.
- G is not finished in time on a Saturday: H waits for the next one.
- Production does not run that Saturday: K0 costs 24 more runs, still inside the budget.
