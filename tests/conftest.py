"""Fixtures: a throwaway git repo and a stub `cog` on PATH."""

from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

import pytest


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture(autouse=True)
def no_workflow_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the CI run's own job summary and attempt number out of the tests."""
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", "-b", "main", cwd=root)
    git("config", "user.email", "t@example.com", cwd=root)
    git("config", "user.name", "tester", cwd=root)
    (root / "f").write_text("x\n")
    git("add", "-A", cwd=root)
    git("commit", "-qm", "init", cwd=root)
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def bare_remote(tmp_path: Path, repo: Path) -> Path:
    remote = tmp_path / "remote.git"
    git("init", "-q", "--bare", str(remote), cwd=repo)
    git("remote", "add", "origin", str(remote), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return remote


@pytest.fixture
def fake_cog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `cog` stub covering `cog check`, `cog bump`, and `cog changelog`.

    `verify` logs its message to ``COG_FAKE_VERIFY_LOG`` and fails when the
    message starts with "bad". `check` exits ``COG_FAKE_CHECK_EXIT`` (default 0) and records its argv to
    ``COG_FAKE_CHECK_ARGV``. `bump` creates the tags in ``COG_FAKE_TAGS``
    (comma-separated), records its argv to ``COG_FAKE_ARGV``, and exits
    ``COG_FAKE_BUMP_EXIT`` (default 0, which cocogitto also uses when there is
    nothing to release). `changelog` records its argv to ``COG_FAKE_CHANGELOG_ARGV``
    and prints ``COG_FAKE_CHANGELOG`` (default empty)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    cog = bindir / "cog"
    cog.write_text(
        textwrap.dedent("""\
        #!/usr/bin/env bash
        set -e
        subcmd=""
        for arg in "$@"; do
          case "$arg" in
            check|bump|changelog|verify) subcmd="$arg" ;;
          esac
        done
        if [ "$subcmd" = check ]; then
          [ -n "${COG_FAKE_CHECK_ARGV:-}" ] && printf '%s ' "$@" > "$COG_FAKE_CHECK_ARGV"
          exit "${COG_FAKE_CHECK_EXIT:-0}"
        fi
        if [ "$subcmd" = verify ]; then
          # The real cog panics in `verify` without a git user.name.
          [ -n "$(git config user.name || true)" ] || exit 101
          message="${@: -1}"
          [ -n "${COG_FAKE_VERIFY_LOG:-}" ] && printf '%s\\n' "$message" >> "$COG_FAKE_VERIFY_LOG"
          case "$message" in bad*) exit 1 ;; esac
          exit 0
        fi
        if [ "$subcmd" = changelog ]; then
          [ -n "${COG_FAKE_CHANGELOG_ARGV:-}" ] && printf '%s ' "$@" > "$COG_FAKE_CHANGELOG_ARGV"
          printf '%s' "${COG_FAKE_CHANGELOG:-}"
          exit 0
        fi
        [ -n "${COG_FAKE_ARGV:-}" ] && printf '%s ' "$@" > "$COG_FAKE_ARGV"
        IFS=',' read -ra tags <<< "${COG_FAKE_TAGS:-}"
        for t in "${tags[@]}"; do
          if [ -n "$t" ]; then git tag "$t"; fi
        done
        exit "${COG_FAKE_BUMP_EXIT:-0}"
        """)
    )
    cog.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return cog
