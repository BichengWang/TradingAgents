# Pass rules for the replay test

Written on January 1, 2027, before any paid run. Later changes are added at the top as dated amendments, and the text below stays as it is.

**Question:** do two prompt changes give forecasts that can be scored and that fall on both sides, without making them worse? [The plan](forecast-selfeval.md) explains why each change is made.

This test can't show that forecasts became more accurate. Only the forward test can.

## What is compared

| Version | Commit | Difference |
|---|---|---|
| K0 | `93a145163` | Today's prompts |
| K1 | `K1_SHA` | K0, with ratings defined against the market and a required horizon of 1–3 months |
| K2 | `K2_SHA` | K1, and both managers see how past ratings turned out |

K2 was planned for the Portfolio Manager alone. We changed that before writing these rules, because the Research Manager decides the side: from October to December the final rating fell on another side in only 31 of 1,916 runs.

Each version decides again on the same 32 October forecasts. It gets the analyst reports and the bull and bear debate saved that day, and no other data. The models are the ones named in each report: `claude-opus-5-5` with `claude-sonnet-5-5`, and `gpt-6-astra` with `gpt-6.1-sol`. Settings match the launchers: five rounds of risk debate, effort `xhigh` for Claude and `max` for GPT. Each version answers once per forecast.

K2 reads a track record with prices through December 31, 2026 (sha256 `TRACK_SHA`). In each replay it uses only results known before that forecast's own date.

## The 32 forecasts

16 per model, at most one per ticker for each model, from analysis dates October 1–29. They come first in the order of `sha256("selfeval-2027-01|<ticker>/<run>")` among published forecasts that have a rating, saved files and 42 later sessions of prices. The selector prints names only, never results.

```
CELLS
```

The list's sha256 is `CELLS_SHA`.

## What we knew when writing this

- October's published ratings: 61% Underweight or Sell for `claude-opus-5-5`, 98% for `gpt-6-astra`.
- October's results as a whole: the rated stocks trailed the market by about 4% on average over 42 sessions.
- That average is why rule 3 removes it. An earlier draft did not, and in simulation it rejected a balanced, harmless version 69% of the time, just for being less bearish.
- Nobody has seen an answer from K1 or K2, or looked up the results of these 32 forecasts.

## Rules

K1 and K2 are each compared with K0. All three rules must pass.

1. **Horizon.** At most 1 of the 32 decisions fails, has no horizon, or has one outside 28 to 93 days.
2. **Two-sided.** The larger side (Buy and Overweight, or Underweight and Sell) is at most 60% of all ratings, Hold included, or at least 15 points below K0's.
3. **No harm.** The change in market-adjusted return after 42 sessions is not below zero by more than noise. For each forecast, take the difference in side (+1, 0 or −1) times the stock's result less the sample's average result. Average that over the forecasts. The rule fails if the average is negative with a one-sided p-value below 5%, with errors grouped by ticker.

`compare report` in `quant-research` (commit `44997dc`) computes all three.

In 4,000 random draws from October's forecasts, a version with random ratings on both sides passed rule 2 every time and rule 3 in 94% of draws. A version that was wrong about every stock always failed rule 3. Smaller harm can slip through: with 32 forecasts, rule 3 only catches losses of about 5.5 points or more.

## Failed runs

- A decision that still has no valid price target or horizon after its one correction counts as failed. It is not repeated.
- Timeouts, rate limits and connection errors are repeated up to twice. After that the decision counts as failed.

## One prepared fix for K1

If K1 fails rule 1 or 2, it gets the matching sentence below and runs once more on the same 32 forecasts. If it fails only rule 3, there is no second try.

- **Rule 1:** the Time Horizon line also says "Write it as a number and weeks or months, nothing else."
- **Rule 2:** the rating scale also says "Across the covered stocks about as many beat the market as trail it, so an Overweight or Underweight needs a reason specific to this stock, not one that applies to every stock."

K2 does not run again after a fix, so it can't be recommended in that case.

## Recommendation

K2 if K1 and K2 both pass. K1, fixed or not, if only K1 passes. Otherwise no change.

We also report, without a pass mark: results by model, the share of Holds, how many forecasts changed side, and what buys earned over sells in the sample.

## Forward test

- On a Saturday, the recommended version forecasts the day production forecasts all its tickers. It covers `SPY QQQ SOXX XBI NVDA AMD ANET ARM MU INTC AVGO SMCI SNDK MRVL QCOM BE GEV CRDO NBIS LITE COHR AMAT ORCL DELL`, with production's models (`claude-opus-5-6` with `claude-sonnet-5-6`) and production's settings. Production's own reports for that day are the other side of each pair.
- Pairs are read at 5, 10, 21 and 42 sessions with the same change as rule 3, plus the six scorecard measures for each version.
- The first read that counts comes when 150 pairs have reached 21 sessions. Weekly pairs overlap in time, so that read is a first sign, not a verdict.

## Budget and stops

120 runs in total. A replay counts as 0.4 and a full run as 1. Paid work waits while production is running, and stops after two login or usage-limit errors in a row.
