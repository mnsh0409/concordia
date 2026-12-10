"""Export recorded runs into one JSON bundle for the inspector."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

from .util import now_iso, read_json, read_jsonl, say, write_json

CLAIM_COLS = ["claim_id", "seq", "entity", "attribute", "lang", "value_text", "value_reported", "unit",
              "as_of", "qualifier", "evidence", "value", "step", "status", "reason", "detail", "event",
              "group_key", "evidence_match"]


def _rows(db, sql, args=()):
    cur = db.execute(sql, args)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def export_run(run_dir: Path) -> dict:
    db = sqlite3.connect(str(run_dir / "store.sqlite"))
    claims = _rows(db, "SELECT %s FROM claim ORDER BY seq" % ",".join(CLAIM_COLS))
    edges = _rows(db, "SELECT * FROM conflict_edge")
    groups = _rows(db, "SELECT * FROM grp ORDER BY group_key")
    clusters = _rows(db, "SELECT * FROM cluster ORDER BY group_key, idx")
    members = defaultdict(list)
    for m in _rows(db, "SELECT * FROM cluster_member"):
        members[(m["group_key"], m["idx"])].append([m["claim_id"], m["also_fits"]])
    for c in clusters:
        c["members"] = members[(c["group_key"], c["idx"])]
    recon = _rows(db, "SELECT * FROM reconciliation ORDER BY group_key")
    support = defaultdict(list)
    for s in _rows(db, "SELECT * FROM memory_support"):
        support[(s["policy"], s["item_id"])].append(s["claim_id"])
    views = defaultdict(list)
    for it in _rows(db, "SELECT * FROM memory_item"):
        it["claims"] = support[(it["policy"], it["item_id"])]
        views[it["policy"]].append(it)
    cites = defaultdict(list)
    for c in _rows(db, "SELECT * FROM sentence_cite"):
        cites[(c["policy"], c["entity"], c["idx"])].append(c["item_id"])
    sentences = defaultdict(lambda: defaultdict(list))
    for s in _rows(db, "SELECT * FROM sentence ORDER BY policy, entity, idx"):
        sentences[s["policy"]][s["entity"]].append(
            {"text": s["text"], "cites": cites[(s["policy"], s["entity"], s["idx"])]})
    db.close()
    meta = read_json(run_dir / "run.json") if (run_dir / "run.json").exists() else {}
    metrics = read_json(run_dir / "metrics.json") if (run_dir / "metrics.json").exists() else {}
    return {"tag": run_dir.name, "backend": meta.get("backend"), "model": meta.get("model"), "meta": meta,
            "claims": claims, "edges": edges, "groups": groups, "clusters": clusters, "reconciliations": recon,
            "views": dict(views), "sentences": {p: dict(v) for p, v in sentences.items()}, "metrics": metrics}


def export_mission(schema, data: Path, runs_dir: Path, max_text: int = 10000) -> dict:
    ents = read_json(data / "entities.json") if (data / "entities.json").exists() else {}
    keep_text = schema.redistribute_text
    mission = {
        "name": schema.name, "title": schema.raw.get("title", schema.name),
        "description": schema.raw.get("description", ""), "sources_note": schema.raw.get("sources_note", ""),
        "reference_note": schema.raw.get("reference_note", ""),
        "schema": {"name": schema.name, "languages": schema.languages, "language_names": schema.language_names,
                   "channel_kind": schema.channel_kind, "as_of_label": schema.as_of_label,
                   "attributes": {k: {"unit": a.unit, "dim": a.dim, "describe": a.describe,
                                      "time_varying": a.time_varying}
                                  for k, a in schema.attributes.items()},
                   "types": {k: {"attributes": t.attributes, "domain": t.domain,
                                 "denial": [d.text for d in t.denial]} for k, t in schema.types.items()},
                   "denials": {d.id: d.text for t in schema.types.values() for d in t.denial}},
        "entities": [dict({"id": e.id, "title": e.title, "type": e.type}, **e.extra, **{
            k: v for k, v in ents.get(e.id, {}).items() if k in ("qid", "labels", "sitelinks")})
            for e in schema.entities],
        "sources": {d["doc_id"]: {"entity": d["entity"], "lang": d["lang"], "title": d["title"],
                                  "url": d.get("url"), "revid": d.get("revid"), "retrieved": d.get("retrieved"),
                                  "text": d["text"][:max_text] if keep_text else None}
                    for d in read_jsonl(data / "sources.jsonl")},
        "reference": [{k: r.get(k) for k in ("entity", "attribute", "value", "step", "as_of", "rank", "source")}
                      for r in read_jsonl(data / "reference.jsonl")],
        "runs": [],
    }
    for run_dir in sorted(runs_dir.glob("*_*"), key=lambda p: (not p.name.startswith("openai"), p.name)):
        if (run_dir / "store.sqlite").exists():
            mission["runs"].append(export_run(run_dir))
    return mission


def export_all(found, out_path: Path) -> dict:
    """found: list of (schema, data dir, runs dir)."""
    bundle = {"version": 2, "created": now_iso(),
              "missions": [m for m in (export_mission(s, d, r) for s, d, r in found) if m["runs"]]}
    write_json(out_path, bundle, indent=None)
    say("wrote %s (%s; %.1f MB)" % (out_path, ", ".join("%s: %d runs" % (m["name"], len(m["runs"]))
                                                           for m in bundle["missions"]) or "no runs",
                                     out_path.stat().st_size / 1e6))
    return bundle
