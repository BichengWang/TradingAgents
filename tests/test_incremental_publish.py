"""Regression coverage for publishing after the original report sources are lost."""

from __future__ import annotations

import gzip
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup

from scripts import (
    build_publish_site as publisher,
    published_history as history,
    report_workflow as workflow,
)
from tests.test_publish_cloudflare import calls, fake_wrangler

REPO_ROOT = Path(__file__).resolve().parents[1]
OLD_RUN = "20260909_test-model_20260909_120000"
NEW_RUN = "20260923_test-model_20260923_120000"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def make_run(docs: Path, ticker: str, folder: str, action: str = "Hold") -> Path:
    run = docs / ticker / folder
    for relative, text in {
        "1_analysts/market.md": "# Synthetic test fixture\n\n**Current Price**: $100\n",
        "3_trading/trader.md": f"**Action**: {action}\n",
        "5_portfolio/decision.md": (
            "**Rating**: Neutral\n\n**Price Target**: $120\n\n"
            "**Time Horizon**: 12 months\n\n**Confidence**: High\n"
        ),
    }.items():
        path = run / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return run


def hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): publisher.digest(path)
        for path in directory.rglob("*")
        if path.is_file()
    }


def commit_site(repo: Path, directory: Path, ref: str = "refs/remotes/origin/gh-pages") -> str:
    index = repo / ".git" / "test-publish-index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    command = ["git", "-C", str(repo), f"--work-tree={directory}"]
    subprocess.run([*command, "read-tree", "--empty"], env=env, check=True)
    subprocess.run([*command, "add", "--all", "--force"], env=env, check=True)
    tree = subprocess.check_output([*command, "write-tree"], env=env, text=True).strip()
    commit = git(repo, "commit-tree", tree, "-m", "Test publication")
    git(repo, "update-ref", ref, commit)
    index.unlink()
    return commit


@pytest.fixture
def publication(tmp_path, monkeypatch):
    pytest.importorskip("mkdocs")
    pytest.importorskip("material")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet")
    git(repo, "config", "user.name", "Publish test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    shutil.copy2(REPO_ROOT / "mkdocs.yml", repo / "mkdocs.yml")
    docs = repo / "docs"
    shutil.copytree(REPO_ROOT / "docs" / "stylesheets", docs / "stylesheets")
    make_run(docs, "AAPL", OLD_RUN)
    make_run(docs, "MSFT", OLD_RUN)
    monkeypatch.setattr(workflow, "DOCS", docs)
    base = repo / "baseline"
    workflow.run_workflow("20260909", allow_na=True, work_root=repo, site_dir=base)
    # A legacy asset must survive a newer theme build as well as the report HTML.
    (base / "assets" / "legacy.js").write_text("legacy asset", encoding="utf-8")
    commit_site(repo, base)
    # Simulate the user's lost source data, keeping only the published HTML.
    shutil.rmtree(docs / "AAPL")
    shutil.rmtree(docs / "MSFT")
    (docs / "index.md").unlink()
    monkeypatch.setattr(publisher, "ROOT", repo)
    monkeypatch.setattr(publisher, "DOCS", docs)
    return repo, docs, base


def build(repo: Path, **kwargs):
    return publisher.build_site(
        analysis_date=kwargs.pop("analysis_date", None),
        retain_dates=kwargs.pop("retain_dates", None),
        site_dir=repo / "_site",
        **kwargs,
    )


def test_new_date_retains_html_only_history_and_rerun_is_noop(publication, monkeypatch):
    repo, docs, base = publication
    make_run(docs, "AAPL", NEW_RUN, "Buy")
    make_run(docs, "NVDA", NEW_RUN)
    # A local edit to an already-published folder must not change its report.
    make_run(docs, "AAPL", OLD_RUN, "Sell")
    source_before = hashes(docs)
    assert build(repo, analysis_date="20260923", retain_dates=1) == ["2026-09-23"]
    output = repo / "_site"
    assert len(history.report_paths(output)) == 4
    for relative in history.report_paths(base):
        assert (output / relative).read_bytes() == (base / relative).read_bytes()
    assert (output / "assets/legacy.js").read_bytes() == b"legacy asset"
    assert hashes(docs) == source_before
    page = history.read_page(output / "index.html")
    assert list(history.daily_sections(page)) == ["2026-09-23", "2026-09-09"]
    assert "4 runs across 3 tickers" in page.get_text()
    assert {a.get_text(strip=True) for a in page.select(".md-tabs__list a")} == {
        "Home",
        "AAPL",
        "MSFT",
        "NVDA",
    }
    history.validate_indexes(output, history.report_paths(output))
    for relative, ticker, campaign in [
        ("index.html", "", "report-footer"),
        ("AAPL/index.html", "AAPL", "hub-footer"),
        ("MSFT/index.html", "MSFT", "hub-footer"),
        (f"AAPL/{NEW_RUN}/complete_report/index.html", "AAPL", "report-footer"),
        (f"MSFT/{OLD_RUN}/complete_report/index.html", "MSFT", "report-footer"),
    ]:
        links = history.read_page(output / relative).select("footer a.altair-live-link")
        assert len(links) == 1
        assert links[0].get_text() == "Browse the live reports"
        target = urlsplit(links[0]["href"])
        assert target.scheme == "https"
        assert target.netloc == "altairworld.com"
        assert target.path == f"/TradingAgents/{ticker + '/' if ticker else ''}"
        assert parse_qs(target.query) == {
            "utm_source": ["tradingagents"],
            "utm_medium": ["referral"],
            "utm_campaign": [campaign],
        }
    assert (
        gzip.decompress((output / "sitemap.xml.gz").read_bytes())
        == (output / "sitemap.xml").read_bytes()
    )
    assert "20260909" in (output / "sitemap.xml").read_text()
    assert "20260923" in (output / "sitemap.xml").read_text()

    commit_site(repo, output)
    before = hashes(output)
    monkeypatch.setattr(
        workflow, "run_workflow", lambda *a, **kw: pytest.fail("Nothing new to compile")
    )
    assert build(repo) == []
    assert hashes(output) == before

    # A style change ships even when no report is new, and reports stay as published.
    style = docs / "stylesheets" / "extra.css"
    style.write_text(style.read_text() + "\n/* restyle */\n", encoding="utf-8")
    assert build(repo) == []
    assert (output / "stylesheets/extra.css").read_bytes() == style.read_bytes()
    changed = {path for path, digest in hashes(output).items() if before.get(path) != digest}
    assert changed == {"stylesheets/extra.css"}


def test_no_new_runs_adds_footer_to_html_only_history(publication):
    repo, docs, base = publication
    # Model a pre-referral deployment whose historical sources are gone.
    original = {}
    pages = history.report_paths(base) | {"index.html", "AAPL/index.html", "MSFT/index.html"}
    for relative in pages:
        path = base / relative
        page = history.read_page(path)
        for link in page.select(".altair-live-link"):
            link.decompose()
        path.write_text(str(page), encoding="utf-8")
        original[path.relative_to(base).as_posix()] = path.read_text(encoding="utf-8")
    commit_site(repo, base)
    assert build(repo) == []
    output = repo / "_site"
    for relative, before in original.items():
        page = history.read_page(output / relative)
        links = page.select("footer a.altair-live-link")
        assert len(links) == 1
        links[0].decompose()
        assert str(page) == before
    before = hashes(output)
    history.refresh_live_links(output)
    assert hashes(output) == before


def test_footer_refresh_preserves_quoted_link_and_crlf_in_report(tmp_path):
    report = tmp_path / "AAPL" / OLD_RUN / "complete_report/index.html"
    report.parent.mkdir(parents=True)
    article = (
        b'<article>\r\n<a class="altair-live-link md-grid" href="other">'
        b'Browse the live reports</a>\r\n</article>'
    )
    original = article + b"<footer></footer>\r\n"
    for path in (report, tmp_path / "AAPL/index.html", tmp_path / "index.html"):
        path.write_bytes(original)
    history.refresh_live_links(tmp_path)
    updated = report.read_bytes()
    assert updated.startswith(article + b'<footer><a class="altair-live-link')
    assert updated.endswith(b"</a></footer>\r\n")
    history.refresh_live_links(tmp_path)
    assert report.read_bytes() == updated


def test_same_date_reruns_models_and_backfills_keep_latest_summary(publication):
    repo, docs, base = publication
    newer = "20260909_test-model_20260909_130000"
    earlier = "20260909_test-model_20260909_110000"
    alternate = "20260909_other-model_20260909_140000"
    for folder, action in [(newer, "Buy"), (earlier, "Sell"), (alternate, "Hold")]:
        make_run(docs, "AAPL", folder, action)
    build(repo)
    output = repo / "_site"
    assert len(history.report_paths(output)) == 5
    rows = history.read_page(output / "index.html").select(".daily-summary-tables tbody tr")
    assert len(rows) == 3  # AAPL's two models, plus the original MSFT.
    aapl = next(row for row in rows if history.summary_key(row) == ("AAPL", "test-model"))
    assert "Buy" in aapl.get_text()
    assert newer in aapl.select_one("a")["href"]
    history.validate_indexes(output, history.report_paths(output))


def test_publication_date_merge_keeps_original_report_url(publication):
    repo, docs, base = publication
    (base / "publication-date-merges.json").write_text('{"2026-09-09":"2026-09-23"}')
    commit_site(repo, base)
    moved = OLD_RUN.replace("20260909_", "20260923_", 1)
    make_run(docs, "AAPL", moved)
    assert build(repo, analysis_date="20260923") == []
    make_run(docs, "AAPL", NEW_RUN)
    assert build(repo, analysis_date="20260923") == ["2026-09-23"]
    published = history.report_paths(repo / "_site")
    assert f"AAPL/{OLD_RUN}/complete_report/index.html" in published
    assert f"AAPL/{NEW_RUN}/complete_report/index.html" in published
    assert f"AAPL/{moved}/complete_report/index.html" not in published


def test_date_filter_leaves_other_unpublished_dates_for_next_release(publication):
    repo, docs, base = publication
    make_run(docs, "AAPL", NEW_RUN)
    backfill = "20260908_test-model_20260923_150000"
    make_run(docs, "MSFT", backfill)
    build(repo, analysis_date="20260923")
    output = repo / "_site"
    assert not (output / "MSFT" / backfill).exists()
    commit_site(repo, output)
    assert build(repo) == ["2026-09-08"]
    assert len(history.report_paths(output)) == 4


def test_over_budget_release_compacts_navigation_and_preserves_articles(publication, monkeypatch):
    def nav_links(html):
        return [
            (a["href"], a.get_text(strip=True))
            for a in BeautifulSoup(html, "html.parser").select("nav a[href]")
        ]

    repo, docs, _ = publication
    make_run(docs, "AAPL", NEW_RUN)
    build(repo)
    output = repo / "_site"
    reports = {path: (output / path).read_bytes() for path in history.report_paths(output)}
    limit = sum(p.stat().st_size for p in output.rglob("*") if p.is_file()) - 1024
    monkeypatch.setattr(publisher, "MAX_SITE_BYTES", limit)
    build(repo)
    assert sum(p.stat().st_size for p in output.rglob("*") if p.is_file()) <= limit
    for path, before in reports.items():
        after = (output / path).read_bytes()
        assert len(after) < len(before)
        assert after.split(b"<article ", 1)[1] == before.split(b"<article ", 1)[1]
        assert publisher.compact_report_navigation(after) == after
        assert nav_links(before) == nav_links(after)
        nested = "nav.md-nav--primary > ul > li.md-nav__item--nested"
        assert BeautifulSoup(before, "html.parser").select(nested)
        assert not BeautifulSoup(after, "html.parser").select(nested)
    history.validate_indexes(output, set(reports))


def test_stylesheet_only_release_enforces_the_same_budget(publication, monkeypatch):
    repo, docs, base = publication
    output = repo / "_site"
    limit = publisher.site_bytes(base)
    monkeypatch.setattr(publisher, "MAX_SITE_BYTES", limit)
    style = docs / "stylesheets/extra.css"
    style.write_bytes(style.read_bytes() + b"\n/* update */\n")
    assert build(repo) == []
    assert publisher.site_bytes(output) <= limit
    assert (output / "stylesheets/extra.css").read_bytes() == style.read_bytes()
    commit_site(repo, output)
    before = hashes(output)
    assert build(repo) == []
    assert hashes(output) == before

    style.write_bytes(b" " * (limit + 1))
    with pytest.raises(workflow.WorkflowError, match="above the .* budget"):
        build(repo)
    assert hashes(output) == before


def test_nav_compaction_preserves_markup_and_skips_preformatted_text():
    tabs = b'<nav class="md-tabs" title="two\n  lines">'
    icon = b'<svg><text>a\n b</text></svg><!-- keep\n formatting -->'
    article = b'<article class="md-content__inner md-typeset"><pre>  a\n  b</pre></article>'
    before = tabs + b'\n   <a href="#one">\n   One\n  </a>' + icon + b'</nav>' + article
    assert publisher.compact_report_navigation(before) == (
        tabs + b' <a href="#one"> One </a>' + icon + b'</nav>' + article
    )
    preformatted = before.replace(icon, b'<pre>  a\n  b</pre>')
    assert publisher.compact_report_navigation(preformatted) == preformatted


def test_compaction_keeps_submenus_with_children_or_other_controls(publication):
    _, _, base = publication
    page = (base / "AAPL" / OLD_RUN / "complete_report/index.html").read_bytes()
    # Limit each example to one known Material group from the actual fixture.
    start = page.index(b'<li class="md-nav__item md-nav__item--nested">')
    end = page.index(b"</li>", start) + len(b"</li>")
    item = page[start:end]
    tabs = b'<nav class="md-tabs">'
    article = publisher.ARTICLE_START + b"</article>"
    for group in (
        item.replace(b"</ul>", b'<li><a href="child/">A child</a></li></ul>'),
        item.replace(b'type="checkbox"', b'type="checkbox" checked'),
        item.replace(b"</div>", b"<button>More</button></div>"),
    ):
        compact = publisher.compact_report_navigation(tabs + group + b"</nav>" + article)
        expected = BeautifulSoup(group, "html.parser")
        actual = BeautifulSoup(compact, "html.parser")
        assert actual.select_one("li.md-nav__item--nested")
        assert [(a.name, a.attrs) for a in expected.li.find_all()] == [
            (a.name, a.attrs) for a in actual.li.find_all()
        ]
    comment = b"<!--" + item + b"-->"
    assert comment in publisher.compact_report_navigation(tabs + comment + b"</nav>" + article)
    assert publisher.compact_report_navigation(tabs + b"</nav>" + article + item).endswith(item)


@pytest.mark.parametrize("failure", ["compile", "size", "index", "article"])
def test_failed_release_preserves_local_site_and_sources(publication, monkeypatch, failure):
    repo, docs, base = publication
    shutil.copytree(base, repo / "_site")
    make_run(docs, "AAPL", NEW_RUN)
    before_site, before_docs = hashes(repo / "_site"), hashes(docs)
    if failure == "compile":

        def fail(*args, **kwargs):
            raise workflow.WorkflowError("Build failed")

        monkeypatch.setattr(workflow, "build_static_site", fail)
    elif failure == "size":
        monkeypatch.setattr(publisher, "MAX_SITE_BYTES", 1)
    elif failure == "article":
        refresh = history.refresh_live_links

        def change_article(site_dir):
            refresh(site_dir)
            old = site_dir / "MSFT" / OLD_RUN / "complete_report/index.html"
            if old.is_file():
                old.write_bytes(old.read_bytes().replace(b"</article>", b"changed</article>"))

        monkeypatch.setattr(history, "refresh_live_links", change_article)
    else:
        (base / "index.html").write_text("<html>unexpected page</html>", encoding="utf-8")
        commit_site(repo, base)
    with pytest.raises(workflow.WorkflowError):
        build(repo)
    assert hashes(repo / "_site") == before_site
    assert hashes(docs) == before_docs


def test_missing_baseline_cannot_replace_existing_preview(publication):
    repo, docs, base = publication
    shutil.copytree(base, repo / "_site")
    make_run(docs, "AAPL", NEW_RUN)
    before = hashes(repo / "_site")
    with pytest.raises(workflow.WorkflowError, match="baseline"):
        build(repo, base_ref="missing-branch")
    assert hashes(repo / "_site") == before


def release_remote(repo: Path) -> tuple[Path, dict[str, str]]:
    """Push the baseline to a bare origin and install the real release scripts."""
    remote = repo.parent / "remote.git"
    subprocess.run(["git", "init", "--bare", "--quiet", str(remote)], check=True)
    git(repo, "remote", "add", "origin", str(remote))
    before = git(repo, "rev-parse", "origin/gh-pages")
    git(repo, "push", "--quiet", "origin", f"{before}:refs/heads/gh-pages")
    for folder in ("scripts", "cli"):
        shutil.copytree(
            REPO_ROOT / folder, repo / folder, ignore=shutil.ignore_patterns("__pycache__")
        )
    # A contributor's own Cloudflare settings must not deploy from the suite.
    env = {key: value for key, value in os.environ.items() if not key.startswith("CLOUDFLARE_")}
    env["PATH"] = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    return remote, env


def test_shell_release_extends_history_and_preserves_main_index(publication):
    repo, docs, base = publication
    remote, env = release_remote(repo)
    before = git(remote, "rev-parse", "gh-pages")
    # Verify release plumbing doesn't change the developer's staged source file.
    (repo / "work.txt").write_text("staged work", encoding="utf-8")
    git(repo, "add", "work.txt")
    index_before = (repo / ".git/index").read_bytes()
    make_run(docs, "AAPL", NEW_RUN)
    command = ["bash", str(repo / "scripts/publish_site.sh"), "--analysis-date", "20260923"]
    shutil.copytree(base, repo / "_site")
    preview_before, docs_before = hashes(repo / "_site"), hashes(docs)
    subprocess.run(
        [*command, "--dry-run"], cwd=repo, env=env, check=True, capture_output=True, text=True
    )
    assert hashes(repo / "_site") == preview_before
    assert hashes(docs) == docs_before
    assert git(remote, "rev-parse", "gh-pages") == before
    subprocess.run(command, cwd=repo, env=env, check=True, capture_output=True, text=True)
    after = git(remote, "rev-parse", "gh-pages")
    assert git(remote, "rev-parse", "gh-pages^") == before
    assert (repo / ".git/index").read_bytes() == index_before
    assert git(remote, "diff", "--name-only", "--diff-filter=D", before, after) == ""
    subprocess.run(command, cwd=repo, env=env, check=True, capture_output=True, text=True)
    assert git(remote, "rev-parse", "gh-pages") == after

    # A second publisher advances the remote just before our push. The script
    # must refuse the stale release instead of erasing that publisher's commit.
    shim_dir = repo.parent / "git-shim"
    shim_dir.mkdir()
    real_git = shutil.which("git")
    shim = shim_dir / "git"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        f"real_git = {real_git!r}\nremote = {str(remote)!r}\n"
        "if sys.argv[1:3] == ['push', 'origin']:\n"
        "    def git(*args):\n"
        "        return subprocess.check_output([real_git, '-C', remote, *args], text=True).strip()\n"
        "    parent = git('rev-parse', 'gh-pages')\n"
        "    tree = git('rev-parse', 'gh-pages^{tree}')\n"
        "    commit = git('-c', 'user.name=Concurrent publisher', '-c', 'user.email=test@example.invalid',\n"
        "                 'commit-tree', tree, '-p', parent, '-m', 'Concurrent release')\n"
        "    git('update-ref', 'refs/heads/gh-pages', commit)\n"
        "sys.exit(subprocess.call([real_git, *sys.argv[1:]]))\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    make_run(docs, "AAPL", "20260923_second-model_20260923_130000")
    race_env = {**env, "PATH": f"{shim_dir}:{env['PATH']}"}
    result = subprocess.run(command, cwd=repo, env=race_env, capture_output=True, text=True)
    assert result.returncode != 0
    assert "rejected" in result.stderr
    assert git(remote, "log", "-1", "--format=%s", "gh-pages") == "Concurrent release"
    assert git(remote, "rev-parse", "gh-pages^") == after
    assert (repo / ".git/index").read_bytes() == index_before


def test_shell_release_mirrors_each_new_commit_to_cloudflare(publication):
    repo, docs, _ = publication
    remote, env = release_remote(repo)
    wrangler, log = fake_wrangler(repo.parent)
    env.update(
        CLOUDFLARE_PAGES_PROJECT="reports",
        TRADINGAGENTS_WRANGLER=wrangler,
        FAKE_WRANGLER_LOG=str(log),
    )

    def publish(*args: str, **settings: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(repo / "scripts/publish_site.sh"), *args],
            cwd=repo,
            env={**env, **settings},
            capture_output=True,
            text=True,
        )

    def deployed() -> list[str]:
        return [call["argv"][call["argv"].index("--commit-hash") + 1] for call in calls(log)]

    make_run(docs, "AAPL", NEW_RUN)
    result = publish("--analysis-date", "20260923")
    assert result.returncode == 0, result.stderr
    first = git(remote, "rev-parse", "gh-pages")
    assert deployed() == [first]
    files = calls(log)[0]["files"]
    assert f"TradingAgents/AAPL/{NEW_RUN}/complete_report/index.html" in files
    assert f"TradingAgents/AAPL/{OLD_RUN}/complete_report/index.html" in files

    # An unchanged gh-pages creates no new deployment either.
    assert publish("--analysis-date", "20260923").returncode == 0
    assert deployed() == [first]

    # A failed upload keeps the gh-pages release and names the retry command.
    make_run(docs, "MSFT", NEW_RUN)
    result = publish("--analysis-date", "20260923", FAKE_WRANGLER_EXIT="1")
    assert result.returncode == 1
    assert "--cloudflare-only" in result.stderr
    second = git(remote, "rev-parse", "gh-pages")
    assert git(remote, "rev-parse", "gh-pages^") == first
    result = publish("--cloudflare-only")
    assert result.returncode == 0, result.stderr
    assert deployed() == [first, second, second]

    # A broken mirror setting stops the release before gh-pages moves.
    make_run(docs, "NVDA", NEW_RUN)
    result = publish("--analysis-date", "20260923", CLOUDFLARE_PAGES_PROJECT="Not A Project")
    assert result.returncode == 1
    assert git(remote, "rev-parse", "gh-pages") == second
    assert deployed() == [first, second, second]
    assert publish("--cloudflare-only", "--dry-run").returncode == 2


def test_summary_backfill_with_relative_link_does_not_replace_newer():
    def table(folder: str, action: str, prefix: str):
        return BeautifulSoup(
            f'<table><tbody><tr><td><a href="{prefix}AAPL/{folder}/complete_report/">AAPL</a>'
            f"</td><td>model</td><td>{action}</td>"
            + "<td>value</td>" * 6
            + "</tr></tbody></table>",
            "html.parser",
        ).table

    old = table("20260909_model_20260909_120000", "Buy", "./")
    new = table("20260909_model_20260909_110000", "Sell", "")
    history.merge_summary(old, new)
    assert "Buy" in old.get_text()
    assert "Sell" not in old.get_text()
