# Recover report publishing and preserve the archive

![December 3 release before and after navigation compaction, with the proposed archive origin](publish-site-recovery.svg)

**The December 3 batch fits on GitHub Pages with every ticker link intact.** A full rehearsal published 84 new reports to a local Git remote and produced a 972,192,931-byte site. That leaves 27,807,069 bytes for growth. The long-term hosting decision is still open.

## Why the publisher stopped

The November 29 deployment occupied 996,143,500 bytes. On December 4, MkDocs successfully compiled 84 pending runs across 60 tickers. The publisher then added them to the historical site and hit its 1,000,000,000-byte budget before creating a release commit. GitHub documents a 1 GB limit for the published site. [Published baseline](https://github.com/BichengWang/TradingAgents/commit/2e994f25838ceba370e3a2e9f4eea2ad8a3a3fa2) · [GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)

| Same 2,822-report candidate | Total bytes | Room under budget |
|---|---:|---:|
| Merged before compaction | 1,016,710,717 | 16,710,717 over |
| Original whitespace compaction | 1,011,850,050 | 11,850,050 over |
| Whitespace compaction and flat links for empty ticker menus | **972,192,931** | **27,807,069 free** |

All 84 runs have the same analysis date. Retention selects local inputs and the publisher carries existing pages forward. The optional Cloudflare mirror uploads a commit only after its GitHub push. Starting from local sources alone would also lose coverage. Of the 2,738 historical reports, 1,633 lacked a local directory at the original published path, including redated runs. [Publisher](../scripts/build_publish_site.py) · [History and date aliases](../scripts/published_history.py) · [Mirror](../scripts/publish_cloudflare.py)

## What the recovery changes

Material emits a direct ticker link, a hidden checkbox and an empty submenu for sections containing only the ticker index. The publisher can render that item as a plain link. Readers can still choose any of the same tickers directly from the phone drawer. Desktop tabs, section anchors, populated submenus and custom controls retain their behavior.

Every candidate, including a stylesheet-only update, goes through the size check. Compaction runs when the staged site exceeds budget. The publisher checks historical page hashes after the merge, verifies article hashes after the footer and navigation edits, and installs the preview only after validation. The release still uses a fast-forward push from the pinned published parent. [Publishing instructions](../scripts/README.md)

### Verification on the December backlog

| Check | Result |
|---|---|
| Historical compatibility | All 2,876 baseline paths were present. All 2,738 historical article hashes matched. All 619,806 historical navigation links retained order, destination and label. |
| New reports | A separate build of the 84 new reports matched the final candidate on every article hash and all 15,331 navigation links. |
| Discovery | All 2,822 reports appeared in the sitemap. All 2,903 sitemap locations resolved to candidate files. The compressed and plain sitemaps agreed. |
| Browser navigation | On June and December reports, a 390 px phone drawer opened and keyboard activation reached the ticker hub. At 1,440 px, a section link reached its heading and a desktop tab opened the hub. |
| Repeat release | The first full shell invocation added 84 reports to a local copy of the published branch. The second reported zero additions and kept the same commit. |

For a production release, run the publisher against the latest fetched baseline. Record the new `gh-pages` SHA, confirm GitHub Pages built that exact commit, and compare the live homepage, an old article and a December article against the validated files. A rollback can restore the previous tree as a new child commit. Keep the ordinary release deletion guard in place. [Release script](../scripts/publish_site.sh)

## Where future releases should live

The baseline’s article elements alone occupied about 810 MB. Navigation savings buy time. Choose a host before the remaining 27.8 MB is consumed. The current candidate contains 2,960 files and its largest file is 1,108,829 bytes.

- **Direct Cloudflare Pages** offers the smaller migration if the expected file count fits the plan. The Free limit is 20,000 files per site and 25 MiB per asset. To use it as the primary host, build from an independently retained release snapshot, validate that target’s limits, and upload the candidate directly. The current mirror-only command can only replay a published GitHub commit. [Pages limits](https://developers.cloudflare.com/pages/platform/limits/)
- **R2 with a read-only Worker** is the proposed destination for a continuously growing archive. Confirm the origin hostname, access model, account and request budget before provisioning. Keep the existing Altair reader and its access checks in front of the origin. [R2 Worker API](https://developers.cloudflare.com/r2/api/workers/workers-api-reference/) · [R2 pricing](https://developers.cloudflare.com/r2/pricing/)

For the R2 path, deliver three independently verifiable changes.

1. **Seed and restore.** Export the verified Pages tree, including old assets and date aliases. Store objects by hash and record path, SHA-256, size and MIME type in a versioned manifest. Restore the complete site from that manifest and verify every entry. Back up local Markdown separately if analyses must be reproducible.
2. **Publish and roll back.** Build new runs and affected indexes against one manifest. Upload missing objects, validate links, then conditionally replace the active manifest pointer using its previous ETag. Test interruption, retry and two competing publishers. Roll back by restoring the previous pointer and retaining every object it references. [Conditional writes](https://developers.cloudflare.com/r2/api/workers/workers-api-reference/)
3. **Switch the reader.** Stage the new upstream under `/TradingAgents/`. Verify GET, HEAD, MIME types, directory and explicit index URLs, old and new articles, sitemap hostnames, and anonymous versus authorized views. The reader filters sitemap entries by upstream origin, so the sitemap and `TRADINGAGENTS_REPORTS_ORIGIN` must agree. Prove that a release over 1 GB can be promoted and rolled back there. Then switch the reader, retain existing GitHub bookmarks, and link the GitHub homepage to current releases.
