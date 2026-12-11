# Agent loop (dev-kit)

Find, author, review, merge, deploy, verify: agents do the work, the owner is pulled in only where a mistake cannot be undone.
The design, with diagrams and the audit matrix, is the Notion page "Agent loop pipeline (dev-kit): design for review" (approved by the
owner on 11 Dec 2026). Tickets: SCRUM-286 (this core), SCRUM-287 (workflows and prompts), SCRUM-288 (JARVIS adopts it), SCRUM-289
(JARVIS deploy watcher), SCRUM-290 (release folders), SCRUM-291 (owner setup), SCRUM-292 (dispatcher and digest), SCRUM-301
(auto-merge), SCRUM-302 (planner), SCRUM-303 (goal epics in `/plan-work`).

## Base and subclass

dev-kit ships the base; each repo extends it.

| Piece | dev-kit (the base) | each repo (the subclass) |
|---|---|---|
| Config | `loop/base.toml` | `.devkit/loop.toml` with `extends = "dev-kit:loop/base.toml@v1"` and only the keys that differ |
| Code | `loop/devkit_loop/` (standard library only) | a vendored copy in `.devkit/loop/`, checked by `python -m devkit_loop.vendorcheck` |
| CI | `.github/workflows/loop-pathguard.yml`, `loop-integrity.yml`, `loop-review.yml`, `loop-automerge.yml`, `loop-dispatch.yml`, `loop-author.yml`, `loop-plan.yml` (`workflow_call`) | caller workflows that `uses:` them at a pinned ref |
| Prompts | `loop/prompts/author.md`, `reviewer.md`, `planner.md` | `review.checklist` in `.devkit/loop.toml` |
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
| `loop auto-merge` | (not a pass/fail check) turns GitHub's auto-merge on or off; see below | the PR's base commit |

The PR that first installs the loop in a repo fails the first two checks by design (the base has no loop yet): the owner merges it by hand.

The reviewer is told each changed path's zone, computed by `devkit_loop.prompt` from the base's zones; it never works zones out
from the patterns. The path guard and the prompt list a renamed file under both names (`git diff --no-renames`), so moving a red
file somewhere green is still red.

## Auto-merge (SCRUM-301)

With `merge.auto = true` (allowed only with `review.mode = "gate"` and a non-empty `merge.auto_authors`), `loop-automerge.yml` turns
GitHub's auto-merge on for a PR when: its author is one of `merge.auto_authors` (the loop's bots; a human's PR never merges itself),
it is open, not a draft and targets `project.base_branch`, the kill switch is off, every changed path (renames under both names) is
green, and the reviewer's latest review on the current head is APPROVED. GitHub then merges once the ruleset's required checks pass
on that head; the mutation is pinned to the head it was decided for. If every check has already passed, GitHub will not queue it, so
the PR is merged directly, pinned to that head. When any condition stops holding (a new push, a red path, a dismissed approval), the
loop turns auto-merge off again, but only where its own identity turned it on.

It merges as the loop App (`LOOP_REVIEWER_APP_ID`), which then needs Contents: Read and write; without the App it does nothing,
because a merge made with the workflow's `GITHUB_TOKEN` would not start the base branch's workflows (tests, deploy). The reviewer's
own token is still minted with contents read only. Owner setup: Settings → General → "Allow auto-merge"; the ruleset requires the
tests, `loop path guard` and `loop test integrity` checks. The reviewer's approval is the merge decision, so the review check need not
be required.

Limit: required checks are matched by name, so a PR that edits the caller workflow could fake them. `.github/**` must be red, and a
red PR never gets auto-merge.

## Budget

`budget.reviews_per_day`, `reviews_per_pr`, `tokens_per_day` and `tokens_per_pr` are enforced by the reviewer gate. Each review round
is recorded in a status comment on the PR (verdict and the tokens the run used, read from claude-code-action's execution file); only
comments by `review.reviewer_logins` count. Author runs (`authors_per_day`, `max_concurrent_authors`) are enforced by the
dispatcher, and each author run records its tokens in its own ledger comment on its PR (`<!-- devkit-loop:author -->`), so
`tokens_per_day` and `tokens_per_pr` count both roles. A run that ends without a PR has nowhere to record its tokens; it still counts
against `authors_per_day`.

## Dispatcher and author (SCRUM-292)

| Piece | What it does |
|---|---|
| `loop-dispatch.yml` + `devkit_loop/dispatcher.py` | Every 30 minutes: reads the Jira tickets labelled `dispatch.ready_label` and the project label in To Do; starts the repo's author workflow once per ticket (`workflow_dispatch`, inputs `ticket` and `mode`), within the kill switch, `authors_per_day`, `tokens_per_day` and `max_concurrent_authors`. An author quiet for `restart_after_hours` (no run, only a draft PR, nothing updated) is restarted `max_restarts` times, then listed for the owner. `--dry-run` prints the plan and starts nothing |
| `loop-author.yml` + `devkit_loop/author.py` | One run per start, restart or follow-up, as the author's own GitHub App. Start: reads the ticket from Jira, works on `loop/<KEY>-<slug>`, opens a draft PR. Follow-up: a CI failure or "changes requested" on its PR. CI passing on its draft marks it ready (no model run). Stops at `followups_per_pr` with `needs-owner` |
| `devkit_loop/digest.py` | The "Loop" section of a repo's daily health report: author runs, PRs opened and merged, `needs-owner` and `loop:paused` PRs, deploys and rollbacks from the watcher's state, the budget used today |

The dispatcher knows what ran from the run names: the caller workflow sets `run-name: loop author <KEY> <mode>`. A ticket counts
as taken once any run is named after it or one of the author's PRs carries its key. Restarting is the only retry: a run that fails
is not started again until it has been quiet for `restart_after_hours`.

## Planner (SCRUM-302)

A goal epic (dev-kit `shared/goal-epics.md`: labels `<project label>` and `loop:goal`, a statement and a done check) is planned,
sequenced and re-planned by `loop-plan.yml` + `devkit_loop/planner.py`. `/plan-work` can write the first plan by hand in the same
format (SCRUM-303); then the owner hands it to the loop by adding `loop:approved`.

| Step | What happens |
|---|---|
| Plan | No plan comment yet: the model proposes one (read-only tools; the plan is the JSON block of its answer). Python validates it (`goals.validate`: every ticket has acceptance criteria, a zone, an owner, known blockers, no cycle, at most `plan.max_tickets`) and posts it as revision 1, `proposed`. Nothing is created |
| Approve | The owner adds `plan.approved_label` after that revision. Only a label added by `plan.approvers` counts (Jira's changelog says who); plans and state count only from `plan.writers` |
| Create | Every ticket of the approved plan: parent the goal epic, labels `<label>`, `loop:for-author` or `loop:for-vision`, `loop:zone-red` where red, assignee `plan.assignee`, and a Blocks link per dependency |
| Offer | A ticket whose blockers are out of the way (Done in Jira, or merged and deployed: `deps.py`) and whose `files` overlap no ticket in flight gets `dispatch.ready_label` (author) or `plan.vision_ready_label` plus a comment (Vision) |
| Check | After a ticket lands, once per new live commit: `runs_on = "ci"` runs the approved command in a job with no secrets and a read-only token; `vps` asks Vision in a comment and reads its `devkit-loop:check` reply (only `plan.checkers`) |
| Finish | The check passes: evidence on the epic, `plan.goal_met_label`; the owner closes it. No agent moves anything to Done |
| Re-plan | A ticket labelled `needs-owner` (on Jira or its PR); every ticket landed but the check fails; with `plan.replan_on_merge`, every landing. The model proposes the next revision; it keeps every id (cancel, never drop). Up to `plan.max_new_without_approval` new tickets, no cancelled work in flight and the same statement and done check: `applied` at once. Anything bigger: `proposed`, the planner removes `loop:approved`, the owner approves again |
| Limits | `plan.max_tickets`, `plan.tokens` (the planner's and the goal PRs' author and reviewer tokens), `plan.max_days` (from the first approval), two invalid proposals in a row: the epic gets `loop:paused` and a comment. The owner removes the label to resume |

The dispatcher enforces the order too: it holds a ready ticket while a Jira blocker is not out of the way, when it is labelled
`loop:for-vision`, or when its planned files overlap an author run or open PR in flight.

**Deployed** means GitHub Deployments: the repo's `DeployWatcher` subclass implements `report(sha, description)` with
`deps.report_deployment` (a token with Deployments: write), and reports the commit it rolled back to after a rollback. Until a
repo reports deploys, blockers stay "merged, not deployed" (or set `plan.require_deployed = false`).

Dry run: `workflow_dispatch` with `dry-run` prints the plan (and what would be created, labelled or commented) in the run summary
and writes nothing to Jira. The model still runs, so a dry run costs tokens.

Jira Blocks links are written with the blocker as `inwardIssue` (it reads back on the blocked ticket as "is blocked by"). That
matched Jira Cloud through the Atlassian connector on 11 Dec 2026; the first real goal run checks it again.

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

So the author workflow refuses to run without `LOOP_AUTHOR_APP_ID` and `LOOP_AUTHOR_PRIVATE_KEY` (a second App, not the reviewer's: an
approval from a PR's own author does not count), and `dispatch.author_logins` must name that App's bot login. The workflow token
cannot be the author either: GitHub starts no workflows for a PR it opens, so CI and the reviewer would never run. What the author's
App may do is bounded by the ruleset (no pushes to the base branch, merges only after the required checks and reviews), not by its
prompt: install the App on that one repo with contents (write), pull requests (write), issues (write, for labels and comments) and
checks (read), and nothing else. The ruleset must not list the author App as a bypass actor.

## Tests

    python -m unittest discover -s loop/tests
