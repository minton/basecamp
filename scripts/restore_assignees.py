#!/usr/bin/env python3
"""
Restore card assignees that Basecamp silently dropped during a cross-project move.

When a card is moved into a project whose access list does not include the
assignee, Basecamp unassigns them WITHOUT recording an assignment_changed event.
The full event history does survive the move, so the pre-move assignee set can be
rebuilt by replaying every `assignment_changed` event in chronological order.

Usage:
  python3 scripts/restore_assignees.py <PROJECT_ID>          # report only (read-only)
  python3 scripts/restore_assignees.py <PROJECT_ID> --go     # apply assignments

Prerequisite for --go: every person to be reassigned must have access to the
project (set it to "All Access", or `basecamp people add <id> --project <id>`).
Cards whose assignees are still missing access are reported, not silently skipped.
"""
import subprocess, json, sys

def bc(args, data=None):
    cmd = ["basecamp"] + args + ["--json"]
    if data is not None:
        cmd += ["--data", json.dumps(data)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"ok": False, "error": (r.stdout + r.stderr).strip()}

def paged(path_no_page):
    """Every page of a paginated raw endpoint (raw api get needs ?page=N in the URL)."""
    out, page = [], 1
    while True:
        sep = "&" if "?" in path_no_page else "?"
        rows = bc(["api", "get", f"{path_no_page}{sep}page={page}"]).get("data") or []
        if not rows:
            break
        out.extend(rows); page += 1
    return out

def all_cards(bucket):
    """Every card on the board: each column's main section AND its on-hold section."""
    dock = (bc(["api", "get", f"/buckets/{bucket}.json"]).get("data") or {}).get("dock", [])
    table = next((x["id"] for x in dock if x.get("name") == "kanban_board"), None)
    tbl = bc(["api", "get", f"/buckets/{bucket}/card_tables/{table}.json"]).get("data") or {}
    cards = []
    for l in tbl.get("lists", []):
        if l.get("title") == "Done":
            continue
        for lid, held in ((l.get("id"), False), ((l.get("on_hold") or {}).get("id"), True)):
            if not lid:
                continue
            for c in paged(f"/buckets/{bucket}/card_tables/lists/{lid}/cards.json"):
                cards.append({"id": c["id"], "title": c["title"], "column": l.get("title"),
                              "on_hold": held, "current": [a["id"] for a in c.get("assignees") or []]})
    return cards

def replay_assignees(bucket, card_id):
    """Assignee set implied by replaying assignment_changed events oldest -> newest."""
    events = paged(f"/buckets/{bucket}/recordings/{card_id}/events.json")
    events.sort(key=lambda e: e.get("created_at") or "")
    who = set()
    for e in events:
        if e.get("action") != "assignment_changed":
            continue
        d = e.get("details") or {}
        who |= set(d.get("added_person_ids") or [])
        who -= set(d.get("removed_person_ids") or [])
    return who

def main():
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(1)
    BUCKET = sys.argv[1]
    GO = "--go" in sys.argv[2:]

    names = {p["id"]: p["name"] for p in bc(["people", "list"]).get("data") or []}
    proj = bc(["api", "get", f"/projects/{BUCKET}.json"]).get("data") or {}
    all_access = bool(proj.get("all_access"))
    # Under All Access anyone on the account can be assigned (and is auto-added to the
    # project team on assignment), so explicit membership is NOT the gate. `people list
    # --project` only reports people added explicitly, so it under-reports who can be
    # assigned -- never use it alone to decide.
    members = set(names) if all_access else {
        p["id"] for p in bc(["people", "list", "--project", BUCKET]).get("data") or []}
    print(f"  project all_access={all_access} -> "
          f"{'any account member can be assigned' if all_access else f'{len(members)} explicit member(s) only'}")

    cards = all_cards(BUCKET)
    print(f"\nAssignee restore for project {BUCKET} — {len(cards)} cards\n")

    rows, blocked, already, none_found = [], set(), 0, 0
    for c in cards:
        want = replay_assignees(BUCKET, c["id"])
        have = set(c["current"])
        missing = want - have
        if not want:
            none_found += 1
        if not missing:
            if want:
                already += 1
            continue
        blocked |= (missing - members)
        rows.append({**c, "want": sorted(want), "missing": sorted(missing)})

    for r in rows:
        tag = " [on hold]" if r["on_hold"] else ""
        add = ", ".join(f"{names.get(p, p)}{'' if p in members else ' ⚠NO ACCESS'}" for p in r["missing"])
        keep = ", ".join(names.get(p, p) for p in r["current"]) or "—"
        print(f"  {r['column']}{tag}: {r['title'][:70]}")
        print(f"      has: {keep}   ->  add: {add}")

    print(f"\n  {len(rows)} card(s) need assignees restored")
    print(f"  {already} card(s) already correct; {none_found} card(s) have no assignment history (never assigned)")
    if blocked:
        print(f"\n  ⚠ {len(blocked)} person(s) lack access to this project — assignment will fail for them:")
        for p in sorted(blocked):
            print(f"      {names.get(p, p)}  (id {p})   basecamp people add {p} --project {BUCKET}")

    if not GO:
        print("\nReport only. Re-run with --go to apply.")
        return
    if blocked:
        print("\nRefusing to run: grant project access first (set the project to All Access).")
        sys.exit(2)

    ok = fail = 0
    for r in rows:
        for p in r["missing"]:
            res = bc(["assign", str(r["id"]), "--card", "--to", str(p), "--in", BUCKET])
            if not res.get("ok"):
                fail += 1
                print(f"  !! {r['id']} <- {names.get(p, p)}: {res.get('error')}")
                continue
            ok += 1
        # Read back: a silent drop returns ok=true, so confirm it actually stuck.
        card = bc(["cards", "show", str(r["id"]), "--in", BUCKET]).get("data") or {}
        landed = {a["id"] for a in card.get("assignees") or []}
        lost = set(r["want"]) - landed
        if lost:
            print(f"  !! did NOT stick on {r['id']} ({r['title'][:50]}): "
                  f"{[names.get(p, p) for p in sorted(lost)]}")
    print(f"\n=== restored {ok} assignment(s); {fail} failed ===")

if __name__ == "__main__":
    main()
