#!/usr/bin/env python3
"""Bump versions with cocogitto (tag-only), then emit and push the new tags.

Driven entirely by environment variables so the composite action can call it
without argument plumbing:

    BUMP        auto | patch | minor | major        (default: auto)
    CONFIG      path to a cog.toml to use            (default: bundled cog.toml)
    PUSH        "true" to push the new tags          (default: "true")
    GH_TOKEN    token for the tag push               (default: unset)

cocogitto is run with ``--config`` so a monorepo repo can supply its own
``[monorepo.packages]`` table; ``cog bump --auto`` then tags every package
whose files changed. Any tags that appear are reported (``tag`` = first, ``tags`` = all,
newline-separated) via ``$GITHUB_OUTPUT`` and pushed. The result is written as
Markdown to ``$GITHUB_STEP_SUMMARY``.

Before bumping, ``cog check <latest-tag>..HEAD`` validates every commit since
the latest version tag against Conventional Commits (the whole history when the
repo has none yet). Commits whose subject is one of GitHub's own "Merge pull
request ..." or "Merge branch ..." subjects are skipped. A commit that doesn't
parse would otherwise be silently dropped from the version calculation by ``cog
bump``, which can under-bump a release, so this fails loudly instead: exit 1,
no tags, nothing pushed.

With ``BUMP=auto``, or in a re-run of a workflow run, a HEAD that a version tag
already contains is not released again; ``existing-tag`` and ``existing-tags``
then report the version tags on HEAD itself, so that the caller can finish a
release that failed after the push. With ``BUMP=auto``, a repo's first release is always 0.1.0, except for a monorepo
config, which keeps ``--auto`` per package.

With ``BUMP=auto``, a ``Release-Bump: major`` line in a commit message since the
latest version tag forces a major bump, which is how a repo leaves 0.x: ``cog bump
--auto`` never does. A monorepo config ignores it.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path
from typing import Any

_BUMPS = ("auto", "patch", "minor", "major")
_SEMVER = (
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?"
)


class ReleaseError(Exception):
    """A problem that must fail the action rather than look like "nothing to release"."""


def git_tags(*args: str) -> set[str]:
    out = subprocess.run(
        ["git", "tag", *args], check=True, text=True, capture_output=True
    ).stdout
    return {line for line in out.splitlines() if line}


def version_tag_pattern(settings: dict[str, Any]) -> re.Pattern[str]:
    """The tags cocogitto itself reads as versions (its `Tag::from_str`).

    Anything else, such as a `nightly` or floating `v1` tag, says nothing about
    what has been released.
    """
    prefix = f"(?:{re.escape(settings.get('tag_prefix', ''))})?"
    separator = re.escape(settings.get("monorepo_version_separator", "-"))
    packages = "|".join(re.escape(name) for name in monorepo_packages(settings))
    package = f"(?:(?:{packages}){separator})?" if packages else ""
    return re.compile(f"{package}{prefix}{_SEMVER}")


def version_tags(settings: dict[str, Any], *args: str) -> set[str]:
    pattern = version_tag_pattern(settings)
    return {tag for tag in git_tags(*args) if pattern.fullmatch(tag)}


def head_version_tags(settings: dict[str, Any]) -> list[str]:
    """The version tags on HEAD itself, lowest version first."""
    out = subprocess.run(
        ["git", "tag", "--points-at", "HEAD", "--sort=version:refname"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout
    pattern = version_tag_pattern(settings)
    return [tag for tag in out.splitlines() if pattern.fullmatch(tag)]


def is_rerun() -> bool:
    return int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1) > 1


def latest_version_tag(settings: dict[str, Any]) -> str | None:
    """The version tag nearest to HEAD, or None when the repo has none at all."""
    reachable = version_tags(settings, "--merged", "HEAD")
    if not reachable:
        if version_tags(settings):
            raise ReleaseError(
                "the repo has version tags, but none is reachable from HEAD"
            )
        return None
    # Tag names can't contain glob characters, so each pattern is an exact name.
    matches = [f"--match={tag}" for tag in sorted(reachable)]
    return subprocess.run(
        ["git", "describe", "--tags", "--abbrev=0", *matches],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


def require_full_history() -> None:
    # Without its tags, an already released repo looks like it has no release.
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()
    if shallow == "true":
        raise ReleaseError(
            "shallow clone: check out with fetch-depth: 0, cog-bump needs the "
            "full history and tags"
        )


def bump_arg(bump: str) -> str:
    if bump not in _BUMPS:
        raise ReleaseError(f"invalid bump {bump!r}: use one of {', '.join(_BUMPS)}")
    return f"--{bump}"


def load_settings(config: str) -> dict[str, Any]:
    # cocogitto silently uses its own defaults (no tag prefix, bump commit) when
    # the file is missing.
    path = resolved_config(config)
    try:
        with Path(path).open("rb") as fh:
            return tomllib.load(fh)
    except (OSError, ValueError) as err:
        raise ReleaseError(f"can't read config {path}: {err}") from err


def monorepo_packages(settings: dict[str, Any]) -> list[str]:
    return list(settings.get("monorepo", {}).get("packages", {}))


def effective_bump_arg(bump: str, monorepo: bool, first_release: bool) -> str:
    # From 0.0.0, --auto gives 0.0.1 for fix-only history and no release at
    # all for chore-only history, so a repo's first release is pinned to 0.1.0.
    # A monorepo keeps --auto: it tags each package on its own.
    if bump == "auto" and first_release and not monorepo:
        return "--minor"
    return bump_arg(bump)


# On a line of its own, but not only in the last paragraph: a squash merge joins
# the messages of several commits, which leaves their trailers in the middle.
_MAJOR_REQUEST = re.compile(r"^Release-Bump: major\s*$", re.MULTILINE)


def major_requested(latest: str | None) -> bool:
    """Whether a commit since the latest version tag asks for a major bump."""
    revision_range = f"{latest}..HEAD" if latest else "HEAD"
    messages = commit_messages(revision_range, no_merges=False)
    return any(_MAJOR_REQUEST.search(message) for message in messages)


def bundled_config() -> str:
    return str(Path(__file__).with_name("cog.toml"))


def resolved_config(config: str) -> str:
    return config or bundled_config()


# GitHub's own merge-commit subjects. A squash or rebase merge can keep one as
# the subject of an ordinary single-parent commit, which cocogitto's
# `ignore_merge_commits` does not recognise, and which no later commit can fix.
_GITHUB_MERGE_SUBJECT = re.compile(
    r"^Merge (pull request|branch|remote-tracking branch|tag) "
)
_RECORD = "\x1e"


def commit_messages(revision_range: str, no_merges: bool) -> list[str]:
    merges = ["--no-merges"] if no_merges else []
    out = subprocess.run(
        ["git", "log", "--reverse", *merges, f"--format=%B{_RECORD}", revision_range],
        check=True,
        text=True,
        capture_output=True,
    ).stdout
    return [m.strip() for m in out.split(_RECORD) if m.strip()]


def is_github_merge(message: str) -> bool:
    return bool(_GITHUB_MERGE_SUBJECT.match(message))


def ensure_git_identity() -> None:
    """`cog verify` panics without a git user.name, which a fresh runner lacks."""
    name = subprocess.run(
        ["git", "config", "user.name"], check=False, text=True, capture_output=True
    ).stdout.strip()
    if name:
        return
    for key, value in (
        ("user.name", "cog-bump"),
        ("user.email", "cog-bump@users.noreply.github.com"),
    ):
        subprocess.run(["git", "config", "--local", key, value], check=True)


def verify_messages(config: str, messages: list[str]) -> bool:
    ensure_git_identity()
    ok = True
    for message in messages:
        cmd = ["cog", "--config", resolved_config(config), "verify", message]
        if subprocess.run(cmd, check=False).returncode != 0:
            ok = False
    return ok


def run_check(config: str, settings: dict[str, Any], latest: str | None) -> bool:
    cmd = ["cog", "--config", resolved_config(config), "check"]
    # An explicit range rather than `--from-latest-tag`, which ignores monorepo
    # package tags. With no tag yet, a repo's first release checks its whole
    # history instead.
    if latest:
        revision_range = f"{latest}..HEAD"
        cmd.append(revision_range)
        scope = "since latest tag"
    else:
        revision_range = "HEAD"
        scope = "in full history (no tags yet)"
    # `cog verify` sees only the message, so leave out real merges here when the
    # config has `cog check` ignore them.
    messages = commit_messages(
        revision_range, no_merges=settings.get("ignore_merge_commits", False)
    )
    skipped = [m for m in messages if is_github_merge(m)]
    if skipped:
        # `cog check` takes a range, not a list, so verify the rest one by one.
        kept = [m for m in messages if not is_github_merge(m)]
        print(
            f"cog-bump: checking commit messages {scope}, skipping "
            f"{len(skipped)} GitHub merge-style subject(s)"
        )
        ok = verify_messages(config, kept)
    else:
        print(f"cog-bump: checking commit messages {scope}: {' '.join(cmd)}")
        ok = subprocess.run(cmd, check=False).returncode == 0
    print(
        "cog-bump: commit messages OK"
        if ok
        else "cog-bump: invalid commit message(s) found (see above)"
    )
    return ok


def run_cog(config: str, arg: str) -> None:
    cmd = ["cog", "--config", resolved_config(config), "bump", arg]
    print(f"cog-bump: running: {' '.join(cmd)}")
    # cocogitto exits 0 when there is nothing to release, so non-zero is an error.
    code = subprocess.run(cmd, check=False).returncode
    if code != 0:
        raise ReleaseError(f"cog bump failed (exit {code}, see above); nothing pushed")


_AUTHORS_SUFFIX = re.compile(r"^(?P<head>.* - \([0-9a-f]+\) - )(?P<authors>.+)$")


def dedupe_authors(notes: str) -> str:
    """Squash-merged commits repeat their Co-Authored-By trailers; list each author once."""
    lines = []
    for line in notes.split("\n"):
        match = _AUTHORS_SUFFIX.match(line)
        if match:
            authors = dict.fromkeys(match["authors"].split(", "))
            line = match["head"] + ", ".join(authors)
        lines.append(line)
    return "\n".join(lines)


def changelog(config: str, tag: str) -> str:
    cmd = ["cog", "--config", resolved_config(config), "changelog", "--at", tag]
    out = subprocess.run(cmd, check=True, text=True, capture_output=True).stdout
    return dedupe_authors(out)


def write_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    # Random, so that no line of the value can end the output early.
    delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
    with Path(path).open("a", encoding="utf-8") as fh:
        fh.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def escape_command(message: str) -> str:
    """Escape a workflow command's message, which would end at the first newline."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def summary(icon: str, result: str, details: str = "") -> None:
    """Add the result to the job summary, in the style hugoh/gh-workflows uses."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    text = f"## {icon} cog-bump: {result}\n"
    if details:
        text += f"\n{details}\n"
    with Path(path).open("a", encoding="utf-8") as fh:
        fh.write(text)


def server_url() -> str:
    return os.environ.get("GITHUB_SERVER_URL") or "https://github.com"


def summarize_release(tags: list[str], pushed: bool) -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if pushed and repo:
        url = f"{server_url()}/{repo}/releases/tag"
        shown = [f"[{tag}]({url}/{tag})" for tag in tags]
    else:
        shown = [f"`{tag}`" for tag in tags]
    suffix = "" if pushed else " (not pushed)"
    if len(shown) == 1:
        summary("🚀", f"{shown[0]}{suffix}")
    else:
        bullets = "\n".join(f"- {tag}" for tag in shown)
        summary("🚀", f"{len(shown)} new versions{suffix}", bullets)


def push_auth_env(token: str, server: str) -> dict[str, str]:
    """Git config, as environment, that authenticates one command with `token`.

    This keeps the token out of .git/config and the process arguments. The
    empty value first drops any header actions/checkout persisted, which git
    would otherwise send instead of this token.
    """
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = dict(os.environ)
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    for value in ("", f"AUTHORIZATION: basic {basic}"):
        env[f"GIT_CONFIG_KEY_{count}"] = f"http.{server}/.extraheader"
        env[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    env["GIT_CONFIG_COUNT"] = str(count)
    return env


def push_tags(tags: list[str], token: str) -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    remote, env = "origin", None
    if token and repo:
        server = server_url()
        remote, env = f"{server}/{repo}", push_auth_env(token, server)
    # All or nothing: with only some tags pushed, a re-run would take HEAD as
    # released and never push the others.
    refs = [f"refs/tags/{tag}" for tag in tags]
    code = subprocess.run(
        ["git", "push", "--atomic", remote, *refs], check=False, env=env
    ).returncode
    if code != 0:
        raise ReleaseError(f"pushing {', '.join(tags)} failed (see above)")


def nothing_to_release(existing: list[str], reason: str = "") -> int:
    print(f"cog-bump: nothing to release{reason}")
    summary("💤", f"nothing to release{reason}")
    for name in ("tag", "tags", "notes"):
        write_output(name, "")
    write_output("existing-tag", existing[-1] if existing else "")
    write_output("existing-tags", "\n".join(existing))
    return 0


def release() -> int:
    bump = os.environ.get("BUMP") or "auto"
    config = os.environ.get("CONFIG", "")
    push = os.environ.get("PUSH", "true") == "true"
    token = os.environ.get("GH_TOKEN", "")

    bump_arg(bump)  # reject a bad value before doing anything
    settings = load_settings(config)
    monorepo = bool(monorepo_packages(settings))
    require_full_history()

    # With no commit since the latest tag, `cog bump --auto` releases the
    # already released commits again. An explicit level is a request for a new
    # version even so (e.g. to promote v0.9.0 to v1.0.0), but only once: a
    # re-run would repeat it.
    existing = head_version_tags(settings)
    released = version_tags(settings, "--contains", "HEAD")
    if released and (bump == "auto" or is_rerun()):
        reason = f": HEAD is already in {', '.join(sorted(released))}"
        if bump != "auto":
            reason += f" (this is a re-run; start a new run to force a {bump} bump)"
        return nothing_to_release(existing, reason)

    latest = latest_version_tag(settings)
    if not run_check(config, settings, latest):
        raise ReleaseError(
            "invalid commit message(s), nothing was released. A follow-up commit "
            "can't fix them: reword them, or tag this release by hand so that "
            "later checks start after them"
        )

    # `cog bump --major` would not bump a monorepo's packages.
    if bump == "auto" and not monorepo and major_requested(latest):
        print("cog-bump: a commit message asks for a major bump")
        bump = "major"

    before = git_tags()
    run_cog(config, effective_bump_arg(bump, monorepo, first_release=latest is None))
    new_tags = sorted(git_tags() - before)

    if not new_tags:
        return nothing_to_release(existing)

    print(f"cog-bump: created {', '.join(new_tags)}")
    write_output("tag", new_tags[0])
    write_output("tags", "\n".join(new_tags))
    write_output("existing-tag", "")
    write_output("existing-tags", "")
    # cocogitto's monorepo changelog isn't filtered by package, so a monorepo
    # builds its own notes (e.g. git-cliff --include-path).
    notes = "" if monorepo else changelog(config, new_tags[0])
    write_output("notes", notes)

    if push:
        push_tags(new_tags, token)
    summarize_release(new_tags, pushed=push)
    return 0


def main() -> int:
    try:
        return release()
    except ReleaseError as err:
        print(f"::error title=cog-bump::{escape_command(str(err))}")
        summary("❌", "failed", str(err))
        return 1


if __name__ == "__main__":
    sys.exit(main())
