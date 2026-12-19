#!/usr/bin/env python3
"""Publish GitHub Pages as redirects to the Cloudflare Pages report archive.

GitHub Pages caps a published site at 1 GB, and the report archive outgrew it.
gh-pages stays the archive's Git record and Cloudflare Pages serves it
(scripts/publish_cloudflare.py). GitHub Pages serves the pages-redirects branch
instead: each archived HTML page becomes a small page that sends readers to the
same path on Cloudflare, so old links keep working and the reports stay free
to read. Other paths fall through to 404.html, which redirects by script.

One-time setup, after the first run creates the branch:
  gh api -X PUT repos/BichengWang/TradingAgents/pages \\
    -f 'source[branch]=pages-redirects' -f 'source[path]=/'
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import (  # noqa: E402
    build_publish_site as publisher,
    publish_cloudflare as cloudflare,
    report_workflow as workflow,
)

BRANCH = "pages-redirects"
REMOTE_REF = f"refs/remotes/origin/{BRANCH}"


def git(*args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=publisher.ROOT, env=env, capture_output=True, text=True, check=True
    ).stdout.strip()


def redirect_page(target: str) -> str:
    href = escape(target, quote=True)
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        "<title>TradingAgents reports moved</title>\n"
        f'<link rel="canonical" href="{href}">\n'
        f'<meta http-equiv="refresh" content="0; url={href}">\n'
        f"<script>location.replace({json.dumps(target)} + location.search + location.hash)</script>\n"
        "</head>\n<body>\n"
        f'<p>The TradingAgents reports moved to <a href="{href}">{href}</a>.</p>\n'
        "</body>\n</html>\n"
    )


def not_found_page(base: str) -> str:
    href = escape(base, quote=True)
    # A project site's paths start with the repository name; keep the rest.
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        "<title>TradingAgents reports moved</title>\n"
        "<script>location.replace("
        f"{json.dumps(base)} + location.pathname.split('/').slice(2).join('/')"
        " + location.search + location.hash)</script>\n"
        "</head>\n<body>\n"
        f'<p>The TradingAgents reports moved to <a href="{href}">{href}</a>.</p>\n'
        "</body>\n</html>\n"
    )


def archive_pages(commit: str) -> list[str]:
    """HTML pages of a published gh-pages commit, except its own 404 page."""
    names = git("ls-tree", "-r", "--name-only", "-z", commit).split("\0")
    return sorted(name for name in names if name.endswith(".html") and name != "404.html")


def build(site: Path, pages: list[str], mirror: cloudflare.Mirror) -> None:
    base = f"{mirror.origin}/{mirror.path}/"
    for page in pages:
        path = site / page
        path.parent.mkdir(parents=True, exist_ok=True)
        target = base + quote(page.removesuffix("index.html"), safe="/")
        path.write_text(redirect_page(target), encoding="utf-8")
    (site / "404.html").write_text(not_found_page(base), encoding="utf-8")
    (site / ".nojekyll").touch()


def published_tip() -> str | None:
    """Fetch the redirect branch; None before its first publication."""
    found = subprocess.run(
        ["git", "ls-remote", "--exit-code", "origin", f"refs/heads/{BRANCH}"],
        cwd=publisher.ROOT,
        capture_output=True,
        text=True,
    )
    if found.returncode == 2:
        return None
    if found.returncode:
        raise workflow.WorkflowError(f"Cannot read origin {BRANCH}: {found.stderr.strip()}")
    git("fetch", "--quiet", "origin", f"+refs/heads/{BRANCH}:{REMOTE_REF}")
    return git("rev-parse", "--verify", f"{REMOTE_REF}^{{commit}}")


def publish(mirror: cloudflare.Mirror, commit: str) -> str | None:
    """Push redirects for every page of a gh-pages commit; None when unchanged."""
    sha = git("rev-parse", "--verify", f"{commit}^{{commit}}")
    pages = archive_pages(sha)
    if "index.html" not in pages:
        raise workflow.WorkflowError(f"Published commit {sha[:12]} has no index.html")
    parent = published_tip()
    with tempfile.TemporaryDirectory(prefix="github-redirects-") as tmp:
        site = Path(tmp) / "site"
        build(site, pages, mirror)
        # An isolated index leaves the developer's branch and staged files alone.
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(f"--work-tree={site}", "add", "--all", "--force", "--", ".", env=env)
        tree = git("write-tree", env=env)
    if parent and tree == git("rev-parse", f"{parent}^{{tree}}"):
        print(f"GitHub Pages redirects are current for gh-pages {sha[:12]}.")
        return None
    message = f"Redirect {len(pages):,} pages to {mirror.origin}/{mirror.path}/ (gh-pages {sha[:12]})"
    redirects = git(
        "-c", "user.useConfigOnly=true", "commit-tree", tree,
        *(["-p", parent] if parent else []), "-m", message,
    )
    # A plain push rejects a concurrent publisher instead of overwriting it.
    git("push", "--quiet", "origin", f"{redirects}:refs/heads/{BRANCH}")
    print(f"Published {len(pages):,} GitHub Pages redirects to {mirror.origin}/{mirror.path}/.")
    return redirects


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--commit",
        default="refs/remotes/origin/gh-pages",
        help="Published gh-pages commit to redirect (default: the fetched origin/gh-pages).",
    )
    args = parser.parse_args(argv)
    try:
        publish(cloudflare.load_mirror(), args.commit)
    except (workflow.WorkflowError, OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) else exc
        print(f"error: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
