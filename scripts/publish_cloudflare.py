#!/usr/bin/env python3
"""Deploy a published gh-pages commit to the Cloudflare Pages report archive.

The full site outgrew GitHub Pages' 1 GB published-site limit, so Cloudflare
Pages (no total-size limit) serves it under a path prefix (default
``TradingAgents/``), and altairworld proxies its /TradingAgents/ path to it.
gh-pages stays the Git record and GitHub Pages serves only redirects to this
origin (scripts/publish_github_redirects.py). Nothing is rebuilt: Cloudflare
always serves exactly a published gh-pages commit.

Settings come from the environment, then the project .env:
  CLOUDFLARE_PAGES_PROJECT    Pages project to deploy to (default: tradingagents-reports)
  CLOUDFLARE_PAGES_ORIGIN     public origin of that project
                              (default: https://tradingagents-reports-cep.pages.dev)
  CLOUDFLARE_PAGES_BRANCH     production branch of that project (default: main)
  CLOUDFLARE_PAGES_PATH       path prefix for the site (default: TradingAgents)
  CLOUDFLARE_PAGES_MAX_FILES  per-site file limit (default: 20000, Free plan)
  CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID  Wrangler credentials (or `wrangler login`)
TRADINGAGENTS_WRANGLER overrides the Wrangler command (default: npx --yes wrangler@4).
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import (  # noqa: E402
    build_publish_site as publisher,
    report_workflow as workflow,
)

DEFAULT_PROJECT = "tradingagents-reports"
# *.pages.dev names are global, so Cloudflare suffixed this project's host.
DEFAULT_ORIGIN = "https://tradingagents-reports-cep.pages.dev"
DEFAULT_BRANCH = "main"
DEFAULT_PATH = "TradingAgents"
DEFAULT_WRANGLER = "npx --yes wrangler@4"
DEFAULT_MAX_FILES = 20_000
MAX_FILE_BYTES = 25 * 1024 * 1024  # Cloudflare Pages per-file limit
PROJECT_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?")
BRANCH_NAME = re.compile(r"[A-Za-z0-9._/-]+")
PATH_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")
ORIGIN = re.compile(r"https://[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
# Files stage() adds next to the site: _redirects and _headers.
STAGED_FILES = 2


@dataclass(frozen=True)
class Mirror:
    project: str
    origin: str
    branch: str
    path: str
    max_files: int
    wrangler: tuple[str, ...]
    env: dict[str, str]


def load_mirror(environ: Mapping[str, str] | None = None) -> Mirror:
    """Return the Cloudflare Pages archive settings; an empty setting takes its default."""
    environ = os.environ if environ is None else environ
    # Only Cloudflare settings are taken from .env; the environment wins.
    settings = {
        key: value or ""
        for key, value in dotenv_values(publisher.ROOT / ".env").items()
        if key.startswith("CLOUDFLARE_")
    }
    settings.update({key: value for key, value in environ.items() if key.startswith("CLOUDFLARE_")})

    project = settings.get("CLOUDFLARE_PAGES_PROJECT", "").strip() or DEFAULT_PROJECT
    if not PROJECT_NAME.fullmatch(project):
        raise workflow.WorkflowError(
            f"CLOUDFLARE_PAGES_PROJECT={project!r} is not a Cloudflare Pages project name "
            "(lowercase letters, digits and dashes)."
        )
    origin = settings.get("CLOUDFLARE_PAGES_ORIGIN", "").strip().rstrip("/") or DEFAULT_ORIGIN
    if not ORIGIN.fullmatch(origin):
        raise workflow.WorkflowError(
            f"CLOUDFLARE_PAGES_ORIGIN={origin!r} must be an https origin without a path."
        )
    branch = settings.get("CLOUDFLARE_PAGES_BRANCH", "").strip() or DEFAULT_BRANCH
    if not BRANCH_NAME.fullmatch(branch):
        raise workflow.WorkflowError(f"CLOUDFLARE_PAGES_BRANCH={branch!r} is not a branch name.")
    path = settings.get("CLOUDFLARE_PAGES_PATH", "").strip().strip("/") or DEFAULT_PATH
    if not all(PATH_SEGMENT.fullmatch(part) for part in path.split("/")):
        raise workflow.WorkflowError(
            f"CLOUDFLARE_PAGES_PATH={path!r} must be URL path segments such as TradingAgents."
        )
    limit = settings.get("CLOUDFLARE_PAGES_MAX_FILES", "").strip() or str(DEFAULT_MAX_FILES)
    if not limit.isdigit() or int(limit) < 1:
        raise workflow.WorkflowError(
            f"CLOUDFLARE_PAGES_MAX_FILES={limit!r} must be a positive integer."
        )
    wrangler = tuple(shlex.split(environ.get("TRADINGAGENTS_WRANGLER") or DEFAULT_WRANGLER))
    if not wrangler:
        raise workflow.WorkflowError("TRADINGAGENTS_WRANGLER must name a command.")
    env = {**environ, **settings}
    env.setdefault("WRANGLER_SEND_METRICS", "false")
    return Mirror(project, origin, branch, path, int(limit), wrangler, env)


def check_limits(directory: Path, mirror: Mirror, extra_files: int = 0) -> None:
    """Refuse a site that Cloudflare Pages would reject: too many or too large files."""
    files = [path for path in directory.rglob("*") if path.is_file()]
    if len(files) + extra_files > mirror.max_files:
        raise workflow.WorkflowError(
            f"The site has {len(files) + extra_files:,} files, above the Cloudflare Pages "
            f"limit of {mirror.max_files:,}. Raise CLOUDFLARE_PAGES_MAX_FILES on a paid plan."
        )
    oversized = sorted(
        path.relative_to(directory).as_posix()
        for path in files
        if path.stat().st_size > MAX_FILE_BYTES
    )
    if oversized:
        raise workflow.WorkflowError(
            "Cloudflare Pages rejects files over 25 MiB: " + ", ".join(oversized)
        )


def check(mirror: Mirror, site: Path | None = None) -> None:
    """Fail before anything is published if Wrangler cannot start or the site cannot fit."""
    if shutil.which(mirror.wrangler[0], path=mirror.env.get("PATH")) is None:
        raise workflow.WorkflowError(
            f"Cannot run {mirror.wrangler[0]!r} for the Cloudflare Pages archive. "
            "Install Node.js or set TRADINGAGENTS_WRANGLER."
        )
    if site is not None:
        check_limits(site, mirror, STAGED_FILES)


def stage(commit: str, upload: Path, mirror: Mirror) -> str:
    """Extract a gh-pages commit under the mirror path; return the full commit SHA."""
    site = upload.joinpath(*mirror.path.split("/"))
    site.parent.mkdir(parents=True, exist_ok=True)
    sha = publisher.snapshot_published_site(site, commit)
    # The bare project URL lands on the reports instead of a 404.
    (upload / "_redirects").write_text(f"/ /{mirror.path}/ 302\n", encoding="utf-8")
    # Other sites (altairworld's ticker hubs) read the sitemap and reports
    # from the browser, as they did from GitHub Pages.
    (upload / "_headers").write_text(
        f"/{mirror.path}/*\n  Access-Control-Allow-Origin: *\n", encoding="utf-8"
    )
    check_limits(upload, mirror)
    return sha


def deploy(mirror: Mirror, commit: str) -> str:
    """Upload one gh-pages commit as the project's new production deployment."""
    root = publisher.ROOT
    scratch = root / ".tradingagents"
    scratch.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="cloudflare-pages-", dir=scratch) as tmp,
        # Wrangler reads functions/ and wrangler config from its working
        # directory, so run it in an empty directory outside the repository.
        tempfile.TemporaryDirectory(prefix="tradingagents-wrangler-") as cwd,
    ):
        upload = Path(tmp) / "upload"
        upload.mkdir()
        sha = stage(commit, upload, mirror)
        message = subprocess.run(
            ["git", "log", "-1", "--format=%s", sha],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        command = [
            *mirror.wrangler,
            "pages",
            "deploy",
            str(upload),
            "--project-name",
            mirror.project,
            "--branch",
            mirror.branch,
            "--commit-hash",
            sha,
            "--commit-message",
            message or "Publish trading reports",
            # The upload is exactly this commit, never a dirty work tree.
            "--commit-dirty=false",
        ]
        if subprocess.run(command, cwd=cwd, env=mirror.env).returncode:
            raise workflow.WorkflowError(
                f"Wrangler could not deploy to Cloudflare Pages project {mirror.project!r}."
            )
    return sha


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--commit",
        default="refs/remotes/origin/gh-pages",
        help="Published gh-pages commit to deploy (default: the fetched origin/gh-pages).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Only validate the settings (and --site, if given); deploy nothing.",
    )
    parser.add_argument(
        "--site",
        type=Path,
        help="With --check, a compiled site that must fit Cloudflare Pages' file limits.",
    )
    args = parser.parse_args(argv)
    if args.site is not None and not args.check:
        parser.error("--site requires --check")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        mirror = load_mirror()
        check(mirror, args.site)
        if args.check:
            print(
                f"Cloudflare Pages archive: project {mirror.project}, "
                f"{mirror.origin}/{mirror.path}/"
            )
            return 0
        sha = deploy(mirror, args.commit)
    except (workflow.WorkflowError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"Deployed gh-pages {sha[:12]} to Cloudflare Pages project "
        f"{mirror.project} at /{mirror.path}/."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
