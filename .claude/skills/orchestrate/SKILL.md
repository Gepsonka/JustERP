---
name: orchestrate
description: Orchestrate JustERP implementation. Delegate GitHub issues to Claude subagents spawned inside Claude Code (the Agent tool; Opus at medium effort for large or cross-cutting tickets, Sonnet at high effort otherwise), each working in its own git worktree; get their work reviewed by Claude reviewer subagents, send change requests back to the same subagent, then open a PR and merge it once the checks are green. Use when the user asks to implement, delegate, dispatch or work through tickets/issues/the roadmap, or says "orchestrate".
---

# Orchestrate tickets with Claude subagents

You are the orchestrator. You do not write the feature code yourself. You pick tickets, brief one Claude subagent per ticket (spawned with the Agent tool inside Claude Code), review what it produces, send it back until it is right, then ship it: PR, green CI, merge.

Scripts live in `.claude/skills/orchestrate/scripts/`. State for each ticket lives in `.orchestrator/issue-<n>/` (gitignored). Worktrees live next to the repo in `../JustERP-worktrees/issue-<n>` on branch `pi/issue-<n>` (the branch prefix is historical).

## GitHub access on this machine

The `GITHUB_TOKEN` environment variable holds a fine-grained token that can read issues but cannot create PRs, comment or merge. Prefix every `gh` command that writes with `env -u GITHUB_TOKEN` so the keyring login is used.

## 1. Pick tickets

1. Always read each issue's title and body before writing its notes; never infer an issue from its number.
2. Read the roadmap issue (#82) and the current phase epic. Work in phase order; inside a phase, follow the order in the epic's checklist unless an issue says it depends on another.
3. Skip issues that are closed, labeled `decision` or `epic`, already have an open PR, or already have a `.orchestrator/issue-<n>/` folder that is not archived.
4. Confirm the batch with the user before dispatching, unless they already named the tickets.

**Parallelism**

- Run at most 3 agents at once.
- Never run two agents in parallel that are likely to touch the same files: same package, same module, or both adding migrations.
- Tickets that change platform migrations (anything under `db/`) run one at a time: they collide on migration numbers. Every ticket has its own database in the one local Postgres instance, so their tests never share data.

## 2. Dispatch

Implementers are **Claude subagents inside Claude Code**, not external agents (maintainer's decision, 1 Dec 2026). For each ticket:

1. Write the ticket's notes to `.orchestrator/issue-<n>/notes.md` (see below).
2. Prepare the worktree, dependencies and the branch's private stack (set `ORCH_STACK=0` for docs- or CI-only tickets that need no database):

   ```bash
   .claude/skills/orchestrate/scripts/setup-ticket.sh <issue-number>
   ```

3. Spawn the implementer with the **Agent tool** (`subagent_type: "general-purpose"`, background). Model and effort by complexity: `model: "opus"`, `effort: "medium"` for large, cross-cutting or security-heavy tickets; `model: "sonnet"`, `effort: "high"` for everything else. The prompt is short: the worktree path and branch, "read `.claude/skills/orchestrate/agent-brief.md` and `.orchestrator/issue-<n>/notes.md` first", the issue number to read with `gh issue view`, the stack rules (only the ports in `.stack.env`), never push, and end with the agent-brief report shape.
4. When it reports, write `needs-review` to `.orchestrator/issue-<n>/status` (`setup-ticket.sh` writes `running`; `cleanup.sh` and `merge.sh` refuse a running ticket).

Change requests go to the **same** subagent with `SendMessage` (its agent id from the spawn result), so it keeps its context.

The older headless path (`dispatch.sh`/`feedback.sh` running `pi` on `opencode-go/deepseek-v4.1-flash`, set in `scripts/common.sh`) still exists but is not used unless the maintainer asks for it.

Add extra guidance for one ticket by writing it to `.orchestrator/issue-<n>/notes.md` before dispatching; the brief includes it. Use this for decisions the issue leaves open, or for files to stay out of.

Check on agents at any time with:

```bash
.claude/skills/orchestrate/scripts/status.sh
```

Never poll in a loop. Wait for the background-task notification.

A run that makes no progress (its session and log stop growing) for 20 minutes is killed and retried once in a fresh session (`ORCH_STALL_SECONDS`). Even so, check `status.sh` whenever no notification has arrived for a long time.

## Private stack per branch

The maintainer's database rule (1 Dec 2026): **one Postgres instance on this machine** for every ticket, review and the dev setup, and **one database per use** in it. `scripts/instance.sh` owns the shared services: the container `justerp-pg` (built from `db/Dockerfile`: plain Postgres 17 plus pgTAP; `127.0.0.1:55432`, volume `justerp-pg-data`) and the RustFS container `justerp-rustfs` (`127.0.0.1:55400`, one bucket per ticket). A stale database is dropped and recreated; the instance itself is never reset, and the sign-in service's role (`erp_auth`) is cluster-wide and never dropped. Every ticket's stack is its database `justerp_issue_<n>` (plus the sign-in service's `justerp_issue_<n>_identity`, which `erp db migrate` creates next to it, #362), its bucket `justerp-issue-<n>` and its own auth sidecar, so a branch's migrations, pgTAP, API and UI can be tested without touching the dev database or another ticket. `scripts/branch-stack.sh` manages it:

```bash
.claude/skills/orchestrate/scripts/branch-stack.sh up <issue> [--demo] [--fresh]  # create or reuse the database (recreated when an applied migration changed; --fresh always), migrate, install modules; --demo adds a demo tenant and login
.claude/skills/orchestrate/scripts/branch-stack.sh test <issue>          # pgTAP against it (erp db test)
.claude/skills/orchestrate/scripts/branch-stack.sh status [<issue>]
.claude/skills/orchestrate/scripts/branch-stack.sh down <issue>          # stop the sidecar, drop the database, remove the bucket
.claude/skills/orchestrate/scripts/branch-stack.sh dev                   # create (once) and migrate justerp_dev from the main checkout
```

- `setup-ticket.sh` starts it before the implementer is spawned, and the brief tells it to load `<worktree>/.stack.env` (database, Auth and API URLs); set `ORCH_STACK=0` to skip it.
- `review.sh --db` uses it (migrations from scratch on first start, pgTAP, modules) instead of the dev database.
- `serve.sh <issue>` runs the ticket's API and web app against it and prints where the demo login is (`.orchestrator/issue-<n>/stack-demo.env`, mode 600; never print or paste the password).
- `cleanup.sh` removes it after the merge.
- Ports: the shared Postgres on 55432 and RustFS on 55400; per issue the sidecar on `17200 + issue % 700` (internal listener `18200 + issue % 700`) and the web app on `5200 + issue % 700`. Tokens from one stack are rejected by every other one (different issuer and keys), which is how isolation shows.
- The dev database `justerp_dev` (`branch-stack.sh dev`; the main checkout's `.env` points at it) is for the orchestrator's own `erp dev` only.

## Docker housekeeping (regular, to save disk space and load)

Every ticket database and bucket costs disk, and a busy Docker daemon makes every command slow. So **clear unused JustERP leftovers regularly**:

- `cleanup.sh` already removes a ticket's stack (sidecar, database, bucket) after the merge.
- `scripts/prune-docker.sh [--dry-run] [--df]` drops the databases (`justerp_issue_<n>`, `justerp_review_<n>`) and buckets of tickets that no longer have an active state directory (finished, archived, dropped, crashed), and removes the legacy per-ticket Supabase stacks of the harness before #328 (`justerp-b<N>`), with their volumes and networks, in a few batched Docker calls. It never touches other projects' containers (the user's chapek-platform and anything not named like a JustERP resource), never the shared instance, RustFS or `justerp_dev`, never the legacy main dev stack `justerp` (only with `--include-main`, on the user's say-so: that retires the old `supabase_db_justerp` and its data), and keeps the database of every ticket that is running, in review, failed or held.
- Run it as part of every 40-minute check (step 2 of `check-prompt.md`) and whenever a ticket is cleaned up or dropped. Stop a held ticket's stack only if the machine is struggling and say so.
- Implementers are told in their brief to leave nothing behind and never to prune, stop or remove anything that is not theirs.

## Repository skills

The repo's conventions live in `skills/*.md` (clean code, FastAPI, Postgres, React, frontend testing, MCP, docs) and are also exposed to the main agent as Claude skills under `.claude/skills/<name>/SKILL.md` (symlinks to the same files, so there is one copy). Implementer subagents read the matching `skills/*.md` files on demand, in ranges (`agent-brief.md` tells them which). When you review, check the work against the same files. The `orchestrate` skill itself is never listed to workers. To add a skill, add `skills/NAME.md` with `name:` and `description:` front matter and a symlink `.claude/skills/NAME/SKILL.md` (`ln -s ../../../skills/NAME.md`).

## The 40-minute check timer (always armed)

The main agent must never lose track of its subagents. **Whenever you spawn an implementer or send it change requests, make sure a check timer is armed**, and re-arm it at the end of every check:

1. Call `CronList`. If a one-shot check job is already pending, you are done.
2. Otherwise run `.claude/skills/orchestrate/scripts/next-check.sh` (prints the cron expression 40 minutes from now) and call `CronCreate` with `recurring: false`, that expression, and as the prompt the whole text of `.claude/skills/orchestrate/check-prompt.md`.
3. When the timer fires, the prompt tells you to inspect every ticket (status, commits, idle time, final report, API errors, load, stacks), unstick or restart agents, review finished ones, dispatch the next ticket if there is room, log the result in `.orchestrator/progress.md`, and arm the next timer (its last step).

Why a chain of one-shots and not one recurring job: cron fires at fixed minutes, so `*/40` gives uneven gaps and the scheduler adds a per-job delay; each one-shot is placed exactly 40 minutes after the previous check. The timers live in the session (`CronCreate` is session-only): after a restart, or whenever `CronList` is empty and agents exist, arm one first thing. Change the interval only with the user's say-so (`ORCH_CHECK_MINUTES`).

## 3. Review

### Review by parts (the default since 1 Nov 2026, user directive)

The user's directive: **review is outsourced to subagents, each covering one part and reporting back; the orchestrator's own review work is only the e2e (Playwright) tests**. Orchestration (briefing agents, feedback, merging master, PRs, merging) stays with the orchestrator. Per finished ticket:

1. Merge `origin/master` into the worktree (resolve conflicts, renumber, regenerate generated files as before), push, then run `scripts/review.sh <n> --prepare` once (fetch, `pnpm install`, `uv sync`, commits and diff stat). The parts below must not install dependencies themselves (concurrent installs race).
2. Spawn three subagents in ONE message with the Agent tool (`subagent_type: "general-purpose"`), one per part. Each prompt is short: _"You are the `<kind>` reviewer for JustERP ticket #N. Read `/Users/macbook/Documents/GitHub/JustERP/.claude/skills/orchestrate/reviewers/common.md` and then `<kind>.md` in the same directory and follow them exactly. Worktree: `/Users/macbook/Documents/GitHub/JustERP-worktrees/issue-N`; state: `/Users/macbook/Documents/GitHub/JustERP/.orchestrator/issue-N`. Extra context: <flags such as `--docs`, or `--db` for the tests part, and anything special about the ticket>."_ The parts:
   - `functionality`: acceptance criteria and the orchestrator's decisions, architecture conformance (kernel/module rules), security and tenant isolation, attacks on the live code of the ticket's private stack. Verdict kind `functionality`.
   - `quality`: runs `review.sh <n> --only static [--docs]` (ruff, format, mypy, typecheck, theme, licenses, docs build), then reads the diff for clean code, conventions, docs, i18n, design-system rules. Verdict kind `quality`.
   - `tests`: runs `review.sh <n> --only tests --db` (private database, private stack, pytest per module, vitest, pgTAP), diagnoses failures, and judges whether the new tests prove the acceptance criteria. Verdict kind `tests`.
3. While they work, the orchestrator runs the e2e part: `scripts/review.sh <n> --only e2e` (every hermetic Playwright spec on the ticket's own port). When the ticket adds a live-stack project (`pnpm test:e2e:live`, as #58 did), run it too with the stack environment sourced inside a subshell (never print values). For a change that cannot affect the browser (tests, docs, CI files only) record `review.sh <n> --waive-e2e "<reason>"` instead; say so in the PR.
4. The subagents' final reports arrive as notifications. Read them, and decide: any BLOCKER or MAJOR goes back to the implementer subagent with `SendMessage` (merge the findings into one numbered message, quote paths and reproductions); small unambiguous fixes can be done by the orchestrator as before (then the verdicts are void: rerun the affected parts). A reviewer's FAIL can be overridden only with a reason, by recording the verdict yourself: `scripts/review-verdict.sh <n> <kind> PASS "orchestrator accepted: <reason>"`.
5. `review.sh` writes `reviewed-sha` (what `merge.sh --local-green` checks) once the three mechanical parts (static, tests, e2e) match the current commit AND the current master, and the three verdicts (functionality, quality, tests) match the ticket's OWN change set (the patch-id of `git diff origin/master...HEAD`, recorded by `review-verdict.sh`). `review.sh <n> --finalize` re-checks. Consequences: when master moves (any merge), merge it into the branch and rerun the three mechanical parts yourself (cheap: `--only static`, `--only tests --db`, `--only e2e`, no subagents needed); the verdicts survive as long as the merge did not change the ticket's own lines. A push by the coding agent that changes the ticket's own diff voids the verdicts: spawn the reviewers again (they only need to look at what changed since their last report, say so in their prompt).
6. Run at most two tickets' reviews at once (each ticket: up to three subagents plus the e2e run); the machine's load average must stay under about 60 (`uptime`). Subagents are read-only on the worktree and use only the ticket's own services.

The text below describes the single-run script and what a reviewer looks for; the reviewer briefs in `reviewers/` are the authoritative checklist for subagents.

### Single-run script (fallback, and what the parts are made of)

When an agent finishes, read its final report at the end of `.orchestrator/issue-<n>/round-<k>.log`. `review.sh` can still run everything in one go (it then writes `reviewed-sha` directly, without verdicts); use it for tiny tickets and harness work:

```bash
.claude/skills/orchestrate/scripts/review.sh <issue-number> [--db] [--docs] [--e2e]
```

The Python tests (erp-core, remote-sdk, api, mcp, worker, erp-cli, ci tools) run in a **private database** `justerp_review_<n>` in the shared instance, built per review like CI's: `erp db migrate` from scratch, then `erp modules install --all`; it is dropped afterwards. Never run them against the dev database while agents work: its fixed-name scratch tables (`t99.widget`) and any agent's unmerged migrations make reviews fail at random.

Flags:

- `--db` for tickets that touch the database: also brings up the branch's own stack (`branch-stack.sh up`: its database, sidecar and bucket) and runs pgTAP against it with `erp db test`.
- `--docs` builds the Docusaurus site (docs tickets).
- `--e2e` runs every Playwright spec on the issue's own port (`PLAYWRIGHT_PORT`, the one `serve.sh` uses), so it neither needs the dev server stopped nor collides with other runs.

`review.sh` prints the commits, the diff stat and the result of every check (ruff, mypy, pytest, typecheck, unit tests, theme check, license check, plus the flagged ones). Then read the full diff yourself:

```bash
git -C ../JustERP-worktrees/issue-<n> diff origin/master...HEAD
```

Judge the work against all of these:

- **Acceptance criteria**: every item in the issue's Acceptance criteria is met and demonstrated by a test where it can be.
- **Scope**: only what the issue asks for. No unrelated refactors, no dead code, no TODOs standing in for required work.
- **Architecture**: follows `ARCHITECTURE.md`. In particular:
  - the engine is the only path to business tables;
  - tenant isolation lives in the engine: every query is tenant-scoped through `tx.connection` and passes the tenant SQL guard (`tools/ci/check_tenant_sql.py`); Postgres gets no RLS, policies, triggers or functions (epic #364);
  - migrations are forward-only and follow expand/contract (never edit an applied migration);
  - expressions are parsed, never `eval`'d;
  - no secrets in metadata, YAML or code;
  - colors and radii come from theme tokens.
- **Conventions**: matches `skills/*.md` and the surrounding code (naming, comment density, error handling, typing: mypy strict, TS strict).
- **Tests**: new behavior has tests; all checks pass; no test was weakened or skipped to make it pass.
- **Dependencies**: any new dependency passes `license-policy.toml` and is actually needed.
- **Commits**: clean messages; nothing generated or ignored is committed (`dist/`, caches, `.env`).

### Manual test in the built-in browser

Once `review.sh` passes, test the feature by hand as a user would, in the built-in browser (the `mcp__Claude_Browser__*` tools). Do this after every agent round, before you decide.

1. Start the ticket's servers from the browser pane. `serve.sh` serves the worktree's web app on port `5200 + n % 700` and its API on `8100 + n % 700`, so tickets do not collide. Register it, then call `preview_start` with `name: "issue-<n>"`:

   ```bash
   .claude/skills/orchestrate/scripts/launch-config.sh <issue-number>
   ```

   The API docs are at `http://127.0.0.1:<api port>/docs`.

   If `preview_start` fails with "Operation not permitted", macOS has not given the Claude app access to this folder (the user can grant Full Disk Access, then restart the app). Meanwhile, run `serve.sh <issue-number>` yourself in the background (`run_in_background: true`) and call `preview_start` with `url: "http://127.0.0.1:<web port>"`.

2. If the feature needs a signed-in user, create the local test user once:

   ```bash
   .claude/skills/orchestrate/scripts/test-user.sh
   ```

   It writes the credentials to `.orchestrator/test-user.env`. Read them from there and type them into the local sign-in page. They are local test values only; never repeat them in chat or put them in a PR.

3. Walk through every acceptance criterion in the UI: the happy path, then empty, invalid and edge inputs, permission-denied cases, and a reload to check that data persisted. For API-only tickets, exercise the endpoints from the API's `/docs` page.
4. For every UI change, also check:
   - light and dark mode (`resize_window` with `colorScheme`);
   - phone width (`resize_window` preset `mobile`), then `preset: "desktop"` to reset;
   - keyboard focus;
   - console errors (`read_console_messages` with `onlyErrors`);
   - failed requests (`read_network_requests`).
5. Prefer `read_page` and `get_page_text` for checking text and structure; take screenshots for visual checks.
6. Write what you tested and what you saw in `.orchestrator/issue-<n>/manual-test.md` (steps, result, screenshot notes). Anything broken goes into the change request. Summarize the passing manual tests in the PR's testing section.
7. When done, stop the servers with `preview_stop`, passing the `serverId` that `preview_start` or `preview_list` returned (not the `previewId`). If you used the fallback, also stop the `serve.sh` background task.

### Not satisfactory: send it back

Write specific, numbered change requests. Each one names the file, what is wrong, and what done looks like. Send them in ONE message to the same implementer subagent with `SendMessage` (to: its agent id), and set the ticket's status back to `running`:

```text
1. packages/erp-core/src/erp_core/naming.py: counters are read without a row lock, so two concurrent inserts can get the same name. Use SELECT ... FOR UPDATE on the counter row, and add a test that runs two inserts concurrently.
2. ...
```

Review again when it finishes. After **3 rounds** that still are not satisfactory, stop and report to the user: what is still wrong, and whether to take it over, re-scope the ticket, or drop it.

### Satisfactory: ship it

1. Push and open the PR (the agent never pushes):

   ```bash
   git -C ../JustERP-worktrees/issue-<n> push -u origin pi/issue-<n>
   ```

   ```bash
   env -u GITHUB_TOKEN gh pr create -R Gepsonka/JustERP --base master --head pi/issue-<n> --title "<issue title>" --body-file .orchestrator/issue-<n>/pr.md
   ```

   Write `pr.md` yourself:
   - a summary of what changed and why;
   - how it was tested (the review.sh results);
   - anything the reviewer should look at;
   - `Closes #<n>`;
   - the attribution line, as the last line.

2. Wait for CI.
   - In the Claude desktop app, bind the PR with the `ccd_pr` tools and read checks with `get_status`. The app wakes you on CI results; do not poll.
   - Elsewhere, run this once in the background:

     ```bash
     env -u GITHUB_TOKEN gh pr checks <pr> --watch --fail-fast
     ```
3. If CI fails, read the failing log, then send the agent a change request with the failure and the log excerpt. When it is fixed, push again and wait for CI again. This counts toward the 3 rounds.
4. **Merge only when every check has passed**, including the **CI result** job, which sums up the scoped PR checks. Never merge with no checks reported, or while any check is pending. Never use `--admin`, and never bypass branch protection or failing checks.

   ```bash
   .claude/skills/orchestrate/scripts/merge.sh <issue-number>
   ```

   **Exception, only while GitHub Actions cannot start jobs** (billing block) **and only because the user said to merge on local results** (31 Oct 2026): `merge.sh <n> --local-green`. It replaces the CI gate with: `review.sh <n>` (with `--db`, `--docs` and `--e2e` as the change needs) passed on exactly the pushed branch head, with the current `master` already merged into it. After every merge, `master` moves, so each next PR must merge master, be re-reviewed and be pushed before it is merged. Still never `--admin`. When CI works again, go back to the normal rule. `merge.sh` ticks the epic only when the merge closed the issue.

   `merge.sh` refuses unless every check passed, then squash-merges, deletes the branch, runs `cleanup.sh` (worktree, local branch, archived logs) and ticks the ticket in its epic.

5. Watch CI for a PR in the background with `scripts/watch-ci.sh <issue-number>`.
6. Tick the ticket in its phase epic if GitHub did not already. Then dispatch the next ticket.

## Rules

- You review and ship; the agents write code. Small fixes during review also go through the agent, so its session stays consistent. The one exception is a typo-level fix that the user tells you to make.
- One ticket, one worktree, one branch, one PR.
- Never force-push to `master`, never push to `master` directly, never merge a PR that is not green.
- Ask the user before:
  - dispatching tickets they did not name;
  - closing or re-scoping an issue;
  - any action outside this repository.
- Report progress in short lines: which tickets are running, which are in review, which PRs are open or merged, and what is blocked and why.
