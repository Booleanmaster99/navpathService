"""Write a plain-text listing of every transport row we have that upstream does not.

"Ours" is derived, not remembered: any row whose id is absent from the upstream database given with
--upstream. Requirements are printed as their keys (a bare id tells you nothing), and a chained row
prints the row it chains to, so each entry reads as the whole mechanism rather than a DB tuple.

    python tools/local_rows_report.py --ours worldReachableTiles.db --upstream upstream-new.db \
                                     --out LOCAL_ROWS.txt
"""
import argparse, datetime, io, sqlite3

TABLES = [("teleports_object_nodes", "OBJECTS"), ("teleports_npc_nodes", "NPCs"),
          ("teleports_item_nodes", "ITEMS"), ("teleports_ifslot_nodes", "INTERFACE SLOTS"),
          ("teleports_door_nodes", "DOORS"), ("teleports_POA_nodes", "PLACES OF ADVENTURE"),
          ("teleports_useOn_nodes", "USE ITEM ON"), ("teleports_fairy_rings_nodes", "FAIRY RINGS"),
          ("teleports_lodestone_nodes", "LODESTONES"), ("teleports_requirements", "REQUIREMENTS")]

ap = argparse.ArgumentParser()
ap.add_argument("--ours", default="worldReachableTiles.db")
ap.add_argument("--upstream", required=True)
ap.add_argument("--out", default="LOCAL_ROWS.txt")
ap.add_argument("--label", help="how to name the upstream side in the header (a commit, not a temp path)")
a = ap.parse_args()


def ro(p):
    c = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
    c.row_factory = sqlite3.Row
    return c


ours, up = ro(a.ours), ro(a.upstream)
reqs = {r["id"]: dict(r) for r in ours.execute("select * from teleports_requirements")}


def area(r, pre):
    x0, x1 = r.get(pre + "_min_x"), r.get(pre + "_max_x")
    y0, y1 = r.get(pre + "_min_y"), r.get(pre + "_max_y")
    p = r.get(pre + "_plane")
    if x0 is None or x0 < 0:
        return None
    one = (x0 == x1 and y0 == y1)
    return "(%d,%d,%s)" % (x0, y0, p) if one else "(%d-%d, %d-%d, p%s)" % (x0, x1, y0, y1, p)


def req_text(value):
    ids = [int(p) for p in str(value or "").split(";") if p.strip()]
    if not ids:
        return "none"
    out = []
    for i in ids:
        r = reqs.get(i)
        if not r:
            out.append("%d (MISSING)" % i); continue
        out.append("%s %s %s%s" % (r["key"], r["comparison"], r["value"],
                                   " [%s]" % r["metaInfo"] if r["metaInfo"] else ""))
    return "; ".join(out)


def chain_text(r):
    t, nid = r.get("next_node_type"), r.get("next_node_id")
    if not t or nid is None or nid < 0:
        return None
    row = ours.execute("select * from teleports_%s_nodes where id = ?" % t, (nid,)).fetchone()
    if not row:
        return "%s %s (MISSING)" % (t, nid)
    d = dict(row)
    if t == "ifslot":
        return "then interface %s:%s:%s (%s) - row %s%s" % (
            d["interface_id"], d["component_id"], d["slot_id"],
            "choose option" if d["click_id"] == 0 else "click option %s" % d["click_id"], nid,
            "" if nid >= 90 else "  <- upstream's own row")
    return "then %s row %s" % (t, nid)


# who chains INTO each row: an interface-slot row on its own says nothing, but "reached from the
# spirit tree at (3187,3507), which lands at (2462,3444)" is the whole mechanism.
KINDS = ["object", "npc", "item", "ifslot", "door", "POA", "useOn", "fairy_rings", "lodestone"]
parents = {}
for kind in KINDS:
    table = "teleports_%s_nodes" % kind
    try:
        rows = [dict(r) for r in ours.execute("select * from %s" % table)]
    except sqlite3.OperationalError:
        continue
    for r in rows:
        t, nid = r.get("next_node_type"), r.get("next_node_id")
        if t and nid is not None and nid >= 0:
            parents.setdefault(("teleports_%s_nodes" % t, nid), []).append((kind, r))


def parent_text(table, rid):
    out = []
    for kind, r in parents.get((table, rid), []):
        name = (r.get("object_name") or r.get("npc_name") or r.get("name")
                or ("item %s" % r["item_id"] if r.get("item_id") else None)
                or ("object %s" % r["object_id"] if r.get("object_id") else None)
                or ("npc %s" % r["npc_id"] if r.get("npc_id") else None) or kind)
        where = area(r, "orig") or ""
        dest = area(r, "dest") or "?"
        label = name if name.startswith(("item ", "object ", "npc ")) else "%s '%s'" % (kind, name)
        out.append("%s row %s%s -> lands at %s" % (label, r["id"],
                   " at %s" % where if where else "", dest))
    return out


lines = []
W = 100
lines.append("=" * W)
lines.append("LOCAL NAVPATH ROWS - everything in our worldReachableTiles.db that upstream does not have")
lines.append("=" * W)
lines.append("")
lines.append("generated   %s by tools/local_rows_report.py" % datetime.date.today().isoformat())
lines.append("ours        %s" % a.ours)
lines.append("upstream    %s" % (a.label or a.upstream))
lines.append("")
lines.append("A row is listed when its id is absent from upstream's database. Requirements are printed")
lines.append("as the profile keys the client has to satisfy, not as ids, and a chained row shows what it")
lines.append("chains into - an object that opens a menu is only half a transport on its own.")
lines.append("")

total = 0
for table, title in TABLES:
    up_ids = {r[0] for r in up.execute("select id from %s" % table)}
    rows = [dict(r) for r in ours.execute("select * from %s order by id" % table) if r["id"] not in up_ids]
    if not rows:
        continue
    total += len(rows)
    lines.append("")
    lines.append("-" * W)
    lines.append("%s  (%d row%s, ids %d-%d)" % (title, len(rows), "" if len(rows) == 1 else "s",
                                                rows[0]["id"], rows[-1]["id"]))
    lines.append("-" * W)
    for r in rows:
        if table == "teleports_requirements":
            lines.append("  %-4s %-34s %s %s%s" % (r["id"], r["key"], r["comparison"], r["value"],
                         "   [%s]" % r["metaInfo"] if r["metaInfo"] else ""))
            continue
        if table == "teleports_object_nodes":
            who = "object %s%s" % (r["object_id"], " '%s'" % r["object_name"] if r["object_name"] else "")
        elif table == "teleports_npc_nodes":
            who = "npc %s%s" % (r["npc_id"], " '%s'" % r["npc_name"] if r["npc_name"] else "")
        elif table == "teleports_item_nodes":
            who = "item %s%s" % (r["item_id"], " '%s'" % r["name"] if r["name"] else "")
        elif table == "teleports_ifslot_nodes":
            who = "interface %s:%s:%s" % (r["interface_id"], r["component_id"], r["slot_id"])
        else:
            who = "row"
        lines.append("")
        lines.append("  [%s] %s" % (r["id"], who))
        act = r.get("action") or ("choose option" if r.get("click_id") == 0 else None)
        if act:
            lines.append("        action      %s" % act)
        if r.get("match_type"):
            lines.append("        matched by  %s" % r["match_type"])
        stand = area(r, "orig")
        if stand:
            lines.append("        stand at    %s%s" % (stand, "   radius %s" % r["search_radius"]
                         if r.get("search_radius") not in (None, -1, 0) else ""))
        dest = area(r, "dest")
        if dest:
            lines.append("        lands at    %s" % dest)
        if r.get("cost") is not None:
            lines.append("        cost        %s ms" % r["cost"])
        ch = chain_text(r)
        if ch:
            lines.append("        chains      %s" % ch)
        for i, pt in enumerate(parent_text(table, r["id"])):
            lines.append("        %s%s" % ("reached from" if i == 0 else "         and", "  " + pt))
        lines.append("        needs       %s" % req_text(r.get("requirements")))

lines.append("")
lines.append("=" * W)
lines.append("%d local rows in total" % total)
lines.append("=" * W)
io.open(a.out, "w", encoding="utf-8", newline="\r\n").write("\n".join(lines) + "\n")
print("wrote %s (%d rows, %d lines)" % (a.out, total, len(lines)))
