# Agent loop (dev-kit)

Find, author, review, merge, deploy, verify: agents do the work, the owner is pulled in only where a mistake cannot be undone.
The design, with diagrams and the audit matrix, is the Notion page "Agent loop pipeline (dev-kit): design for review" (approved by the
owner on 11 Dec 2026). Tickets: SCRUM-286 (this core), SCRUM-287 (workflows and prompts), SCRUM-288 (JARVIS adopts it), SCRUM-289
(JARVIS deploy watcher), SCRUM-290 (release folders), SCRUM-291 (owner setup), SCRUM-292 (dispatcher and digest).

## Base and subclass

dev-kit ships the base; each repo extends it.

| Piece | dev-kit (the base) | each repo (the subclass) |
|---|---|---|
| Config | `loop/base.toml` | `.devkit/loop.toml` with `extends = "dev-kit:loop/base.toml@v1"` and only the keys that differ |
| Code | `loop/devkit_loop/` (standard library only) | a vendored copy in `.devkit/loop/`, checked by `python -m devkit_loop.vendorcheck` |
| CI | `.github/workflows/loop-pathguard.yml`, `loop-integrity.yml`, `loop-review.yml` (`workflow_call`) | one caller workflow that `uses:` them at a pinned ref |
| Prompts | `loop/prompts/author.md`, `reviewer.md` | `review.checklist` in `.devkit/loop.toml` |
| Deploy | `devkit_loop.watcher.DeployWatcher`: the order of decisions, state, kill switch, rollback count | a subclass with the hooks: head, ci, in_blackout, busy, release, check, rollback, verify, notify |

Merge rules: tables merge key by key; lists and values replace (a repo always states its full zone lists). `zones.default` is always
red, and a path that no pattern names is red. The most specific pattern wins (an exact path beats a glob, then more literal
characters); a tie between red and green is red.

## The checks

| Check | What fails it | Where its rules come from |
|---|---|---|
| `loop path guard` | a red or unlisted path changed, and no owner approved the current head | the PR's base commit |
| `loop test integrity` | fewer collected tests than the base, or a new skip / xfail / importorskip, without an owner's approval | the PR's base commit |
| `loop review` | (not a pass/fail check) the reviewer's verdict; stops at `review.max_rounds` and labels `needs-owner` | the PR's base commit |

The PR that first installs the loop in a repo fails the first two checks by design (the base has no loop yet): the owner merges it by hand.

## Budget

`budget.reviews_per_day`, `reviews_per_pr`, `tokens_per_day` and `tokens_per_pr` are enforced by the reviewer gate. Each review round
is recorded in a status comment on the PR (verdict and the tokens the run used, read from claude-code-action's execution file); only
comments by `review.reviewer_logins` count. Author sessions (`authors_per_day`, `max_concurrent_authors`) are enforced by the
dispatcher (SCRUM-292). Cloud author sessions do not report their tokens, so for them the budget is a count of sessions.

## Adopting it in a repo

1. `python loop/vendor.py <repo>`; write `<repo>/.devkit/loop.toml`; add CODEOWNERS for the red paths.
2. Add the caller workflow (see the header of each reusable workflow) pinned to a dev-kit commit or tag.
3. Owner: dev-kit → Settings → Actions → Access → "Accessible from repositories owned by the user"; the secrets and the
   `LOOP_ENABLED` variable named in `loop-review.yml`; the ruleset (SCRUM-291).
4. Subclass `DeployWatcher` for the repo's deploy, or set `deploy.runner = "none"`.

## Identity: read this before relying on the red zone

GitHub cannot tell two actors apart if they use the same account. Cloud Claude Code sessions open PRs as the owner's account, so for
those PRs an "owner approval" is impossible (GitHub does not let an author approve their own PR) and an agent holding that account's
token could do whatever the owner can. The red zone is mechanical only for authors with their own identity (a bot account, a GitHub
App). See SCRUM-291.

## Tests

    python -m unittest discover -s loop/tests
