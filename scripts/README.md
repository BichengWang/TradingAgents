# scripts/

Run TradingAgents analyses and build the report site.

| Script | What it does | Key args |
|--------|--------------|----------|
| `report_workflow.py` | **Main entry.** Reassemble reports, validate `docs/`, and compile `_site`. | `--analysis-date YYYYMMDD`, `--dry-run` |
| `build_publish_site.py` | Merge unpublished local reports with the compiled `gh-pages` history. | `--analysis-date`, `--base-ref`, `--dry-run` |
| `publish_site.sh` | Incrementally publish new reports, preserving prior dates and Git history. | `--analysis-date`, `--build-only`, `--dry-run`, `--cloudflare-only` |
| `publish_cloudflare.py` | Deploy a published `gh-pages` commit to the Cloudflare Pages report archive. | `--commit`, `--check`, `--site` |
| `publish_github_redirects.py` | Point every GitHub Pages page at the same path on the Cloudflare archive. | `--commit` |
| `run_one.py` | One-ticker headless run (max depth). | `--ticker` (req), `--date` |
| `run_top_tickers.sh` | Parallel run, one Docker container per ticker. | env: `CONCURRENCY`, `TRADINGAGENTS_DATE` |
| `build_reports_site.py` | Lower-level generated Markdown renderer used by `report_workflow.py`. | `--summary-analysis-date`, `--summary-only` |
| `reassemble_complete_reports.py` | Rebuild missing `complete_report.md`. | — |
| `prune_report_headings.py` | Normalize headings across reports. | — |
| `smoke_structured_output.py` | Smoke-test structured-output agents vs. a real LLM. | `provider`, `--deep-model`, `--quick-model` |

Run every ticker missing today's report via the `/run-missing` skill.

## Missing-report launcher mode

`run_missing_today_claude.sh`, `run_missing_today_gemini.sh`, and
`run_missing_today_gpt.sh` use CLIProxyAPI by default. Set one shared variable
to use each provider's direct API instead:

```bash
export TRADINGAGENTS_MODE=direct
bash scripts/run_missing_today_gemini.sh --check-only
bash scripts/run_missing_today_claude.sh --check-only
bash scripts/run_missing_today_gpt.sh --check-only
```

`TRADINGAGENTS_CLAUDE_MODE`, `TRADINGAGENTS_GEMINI_MODE`, and
`TRADINGAGENTS_GPT_MODE` override the shared setting for their own launcher.
Each mode accepts `proxy` or `direct`. Direct mode uses the corresponding
provider API key from the environment or project `.env`.
`TRADINGAGENTS_GEMINI_MODE` also accepts `vertex`: Gemini on Vertex AI, signed
in with `gcloud auth application-default login` and billed to
`GOOGLE_CLOUD_PROJECT` (environment, then `.env`, then gcloud's current
project). `GOOGLE_CLOUD_LOCATION` defaults to `global`, the only location that
serves Gemini 4.
The older `run_all_today.sh` has no proxy/direct selector.

Without ticker arguments, the `run_missing_today_*` and `run_batch_*`
launchers use `DEFAULT_TICKERS` from `default_tickers.sh`: every ticker group
when the run date (`TRADINGAGENTS_DATE`, default today) is a Saturday, otherwise
only `INDEX_TICKERS`.

`run_missing_today_claude.sh` and `run_batch_claude.sh` run the index tickers
(`INDEX_TICKERS` in `default_tickers.sh`) with `claude-fable-5-2` as the deep
model (`run_batch_claude.sh` still defaults to `claude-fable-5-1`) and every
other ticker with `TRADINGAGENTS_DEEP_MODEL` (default
`claude-opus-5-5`). Set `TRADINGAGENTS_INDEX_DEEP_MODEL` to change the index
model; all other settings are shared. Index reports, completion checks, and
locks use the index model's slug. The batch launcher submits the index tickers
as their own run; `status`, `collect`, `retry`, and `wait` without a `RUN_ID`
act on every run of the last submit.

## Incremental releases

Install the documentation dependencies with `python3 -m pip install '.[docs]'`.
Place completed runs in `docs/<TICKER>/<YYYYMMDD>_<MODEL>_<RUN_TIMESTAMP>/`.
Use a new run folder when correcting a published report: existing published
folders are immutable and are skipped, even if their local Markdown changes.

```bash
# Offline preview against the locally cached origin/gh-pages commit:
bash scripts/publish_site.sh --analysis-date 20260923 --dry-run
bash scripts/publish_site.sh --analysis-date 20260923 --build-only

# Fetch the latest deployment, add this date's unpublished runs, and publish:
bash scripts/publish_site.sh --analysis-date 20260923
```

Omit `--analysis-date` to add all unpublished local runs, including backfills.
Each release starts from `gh-pages`, compiles only unpublished runs using the
report workflow, merges daily summaries, ticker indexes and sitemaps, then
checks each historical report page against the published copy. Old assets remain
available for old pages. The homepage and updated ticker hubs link to the
merged history.

After the history check, builds refresh the shared "Browse the live reports"
link within each footer, including on releases with no new runs. Reports
and ticker hubs link to the corresponding `https://altairworld.com/TradingAgents/<TICKER>/`
hub; the homepage links to the index. Links carry `utm_source=tradingagents`,
`utm_medium=referral`, and `utm_campaign=report-footer` (reports and index) or
`hub-footer` (hubs). The `altair-live-link` class lets the altairworld.com proxy
remove these upstream referral links from its own copy.

The normal push extends the prior deployment commit. If another release lands
while building, the push fails safely; rerun to rebuild against that deployment.
Running again after a successful release creates no additional release commit.
`PUBLISH_RETAIN_DATES` only limits which **local** dates to consider; it never
deletes published dates. Every build prints the merged site size and checks
that published article hashes are unchanged. Before pushing, `publish_site.sh`
refuses a site that Cloudflare Pages would reject (see below).

Builds use temporary directories before installing `_site/`. Previous local
previews are kept in `.tradingagents/site-backups/`; these backups accumulate
and can be removed manually once no longer needed. Dry runs leave `_site/` and
`docs/` unchanged. Missing or malformed published history stops the release.

`report_workflow.py` and the pre-commit hook still build from local Markdown
only. Use `publish_site.sh` for releases: it restores historical content from
`gh-pages` even if a local-only build has replaced `_site/`.

All report Markdown under `docs/` is currently gitignored. Incremental releases
preserve published HTML, **not** original Markdown, stage outputs, or raw market
data. Back up those source files separately if you need to rerun analyses.

## Cloudflare Pages archive and GitHub Pages redirects

The published site passed GitHub Pages' 1 GB limit in December 2026 (1.04 GB,
3,400 files, 86% of it report text). Cloudflare Pages has no total-size limit,
so it serves the full archive at
<https://tradingagents-reports-cep.pages.dev/TradingAgents/>, and altairworld.com
proxies its `/TradingAgents/` path to it. `gh-pages` stays the archive's Git
record. GitHub Pages serves the `pages-redirects` branch instead: every archived
page there sends readers to the same path on Cloudflare, so old links keep
working and the reports stay free to read.

Each release pushes `gh-pages`, deploys that commit to Cloudflare (Wrangler
uploads only files Cloudflare does not have yet), and then updates the
redirects, so GitHub never redirects to a page Cloudflare does not serve. A
broken Cloudflare setting, or a site over Cloudflare's file limits, stops the
release before `gh-pages` moves. If the upload or the redirect push fails after
`gh-pages` moved, the script exits non-zero and `--cloudflare-only` retries both.
Unchanged releases create no deployment. Wrangler runs through
`npx --yes wrangler@4` (Node.js required, signed in with `npx wrangler login`
or `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`); set
`TRADINGAGENTS_WRANGLER` to use another command.

| Setting | Default | Meaning |
|---------|---------|---------|
| `CLOUDFLARE_PAGES_PROJECT` | `tradingagents-reports` | Pages project to deploy to |
| `CLOUDFLARE_PAGES_ORIGIN` | `https://tradingagents-reports-cep.pages.dev` | Its public origin, where GitHub Pages redirects |
| `CLOUDFLARE_PAGES_BRANCH` | `main` | The project's production branch |
| `CLOUDFLARE_PAGES_PATH` | `TradingAgents` | Path prefix; keep it equal to the `site_url` path |
| `CLOUDFLARE_PAGES_MAX_FILES` | `20000` | Files per site (Free plan; raise on paid plans) |

Only `CLOUDFLARE_*` keys are read from `.env`; the environment overrides them,
and an empty value takes the default. The release is refused if the site would
exceed the file limit or has a file over 25 MiB. At the 600–850 reports a month
of late 2026, the Free plan's 20,000 files last into late 2028.

`*.pages.dev` names are global, so Cloudflare named the project's host
`tradingagents-reports-cep`. To set up a new project, run
`npx wrangler pages project create <name> --production-branch main --force`,
where `--force` keeps it on Cloudflare Pages instead of Workers. Set
`CLOUDFLARE_PAGES_PROJECT` and `CLOUDFLARE_PAGES_ORIGIN`, then copy the current
site once with `bash scripts/publish_site.sh --cloudflare-only`. After the first
redirect push, point GitHub Pages at the branch:

```bash
gh api -X PUT repos/BichengWang/TradingAgents/pages \
  -f 'source[branch]=pages-redirects' -f 'source[path]=/'
```

## Visitor counter

Every page's footer shows a page-view badge from [hits.sh](https://hits.sh/),
which counts each page load (not unique visitors) on the Cloudflare archive;
GitHub Pages only redirects. Daily statistics are at
<https://hits.sh/bichengwang.github.io/TradingAgents/>. The badge is set in
`docs/stylesheets/extra.css`, which every published page links, so it reaches
historical reports with the next release; delete that rule to remove it.

## Duplicate report protection

All four generation launchers (`run_missing_today_claude.sh`,
`run_missing_today_gemini.sh`, `run_missing_today_gpt.sh`, and `run_all_today.sh`)
skip existing `docs/<TICKER>/<YYYYMMDD>_<DEEP_MODEL_SLUG>_<RUN_DATE>_<RUN_TIME>/`
report folders, using the writer's `YYYYMMDD_HHMMSS` timestamp suffix.
The deep model uses the report writer's normalization (`/`, `:`, and `.` become
`-`). Ticker arguments are uppercased and deduplicated. Different dates, models,
or tickers remain eligible; quick model and proxy/direct mode do not change
this identity.

A shared Python 3 helper holds an OS lock for each report identity while its
worker runs, then waiting launchers recheck `docs/` before generating. A failed
worker that saved no report can be retried. Duplicate skips do not truncate the
original worker log. Lock files live in `.tradingagents/report-locks/`; they
remain on disk but the OS releases their locks when processes exit. Do not
remove lock files while workers are running. These locks coordinate the shell
launchers on one host; standalone CLI invocations do not participate.

`run_all_today.sh` now honors `TRADINGAGENTS_DEEP_MODEL` and
`TRADINGAGENTS_QUICK_MODEL` so its completion check matches the models it runs.
