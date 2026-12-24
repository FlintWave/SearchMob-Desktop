"""tools/release_checks.py: the tag/version gate and the signing-key controls."""

from __future__ import annotations

import datetime
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.update.support import REPO_ROOT, load_tool

TODAY = datetime.date(2026, 12, 24)


def _repo(tmp_path: Path, version: str = "26.12.01", briefcase: str | None = None) -> Path:
    root = tmp_path / "repo"
    (root / "src" / "searchmob_desktop").mkdir(parents=True)
    (root / "src" / "searchmob_desktop" / "version.py").write_text(f'__version__ = "{version}"\n')
    (root / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndynamic = ["version"]\n\n'
        f'[tool.briefcase]\nversion = "{briefcase or version}"\n\n'
        "[tool.briefcase.app.searchmob_desktop]\nformal_name = 'x'\n"
    )
    return root


@pytest.mark.parametrize("tag", ["v26.12.01", "v26.12.01-rc.3"])
def test_version_gate_accepts_a_matching_tag(tmp_path: Path, tag: str) -> None:
    tool = load_tool("release_checks")
    assert tool.check_version(tag, _repo(tmp_path), TODAY) == "26.12.01"


@pytest.mark.parametrize(
    "tag,match",
    [
        ("26.12.01", "is not vYY"),
        ("v26.12.1", "is not vYY"),
        ("v26.12.01\n", "is not vYY"),
        ("v26.12.01-beta", "is not vYY"),
        ("v\uff12\uff16.12.01", "is not vYY"),  # fullwidth digits
        ("v26.12.02", "does not match"),
    ],
)
def test_version_gate_refuses_bad_tags(tmp_path: Path, tag: str, match: str) -> None:
    tool = load_tool("release_checks")
    with pytest.raises(tool.CheckError, match=match):
        tool.check_version(tag, _repo(tmp_path), TODAY)


def test_version_gate_refuses_a_stale_briefcase_version(tmp_path: Path) -> None:
    """v26.11.02 was tagged while pyproject still said 26.11.01."""
    tool = load_tool("release_checks")
    root = _repo(tmp_path, "26.11.02", briefcase="26.11.01")
    with pytest.raises(tool.CheckError, match="briefcase"):
        tool.check_version("v26.11.02", root, datetime.date(2026, 11, 20))


@pytest.mark.parametrize(
    "tag,ok", [("v27.01.01", True), ("v27.02.01", False), ("v26.10.01", False)]
)
def test_version_gate_checks_the_date(tmp_path: Path, tag: str, ok: bool) -> None:
    tool = load_tool("release_checks")
    root = _repo(tmp_path, tag[1:9])
    if ok:
        tool.check_version(tag, root, TODAY)
    else:
        with pytest.raises(tool.CheckError, match="within a month"):
            tool.check_version(tag, root, TODAY)


def test_version_gate_requires_a_dynamic_project_version(tmp_path: Path) -> None:
    tool = load_tool("release_checks")
    root = _repo(tmp_path)
    text = (root / "pyproject.toml").read_text()
    (root / "pyproject.toml").write_text(text.replace('dynamic = ["version"]', 'version = "1"'))
    with pytest.raises(tool.CheckError, match="dynamic"):
        tool.check_version("v26.12.01", root, TODAY)


def test_version_gate_reads_this_repository(tmp_path: Path) -> None:
    tool = load_tool("release_checks")
    copy = tmp_path / "copy"
    (copy / "src" / "searchmob_desktop").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "pyproject.toml", copy / "pyproject.toml")
    shutil.copy(REPO_ROOT / "src/searchmob_desktop/version.py", copy / "src/searchmob_desktop")
    version = (copy / "src/searchmob_desktop/version.py").read_text().split('"')[1]
    yy, mm = int(version[:2]), int(version[3:5])
    assert tool.check_version(f"v{version}", copy, datetime.date(2000 + yy, mm, 15)) == version


# --- controls -----------------------------------------------------------------------------

REPO = "FlintWave/SearchMob-Desktop"
GOOD_ENV = {
    "name": "release",
    "protection_rules": [
        {"type": "required_reviewers", "reviewers": [{"type": "User", "reviewer": {"id": 1}}]}
    ],
    "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
}
GOOD_POLICIES = {"total_count": 1, "branch_policies": [{"name": "v*", "type": "tag"}]}
GOOD_RULESET = {
    "id": 7,
    "target": "tag",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
    "rules": [{"type": "creation"}, {"type": "update"}, {"type": "deletion"}],
}


def _fetcher(**override: Any) -> Any:
    routes: dict[str, tuple[int, Any]] = {
        f"/repos/{REPO}/environments/release": (200, GOOD_ENV),
        f"/repos/{REPO}/environments/release/deployment-branch-policies": (200, GOOD_POLICIES),
        f"/repos/{REPO}/rulesets?targets=tag&includes_parents=true": (
            200,
            [{"id": 7, "enforcement": "active", "target": "tag"}],
        ),
        f"/repos/{REPO}/rulesets/7": (200, GOOD_RULESET),
    }
    for key, value in override.items():
        routes[{"env": f"/repos/{REPO}/environments/release",
                "policies": f"/repos/{REPO}/environments/release/deployment-branch-policies",
                "ruleset": f"/repos/{REPO}/rulesets/7"}[key]] = value  # fmt: skip
    seen: list[str] = []

    def fetch(path: str) -> tuple[int, Any]:
        seen.append(path)
        return routes.get(path, (404, None))

    fetch.seen = seen  # type: ignore[attr-defined]
    return fetch


def test_controls_pass_when_everything_is_in_place() -> None:
    tool = load_tool("release_checks")
    assert tool.check_controls(REPO, _fetcher(), key_is_repo_secret=False) == []


def test_controls_fail_for_a_repository_secret() -> None:
    tool = load_tool("release_checks")
    problems = tool.check_controls(REPO, _fetcher(), key_is_repo_secret=True)
    assert len(problems) == 1 and "repository" in problems[0]


@pytest.mark.parametrize(
    "override,expect",
    [
        ({"env": (404, None)}, "does not exist"),
        ({"env": (200, {**GOOD_ENV, "protection_rules": []})}, "no required reviewers"),
        (
            {"env": (200, {**GOOD_ENV, "protection_rules": [{"type": "wait_timer"}]})},
            "no required reviewers",
        ),
        ({"env": (200, {**GOOD_ENV, "deployment_branch_policy": None})}, "selected tags"),
        (
            {
                "env": (
                    200,
                    {
                        **GOOD_ENV,
                        "deployment_branch_policy": {
                            "protected_branches": True,
                            "custom_branch_policies": False,
                        },
                    },
                )
            },
            "selected tags",
        ),
        (
            {"policies": (200, {"branch_policies": [{"name": "main", "type": "branch"}]})},
            "allows a branch",
        ),
        ({"policies": (200, {"branch_policies": [{"name": "*", "type": "tag"}]})}, "pattern"),
        ({"policies": (200, {"branch_policies": []})}, "allows no tags"),
        ({"ruleset": (200, {**GOOD_RULESET, "rules": [{"type": "deletion"}]})}, "ruleset"),
        (
            {"ruleset": (200, {**GOOD_RULESET, "enforcement": "evaluate", "target": "branch"})},
            "ruleset",
        ),
        (
            {
                "ruleset": (
                    200,
                    {**GOOD_RULESET, "conditions": {"ref_name": {"include": ["refs/tags/x*"]}}},
                )
            },
            "ruleset",
        ),
    ],
)
def test_controls_fail_without_reviewers_tag_policy_or_ruleset(
    override: dict[str, Any], expect: str
) -> None:
    tool = load_tool("release_checks")
    problems = tool.check_controls(REPO, _fetcher(**override), key_is_repo_secret=False)
    assert any(expect in p for p in problems), problems


def test_controls_refuse_odd_repository_names() -> None:
    tool = load_tool("release_checks")
    with pytest.raises(tool.CheckError):
        tool.check_controls("../x", _fetcher(), key_is_repo_secret=False)
    with pytest.raises(tool.CheckError):
        tool.check_controls("FlintWave/..", _fetcher(), key_is_repo_secret=False)


def test_controls_cli_reports_problems(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tool = load_tool("release_checks")
    monkeypatch.setattr(tool, "github_fetch", lambda token: _fetcher(env=(404, None)))
    monkeypatch.setenv("KEY_IS_REPO_SECRET", "false")
    assert tool.main(["controls", "--repo", REPO]) == 1
    assert "::error::the 'release' environment does not exist" in capsys.readouterr().out
    monkeypatch.setattr(tool, "github_fetch", lambda token: _fetcher())
    assert tool.main(["controls", "--repo", REPO]) == 0
