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
| D. Input archive | [`plans/pit-input-archive.md`](pit-input-archive.md) | Design and open issues are written, and the size is measured or marked unmeasured |
| Gate | The rating wording, settled from C; the pass rules and the list of 32 forecasts, committed; then a pilot of 2 forecasts | Both October models answer |
| E. Forecast contract | Branch B2: ratings mean "beats or trails the market", and a horizon of 1–3 months is required, with one retry | Tests pass, and a "3-6 months" answer is corrected once |
| F. Track record | Branch B3: both managers see how ratings did 42 sessions later, cut off at the run date | It is empty when there is too little history, and never uses a result from after the run date |
| G. Replay test | 32 October forecasts in versions K0, K1 and K2 | Every pass rule reads pass or fail |
| H. Forward test | The winning version against production, 24 tickers on the same Saturday. Production's prompts match `main`, so its Saturday reports are the K0 side. A weekly job repeats this, and stays off until the owner turns it on | One run of the job by hand has saved 24 pairs |

A to D run side by side. E and F follow the gate. Every branch must pass the full test suite and the linter.

Spike C changed F: the Research Manager decides the side in 98–99% of runs, so the track record goes to both managers, not only the Portfolio Manager.

## Pass rules for the replay test

In short; [the full rules](forecast-selfeval-rules.md) were committed before the first paid run.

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

A full replay of a past date would need exactly what the agents saw that day, from a record that no pipeline-editing agent can alter. [The archive design](pit-input-archive.md) covers what to record, where to keep it, its measured size and ten open issues. Until it exists, only the final decision of a past run can be replayed.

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
