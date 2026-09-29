# Basecamp Playbooks

A collection of **runbooks** (playbooks) for recurring Basecamp chores, executed by Claude Code through the `basecamp` CLI skill. The goal is to run these tasks consistently and largely automatically instead of doing them by hand each time.

## How to run a runbook

Tell Claude which runbook to run (e.g. *"close out a cycle"*). Claude opens the matching file in `runbooks/`, then follows it step by step, pausing to confirm before any bulk or irreversible action (moving cards, creating projects, trashing things).

## Runbook index

| Runbook | File | What it does |
|---------|------|--------------|
| Closing out a cycle | [`runbooks/closing-out-a-cycle.md`](runbooks/closing-out-a-cycle.md) | Carry unfinished cards from the ending cycle into the next cycle (same column), then create a "Moved Work" summary card. Automated by [`scripts/close_out_cycle.py`](scripts/close_out_cycle.py). |

## Conventions

- **One CLI**: everything goes through the `basecamp` skill/CLI. Prefer `--json` / `--jq` for machine steps and `--md` when showing results to a person.
- **Parse URLs first**: `basecamp url parse "<url>"` to extract `account_id` / `project_id` (bucket) / `recording_id` before acting.
- **Each cycle is its own project (bucket)** with **exactly one card table** whose columns share the same names across cycles (Triage, Not now, Next, In Progress, Dev Complete, Awaiting Build, QA, Awaiting Release Notes, Done). Map columns **by name** between cycles.
- **Raw API passthrough**: for endpoints the CLI doesn't wrap, use `basecamp api {get,post,put,delete} <path> [--data '<json>']`. Paths look like `/buckets/{bucket}/...` — the account is added automatically.
- **Confirm before bulk/irreversible actions.** Never move cards out of a **Done** column.
- **Work directly on `master`.** Don't create feature branches or PRs for changes in this repo — commit straight to `master` (and push when asked).

## Key facts learned about the Basecamp API (relevant to these runbooks)

- **Cards cannot be moved directly across projects.** Passing a column id from another project to a card move returns `Not Found` (tested with boards enabled on both sides).
- **Cross-project moves require a "wormhole"** created on the *source* card table that points at a *destination* column in the other project; you then "move" the card into the wormhole. See the runbook for exact commands. This preserves the card's comments/attachments and gives it a **new card id** in the destination bucket (mirrors Basecamp's native *Move*).
- **Wormhole creation requires the destination board to be enabled** (real cycle projects always are).
- **A card table allows at most 4 wormholes** — for moves spanning more than 4 destination columns, create/move/delete wormholes in batches.
- **`cards list` does NOT return on-hold cards.** A column's On-hold section is a separate list; read it via the card table object's `lists[].on_hold.id`. Per-column counts also live on the card table object.
- The card table id equals the project dock's `kanban_board` entry id: `basecamp api get "/buckets/{bucket}.json"` → dock item where `name == "kanban_board"`.
