---
kind: handoff
status: "retired"
created: "2026-12-06T12:48:38Z"
created_at: "2026-12-06T12:48:38Z"
owner: ntwest
branch: main
scope: close-wej-p4
worktree: /mnt/work/projects/agent-practice-ops
base_commit: b0697175f0573957273d893ad9e3077b238c4aaf
supersedes: ""
handoff_reason: user_requested
host: claude-code
---

# Handoff: overnight maintenance pass on Agent Practice Ops

## Goal

The owner asked for an overnight Agent Practice maintenance pass: docs cleanup, git cleanup, architecture diagrams, Sprawl and build configuration. Reviewed work was to be committed and pushed to the `sengine-team` origin. The pass is finished, and the owner has now asked for shutdown.

This handoff retired on 2026-12-09 because the overnight run ended. The follow-ups below record what was open at shutdown.

## Done

- `241181b`: each hook command now ends with `|| true`, so a deleted plugin snapshot cannot block tool calls with exit 2. The hotfix was already in the installed copy of `3f97e00`; this commit records it in the repo. The commit also updates the hook-file test and the Grok installer note.
- `877549e`: moved the extraction plan from `docs/superpowers/plans/` to `docs/plans/`, fixed the README links, and set the redesign plan's Agent Index status to implemented.
- `a58c5b2`: added `docs/diagrams/` with a C4 component picture of the seven modules and an activity picture of `decide()`.
- `b069717`: restored `max_unpushed_commits = 30` in `agent-practice-sprawl.toml`.
- First push to the empty remote. `origin/main` equals local `main` at `b069717`, checked with `git ls-remote`.
- Before the push, gitleaks found no leaks in all history. The only emails in history are noreply addresses and test placeholders.
- One reviewer checked the changes, and its findings were fixed.
- Run `r-20261206-0002-18a3` was ended. No scheduled wakes were created.

## Not yet done

- `reports/` and `research_notes/` are untracked. They hold a research report from 2026-12-03 on keeping module imports acyclic. They were left untouched with their original bytes, and the owner must decide which repo they belong in.
- The installed host provider is still the `3f97e00` snapshot. It was not reinstalled from `b069717`, because nobody authorized changing the live tool.
- `just ci` has no TOML or Markdown lint. A trial run found 4 unformatted TOML files and 434 Markdown findings, 386 of them for line length. Adding these checks needs owner choices on tool pins and line length.

## Failed approaches

- Running `agent-practice-sprawl check` with baseline update did not record the 18 `boundary-edges` warnings marked "baseline none". This is likely a gap in the Sprawl tool, not in this repo.

## Key decisions

- The `|| true` edits from 2026-12-03 were committed rather than discarded. They matched the live installed snapshot, and `hook.py` always exits 0, so no hook path relies on a nonzero exit.
- The research files were not committed and not moved, to keep their bytes unchanged.

## Current state

`main` is clean and in sync with `origin/main` at `b069717`, apart from the two untracked research folders. On that commit `just ci` passes: 561 tests, a clean docs check, and Sprawl with 0 failures and 29 warnings.

## Pointers

- `docs/diagrams/README.md`
- `docs/plans/2026-12-03-extract-agent-runs.md`
- `agent-practice-sprawl.toml`
- `reports/Acyclic module dependency practice.md`

## Resume steps

1. Ask the owner where `reports/` and `research_notes/` belong.
2. Ask the owner to write the `owns` charter for `agent-ops-hooks`. It is at 208 of its 210-line budget.
3. If authorized, reinstall the providers from `b069717` with `./install.sh <host>`.

## Setup & warnings

The `gitleaks`, `taplo` and `markdownlint-cli2` mise shims have no global version. Run them as `mise x <tool>@<version> -- ...`.
