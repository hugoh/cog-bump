"""Runs against the real `cog`, whose behaviour the stub can only assume."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import cog_bump
from tests.conftest import git

pytestmark = pytest.mark.skipif(
    shutil.which("cog") is None, reason="cocogitto is not installed (mise install)"
)

MONOREPO = """\
disable_changelog = true
disable_bump_commit = true
ignore_merge_commits = true
generate_mono_repository_global_tag = false
monorepo_version_separator = "-v"

[monorepo.packages]
a = { path = "a" }
b = { path = "b" }
"""


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BUMP", "CONFIG", "GITHUB_OUTPUT", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PUSH", "false")


def commit(repo: Path, message: str, *args: str) -> None:
    git("commit", "-q", "--allow-empty", "-m", message, *args, cwd=repo)


@pytest.fixture
def released(repo: Path) -> Path:
    """A repo whose HEAD is a feature released as v0.1.0."""
    commit(repo, "chore: init", "--amend")
    commit(repo, "feat: a")
    git("tag", "v0.1.0", cwd=repo)
    return repo


def test_releases_new_commits(released: Path) -> None:
    commit(released, "feat: b")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0", "v0.2.0"}


def test_first_release(repo: Path) -> None:
    commit(repo, "chore: init", "--amend")
    git("tag", "nightly", cwd=repo)
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"nightly", "v0.1.0"}


def test_nothing_to_release_is_not_an_error(released: Path) -> None:
    commit(released, "chore: b")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0"}


def test_rerun_does_not_release_again(released: Path) -> None:
    git("tag", "v0", cwd=released)
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0", "v0.1.0"}


def test_rerun_of_an_older_commit_does_not_release(released: Path) -> None:
    commit(released, "feat: b")
    commit(released, "feat: c")
    git("tag", "v0.2.0", cwd=released)
    git("checkout", "-q", "HEAD~1", cwd=released)
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0", "v0.2.0"}


def test_explicit_level_promotes_a_released_commit(
    released: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BUMP", "major")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0", "v1.0.0"}


def test_rerun_does_not_repeat_an_explicit_level(
    released: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BUMP", "major")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    assert cog_bump.main() == 0
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0", "v1.0.0"}
    assert "start a new run to force a major bump" in capsys.readouterr().out


def test_rerun_still_releases_an_unreleased_commit(
    released: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit(released, "chore: b")
    monkeypatch.setenv("BUMP", "minor")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0", "v0.2.0"}


def test_untracked_file_is_an_error(released: Path) -> None:
    commit(released, "feat: b")
    (released / "stray").touch()
    assert cog_bump.main() == 1
    assert cog_bump.git_tags() == {"v0.1.0"}


def test_nightly_tag_does_not_hide_a_bad_commit(released: Path) -> None:
    commit(released, "oops bad")
    git("tag", "nightly", cwd=released)
    commit(released, "fix: b")
    assert cog_bump.main() == 1
    assert cog_bump.git_tags() == {"nightly", "v0.1.0"}


def test_real_merges_are_ignored_next_to_github_merge_subjects(released: Path) -> None:
    git("checkout", "-q", "-b", "topic", cwd=released)
    commit(released, "feat: b")
    git("checkout", "-q", "main", cwd=released)
    git("merge", "-q", "--no-ff", "-m", "Bring in topic", "topic", cwd=released)
    commit(released, "Merge pull request #1 from me/branch")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == {"v0.1.0", "v0.2.0"}


def test_monorepo(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def change(message: str, *packages: str) -> None:
        for package in packages:
            (repo / package).mkdir(exist_ok=True)
            with (repo / package / "f").open("a") as fh:
                fh.write("x\n")
        git("add", "-A", cwd=repo)
        commit(repo, message)

    commit(repo, "chore: init", "--amend")
    (repo / "cog.toml").write_text(MONOREPO)
    monkeypatch.setenv("CONFIG", "cog.toml")
    change("feat: both", "a", "b")
    first = {"a-v0.1.0", "b-v0.1.0"}
    for _ in range(2):  # the second run is a re-run
        assert cog_bump.main() == 0
        assert cog_bump.git_tags() == first

    change("fix: a", "a")
    assert cog_bump.main() == 0
    assert cog_bump.git_tags() == first | {"a-v0.1.1"}
