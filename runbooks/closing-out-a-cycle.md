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
