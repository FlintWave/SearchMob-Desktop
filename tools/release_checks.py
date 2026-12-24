#!/usr/bin/env python3
"""Checks the release workflow runs before it builds anything (standard library only).

Subcommands:

  version   The tag is vYY.MM.VV (optionally -rc.N), equals every version in the repo, and its
            YY.MM is within a month of today. (The workflow checks separately that the tagged
            commit is on main.)
  controls  The signing key is set up the way the release depends on: not a repository or
            organization secret, and the `release` environment has required reviewers, a
            deployment policy limited to tags, and a ruleset protects v* tags.

`controls` reads the repository's settings with the workflow's GITHUB_TOKEN (permission
`actions: read` is what the environment endpoints need; on a public repository they are readable
by anyone, and rulesets need only read access). It cannot see which actors may bypass a ruleset;
that one stays an owner step.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
ENVIRONMENT = "release"
_TAG_RE = re.compile(r"v(\d{2})\.(\d{2})\.(\d{2})(-rc\.[0-9]+)?", re.ASCII)
_REPO_RE = re.compile(r"[A-Za-z0-9-]+/(?!\.\.?$)[A-Za-z0-9_.-]+", re.ASCII)


class CheckError(Exception):
    pass


# --- version -----------------------------------------------------------------------------------


def check_version(tag: str, root: Path = REPO_ROOT, today: datetime.date | None = None) -> str:
    """Return the version the tag names, or raise `CheckError` saying what does not match."""
    match = _TAG_RE.fullmatch(tag)
    if match is None:
        raise CheckError(f"tag {tag!r} is not vYY.MM.VV or vYY.MM.VV-rc.N")
    want = f"{match.group(1)}.{match.group(2)}.{match.group(3)}"
    source = (root / "src" / "searchmob_desktop" / "version.py").read_text(encoding="utf-8")
    found = re.findall(r'^__version__\s*=\s*"([^"]+)"', source, re.M)
    with (root / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    project = pyproject["project"]
    if project.get("version") is not None or "version" not in project.get("dynamic", []):
        raise CheckError("[project] version must stay dynamic (read from version.py)")
    versions: dict[str, str | None] = {
        "version.py": found[0] if len(found) == 1 else None,
        "[tool.briefcase] version": pyproject["tool"]["briefcase"].get("version"),
    }
    for name, app in pyproject["tool"]["briefcase"].get("app", {}).items():
        if "version" in app:
            versions[f"[tool.briefcase.app.{name}] version"] = app["version"]
    bad = {k: v for k, v in versions.items() if v != want}
    if bad:
        raise CheckError(f"tag {tag} does not match {bad}")
    month = int(match.group(2))
    day = today or datetime.datetime.now(datetime.UTC).date()
    tagged = (2000 + int(match.group(1))) * 12 + month
    current = day.year * 12 + day.month
    if not 1 <= month <= 12 or abs(tagged - current) > 1:
        raise CheckError(f"tag {tag} is not within a month of {day:%y.%m}")
    return want


# --- controls ----------------------------------------------------------------------------------

Fetch = Callable[[str], tuple[int, Any]]


def github_fetch(token: str | None) -> Fetch:
    """GET a GitHub API path; returns (status, parsed JSON or None)."""

    def fetch(path: str) -> tuple[int, Any]:
        request = urllib.request.Request(API + path)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("User-Agent", "release-checks")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, None

    return fetch


def _check_environment(repo: str, fetch: Fetch) -> list[str]:
    problems: list[str] = []
    status, env = fetch(f"/repos/{repo}/environments/{ENVIRONMENT}")
    if status == 404:
        return [f"the {ENVIRONMENT!r} environment does not exist"]
    if status != 200 or not isinstance(env, dict):
        return [f"could not read the {ENVIRONMENT!r} environment (HTTP {status})"]
    rules = env.get("protection_rules") or []
    reviewers = [
        r
        for rule in rules
        if isinstance(rule, dict) and rule.get("type") == "required_reviewers"
        for r in (rule.get("reviewers") or [])
    ]
    if not reviewers:
        problems.append(f"the {ENVIRONMENT!r} environment has no required reviewers")
    policy = env.get("deployment_branch_policy")
    if not isinstance(policy, dict) or policy.get("custom_branch_policies") is not True:
        problems.append(
            f"the {ENVIRONMENT!r} environment does not limit deployments to selected tags"
        )
        return problems
    status, listing = fetch(f"/repos/{repo}/environments/{ENVIRONMENT}/deployment-branch-policies")
    entries = listing.get("branch_policies") if isinstance(listing, dict) else None
    if status != 200 or not isinstance(entries, list):
        problems.append(f"could not read the deployment policies (HTTP {status})")
        return problems
    if not entries:
        problems.append("the deployment policy allows no tags")
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "tag":
            name = entry.get("name") if isinstance(entry, dict) else entry
            problems.append(f"the deployment policy allows a branch ({name!r}); allow only tags")
        elif not str(entry.get("name", "")).startswith("v"):
            problems.append(f"the deployment policy allows tag pattern {entry.get('name')!r}")
    return problems


_TAG_RULES = {"creation", "update", "deletion"}


def _covers_release_tags(conditions: Any) -> bool:
    ref = conditions.get("ref_name") if isinstance(conditions, dict) else None
    include = ref.get("include") if isinstance(ref, dict) else None
    exclude = ref.get("exclude") if isinstance(ref, dict) else None
    if not isinstance(include, list) or exclude:
        return False
    return any(p in ("~ALL", "refs/tags/v*", "refs/tags/*", "refs/tags/**/*") for p in include)


def _check_tag_ruleset(repo: str, fetch: Fetch) -> list[str]:
    status, rulesets = fetch(f"/repos/{repo}/rulesets?targets=tag&includes_parents=true")
    if status != 200 or not isinstance(rulesets, list):
        return [f"could not read the tag rulesets (HTTP {status})"]
    for summary in rulesets:
        if not isinstance(summary, dict) or summary.get("enforcement") != "active":
            continue
        status, ruleset = fetch(f"/repos/{repo}/rulesets/{int(summary['id'])}")
        if status != 200 or not isinstance(ruleset, dict) or ruleset.get("target") != "tag":
            continue
        kinds = {r.get("type") for r in ruleset.get("rules") or [] if isinstance(r, dict)}
        if _TAG_RULES <= kinds and _covers_release_tags(ruleset.get("conditions")):
            return []
    return ["no active tag ruleset restricts creating, updating and deleting v* tags"]


def check_controls(repo: str, fetch: Fetch, *, key_is_repo_secret: bool) -> list[str]:
    """Everything wrong with how the signing key is protected (empty when all is in place)."""
    if not _REPO_RE.fullmatch(repo):
        raise CheckError(f"not a repository name: {repo!r}")
    problems: list[str] = []
    if key_is_repo_secret:
        problems.append(
            "UPDATE_SIGNING_KEY is visible outside the release environment (a repository or"
            " organization secret): delete it there and keep it only in the environment"
        )
    problems += _check_environment(repo, fetch)
    problems += _check_tag_ruleset(repo, fetch)
    return problems


# --- CLI ---------------------------------------------------------------------------------------


def _cmd_version(args: argparse.Namespace) -> int:
    version = check_version(args.tag)
    print(f"tag {args.tag} matches every version ({version}) and the date")
    return 0


def _cmd_controls(args: argparse.Namespace) -> int:
    exposed = os.environ.get("KEY_IS_REPO_SECRET", "").strip().lower() == "true"
    problems = check_controls(
        args.repo, github_fetch(os.environ.get("GITHUB_TOKEN")), key_is_repo_secret=exposed
    )
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        print("See the owner steps in SECURITY.md.", file=sys.stderr)
        return 1
    print("release controls are in place")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("version", help="check the tag against the versions and the date")
    p.add_argument("--tag", required=True)
    p.set_defaults(func=_cmd_version)
    p = sub.add_parser("controls", help="check the signing key's environment and tag ruleset")
    p.add_argument("--repo", required=True, help="owner/name")
    p.set_defaults(func=_cmd_controls)
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CheckError as exc:
        print(f"::error::{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
