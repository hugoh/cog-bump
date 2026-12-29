from __future__ import annotations

import base64
import http.server
import subprocess
import threading
from pathlib import Path
from typing import ClassVar

import pytest

import cog_bump
from tests.conftest import git

MONOREPO = """\
disable_changelog = true
disable_bump_commit = true
generate_mono_repository_global_tag = false
monorepo_version_separator = "-v"

[monorepo.packages]
asyncgh = { path = "asyncgh" }
repokit = { path = "repokit" }
"""


def read_outputs(path: Path) -> dict[str, str]:
    """Parse the ``name<<DELIM ... DELIM`` blocks GitHub Actions uses."""
    out: dict[str, str] = {}
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        name, _, delim = lines[i].partition("<<")
        i += 1
        body: list[str] = []
        while i < len(lines) and lines[i] != delim:
            body.append(lines[i])
            i += 1
        i += 1
        out[name] = "\n".join(body)
    return out


@pytest.fixture
def github_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "gh_output"
    path.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))
    return path


def _sub_config(repo: Path) -> str:
    (repo / "sub").mkdir()
    (repo / "sub/cog.toml").write_text('tag_prefix = "v"\n')
    return "sub/cog.toml"


def _commit(repo: Path, message: str) -> None:
    git("commit", "-q", "--allow-empty", "-m", message, cwd=repo)


@pytest.mark.parametrize(
    ("bump", "expected"),
    [
        ("auto", "--auto"),
        ("patch", "--patch"),
        ("minor", "--minor"),
        ("major", "--major"),
    ],
)
def test_bump_arg(bump: str, expected: str) -> None:
    assert cog_bump.bump_arg(bump) == expected


def test_nothing_to_release(
    repo: Path, fake_cog: Path, github_output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.delenv("COG_FAKE_TAGS", raising=False)

    assert cog_bump.main() == 0

    outputs = read_outputs(github_output)
    assert outputs == dict.fromkeys(
        ("tag", "tags", "notes", "existing-tag", "existing-tags"), ""
    )


def test_single_tag(
    repo: Path, fake_cog: Path, github_output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.3.0")
    monkeypatch.setenv("COG_FAKE_CHANGELOG", "## v1.3.0\n- feat: thing\n")

    assert cog_bump.main() == 0

    outputs = read_outputs(github_output)
    assert outputs["tag"] == "v1.3.0"
    assert outputs["tags"] == "v1.3.0"
    assert outputs["existing-tag"] == ""
    assert outputs["existing-tags"] == ""
    assert outputs["notes"] == "## v1.3.0\n- feat: thing\n"


def test_changelog_uses_first_tag_and_config(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    argv = tmp_path / "changelog_argv"
    monkeypatch.setenv("COG_FAKE_CHANGELOG_ARGV", str(argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "repokit-v0.3.0,asyncgh-v0.6.0")
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("CONFIG", _sub_config(repo))

    assert cog_bump.main() == 0

    assert argv.read_text().split() == [
        "--config",
        "sub/cog.toml",
        "changelog",
        "--at",
        "asyncgh-v0.6.0",
    ]


def test_monorepo_skips_changelog(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # cocogitto's monorepo changelog isn't filtered by package: every template
    # lists all commits in the range, so a monorepo builds its own notes.
    config = tmp_path / "cog.toml"
    config.write_text('[monorepo.packages]\nrepokit = { path = "repokit" }\n')
    argv = tmp_path / "changelog_argv"
    monkeypatch.setenv("COG_FAKE_CHANGELOG_ARGV", str(argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "repokit-v0.3.1")
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("CONFIG", str(config))

    assert cog_bump.main() == 0

    assert not argv.exists()
    assert read_outputs(github_output)["notes"] == ""


def test_monorepo_multiple_tags(
    repo: Path, fake_cog: Path, github_output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("COG_FAKE_TAGS", "repokit-v0.3.0,asyncgh-v0.6.0")

    assert cog_bump.main() == 0

    outputs = read_outputs(github_output)
    assert outputs["tags"].splitlines() == ["asyncgh-v0.6.0", "repokit-v0.3.0"]
    assert outputs["tag"] == "asyncgh-v0.6.0"


def test_preexisting_tags_are_ignored(
    repo: Path, fake_cog: Path, github_output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git("tag", "asyncgh-v0.5.1", cwd=repo)
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("COG_FAKE_TAGS", "asyncgh-v0.6.0")

    assert cog_bump.main() == 0

    assert read_outputs(github_output)["tags"] == "asyncgh-v0.6.0"


def test_config_is_passed_through(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "feat: next")
    argv = tmp_path / "argv"
    monkeypatch.setenv("COG_FAKE_ARGV", str(argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("CONFIG", _sub_config(repo))

    cog_bump.main()

    assert argv.read_text().split() == ["--config", "sub/cog.toml", "bump", "--auto"]


def test_no_config_uses_bundled(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "feat: next")
    argv = tmp_path / "argv"
    monkeypatch.setenv("COG_FAKE_ARGV", str(argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.delenv("CONFIG", raising=False)

    cog_bump.main()

    assert argv.read_text().split() == [
        "--config",
        cog_bump.bundled_config(),
        "bump",
        "--auto",
    ]


def test_check_failure_blocks_release(
    repo: Path, fake_cog: Path, github_output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("COG_FAKE_CHECK_EXIT", "1")
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")

    assert cog_bump.main() == 1

    assert cog_bump.git_tags() == set()
    assert github_output.read_text() == ""


def test_check_passes_config_through(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "feat: next")
    check_argv = tmp_path / "check_argv"
    monkeypatch.setenv("COG_FAKE_CHECK_ARGV", str(check_argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("CONFIG", _sub_config(repo))

    assert cog_bump.main() == 0

    assert check_argv.read_text().split() == [
        "--config",
        "sub/cog.toml",
        "check",
        "v0.9.0..HEAD",
    ]


def test_check_range_starts_at_package_tag(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A monorepo has only `<package>-v<version>` tags, which `cog check
    # --from-latest-tag` doesn't count: it fails with "unable to get any tag".
    git("tag", "asyncgh-v0.5.0", cwd=repo)
    _commit(repo, "feat: next")
    config = tmp_path / "cog.toml"
    config.write_text(MONOREPO)
    monkeypatch.setenv("CONFIG", str(config))
    check_argv = tmp_path / "check_argv"
    monkeypatch.setenv("COG_FAKE_CHECK_ARGV", str(check_argv))
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0

    assert check_argv.read_text().split()[-1] == "asyncgh-v0.5.0..HEAD"


def test_check_covers_full_history_when_untagged(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `cog check --from-latest-tag` fails with "unable to get any tag" in a repo
    # with no tags, which would block a new repo's first release.
    check_argv = tmp_path / "check_argv"
    monkeypatch.setenv("COG_FAKE_CHECK_ARGV", str(check_argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.1.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0

    assert check_argv.read_text().split() == [
        "--config",
        cog_bump.bundled_config(),
        "check",
    ]
    assert read_outputs(github_output)["tag"] == "v0.1.0"


def _verified(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def test_github_merge_subjects_are_not_checked(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A squash that kept GitHub's "Merge pull request" subject is not a merge
    # commit (one parent), so cocogitto's ignore_merge_commits misses it. It
    # must not block every later release.
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "feat: first")
    _commit(repo, "Merge pull request #2 from me/branch\n\nci: gate the release")
    _commit(repo, "fix: second")
    log = tmp_path / "verify_log"
    check_argv = tmp_path / "check_argv"
    monkeypatch.setenv("COG_FAKE_VERIFY_LOG", str(log))
    monkeypatch.setenv("COG_FAKE_CHECK_ARGV", str(check_argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0

    assert _verified(log) == ["feat: first", "fix: second"]
    assert not check_argv.exists()
    assert read_outputs(github_output)["tag"] == "v1.0.0"


def test_a_bad_message_still_blocks_next_to_ignored_ones(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "Merge pull request #2 from me/branch")
    _commit(repo, "bad message")
    monkeypatch.setenv("COG_FAKE_VERIFY_LOG", str(tmp_path / "verify_log"))
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 1

    assert cog_bump.git_tags() == {"v0.9.0"}
    assert github_output.read_text() == ""


def test_untagged_history_is_filtered_the_same_way(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _commit(repo, "Merge branch 'main' into feature")
    log = tmp_path / "verify_log"
    monkeypatch.setenv("COG_FAKE_VERIFY_LOG", str(log))
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.1.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0

    assert _verified(log) == ["init"]


def test_without_such_commits_the_range_is_checked_in_one_call(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "feat: only")
    log = tmp_path / "verify_log"
    monkeypatch.setenv("COG_FAKE_VERIFY_LOG", str(log))
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0

    assert _verified(log) == []


def _without_git_identity(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    git("config", "--unset", "user.name", cwd=repo)
    git("config", "--unset", "user.email", cwd=repo)


def test_verify_works_on_a_runner_with_no_git_identity(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `cog verify` panics with "config value 'user.name' was not found", which
    # is what a fresh CI runner has.
    git("tag", "v0.9.0", cwd=repo)
    _without_git_identity(repo, tmp_path, monkeypatch)
    _commit_as(repo, "Merge pull request #2 from me/branch")
    _commit_as(repo, "feat: first")
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0


def test_an_existing_git_identity_is_left_alone(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("config", "user.name", "someone", cwd=repo)
    git("tag", "v0.9.0", cwd=repo)
    _commit(repo, "Merge pull request #2 from me/branch")
    monkeypatch.setenv("COG_FAKE_TAGS", "v1.0.0")
    monkeypatch.setenv("PUSH", "false")

    assert cog_bump.main() == 0

    name = subprocess.run(
        ["git", "config", "user.name"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert name == "someone"


def _commit_as(repo: Path, message: str) -> None:
    git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        message,
        cwd=repo,
    )


def _bump_argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    argv = tmp_path / "argv"
    monkeypatch.setenv("COG_FAKE_ARGV", str(argv))
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.1.0")
    monkeypatch.setenv("PUSH", "false")
    return argv


def test_first_release_is_forced_to_0_1_0(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # From 0.0.0, --auto would give 0.0.1 for fix-only history and nothing at
    # all for chore-only history; a first release is always 0.1.0 instead.
    argv = _bump_argv(tmp_path, monkeypatch)

    assert cog_bump.main() == 0

    assert argv.read_text().split()[-2:] == ["bump", "--minor"]


def test_explicit_bump_is_kept_on_first_release(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    argv = _bump_argv(tmp_path, monkeypatch)
    monkeypatch.setenv("BUMP", "major")

    cog_bump.main()

    assert argv.read_text().split()[-2:] == ["bump", "--major"]


def test_monorepo_first_release_stays_auto(
    repo: Path,
    fake_cog: Path,
    github_output: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A monorepo config tags each package on its own; --auto decides which.
    config = tmp_path / "cog.toml"
    config.write_text(MONOREPO)
    argv = _bump_argv(tmp_path, monkeypatch)
    monkeypatch.setenv("CONFIG", str(config))

    cog_bump.main()

    assert argv.read_text().split()[-2:] == ["bump", "--auto"]


def test_bundled_config_points_at_repo_cog_toml() -> None:
    assert cog_bump.bundled_config().endswith("/cog.toml")
    assert Path(cog_bump.bundled_config()).is_file()


def test_push_sends_every_new_tag(
    repo: Path,
    bare_remote: Path,
    fake_cog: Path,
    github_output: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSH", "true")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("COG_FAKE_TAGS", "asyncgh-v0.6.0,repokit-v0.3.0")

    assert cog_bump.main() == 0

    pushed = subprocess.run(
        ["git", "tag"], cwd=bare_remote, check=True, text=True, capture_output=True
    ).stdout.split()
    assert sorted(pushed) == ["asyncgh-v0.6.0", "repokit-v0.3.0"]


def test_push_skipped_when_disabled(
    repo: Path,
    bare_remote: Path,
    fake_cog: Path,
    github_output: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("COG_FAKE_TAGS", "v9.9.9")

    assert cog_bump.main() == 0

    pushed = subprocess.run(
        ["git", "tag"], cwd=bare_remote, check=True, text=True, capture_output=True
    ).stdout
    assert "v9.9.9" not in pushed


def test_notes_list_each_author_once(
    repo: Path, fake_cog: Path, github_output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A squash-merged PR concatenates every commit message, so the same
    # Co-Authored-By trailer arrives once per commit.
    monkeypatch.setenv("PUSH", "false")
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.2.0")
    monkeypatch.setenv(
        "COG_FAKE_CHANGELOG",
        "## v0.2.0 - 2026-11-22\n#### Features\n"
        "- (**http**) retry reads (#10) - (493888f) - Hugo Haas, *Claude Sonnet 5.5*,"
        " *Claude Sonnet 5.5*, *Claude Sonnet 5.5*, *Claude*\n",
    )

    assert cog_bump.main() == 0

    assert read_outputs(github_output)["notes"] == (
        "## v0.2.0 - 2026-11-22\n#### Features\n"
        "- (**http**) retry reads (#10) - (493888f) - Hugo Haas, *Claude Sonnet 5.5*,"
        " *Claude*\n"
    )


@pytest.fixture
def step_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "step_summary"
    path.touch()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    return path


RELEASES = "https://github.com/me/repo/releases/tag"


@pytest.mark.parametrize(
    ("tags", "push", "expected"),
    [
        ("", "true", "## 💤 cog-bump: nothing to release\n"),
        ("v1.3.0", "true", f"## 🚀 cog-bump: [v1.3.0]({RELEASES}/v1.3.0)\n"),
        ("v1.3.0", "false", "## 🚀 cog-bump: `v1.3.0` (not pushed)\n"),
        (
            "b-v0.3.0,a-v0.6.0",
            "true",
            (
                "## 🚀 cog-bump: 2 new versions\n\n"
                f"- [a-v0.6.0]({RELEASES}/a-v0.6.0)\n"
                f"- [b-v0.3.0]({RELEASES}/b-v0.3.0)\n"
            ),
        ),
    ],
)
def test_result_is_in_the_job_summary(
    tags: str,
    push: str,
    expected: str,
    repo: Path,
    bare_remote: Path,
    fake_cog: Path,
    step_summary: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUSH", push)
    monkeypatch.setenv("COG_FAKE_TAGS", tags)

    assert cog_bump.main() == 0

    assert step_summary.read_text() == expected


def test_failure_is_in_the_job_summary(
    repo: Path, fake_cog: Path, step_summary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COG_FAKE_BUMP_EXIT", "1")

    assert cog_bump.main() == 1

    assert step_summary.read_text() == (
        "## ❌ cog-bump: failed\n\n"
        "cog bump failed (exit 1, see above); nothing pushed\n"
    )


def _error(capsys: pytest.CaptureFixture[str]) -> str:
    lines = capsys.readouterr().out.splitlines()
    return next(line for line in lines if line.startswith("::error"))


def test_a_failing_cog_bump_fails_the_action(
    repo: Path,
    bare_remote: Path,
    fake_cog: Path,
    github_output: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.1.0")
    monkeypatch.setenv("COG_FAKE_BUMP_EXIT", "101")

    assert cog_bump.main() == 1

    assert "cog bump failed (exit 101" in _error(capsys)
    assert _remote_tags(bare_remote) == []
    assert github_output.read_text() == ""


def test_an_error_annotation_is_escaped(
    repo: Path,
    fake_cog: Path,
    step_summary: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CONFIG", "100%\r\nmissing.toml")

    assert cog_bump.main() == 1

    assert "can't read config 100%25%0D%0Amissing.toml: " in _error(capsys)
    # Only workflow commands are unescaped, not the summary.
    assert "%25" not in step_summary.read_text()


def test_each_output_has_its_own_delimiter(github_output: Path) -> None:
    cog_bump.write_output("notes", "one\ntwo")
    first = github_output.read_text().splitlines()[0].removeprefix("notes<<")
    # A value can't end its output early, even with a delimiter seen before.
    value = f"before\n{first}\nafter"
    cog_bump.write_output("tag", value)

    assert read_outputs(github_output) == {"notes": "one\ntwo", "tag": value}


def _remote_tags(remote: Path) -> list[str]:
    return subprocess.run(
        ["git", "tag"], cwd=remote, check=True, text=True, capture_output=True
    ).stdout.split()


def test_invalid_bump_is_rejected(
    repo: Path,
    fake_cog: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("BUMP", "Minor")
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.1.0")

    assert cog_bump.main() == 1

    assert "invalid bump 'Minor'" in _error(capsys)
    assert cog_bump.git_tags() == set()


@pytest.mark.parametrize("content", [None, "not toml"])
def test_unreadable_config_is_rejected(
    content: str | None,
    repo: Path,
    fake_cog: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "nope.toml"
    if content is not None:
        config.write_text(content)
    monkeypatch.setenv("CONFIG", str(config))
    monkeypatch.setenv("COG_FAKE_TAGS", "0.1.0")

    assert cog_bump.main() == 1

    assert "can't read config" in _error(capsys)
    assert cog_bump.git_tags() == set()


def test_shallow_clone_is_rejected(
    repo: Path,
    fake_cog: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    git("tag", "v1.0.0", cwd=repo)
    _commit(repo, "fix: b")
    clone = tmp_path / "clone"
    git("clone", "-q", "--depth=1", f"file://{repo}", str(clone), cwd=tmp_path)
    monkeypatch.chdir(clone)
    monkeypatch.setenv("COG_FAKE_TAGS", "v0.1.0")

    assert cog_bump.main() == 1

    assert "fetch-depth: 0" in _error(capsys)
    assert cog_bump.git_tags() == set()


def test_version_tags_elsewhere_only_is_an_error(
    repo: Path, fake_cog: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git("checkout", "-q", "-b", "other", cwd=repo)
    _commit(repo, "feat: other")
    git("tag", "v5.0.0", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    _commit(repo, "feat: here")

    assert cog_bump.main() == 1

    assert "none is reachable from HEAD" in _error(capsys)


@pytest.mark.parametrize(
    ("settings", "tag", "expected"),
    [
        ({"tag_prefix": "v"}, "v1.2.3", True),
        ({"tag_prefix": "v"}, "v1.2.3-rc.1+b5", True),
        ({"tag_prefix": "v"}, "1.2.3", True),
        ({"tag_prefix": "v"}, "v1", False),
        ({"tag_prefix": "v"}, "nightly", False),
        ({"tag_prefix": "v"}, "pkg-v1.2.3", False),
        ({}, "v1.2.3", False),
        ({"monorepo": {"packages": {"pkg": {}}}}, "pkg-1.2.3", True),
        ({"monorepo": {"packages": {"pkg": {}}}}, "1.2.3", True),
        ({"monorepo": {"packages": {"pkg": {}}}}, "other-1.2.3", False),
    ],
)
def test_version_tag_pattern(
    settings: dict[str, object], tag: str, expected: bool
) -> None:
    pattern = cog_bump.version_tag_pattern(settings)
    assert bool(pattern.fullmatch(tag)) is expected


class _GitServer(http.server.BaseHTTPRequestHandler):
    """Records the Authorization headers git sends, then refuses the push."""

    seen: ClassVar[list[list[str]]] = []

    def do_GET(self) -> None:
        self.seen.append(self.headers.get_all("Authorization") or [])
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_push_uses_only_the_given_token_and_does_not_store_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git("tag", "v0.1.0", cwd=repo)
    _GitServer.seen.clear()
    server = http.server.HTTPServer(("127.0.0.1", 0), _GitServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    # What actions/checkout leaves behind unless persist-credentials is false.
    git("config", f"http.{url}/.extraheader", "AUTHORIZATION: basic old", cwd=repo)
    monkeypatch.setenv("GITHUB_SERVER_URL", url)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    try:
        with pytest.raises(cog_bump.ReleaseError, match=r"pushing v0\.1\.0 failed"):
            cog_bump.push_tags(["v0.1.0"], "s3cret")
    finally:
        server.shutdown()
        server.server_close()

    basic = base64.b64encode(b"x-access-token:s3cret").decode()
    assert _GitServer.seen
    assert all(headers == [f"basic {basic}"] for headers in _GitServer.seen)
    config = (repo / ".git/config").read_text()
    assert "s3cret" not in config
    assert basic not in config


def test_push_is_all_or_nothing(repo: Path, bare_remote: Path) -> None:
    git("tag", "a-v0.1.0", cwd=repo)
    git("push", "-q", "origin", "a-v0.1.0", cwd=repo)
    _commit(repo, "feat: next")
    git("tag", "-f", "a-v0.1.0", cwd=repo)
    git("tag", "b-v0.1.0", cwd=repo)

    with pytest.raises(cog_bump.ReleaseError):
        cog_bump.push_tags(["a-v0.1.0", "b-v0.1.0"], "")

    assert _remote_tags(bare_remote) == ["a-v0.1.0"]


def test_existing_tags_on_head_are_reported(
    repo: Path, fake_cog: Path, github_output: Path
) -> None:
    git("tag", "v0.8.0", cwd=repo)
    _commit(repo, "feat: next")
    for tag in ("v0.10.0", "v0.9.0", "v0", "nightly"):
        git("tag", tag, cwd=repo)

    assert cog_bump.main() == 0

    outputs = read_outputs(github_output)
    assert outputs["tag"] == ""
    assert outputs["existing-tag"] == "v0.10.0"
    assert outputs["existing-tags"] == "v0.9.0\nv0.10.0"


def test_a_commit_released_by_a_later_tag_has_no_existing_tag(
    repo: Path, fake_cog: Path, github_output: Path
) -> None:
    _commit(repo, "feat: next")
    git("tag", "v0.1.0", cwd=repo)
    git("checkout", "-q", "HEAD~1", cwd=repo)

    assert cog_bump.main() == 0

    assert read_outputs(github_output)["existing-tag"] == ""
