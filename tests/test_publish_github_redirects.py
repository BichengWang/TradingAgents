"""GitHub Pages redirects to the Cloudflare Pages report archive."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from scripts import (
    build_publish_site as publisher,
    publish_cloudflare as cloudflare,
    publish_github_redirects as redirects,
    report_workflow as workflow,
)

ORIGIN = "https://reports.example"
REPORT = "AAPL/20260909_test-model_20260909_120000/complete_report/index.html"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def publish_pages(repo: Path, site: Path, pages: dict[str, str]) -> str:
    """Push a gh-pages commit holding these files and return its SHA."""
    for relative, text in pages.items():
        (site / relative).parent.mkdir(parents=True, exist_ok=True)
        (site / relative).write_text(text, encoding="utf-8")
    env = {**os.environ, "GIT_INDEX_FILE": str(site.parent / "index")}
    command = ["git", "-C", str(repo), f"--work-tree={site}"]
    subprocess.run([*command, "add", "--all", "--force"], env=env, check=True)
    tree = subprocess.check_output([*command, "write-tree"], env=env, text=True).strip()
    commit = git(repo, "commit-tree", tree, "-m", "Add unpublished trading reports")
    git(repo, "push", "--quiet", "origin", f"+{commit}:refs/heads/gh-pages")
    return commit


@pytest.fixture
def archive(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "--quiet", str(remote)], check=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet")
    git(repo, "config", "user.name", "Publish test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "remote", "add", "origin", str(remote))
    monkeypatch.setattr(publisher, "ROOT", repo)
    commit = publish_pages(repo, tmp_path / "site", {
        "index.html": "<h1>Reports</h1>",
        "404.html": "<h1>Missing</h1>",
        "AAPL/index.html": "<h1>AAPL</h1>",
        "BRK.B^/index.html": "<h1>Odd ticker</h1>",
        REPORT: "<h1>Report</h1>",
        "assets/javascripts/bundle.js": "console.log(1)",
        "sitemap.xml": "<urlset/>",
    })
    mirror = cloudflare.load_mirror({"CLOUDFLARE_PAGES_ORIGIN": ORIGIN})
    return repo, remote, tmp_path / "site", mirror, commit


def published(remote: Path) -> dict[str, str]:
    names = git(remote, "ls-tree", "-r", "--name-only", "pages-redirects").splitlines()
    return {name: git(remote, "show", f"pages-redirects:{name}") for name in names}


def target(page: str) -> tuple[str, str, str]:
    """The refresh, canonical and script targets of one redirect page."""
    soup = BeautifulSoup(page, "html.parser")
    refresh = soup.find("meta", attrs={"http-equiv": "refresh"})["content"]
    return refresh.removeprefix("0; url="), soup.find("link", rel="canonical")["href"], soup.script.string


def test_every_archived_page_redirects_to_the_same_cloudflare_path(archive):
    repo, remote, _, mirror, commit = archive
    first = redirects.publish(mirror, commit)
    assert git(remote, "rev-parse", "pages-redirects") == first
    files = published(remote)
    # Only pages get redirects; other paths fall through to the scripted 404.
    assert sorted(files) == sorted([
        ".nojekyll", "404.html", "AAPL/index.html", "BRK.B^/index.html", "index.html", REPORT,
    ])
    for page, url in {
        "index.html": f"{ORIGIN}/TradingAgents/",
        "AAPL/index.html": f"{ORIGIN}/TradingAgents/AAPL/",
        "BRK.B^/index.html": f"{ORIGIN}/TradingAgents/BRK.B%5E/",
        REPORT: f"{ORIGIN}/TradingAgents/{REPORT.removesuffix('index.html')}",
    }.items():
        refresh, canonical, script = target(files[page])
        assert refresh == canonical == url
        assert script == f'location.replace("{url}" + location.search + location.hash)'
    assert "location.pathname.split('/').slice(2)" in files["404.html"]
    assert f'"{ORIGIN}/TradingAgents/"' in files["404.html"]

    # Unchanged pages publish nothing; the developer's own index stays untouched.
    assert redirects.publish(mirror, commit) is None
    assert git(remote, "rev-parse", "pages-redirects") == first
    assert not (repo / ".git" / "index").exists()


def test_new_reports_extend_the_redirect_history(archive):
    repo, remote, site, mirror, commit = archive
    first = redirects.publish(mirror, commit)
    new_report = "MSFT/20260923_test-model_20260923_120000/complete_report/index.html"
    second_commit = publish_pages(repo, site, {new_report: "<h1>New</h1>"})
    second = redirects.publish(mirror, second_commit)
    assert git(remote, "rev-parse", "pages-redirects^") == first
    assert git(remote, "rev-parse", "pages-redirects") == second
    assert target(published(remote)[new_report])[0] == (
        f"{ORIGIN}/TradingAgents/{new_report.removesuffix('index.html')}"
    )


def test_a_commit_without_a_home_page_is_refused(archive):
    repo, remote, site, mirror, _ = archive
    other = site.parent / "other"
    other.mkdir()
    (other / "page.html").write_text("<h1>Not a site</h1>", encoding="utf-8")
    env = {**os.environ, "GIT_INDEX_FILE": str(site.parent / "other-index")}
    command = ["git", "-C", str(repo), f"--work-tree={other}"]
    subprocess.run([*command, "add", "--all"], env=env, check=True)
    tree = subprocess.check_output([*command, "write-tree"], env=env, text=True).strip()
    commit = git(repo, "commit-tree", tree, "-m", "Not a site")
    with pytest.raises(workflow.WorkflowError, match="no index.html"):
        redirects.publish(mirror, commit)
    assert subprocess.run(
        ["git", "-C", str(remote), "rev-parse", "--verify", "--quiet", "pages-redirects"],
        capture_output=True,
    ).returncode
