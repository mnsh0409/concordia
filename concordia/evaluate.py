"""Evaluation of a recorded run against a mission's held-out reference (never shown to agents).

A memory value is correct when it can be a rounding of a reference value or lies within the
attribute's tolerance of one (1% for measurements; dates the same day, or one day off for a
deadline). A time-varying figure is judged against the reference value of the version it states
(a population's year, a deadline's round). Last writer wins is scored over every order in which
the agents could finish, since its outcome depends on that order, and its figures are scored with
the precision they were written with, as the checked views' figures are.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from .normalize import compatible, date_spans, nfkc
from .schema import ordinal_to_iso
from .policies import naive_value

def _ver(x):
    return None if x in (None, 0, "") else int(x)


def reference_index(refs, schema=None):
    """Reference values by (entity, attribute, version); version is None for time-invariant attributes."""
    idx = defaultdict(list)
    for r in refs:
        tv = schema is not None and r["attribute"] in schema.attributes and \
            schema.attributes[r["attribute"]].time_varying
        idx[(r["entity"], r["attribute"], _ver(r.get("as_of")) if tv else None)].append(r)
    out = {}
    for key, rows in idx.items():
        preferred = [r for r in rows if r.get("rank") == "preferred"]
        out[key] = preferred or rows
    return out


def is_correct(value, step, refs, attr=None) -> bool:
    """A memory value is correct when it can be a rounding of a reference value or lies within the
    attribute's evaluation tolerance of one (1% for measurements, none for years and ratios; dates
    may differ by the attribute's eval_tol_days, one day for a deadline, the width of a time-zone shift)."""
    if value is None:
        return False
    step = step if step else 0.0
    for r in refs:
        if attr is not None and attr.dim == "date":
            if abs(value - r["value"]) <= attr.eval_tol_days + 1e-9:
                return True
            continue
        tol = attr.eval_rel_tol if attr is not None else 0.01
        if compatible(value, step, r["value"], r.get("step") or 0.0, rel_tol=tol):
            return True
    return False


def stated_figure(schema, claim):
    """(value, step) of the figure a memory without checks states for a claim, in the canonical unit.

    It is scored with the precision it was written with, as the checked views' figures are: the
    gate's step where the gate parsed the claim to the value the agent reported, otherwise the
    decimals of the reported number."""
    value = naive_value(schema, claim)
    if value is None:
        return None, 0.0
    attr = schema.attributes[claim["attribute"]]
    if attr.dim == "date":
        return value, 0.0
    if claim.get("step") is not None and claim.get("value") is not None and \
            abs(claim["value"] - value) <= 1e-9 * max(1.0, abs(value)):
        return value, claim["step"]
    text = repr(float(claim["value_reported"]))
    decimals = len(text.split(".")[1].rstrip("0")) if "." in text and "e" not in text else 0
    return value, (10.0 ** -decimals) * schema.unit_factor(claim["attribute"], claim.get("unit"))


def _rows(db, sql, args=()):
    cur = db.execute(sql, args)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def gate_stats(db, schema) -> dict:
    claims = _rows(db, "SELECT lang, status, reason, event, evidence_match FROM claim")
    by_lang = {}
    for lang in schema.languages:
        cs = [c for c in claims if c["lang"] == lang]
        by_lang[lang] = {"claims": len(cs), "accepted": sum(c["status"] == "accepted" for c in cs),
                         "rejected": dict(Counter(c["reason"] for c in cs if c["status"] == "rejected")),
                         "conflict_events": sum(c["event"] == "conflict" for c in cs),
                         "fuzzy_quotes": sum(c["evidence_match"] not in ("exact", "none", None) for c in cs)}
    groups = _rows(db, "SELECT status, attribute FROM grp")
    recs = _rows(db, "SELECT conflict_type, preferred, decisions FROM reconciliation")
    dropped = 0
    import json
    for r in recs:  # the Concordia view drops a cluster only when the conflict is an extraction error
        if r["conflict_type"] == "extraction_error":
            dropped += sum(1 for d in json.loads(r["decisions"]) if not d.get("keep", True))
    dc = _rows(db, "SELECT kind, COUNT(*) AS n FROM conflict_edge WHERE kind LIKE 'dc:%' GROUP BY kind")
    return {"claims": len(claims), "accepted": sum(c["status"] == "accepted" for c in claims),
            "rejected": dict(Counter(c["reason"] for c in claims if c["status"] == "rejected")),
            "quote_match": dict(Counter(c["evidence_match"] for c in claims if c["status"] == "accepted")),
            "by_lang": by_lang,
            "groups": dict(Counter(g["status"] for g in groups)),
            "conflict_types": dict(Counter(r["conflict_type"] for r in recs)),
            "reconciled_without_preference": sum(1 for r in recs if r["preferred"] == -1),
            "clusters_dropped": dropped,
            "denial_flags": {r["kind"]: r["n"] for r in dc}}


def accuracy(db, schema, refs) -> dict:
    ref = reference_index(refs, schema)
    claims = _rows(db, "SELECT * FROM claim ORDER BY seq")
    items = _rows(db, "SELECT * FROM memory_item")
    by_attr = defaultdict(list)          # (entity, attribute): every write, any version
    for c in claims:
        by_attr[(c["entity"], c["attribute"])].append(c)
    view = defaultdict(lambda: defaultdict(list))
    for it in items:
        if it["attribute"] not in schema.attributes:
            continue
        tv = schema.attributes[it["attribute"]].time_varying
        view[it["policy"]][(it["entity"], it["attribute"], _ver(it["as_of"]) if tv else None)].append(it)
    versioned = {(k[0], k[1]) for k in ref if k[2] is not None}

    def same_version(ent, attr_name, ver, other) -> bool:
        """For a time-varying attribute, whether a write's version is the pair's; a reference without
        versions (a call with a single round) also takes writes marked as round 1."""
        if _ver(other) == ver:
            return True
        return ver is None and (ent, attr_name) not in versioned and _ver(other) == 1

    def writes_for(ent, attr_name, ver):
        """The writes a pair is judged on: for a time-varying attribute, only those stating its version."""
        ws = by_attr.get((ent, attr_name), [])
        if attr_name in schema.attributes and schema.attributes[attr_name].time_varying:
            ws = [c for c in ws if same_version(ent, attr_name, ver, c["as_of"])]
        return ws

    # A pair is a reference value that some agent wrote: for a time-varying attribute, a reference
    # version that at least one write states (the other versions of the series are not judged).
    keys = sorted((k for k in ref if k[1] in schema.attributes and writes_for(*k)),
                  key=lambda k: (k[0], k[1], -1 if k[2] is None else k[2]))
    result = {"pairs": len(keys), "policies": {}, "per_pair": []}
    tallies = {p: Counter() for p in ("lww", "fww", "vote", "concordia", "any_accepted")}
    for key in keys:
        ent, attr_name, ver = key
        attr = schema.attributes[attr_name]
        refs_k = ref[key]
        writes = writes_for(ent, attr_name, ver)
        channels = sorted({c["lang"] for c in writes})
        # Under a uniformly random finishing order every channel is equally likely to write last
        # (or first), so the expected outcome is the mean over channels of their last (first) write.
        lww = sum(is_correct(*stated_figure(schema, [c for c in writes if c["lang"] == ch][-1]), refs_k, attr)
                  for ch in channels) / len(channels)
        fww = sum(is_correct(*stated_figure(schema, [c for c in writes if c["lang"] == ch][0]), refs_k, attr)
                  for ch in channels) / len(channels)
        tallies["lww"]["correct"] += lww
        tallies["lww"]["wrong"] += 1 - lww
        tallies["fww"]["correct"] += fww
        tallies["fww"]["wrong"] += 1 - fww
        group = [c for c in writes if c["status"] == "accepted"]
        acc_ok = any(is_correct(c["value"], c["step"], refs_k, attr) for c in group)
        tallies["any_accepted"]["correct" if acc_ok else "wrong"] += 1
        row = {"entity": ent, "attribute": attr_name, "version": ver, "channels": channels,
               "reference": [r["value"] for r in refs_k], "lww_correct_share": round(lww, 4)}
        for policy in ("vote", "concordia"):
            its = list(view[policy].get(key, []))
            if attr.time_varying and ver is None and (ent, attr_name) not in versioned:
                its += view[policy].get((ent, attr_name, 1), [])
            if not its:
                outcome = "missing"
            else:
                main = [i for i in its if i["flag"] in ("", "preferred")]
                if len(main) > 1 and all(compatible(m["value"], m["step"] or 0.0, main[0]["value"],
                                                    main[0]["step"] or 0.0) for m in main[1:]):
                    main = main[:1]  # the same value held under two version keys (round 1 and no round)
                if len(main) == 1:
                    # A wrong figure is 'wrong' when the memory holds it alone, 'wrong_contested' when the
                    # memory also shows other figures for the pair (alternatives or disputed ones).
                    outcome = "correct" if is_correct(main[0]["value"], main[0]["step"], refs_k, attr) else \
                        ("wrong_contested" if len(its) > 1 else "wrong")
                else:
                    outcome = "flagged_ok" if any(is_correct(i["value"], i["step"], refs_k, attr) for i in its) \
                        else "flagged_wrong"
            tallies[policy][outcome] += 1
            row[policy] = outcome
        result["per_pair"].append(row)
    for policy, t in tallies.items():
        result["policies"][policy] = {k: round(v, 3) for k, v in t.items()}
    return result


_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?:\s*(?:million|billion))?", re.I)


def _numbers_in(text: str):
    out = []
    for m in _NUMBER.finditer(text):
        s = m.group().lower()
        mult = 1e6 if "million" in s else (1e9 if "billion" in s else 1.0)
        digits = re.sub(r"[^\d.\-]", "", s.replace("million", "").replace("billion", ""))
        try:
            out.append((m.group(), float(digits) * mult))
        except ValueError:
            pass
    return out


def _item_date(it):
    import datetime
    return datetime.date.fromisoformat(ordinal_to_iso(it["value"]))


def deliverable_checks(db, schema, refs) -> dict:
    """Numbers and dates in each fact sheet must equal a cited item's figure, date or version
    (numbers in the entity's own name, such as Taipei 101, are not figures)."""
    ref = reference_index(refs, schema)
    items = {(it["policy"], it["item_id"]): it for it in _rows(db, "SELECT * FROM memory_item")}
    sents = _rows(db, "SELECT * FROM sentence")
    cites = defaultdict(list)
    for c in _rows(db, "SELECT * FROM sentence_cite"):
        cites[(c["policy"], c["entity"], c["idx"])].append(c["item_id"])
    has_dates = any(a.dim == "date" for a in schema.attributes.values())
    out = {}
    for policy in sorted({s["policy"] for s in sents}):
        t = Counter()
        stated = defaultdict(set)
        for s in [x for x in sents if x["policy"] == policy]:
            t["sentences"] += 1
            cited = [items.get((policy, i)) for i in cites[(policy, s["entity"], s["idx"])]]
            cited = [c for c in cited if c]
            allowed, allowed_dates = [], []
            for it in cited:
                is_date = it["attribute"] in schema.attributes and schema.attributes[it["attribute"]].dim == "date"
                if it["value"] is not None:
                    (allowed_dates if is_date else allowed).append(_item_date(it) if is_date else it["value"])
                if it["as_of"]:
                    allowed.append(float(it["as_of"]))
                for y in re.findall(r"\b(1[0-9]{3}|20[0-9]{2})\b", it.get("qualifier") or ""):
                    allowed.append(float(y))
            text = nfkc(s["text"])
            ent = schema.entity_by_id.get(s["entity"])
            if ent is not None:
                text = text.replace(nfkc(ent.title), " ")
            if has_dates:
                spans = date_spans(text)
                for _, _, d in spans:
                    t["numbers"] += 1
                    t["supported" if any(d.matches(a) for a in allowed_dates) else "unsupported"] += 1
                for a, b, _ in reversed(spans):
                    text = text[:a] + " " + text[b:]
            for raw, val in _numbers_in(text):
                t["numbers"] += 1
                if any(abs(val - a) <= max(1e-6, 0.005 * abs(a)) for a in allowed):
                    t["supported"] += 1
                else:
                    t["unsupported"] += 1
            for it in cited:
                stated[(s["entity"], it["attribute"])].add((it["item_id"], it["value"], it["step"] or 0.0))
        for (ent, attr), vals in stated.items():
            if (ent, attr, None) not in ref or schema.attributes[attr].time_varying:
                continue
            oks = [is_correct(v, st, ref[(ent, attr, None)], schema.attributes[attr]) for _, v, st in vals]
            if len(vals) == 1:
                t["facts_single_correct" if oks[0] else "facts_single_wrong"] += 1
            else:
                t["facts_multi_with_correct" if any(oks) else "facts_multi_all_wrong"] += 1
        out[policy] = dict(t)
    return out


def evaluate(db, schema, refs) -> dict:
    return {"gate": gate_stats(db, schema), "accuracy": accuracy(db, schema, refs),
            "deliverables": deliverable_checks(db, schema, refs)}
