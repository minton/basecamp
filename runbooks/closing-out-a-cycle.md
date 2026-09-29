# Runbook: Closing out a cycle

## What / when

Run this at the **end of a cycle**, once the next cycle's project exists. It carries every **unfinished** card from the ending ("old") cycle into the next ("new") cycle — keeping each card in the **same-named column** it was in — and then creates a **"Moved Work"** card in the old cycle that lists what moved, grouped by column, with links to the moved cards in the new cycle. Finally it files that "Moved Work" card under **Done** in the old cycle.

Each cycle is a separate Basecamp **project (bucket)** with one card table; columns share names across cycles.

## Golden rules

1. **Never move cards out of the `Done` column.** Completed work stays in the old cycle.
2. **Do not rename cards.** Use each card's **exact current title** as the link text in the Moved Work card.
3. **Order matters:** move the cards **and capture their new URLs first**, *then* build and create the "Moved Work" card (so its links resolve), *then* move "Moved Work" to Done **last**.
4. Cross-project moves go through a **wormhole** (direct moves are not supported). The new cycle's board must be enabled (it always is for a live cycle).
5. Pause and show the operator the grouped carry-over list **before** moving anything.
6. **Set the destination project to "All Access" BEFORE moving any cards.** A card moved into a project the assignee cannot access is **silently unassigned** — no error, no `assignment_changed` event. See Step 0.

## Automated path (recommended)

[`scripts/close_out_cycle.py`](../scripts/close_out_cycle.py) encodes this whole procedure (wormhole moves, the 4-wormhole cap, on-hold handling, before/after diffing, and the Moved Work card). **Run it as a dry run first** to review the plan, then with `--go`:

```bash
python3 scripts/close_out_cycle.py {SRC} {NEW}        # dry run: prints the carry-over plan + any column mismatches
python3 scripts/close_out_cycle.py {SRC} {NEW} --go   # execute
```

Show the dry-run plan to the operator for confirmation before running with `--go`. It refuses to run if a source column has cards but the new cycle has no same-named column (resolve first — see Field notes). The manual steps below are the reference / fallback and explain what the script does.

## Inputs

- **Old cycle**: project URL or id → `{SRC}` (bucket id).
- **New cycle**: project URL or id → `{NEW}` (bucket id).

---

## Step 0 — Resolve context

> 🚨 **Prerequisite: the destination project must be "All Access" (or already include every assignee).**
> Basecamp drops an assignee when a card lands in a project that person cannot access. It happens
> **silently** — the move reports success and **no `assignment_changed` event is written**, so nothing
> in the card's history marks the loss. Fix this *before* Step 2.
>
> **Check it with `project.all_access`** — readable via the API, but **not writable** (`projects update`
> exposes only `--name` / `--description`), so flipping it on is a UI step: project → *Change who can
> see this* → All Access.
> ```bash
> # THE check. true => any account member can be assigned; nobody will be dropped.
> basecamp api get "/projects/{NEW}.json" --jq '{name: .data.name, all_access: .data.all_access}'
> # If all_access is false, mirror the source project's membership instead:
> basecamp people add <id> [<id>...] --project {NEW}
> ```
> ⚠️ **Do NOT gauge this with `basecamp people list --project`.** It returns only people added
> **explicitly**, so an All Access project can list 1 person while all 263 account members can in fact
> be assigned — a false alarm that looks exactly like the real failure. Under All Access, assigning
> someone **auto-adds them to the project team**, which is why the list grows as you assign.
> **If you already moved cards without doing this**, it is recoverable — see
> [`scripts/restore_assignees.py`](../scripts/restore_assignees.py) and the 2026-09-29 field note.


```bash
basecamp url parse "<old cycle url>" --json      # -> project_id = {SRC}
basecamp url parse "<new cycle url>" --json      # -> project_id = {NEW}

# Card table id for the OLD cycle (needed to create wormholes on it):
basecamp api get "/buckets/{SRC}.json" --jq '.data.dock[] | select(.name=="kanban_board") | .id'   # -> {SRC_TABLE}

# Column name -> id maps for both cycles:
basecamp cards columns --in {SRC} --jq '[.data[] | {title, id}]'
basecamp cards columns --in {NEW} --jq '[.data[] | {title, id}]'
```

Confirm the two cycles have the same column names. Build a `columnName -> {NEW} columnId` lookup.

## Step 1 — Identify carry-over cards

```bash
basecamp cards list --in {SRC} --json    # cards grouped under .parent.title
```

**Carry over** every card in these columns — by default:
`Triage`, `Next`, `In Progress`, `Dev Complete`, `Awaiting Build`, `QA`, `Awaiting Release Notes`
(plus any cards sitting in a column's **on-hold** section).

**Do NOT carry over**: the `Done` column (rule #1) and the `Not now` column. (These defaults match current practice; confirm with the operator if a cycle differs.)

> ⚠️ **`cards list` does NOT include on-hold cards.** Cards parked in a column's **On hold** section belong to a separate list and are invisible to `cards list` (and to `cards list --column`). You must fetch them separately, or you will silently leave work behind. Find on-hold sections and their cards from the card table object:
> ```bash
> # Each column that has an On hold section exposes it as list.on_hold
> basecamp api get "/buckets/{SRC}/card_tables/{SRC_TABLE}.json" \
>   --jq '.data.lists[] | select(.on_hold) | {column: .title, on_hold_list: .on_hold.id, count: .on_hold.cards_count}'
> # Then list that section's cards:
> basecamp api get "/buckets/{SRC}/card_tables/lists/{ON_HOLD_LIST_ID}/cards.json" --jq '[.data[] | {id, title}]'
> ```

Group the cards by column (treating each **On hold** section as its own group) and **show the operator for confirmation before proceeding.** Record for each card: `id`, `title`, source column, and whether it was on-hold.

> **Prep:** if any on-hold cards are moving, make sure the destination cycle's matching column has its **On hold** section enabled first (`basecamp cards column on-hold {NEW_COL_ID} --in {NEW}`), so you can re-park them after the move (Step 3). Verify with the `list.on_hold.id` from the new cycle's card table.

## Step 2 & 3 — Move the cards, one destination column at a time

> ⚠️ **A card table allows a maximum of 4 wormholes at once.** With 5–7 carry-over columns you cannot create them all up front — you must **create → move → delete** per destination column (or in batches ≤ 4), freeing slots as you go. Deleting a wormhole after its cards have arrived is safe.

For **each** destination column that will receive cards:

```bash
# a) Create the wormhole on the OLD table pointing at the NEW cycle's same-named column
WH=$(basecamp api post "/buckets/{SRC}/card_tables/{SRC_TABLE}/wormholes.json" \
      --data '{"destination_recording_id": {NEW_COL_ID}}' --jq '.data.id')
#    Title comes back as "New Cycle › Card Table › Column" — confirms the target.

# b) Record the destination column's existing card ids BEFORE (the new cycle often already
#    has planned work), so you can identify exactly which cards you moved:
basecamp api get "/buckets/{NEW}/card_tables/lists/{NEW_COL_ID}/cards.json" --jq '[.data[].id]'

# c) Move each carry-over card for this column into the wormhole:
basecamp api post "/buckets/{SRC}/card_tables/cards/{CARD_ID}/moves.json" --data '{"column_id": '"$WH"'}'

# d) Moves are ASYNC (a second or two). Poll until the expected count arrives:
basecamp api get "/buckets/{NEW}/card_tables/lists/{NEW_COL_ID}/cards.json" --jq '[.data[] | {id, title, url: .app_url}]'

# e) Delete the wormhole to free a slot for the next column:
basecamp api delete "/buckets/{SRC}/card_tables/wormholes/{WH}.json"
```

Each moved card gets a **new id** in `{NEW}`, keeps its title and comments/attachments, and disappears from the old board. The moved cards are `(ids after) − (ids before)`; capture their `app_url` here for Step 5.

**On-hold cards:** move them through their column's wormhole like the rest (they land in the column's main section), then re-park each in the destination's On hold section:

```bash
basecamp cards move {NEW_CARD_ID} --on-hold --in {NEW}
```

> Note: `/card_tables/lists/{colId}/cards.json` returns a column's **main** section only. Read the destination's On hold section (`list.on_hold.id`) separately to capture those cards' URLs.

## Step 4 — Capture the moved cards' new URLs

Re-read each destination column in the new cycle and match the moved cards **by title** to get their new app URLs:

```bash
basecamp cards list --in {NEW} --column {NEW_COL_ID} --jq '[.data[] | {title, url: .app_url}]'
```

Build, in board order, a mapping: `column -> [ {title, url}, ... ]`.

## Step 5 — Build the "Moved Work" body (HTML)

Card content is sent as-is, so author HTML directly — a nested list with **bold column headers** and one link per moved card (verbatim titles):

```html
<ul>
  <li><strong>Next</strong>
    <ul>
      <li><a href="{url}">{exact card title}</a></li>
      ...
    </ul>
  </li>
  <li><strong>In Progress</strong>
    <ul>
      <li><a href="{url}">{exact card title}</a></li>
      ...
    </ul>
  </li>
  ...
</ul>
```

Include only columns that actually had cards moved, in board order.

## Step 6 — Create the "Moved Work" card in the OLD cycle

```bash
basecamp card "Moved Work" '<ul>…the HTML from Step 5…</ul>' --in {SRC} --column {SRC_ANY_WORKING_COL_ID}
# -> returns the new card id {MOVED_CARD_ID}
```

Verify it renders correctly and every link points to the right card in the new cycle:

```bash
basecamp cards show {MOVED_CARD_ID} --in {SRC} --md
```

## Step 7 — File "Moved Work" under Done (last)

```bash
basecamp cards move {MOVED_CARD_ID} --to {SRC_DONE_COL_ID} --in {SRC}
```

## Step 8 — Clean up the wormholes

Remove each wormhole created in Step 2 so no portals linger on the old board:

```bash
basecamp api delete "/buckets/{SRC}/card_tables/wormholes/{WH}.json"
```

---

## Quick reference (mechanism that was verified live)

- Direct cross-project move → **fails** (`Not Found`). Must use a wormhole.
- Create wormhole: `POST /buckets/{SRC}/card_tables/{SRC_TABLE}/wormholes.json` body `{"destination_recording_id": <newColumnId>}` → returns `.id`. Requires the **destination board enabled**.
- Move card into wormhole: `POST /buckets/{SRC}/card_tables/cards/{cardId}/moves.json` body `{"column_id": <wormholeId>}` (async).
- Delete wormhole: `DELETE /buckets/{SRC}/card_tables/wormholes/{wormholeId}.json`.
- **Max 4 wormholes per card table** → create/move/delete per destination column.
- **`cards list` omits on-hold cards** → read on-hold sections via `card_table.lists[].on_hold.id`.
- `/card_tables/lists/{listId}/cards.json` returns a column's **main** section only; paginate with `?page=N`.
- Card table id = project dock's `kanban_board` id.
- Column card counts (incl. per-column `on_hold.cards_count`) come from the card table object's `lists`.

## Field notes (from real runs)

**2026-08-17 — 26-4🧊 (`45737267`) → 26-5 (`45737270`), 50 cards.** Went cleanly end to end. Learnings folded into this runbook and the script:

- **On-hold cards are easy to miss.** `cards list` reported 45 carry-over cards; there were actually **50** — 5 sat in In Progress's On-hold section, which `cards list` doesn't return. Always enumerate on-hold sections (Step 1). The script does this automatically.
- **4-wormhole cap is real.** Creating wormholes for all destination columns up front failed on the 5th. Fix: **create → move → delete one destination column at a time** (script does this; never more than 1 live wormhole).
- **The new cycle already had planned work** (8 cards in Next). Identify moved cards by a **before/after id diff** per destination column — don't assume the column was empty and don't rely on title matching alone.
- **Enable the destination's On-hold section before re-parking** on-hold cards (`cards column on-hold {NEW_COL}`). The script does this idempotently.
- **Column set can differ between cycles.** 26-4🧊 had an `Awaiting Build` column that 26-5 lacks (it was empty, so no impact). If a *populated* column has no same-named destination, the script stops and asks you to resolve it — create the column in the new cycle first, or decide an alternate target.
- **Rendering choice:** on-hold cards were listed under their own top-level **On Hold** group placed right after In Progress (not nested inside it). Change `close_out_cycle.py`'s body-building section if a different layout is preferred.
- **Pagination:** raw `api get` paginates via `?page=N` in the URL — the `--page` *flag* is a list-command flag and silently no-ops on the passthrough.

**2026-09-29 — 26-5 (`45737270`) → 26-5🧊 (`45737273`), 44 cards.** Clean run; one new failure mode found and fixed:

- **Enabling an On-hold section is not immediately effective.** `cards column on-hold {NEW_COL}` returned success, but the first two `cards move --on-hold` calls fired right after it failed with `Column 'In Progress' does not have an on-hold section` — the section wasn't queryable yet. The two cards landed in the column's main section and had to be re-parked by hand. `close_out_cycle.py` now has `ensure_on_hold()`, which enables the section and then **polls the card table until `list.on_hold.id` appears** before re-parking, and retries each re-park up to 3×. The script's `re-parked on-hold` line now prints `parked/expected` so a shortfall is visible.
- **Watch the on-hold count when verifying**, not just the column total: the failure above left In Progress showing 9 main + 4 on-hold instead of 7 + 6 — the column total was right, so a total-only check would have missed it.
- **Comment preservation confirmed** across the wormhole: 260 comments over 28 cards arrived intact. Note the field is `comments_count` (plural) on `cards list`; `cards show` has no `comment_count`, so reading that name silently returns 0 and looks like data loss.
- `Awaiting Build` existed in 26-5 but not 26-5🧊; empty again, so no impact — it has now been absent from the destination two cycles running.

**2026-09-29 (same run) — assignees silently lost, and recovered.** The destination project was **not** set to All Access, so 34 of the 44 moved cards arrived **unassigned**: Basecamp drops an assignee who cannot see the destination project. This is the nastiest failure in this runbook because it is completely silent — the move returns success, and **no `assignment_changed` event is written for the removal**, so the card's own history does not record it.

- **Prevention** is now golden rule #6 + a Step 0 prerequisite, and `close_out_cycle.py` refuses to run when any carry-over card's assignee lacks destination access (checked per-assignee, not by comparing project head-counts, which is unreliable under All Access). Override with `--force-unassign` only if the loss is intended.
- **Recovery** — [`scripts/restore_assignees.py`](../scripts/restore_assignees.py). The *removal* leaves no event, but the whole prior `assignment_changed` history **does survive the wormhole**, so the pre-move assignee set can be rebuilt by replaying every `assignment_changed` event oldest → newest (`added_person_ids` / `removed_person_ids`). Run it read-only first; `--go` applies.
  ```bash
  python3 scripts/restore_assignees.py {NEW}        # report
  python3 scripts/restore_assignees.py {NEW} --go   # apply
  ```
- **The replay is verifiable, so verify it.** Cards whose assignee happened to have access kept it; the replay reproduced those exactly (5/5), and predicted no assignee that contradicted a surviving one (0 contradictions). Check both before trusting a restore.
- **`/recordings/{id}/events.json` paginates** — one page returned 15 of 33 events. Reading only page 1 truncates history and silently corrupts the replay. Fetch every page (`?page=N`).
- Assignment restore must cover **on-hold cards too** — they are not in `cards list`, same trap as the move itself.

**2026-09-29 (same run) — `people list --project` is the wrong access check.** While recovering the assignees above, the first version of both scripts gated on project membership and declared 7 people blocked. That was a **false alarm**: the project was already All Access, and assigning a non-member succeeded immediately and stuck.

- **`project.all_access` is the real signal**, and it *is* exposed on `GET /projects/{id}.json` (read-only — still not writable, so turning it on remains a UI step). `all_access: true` ⇒ any account member can be assigned; no one can be dropped.
- **`basecamp people list --project` only returns explicitly-added people.** On an All Access project it listed **1** person while all **263** account members were assignable. Gating on it blocks valid work and mimics the real failure.
- **Assigning under All Access auto-adds the person to the project team** — `people.team.count` on the project went 1 → 2 the moment the first assignment landed. So the membership list is an *output* of assigning, not a precondition for it.
- Both scripts now short-circuit on `all_access` and fall back to a membership check only when it is false. `restore_assignees.py` additionally **reads each card back** after assigning, since a silent drop returns `ok: true`.
