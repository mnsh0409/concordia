"""Memory views: what the shared memory holds under each write policy.

append_only  every claim exactly as written; no checks (a shared scratchpad).
lww          one value per (entity, attribute); the last write wins; no checks.
vote         the gate, then the cluster backed by the most languages; ties are disputed.
concordia    the gate, then the reconciler's decision for every conflicting group.
"""
from __future__ import annotations

import json

from .agents import display_value
from .normalize import yyyymmdd
from .schema import date_to_ordinal

POLICIES = ("append_only", "lww", "vote", "concordia")


def show_number(x) -> str:
    if x is None:
        return "?"
    if abs(x - round(x)) < 1e-9:
        return "{:,.0f}".format(x)
    s = ("%.6f" % x).rstrip("0").rstrip(".")
    neg = s.startswith("-")
    whole, _, frac = s.lstrip("-").partition(".")
    return ("-" if neg else "") + "{:,}".format(int(whole)) + ("." + frac if frac else "")


def naive_value(schema, claim):
    """What a memory without checks would hold, in the canonical unit (None if unusable)."""
    if claim.get("value_reported") is None or claim.get("attribute") not in schema.attributes:
        return None
    if schema.attributes[claim["attribute"]].dim == "date":
        d = yyyymmdd(claim["value_reported"])
        return float(date_to_ordinal(d)) if d else None
    factor = schema.unit_factor(claim["attribute"], claim.get("unit"))
    if factor is None:
        return None
    return claim["value_reported"] * factor


def shown_raw(schema, claim) -> str:
    """The value as the agent reported it, for memories that keep writes unchecked."""
    attr = schema.attributes.get(claim.get("attribute"))
    if attr is not None and attr.dim == "date":
        d = yyyymmdd(claim.get("value_reported"))
        return d.isoformat() if d else str(claim.get("value_reported"))
    return show_number(claim.get("value_reported"))


def _attr_rank(schema, entity_id):
    return {a: i for i, a in enumerate(schema.attributes_of(entity_id))}


def view_append_only(mem, schema, entity_id):
    rank = _attr_rank(schema, entity_id)
    rows = mem.rows("SELECT * FROM claim WHERE entity=? ORDER BY seq", (entity_id,))
    rows.sort(key=lambda r: (rank.get(r["attribute"], 99), r["seq"]))
    items = []
    for r in rows:
        items.append({"attribute": r["attribute"], "value": r["value_reported"], "step": None,
                      "unit": r["unit"], "shown": shown_raw(schema, r), "as_of": r["as_of"],
                      "qualifier": r["qualifier"], "flag": "", "langs": [r["lang"]],
                      "claim_ids": [r["claim_id"]], "canonical": naive_value(schema, r)})
    return items


def view_lww(mem, schema, entity_id, order=None):
    """Last write wins per attribute. `order` is a language order; default is arrival order."""
    rows = mem.rows("SELECT * FROM claim WHERE entity=? ORDER BY seq", (entity_id,))
    if order is not None:
        pos = {l: i for i, l in enumerate(order)}
        rows.sort(key=lambda r: (pos.get(r["lang"], 99), r["seq"]))
    last = {}
    for r in rows:
        if r["attribute"] in schema.attributes:
            last[r["attribute"]] = r
    rank = _attr_rank(schema, entity_id)
    items = []
    for attr in sorted(last, key=lambda a: rank.get(a, 99)):
        r = last[attr]
        unit = schema.attributes[attr].unit
        val = naive_value(schema, r)
        items.append({"attribute": attr, "value": val, "step": None, "unit": unit if val is not None else r["unit"],
                      "shown": (display_value(schema, attr, val, 1e-9) if val is not None and
                                schema.attributes[attr].dim == "date" else
                                show_number(val if val is not None else r["value_reported"])),
                      "as_of": r["as_of"], "qualifier": r["qualifier"], "flag": "", "langs": [r["lang"]],
                      "claim_ids": [r["claim_id"]], "canonical": val})
    return items


def _cluster_item(schema, grp, cl, flag="", qualifier=None):
    attr = grp["attribute"]
    members = cl["members"]
    quals = sorted({m["qualifier"] for m in members if m.get("qualifier")})
    years = sorted({m["as_of"] for m in members if m.get("as_of")})
    return {"attribute": attr, "value": cl["value"], "step": cl["step"], "unit": schema.attributes[attr].unit,
            "shown": display_value(schema, attr, cl["value"], cl["step"]),
            "as_of": grp["as_of"] if grp["as_of"] is not None else (years[-1] if len(years) == 1 else None),
            "qualifier": qualifier if qualifier is not None else ("; ".join(quals) if quals else None),
            "flag": flag, "langs": cl["langs"].split(","), "claim_ids": [m["claim_id"] for m in members],
            "canonical": cl["value"]}


def _groups(mem, entity_id, schema):
    rank = _attr_rank(schema, entity_id)
    groups = mem.rows("SELECT * FROM grp WHERE entity=?", (entity_id,))
    groups.sort(key=lambda g: (rank.get(g["attribute"], 99), g["as_of"] or 0))
    return groups


def view_vote(mem, schema, entity_id):
    items = []
    for g in _groups(mem, entity_id, schema):
        clusters = mem.clusters_of(g["group_key"])
        top = max(c["n_langs"] for c in clusters)
        winners = [c for c in clusters if c["n_langs"] == top]
        flag = "disputed" if len(winners) > 1 else ""
        for c in winners:
            items.append(_cluster_item(schema, g, c, flag=flag))
    return items


def view_concordia(mem, schema, entity_id):
    items = []
    for g in _groups(mem, entity_id, schema):
        clusters = mem.clusters_of(g["group_key"])
        if g["status"] != "conflict":
            items.append(_cluster_item(schema, g, clusters[0]))
            continue
        rec = mem.rows("SELECT * FROM reconciliation WHERE group_key=?", (g["group_key"],))
        if not rec:
            for c in clusters:
                items.append(_cluster_item(schema, g, c, flag="disputed"))
            continue
        rec = rec[0]
        decisions = {d["index"]: d for d in json.loads(rec["decisions"]) if isinstance(d, dict)}
        ctype, pref = rec["conflict_type"], rec["preferred"]
        # A cluster that passed the gate is dropped only for an extraction error, where its quotes do
        # not support it; figures that differ by definition or by survey all stay, with qualifiers.
        kept = clusters
        if ctype == "extraction_error":
            kept = [c for c in clusters if decisions.get(c["idx"], {}).get("keep", True)] or clusters
        if ctype == "source_disagreement":
            # No stated reason to prefer a figure: follow a strict majority of agents, else flag all.
            top = max(c["n_langs"] for c in kept)
            winners = [c for c in kept if c["n_langs"] == top]
            pref = winners[0]["idx"] if len(winners) == 1 else -1
        if pref not in [c["idx"] for c in kept]:
            pref = -1
        soft = ctype in ("survey_or_date", "definition")
        for c in kept:
            if pref == -1:
                flag = "disputed"
            elif c["idx"] == pref:
                flag = "preferred"
            else:
                flag = "alternative" if soft else "disputed"
            q = (decisions.get(c["idx"], {}).get("qualifier") or "").strip() or None
            items.append(_cluster_item(schema, g, c, flag=flag, qualifier=q))
    return items


def build_view(mem, schema, policy, entity_id):
    if policy == "append_only":
        items = view_append_only(mem, schema, entity_id)
    elif policy == "lww":
        items = view_lww(mem, schema, entity_id)
    elif policy == "vote":
        items = view_vote(mem, schema, entity_id)
    elif policy == "concordia":
        items = view_concordia(mem, schema, entity_id)
    else:
        raise ValueError(policy)
    for i, it in enumerate(items, 1):
        it["item_id"] = "m%d" % i
        it["entity"] = entity_id
    return items


def store_view(mem, policy, items) -> None:
    for it in items:
        key = "%s/%s" % (it["entity"], it["item_id"])
        mem.db.execute("INSERT INTO memory_item VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (policy, key, it["entity"], it["attribute"], it.get("canonical"), it.get("step"),
                        it.get("unit"), it.get("as_of"), it.get("qualifier"), it.get("flag"),
                        ",".join(it.get("langs") or [])))
        for cid in it["claim_ids"]:
            mem.db.execute("INSERT INTO memory_support VALUES (?,?,?)", (policy, key, cid))
