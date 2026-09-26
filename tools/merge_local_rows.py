"""Rebase our local transport rows onto an upstream worldReachableTiles.db.

Upstream (ShaggyHW) owns the tile grid and its own transport rows, so a merge starts from THEIR db
and re-adds ours on top. Three things must be remapped or the graph builder quietly drops rows:

  * ids             ours are numbered above the upstream max of the day, and upstream then uses
                    those numbers for its own new rows (2026-09-26: object 1067-1073 were ours and
                    are now his).
  * next_node_id    a chained row - an object that opens a menu, then the menu entry - points at
                    another row by id, so a re-ID has to follow the pointer.
  * requirements    a ";"-separated list of requirement ids; ours move, upstream's do not.

WHICH ROWS ARE OURS is taken from the two databases, never from a hand-kept list: ours = the rows in
our db whose id is absent from the upstream BASE we last merged from. A list gets stale (in
2026-09-24 a content-match dropped 56 rows silently, because the previous merge had already rewritten
their requirement ids); the id difference cannot.

A row of ours that upstream now carries itself is dropped and anything chaining to it is repointed at
upstream's copy - decided by comparing every column except the id.

    python tools/merge_local_rows.py --ours ours.db --base upstream-old.db --new upstream-new.db \
                                    --out merged.db [--json local_additions.json]
"""
import argparse, io, json, os, shutil, sqlite3

TABLES = ["teleports_requirements", "teleports_ifslot_nodes", "teleports_item_nodes",
          "teleports_object_nodes", "teleports_npc_nodes", "teleports_door_nodes",
          "teleports_POA_nodes", "teleports_useOn_nodes", "teleports_fairy_rings_nodes",
          "teleports_lodestone_nodes"]
SENTINEL = 90000          # upstream parks an impossible requirement at 99999 ("Unkown")

ap = argparse.ArgumentParser()
ap.add_argument("--ours", required=True)
ap.add_argument("--base", required=True, help="the upstream db our rows were added on top of")
ap.add_argument("--new", required=True, help="the upstream db to rebase onto")
ap.add_argument("--out", required=True)
ap.add_argument("--json", help="also refresh this local_additions.json (notes are kept)")
a = ap.parse_args()


def ro(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    c.row_factory = sqlite3.Row
    return c


def cols(conn, t):
    return [r[1] for r in conn.execute("pragma table_info(%s)" % t)]


ours, base = ro(a.ours), ro(a.base)
if os.path.exists(a.out):
    os.remove(a.out)
shutil.copy2(a.new, a.out)
out = sqlite3.connect(a.out)
out.row_factory = sqlite3.Row
oc = out.cursor()

# 1. ours = ids we have that the base we merged from did not
mine = {}
for t in TABLES:
    base_ids = {r[0] for r in base.execute("select id from %s" % t)}
    mine[t] = [dict(r) for r in ours.execute("select * from %s" % t) if r["id"] not in base_ids]

# 2. drop any of ours upstream now carries itself (every column but the id equal)
def signature(t, row):
    return tuple(("" if row.get(c) is None else str(row[c])) for c in cols(out, t) if c != "id")

redundant = {}
for t in TABLES:
    if not mine[t]:
        continue
    theirs = {signature(t, dict(r)): dict(r)["id"] for r in oc.execute("select * from %s" % t)}
    for row in mine[t]:
        hit = theirs.get(signature(t, row))
        if hit is not None:
            redundant[(t, row["id"])] = hit

# 3. a new id for each row of ours that survives
newid, nextfree = {}, {}
for t in TABLES:
    nextfree[t] = (oc.execute("select max(id) from %s where id < ?" % t, (SENTINEL,)).fetchone()[0] or 0) + 1
    for row in mine[t]:
        key = (t, row["id"])
        if key in redundant:
            newid[key] = redundant[key]
            continue
        newid[key] = nextfree[t]
        nextfree[t] += 1

req_map = {old: new for (t, old), new in newid.items() if t == "teleports_requirements"}


def remap_reqs(value):
    if not value:
        return value
    parts = [p.strip() for p in str(value).split(";") if p.strip()]
    return ";".join(str(req_map.get(int(p), int(p))) for p in parts)


def remap_chain(row):
    t, nid = row.get("next_node_type"), row.get("next_node_id")
    if not t or nid is None:
        return nid
    return newid.get(("teleports_%s_nodes" % t, nid), nid)


# 4. insert with every pointer rewritten
inserted = 0
for t in TABLES:
    for row in mine[t]:
        if (t, row["id"]) in redundant:
            continue
        r = dict(row)
        r["id"] = newid[(t, row["id"])]
        if "requirements" in r:
            r["requirements"] = remap_reqs(r.get("requirements"))
        if "next_node_id" in r:
            r["next_node_id"] = remap_chain(r)
        cl = cols(out, t)
        oc.execute("insert into %s (%s) values (%s)" % (t, ", ".join(cl), ", ".join("?" * len(cl))),
                   [r.get(c) for c in cl])
        inserted += 1
out.commit()

# 5. prove every pointer and requirement resolves
broken = []
for t in TABLES:
    for r in oc.execute("select * from %s" % t):
        d = dict(r)
        nt, nid = d.get("next_node_type"), d.get("next_node_id")
        if nt and nid is not None:
            tgt = "teleports_%s_nodes" % nt
            if not oc.execute("select 1 from %s where id = ?" % tgt, (nid,)).fetchone():
                broken.append("%s row %s chains to %s %s, which does not exist" % (t, d["id"], tgt, nid))
        for p in [p.strip() for p in str(d.get("requirements") or "").split(";") if p.strip()]:
            if not oc.execute("select 1 from teleports_requirements where id = ?", (int(p),)).fetchone():
                broken.append("%s row %s needs requirement %s, which does not exist" % (t, d["id"], p))

print("merged into %s" % a.out)
print("  our rows re-added: %d" % inserted)
for (t, old), new in sorted(redundant.items()):
    print("  dropped ours %s %s - upstream now has it as %s (chains repointed)" % (t, old, new))
for t in TABLES:
    got = [v for (tt, _), v in newid.items() if tt == t and (tt, _) not in redundant]
    if got:
        print("    %-30s ours now %d..%d" % (t, min(got), max(got)))
print("  dangling pointers: %d" % len(broken))
for b in broken[:10]:
    print("    " + b)
if broken:
    raise SystemExit("refusing to finish: the merged db has dangling references")

if a.json:
    doc = json.load(io.open(a.json, encoding="utf-8")) if os.path.exists(a.json) else {}
    for t in TABLES:
        rows = []
        for row in mine[t]:
            if (t, row["id"]) in redundant:
                continue
            r = dict(row)
            r["id"] = newid[(t, row["id"])]
            if "requirements" in r:
                r["requirements"] = remap_reqs(r.get("requirements"))
            if "next_node_id" in r:
                r["next_node_id"] = remap_chain(r)
            rows.append(r)
        if rows:
            doc[t] = rows
        elif t in doc and not isinstance(doc[t], str):
            doc.pop(t)
    json.dump(doc, io.open(a.json, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print("  refreshed %s with the post-merge ids" % a.json)
