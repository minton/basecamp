#!/usr/bin/env python3
"""
Close out a cycle: carry unfinished cards from an old cycle project into the next
cycle (same-named column), preserving on-hold placement, then build a "Moved Work"
summary card in the old cycle and file it to Done.

Encapsulates the mechanics learned from real runs:
  - Cross-project moves require a WORMHOLE (direct moves 404).
  - A card table allows at most 4 wormholes -> we create/move/delete ONE at a time.
  - `cards list` omits on-hold cards -> we read on-hold sections explicitly.
  - The new cycle may already contain planned work -> we identify moved cards by a
    before/after id diff on each destination column, not by title alone.

Usage:
  python3 scripts/close_out_cycle.py <OLD_PROJECT_ID> <NEW_PROJECT_ID>          # dry run: prints the plan
  python3 scripts/close_out_cycle.py <OLD_PROJECT_ID> <NEW_PROJECT_ID> --go     # execute

Everything goes through the `basecamp` CLI (must be authenticated).
State is written to /tmp/close_out_<OLD>_<NEW>.json for recovery.
"""
import subprocess, json, sys, html

# Columns whose cards carry into the next cycle, in board order.
CARRY_ORDER = ["Triage", "Next", "In Progress", "Dev Complete", "Awaiting Build", "QA", "Awaiting Release Notes"]
# Columns that never carry over.
SKIP = {"Not now", "Done"}

def bc(args, data=None):
    cmd = ["basecamp"] + args + ["--json"]
    if data is not None:
        cmd += ["--data", json.dumps(data)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"ok": False, "error": (r.stdout + r.stderr).strip()}

def col_cards(bucket, list_id):
    """All cards in a column OR on-hold section (paginated). Column endpoint returns MAIN section only."""
    out, page = [], 1
    while True:
        d = bc(["api", "get", f"/buckets/{bucket}/card_tables/lists/{list_id}/cards.json?page={page}"])
        rows = d.get("data") or []
        if not rows:
            break
        out.extend(rows); page += 1
    return out

def ensure_on_hold(bucket, table_id, col_id):
    """Enable a column's On-hold section and wait until it really exists.

    `cards column on-hold` returns before the section is queryable, so firing
    re-parks immediately loses the first card or two to
    "Column ... does not have an on-hold section". Poll the card table instead.
    """
    bc(["cards", "column", "on-hold", str(col_id), "--in", bucket])  # idempotent
    for _ in range(30):
        tbl = bc(["api", "get", f"/buckets/{bucket}/card_tables/{table_id}.json"]).get("data") or {}
        for l in tbl.get("lists", []):
            if l.get("id") == int(col_id) and (l.get("on_hold") or {}).get("id"):
                return (l["on_hold"] or {}).get("id")
        bc(["me"])  # cheap call = brief delay
    return None

def discover(bucket):
    dock = (bc(["api", "get", f"/buckets/{bucket}.json"]).get("data") or {}).get("dock", [])
    table_id = next((x["id"] for x in dock if x.get("name") == "kanban_board"), None)
    tbl = bc(["api", "get", f"/buckets/{bucket}/card_tables/{table_id}.json"]).get("data") or {}
    cols = {}
    for l in tbl.get("lists", []):
        oh = l.get("on_hold") or {}
        cols[l.get("title")] = {"id": l.get("id"), "on_hold_id": oh.get("id"), "on_hold_count": oh.get("cards_count", 0)}
    return table_id, cols

def match_in_order(source_titles, new_cards):
    """Return new_cards ordered to follow source_titles (by title, consuming duplicates in order)."""
    pool = {}
    for c in new_cards:
        pool.setdefault(c["title"], []).append(c)
    ordered, leftover = [], list(new_cards)
    for t in source_titles:
        if pool.get(t):
            c = pool[t].pop(0); ordered.append(c)
            if c in leftover: leftover.remove(c)
    return ordered + leftover  # append anything unmatched so nothing is lost

def check_assignee_access(new_bucket, plan):
    """Assignees who'd be silently dropped by the move (no dest project access).

    Basecamp unassigns a person when a card lands in a project they can't see, with
    no error and NO assignment_changed event -- so this must be caught BEFORE moving.
    Checks the exact condition rather than comparing project head-counts, which is
    unreliable when a project is set to All Access.
    """
    # A project with all_access=true lets ANY account member be assigned (they are
    # auto-added to the project team on assignment), so nobody is at risk. Do not use
    # `people list --project` as the gate: it reports only explicitly-added people and
    # therefore under-reports who can be assigned.
    if (bc(["api", "get", f"/projects/{new_bucket}.json"]).get("data") or {}).get("all_access"):
        return {}
    members = {p["id"] for p in bc(["people", "list", "--project", new_bucket]).get("data") or []}
    names, at_risk = {}, {}
    for g in plan:
        for c in g["main"] + g["onhold"]:
            for a in c.get("assignees") or []:
                names[a["id"]] = a.get("name", a["id"])
                if a["id"] not in members:
                    at_risk.setdefault(a["id"], []).append(c["title"])
    return {names[pid]: titles for pid, titles in at_risk.items()}

def main():
    if len(sys.argv) < 3:
        print(__doc__); sys.exit(1)
    SRC, NEW = sys.argv[1], sys.argv[2]
    GO = "--go" in sys.argv[3:]

    src_table, src_cols = discover(SRC)
    new_table, new_cols = discover(NEW)

    # Build the carry-over plan.
    plan = []  # {name, dest_id, dest_onhold_needed, main:[cards], onhold:[cards], missing_dest}
    for name in CARRY_ORDER:
        sc = src_cols.get(name)
        if not sc:
            continue
        main_cards = col_cards(SRC, sc["id"]) if sc["id"] else []
        onhold_cards = col_cards(SRC, sc["on_hold_id"]) if sc["on_hold_id"] else []
        if not main_cards and not onhold_cards:
            continue
        dest = new_cols.get(name)
        plan.append({
            "name": name,
            "dest_id": dest["id"] if dest else None,
            "main": main_cards, "onhold": onhold_cards,
            "missing_dest": dest is None,
        })

    # Print the plan.
    print(f"\nClose-out plan: {SRC}  ->  {NEW}")
    total = 0
    for g in plan:
        flag = "  ⚠ NO MATCHING DEST COLUMN" if g["missing_dest"] else ""
        print(f"  {g['name']}: {len(g['main'])} main + {len(g['onhold'])} on-hold{flag}")
        total += len(g["main"]) + len(g["onhold"])
    print(f"  TOTAL: {total} cards")
    missing = [g["name"] for g in plan if g["missing_dest"] and (g["main"] or g["onhold"])]
    if missing:
        print(f"\n  ⚠ These columns have cards but no same-named column in the new cycle: {missing}")
        print("    Create the column in the new cycle (or decide a target) before running with --go.")

    # Assignees who cannot see the destination project would be SILENTLY unassigned.
    at_risk = check_assignee_access(NEW, plan)
    if at_risk:
        n = sum(len(v) for v in at_risk.values())
        print(f"\n  \u26a0 {len(at_risk)} assignee(s) cannot access the destination project.")
        print(f"    Moving now would SILENTLY unassign them from {n} card(s) (no error, no event):")
        for name, titles in sorted(at_risk.items()):
            print(f"      {name}  ({len(titles)} card(s))")
        print(f"    Fix: set project {NEW} to \"All Access\" in the Basecamp UI (readable as")
        print(f"         project.all_access, but not writable via the API),")
        print(f"         or: basecamp people add <id> --project {NEW}")

    if not GO:
        print("\nDry run. Re-run with --go to execute.")
        return
    if missing:
        print("\nRefusing to run with unresolved column mismatches. Fix and retry.")
        sys.exit(2)
    if at_risk:
        if "--force-unassign" in sys.argv[3:]:
            print("\n--force-unassign given: proceeding, those assignees WILL be dropped.")
        else:
            print("\nRefusing to run: assignees would be silently dropped. Grant access first.")
            print("  (Override with --force-unassign if losing those assignees is intended.)")
            sys.exit(4)

    statefile = f"/tmp/close_out_{SRC}_{NEW}.json"
    results = {}  # name -> {"main":[{title,url}], "onhold":[{title,url}]}

    # Move ONE destination column at a time (create -> move -> delete) to respect the 4-wormhole cap.
    for g in plan:
        name, dest_id = g["name"], g["dest_id"]
        cards = g["main"] + g["onhold"]
        print(f"\n=== {name}: moving {len(cards)} ===")
        wh = bc(["api", "post", f"/buckets/{SRC}/card_tables/{src_table}/wormholes.json"],
                data={"destination_recording_id": int(dest_id)})
        wid = (wh.get("data") or {}).get("id")
        if not wid:
            print(f"  !! wormhole failed: {wh.get('error')}"); sys.exit(3)
        before = {c["id"] for c in col_cards(NEW, dest_id)}
        for c in cards:
            m = bc(["api", "post", f"/buckets/{SRC}/card_tables/cards/{c['id']}/moves.json"],
                   data={"column_id": wid})
            if not m.get("ok"):
                print(f"  !! move failed {c['id']}: {m.get('error')}")
        after = []
        for _ in range(60):
            after = col_cards(NEW, dest_id)
            if len(after) >= len(before) + len(cards):
                break
            bc(["me"])  # cheap call = brief delay
        new_cards = [c for c in after if c["id"] not in before]
        print(f"  arrived: {len(new_cards)}/{len(cards)}")

        main_titles = [c["title"] for c in g["main"]]
        onhold_titles = [c["title"] for c in g["onhold"]]
        onhold_new = [c for c in new_cards if c["title"] in set(onhold_titles)]
        main_new = [c for c in new_cards if c not in onhold_new]

        if onhold_new:
            if not ensure_on_hold(NEW, new_table, dest_id):
                print(f"  !! could not create On-hold section on dest column {dest_id}")
            parked = 0
            for c in onhold_new:
                for _ in range(3):  # section creation can still lag a beat
                    r = bc(["cards", "move", str(c["id"]), "--on-hold", "--in", NEW])
                    if r.get("ok"):
                        parked += 1
                        break
                    bc(["me"])  # brief delay before retry
                else:
                    print(f"  !! on-hold failed {c['id']}: {r.get('error')}")
            print(f"  re-parked on-hold: {parked}/{len(onhold_new)}")

        results[name] = {
            "main": [{"title": c["title"], "url": c["app_url"]} for c in match_in_order(main_titles, main_new)],
            "onhold": [{"title": c["title"], "url": c["app_url"]} for c in match_in_order(onhold_titles, onhold_new)],
        }
        bc(["api", "delete", f"/buckets/{SRC}/card_tables/wormholes/{wid}.json"])
        json.dump(results, open(statefile, "w"), indent=2)  # incremental recovery point

    # Build the Moved Work body: bold column headers; on-hold as its own group right after its column.
    parts = ["<ul>"]
    for g in plan:
        r = results.get(g["name"], {})
        if r.get("main"):
            parts.append(f"<li><strong>{html.escape(g['name'])}</strong><ul>")
            parts += [f'<li><a href="{html.escape(i["url"])}">{html.escape(i["title"])}</a></li>' for i in r["main"]]
            parts.append("</ul></li>")
        if r.get("onhold"):
            parts.append("<li><strong>On Hold</strong><ul>")
            parts += [f'<li><a href="{html.escape(i["url"])}">{html.escape(i["title"])}</a></li>' for i in r["onhold"]]
            parts.append("</ul></li>")
    parts.append("</ul>")
    body = "".join(parts)

    # Create the Moved Work card in the OLD cycle and file it to Done.
    src_done = src_cols["Done"]["id"]
    any_col = next(iter(c["id"] for c in src_cols.values() if c["id"]))
    moved = bc(["card", "Moved Work", body, "--column", str(any_col), "--in", SRC])
    mid = (moved.get("data") or {}).get("id")
    bc(["cards", "move", str(mid), "--to", str(src_done), "--in", SRC])
    total_moved = sum(len(r["main"]) + len(r["onhold"]) for r in results.values())
    print(f"\n=== DONE: moved {total_moved} cards; Moved Work card {mid} filed to Done ===")
    print(f"    https://app.basecamp.com/3683996/buckets/{SRC}/card_tables/cards/{mid}")

if __name__ == "__main__":
    main()
