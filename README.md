# cog-bump

Bumps a repo's version with [cocogitto](https://github.com/cocogitto/cocogitto)
using the bundled fleet `cog.toml` (`tag_prefix = "v"`, `disable_changelog`,
`disable_bump_commit` → tag-only: no commit, no `CHANGELOG.md`), then pushes the
new tag(s) by default. The `tag` / `tags` outputs are what cocogitto created, or
empty when nothing was releasable.
The result is also written as Markdown to the job summary: 🚀 for new tags, 💤 for
nothing to release, ❌ for an error.

Expects the repo already checked out with full history (`fetch-depth: 0`),
and fails on a shallow clone: without its tags, a released repo would look like
one with no release yet.

An error (an invalid `bump`, a missing or unreadable `config`, uncommitted files,
a failing hook) fails the action; only a genuine "nothing to release" succeeds
without a tag.

With `bump: auto`, a commit that a version tag already contains is not released
again, so re-running a job is safe. An explicit `patch`, `minor` or `major`
creates a new version even so, for example to promote `v0.9.0` to `v1.0.0`, but
not in a re-run, which would repeat it: start a new run instead.

If a later step fails after the tag was pushed, a re-run creates no tag, but
`existing-tag` / `existing-tags` report the version tags on `HEAD`. Use them to
create a GitHub Release that is still missing.

`bump: auto` never takes a repo from `0.x` to `1.0.0`, even for a breaking change.
To release a major version, put this on a line of its own in a commit message:

```text
Release-Bump: major
```

It applies with `bump: auto`, whatever the commit types, if any commit since the
latest version tag has it, so it is used once. An explicit `patch`, `minor` or
`major` wins, and a monorepo `config:` ignores it. A squash merge must keep the
line in its message.

Before bumping, `cog check <latest-tag>..HEAD` validates every commit since the
latest version tag (including monorepo package tags, which `--from-latest-tag`
ignores, but not other tags such as `nightly` or a floating `v1`) against
Conventional Commits. `cog bump` otherwise just silently drops
a commit it can't parse from the version calculation — which can under-bump a
release (e.g. a mistyped `BREAKING CHANGE:` footer shipping as a patch) — so an
invalid commit message fails the action instead: no tag, no push. A
follow-up commit can't fix this, since the invalid one stays in the range.
Recover by rewording the commit, or by computing and pushing a version tag on
`HEAD` yourself: later checks start from that tag. The calling workflow can
create the release from that tag directly, bypassing this action. In a repo with
no version tag yet, `cog check` validates the whole history instead, so a new
repo can cut its first release.

Commits whose subject is one of GitHub's own `Merge pull request ...` or
`Merge branch ...` subjects are skipped. A squash or rebase merge can keep such
a subject on an ordinary single-parent commit, which cocogitto's
`ignore_merge_commits` does not treat as a merge, and no follow-up commit can
fix it. When one is in the range, the other commits are checked one by one with
`cog verify` instead of one `cog check` call.

A repo's first release (no version tags yet) is always `v0.1.0` with `bump: auto`,
whatever the commit types: from 0.0.0, cocogitto would otherwise release
`fix:`-only history as 0.0.1 and `chore:`-only history not at all. An explicit
`bump` or a `Release-Bump: major` line still wins (`major` gives 1.0.0), and a monorepo `config:` keeps
`--auto`, since it tags each package on its own.

## Inputs

<!-- AUTO-DOC-INPUT:START - Do not remove or modify this section -->

| INPUT  | REQUIRED |         DEFAULT         |                                                         DESCRIPTION                                                          |
|--------|----------|-------------------------|------------------------------------------------------------------------------------------------------------------------------|
|  bump  |  false   |        `"auto"`         |                                              one of: auto, patch, minor, major                                               |
| config |  false   |                         | Path to a cog.toml to use instead of the bundled fleet config. Set this for monorepos that need a [monorepo.packages] table. |
|  push  |  false   |        `"true"`         |                                  Push the created tag(s) to origin (needs contents: write)                                   |
| token  |  false   | `"${{ github.token }}"` |                                                 Token used for the tag push                                                  |

<!-- AUTO-DOC-INPUT:END -->

## Outputs

<!-- AUTO-DOC-OUTPUT:START - Do not remove or modify this section -->

|    OUTPUT     |                                                                                                          DESCRIPTION                                                                                                          |
|---------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| existing-tag  |                                          Highest version tag already on HEAD when no tag was created, or empty. Lets a re-run finish a release that failed after the tag was pushed.                                          |
| existing-tags |                                                          All version tags already on HEAD (newline-separated) when no tag was created. Use this one for a monorepo.                                                           |
|     notes     | `cog changelog --at <tag>` output for the first created tag, grouped by conventional commit type. Empty when nothing was releasable, and always empty for a monorepo config: cocogitto's changelog isn't filtered by package. |
|      tag      |                                                                               First tag cocogitto created, or empty when nothing was releasable                                                                               |
|     tags      |                                                   All tags cocogitto created (newline-separated), empty when none. A monorepo `cog bump --auto` can create several at once.                                                   |

<!-- AUTO-DOC-OUTPUT:END -->

## Usage

```yaml
jobs:
  tag:
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@<pinned-sha>
        with:
          persist-credentials: false
          fetch-depth: 0
      - id: bump
        uses: hugoh/cog-bump@<pinned-sha>
      - if: steps.bump.outputs.tag != ''
        run: echo "released ${{ steps.bump.outputs.tag }}"
```

## Monorepo

Pass `config:` pointing at a repo `cog.toml` with a `[monorepo.packages]` table
(cocogitto 7 schema — what `cocogitto-action@v4.2.0` installs; it rejects the
`[packages]` table of 6.x). `cog bump --auto` then tags every
package whose files changed since its last tag, and `tags` carries them all.
Keep `disable_bump_commit` so the release stays tag-only, and use
`monorepo_version_separator = "-v"` (**not** `tag_prefix`, which would stack
into `pkg-vv1.2.3`) for `pkg-v1.2.3` tags.

Set `generate_mono_repository_global_tag = false` unless you want a repo-wide
version too. By default cocogitto also creates a global tag such as `0.1.0`,
which sorts before the package tags and so becomes the `tag` output.

```toml
disable_changelog = true
disable_bump_commit = true
ignore_merge_commits = true
generate_mono_repository_global_tag = false
monorepo_version_separator = "-v"

[monorepo.packages]
asyncgh = { path = "asyncgh" }
repokit = { path = "repokit" }
```

Use `bump: auto` only: with an explicit `patch`, `minor` or `major`, cocogitto
creates just the global tag, whatever that setting says, and no package tags.

```yaml
      - id: bump
        uses: hugoh/cog-bump@<pinned-sha>
        with:
          config: cog.toml
      - if: steps.bump.outputs.tags != ''
        run: |
          while IFS= read -r t; do
            [ -n "$t" ] && echo "released $t"
          done <<< '${{ steps.bump.outputs.tags }}'
```

Used by the reusable
[`release.yml`](https://github.com/hugoh/gh-workflows/blob/main/.github/workflows/release.yml)
in `hugoh/gh-workflows` and by `spoon-tools`' `spoon-tag.yml`.

## History

Originally lived at `cog-bump/` inside
[`hugoh/gh-workflows`](https://github.com/hugoh/gh-workflows), alongside that
repo's other composite actions. Split out into its own repo since GitHub
Marketplace only publishes an Action whose `action.yml` sits at a repository
root.
