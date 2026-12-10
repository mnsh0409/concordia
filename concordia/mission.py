"""Run a mission: readers write claims, the gate checks them, the reconciler settles
conflicts, writers compose fact sheets from each policy's memory view."""
from __future__ import annotations

import json
import random
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .agents import run_reader, run_reconciler, run_writer
from .evaluate import evaluate
from .memory import SharedMemory
from .policies import POLICIES, build_view, store_view
from .util import now_iso, read_jsonl, say, sha256_text, write_json, write_jsonl

STAGES = ("read", "gate", "reconcile", "write")


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "-", text).strip("-").lower()


def load_sources(data_dir) -> list:
    return read_jsonl(Path(data_dir) / "sources.jsonl")


def _pmap(fn, items, workers: int, label: str):
    out, n = [None] * len(items), len(items)
    if workers <= 1:
        for i, it in enumerate(items):
            out[i] = fn(it)
            if (i + 1) % 10 == 0 or i + 1 == n:
                say("  %s %d/%d" % (label, i + 1, n))
        return out
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(fn, it): i for i, it in enumerate(items)}
        done = 0
        for fut in futures:
            out[futures[fut]] = fut.result()
            done += 1
            if done % 10 == 0 or done == n:
                say("  %s %d/%d" % (label, done, n))
    return out


def stage_read(llm, schema, docs, out_dir, workers: int):
    order = {e.id: i for i, e in enumerate(schema.entities)}
    lang_order = {l: i for i, l in enumerate(schema.languages)}
    jobs = sorted((d for d in docs if d["entity"] in order),
                  key=lambda d: (order[d["entity"]], lang_order.get(d["lang"], 9)))

    def work(doc):
        ent = schema.entity_by_id[doc["entity"]]
        try:
            claims, key, err = run_reader(llm, schema, ent, doc)
        except Exception as e:  # recorded, not fatal: the run reports which documents failed
            claims, key, err = [], None, "%s: %s" % (type(e).__name__, e)
        return {"doc_id": doc["doc_id"], "entity": doc["entity"], "lang": doc["lang"],
                "call_key": key, "error": err, "claims": claims}

    rows = _pmap(work, jobs, workers, "read")
    write_jsonl(Path(out_dir) / "extractions.jsonl", rows)
    return rows


def stage_gate(schema, docs, extractions, model: str, seed: int = 2027, rel_tol: float = 0.0):
    mem = SharedMemory(schema, rel_tol=rel_tol)
    by_id = {d["doc_id"]: d for d in docs}
    for d in docs:
        if d["entity"] in schema.entity_by_id:
            mem.add_source(d)
    arrival = [x for x in extractions if x["doc_id"] in by_id]
    random.Random(seed).shuffle(arrival)
    n = 0
    for ex in arrival:
        for c in ex["claims"]:
            n += 1
            mem.submit(dict(c, claim_id="c%04d" % n, entity=ex["entity"], lang=ex["lang"],
                            agent="reader-" + ex["lang"], model=model, doc_id=ex["doc_id"],
                            call_key=ex["call_key"]))
    mem.build_groups()
    return mem


def _sanitize_reconciliation(out, clusters):
    idxs = [c["idx"] for c in clusters]
    if not isinstance(out, dict) or "_unparsed" in out:
        return "unparsed", -1, "", [{"index": i, "keep": True, "qualifier": ""} for i in idxs]
    given = {}
    for d in out.get("clusters") or []:
        if isinstance(d, dict) and isinstance(d.get("index"), int) and d["index"] in idxs:
            given[d["index"]] = {"index": d["index"], "keep": bool(d.get("keep", True)),
                                 "qualifier": str(d.get("qualifier") or "")[:80]}
    decisions = [given.get(i, {"index": i, "keep": True, "qualifier": ""}) for i in idxs]
    pref = out.get("preferred_index")
    pref = pref if isinstance(pref, int) and pref in idxs else -1
    return str(out.get("conflict_type") or "unknown"), pref, str(out.get("rationale") or ""), decisions


def stage_reconcile(llm, schema, mem, out_dir, workers: int):
    groups = mem.rows("SELECT * FROM grp WHERE status='conflict' ORDER BY group_key")
    prepared = [(g, mem.clusters_of(g["group_key"])) for g in groups]

    def work(gc):
        g, clusters = gc
        try:
            return run_reconciler(llm, schema, schema.entity_by_id[g["entity"]], g["attribute"], clusters,
                                  schema.language_names)
        except Exception as e:
            return {"_unparsed": "%s: %s" % (type(e).__name__, e)}, None

    outs = _pmap(work, prepared, workers, "reconcile")
    rows = []
    for (g, clusters), (out, key) in zip(prepared, outs):
        ctype, pref, why, decisions = _sanitize_reconciliation(out, clusters)
        mem.db.execute("INSERT INTO reconciliation VALUES (?,?,?,?,?,?)",
                       (g["group_key"], ctype, pref, why, json.dumps(decisions), key))
        rows.append({"group_key": g["group_key"], "conflict_type": ctype, "preferred": pref,
                     "rationale": why, "decisions": decisions, "call_key": key})
    mem.db.commit()
    write_jsonl(Path(out_dir) / "reconciliations.jsonl", rows)
    return rows


def stage_views(mem, schema):
    views = {}
    for policy in POLICIES:
        views[policy] = {}
        for ent in schema.entities:
            items = build_view(mem, schema, policy, ent.id)
            store_view(mem, policy, items)
            views[policy][ent.id] = items
    mem.db.commit()
    return views


def stage_write(llm, schema, mem, views, out_dir, workers: int, policies=POLICIES):
    jobs = [(p, e) for p in policies for e in schema.entities if views[p][e.id]]

    def work(job):
        policy, ent = job
        try:
            return run_writer(llm, schema, ent, views[policy][ent.id])
        except Exception as e:
            return [], "error: %s: %s" % (type(e).__name__, e)

    outs = _pmap(work, jobs, workers, "write")
    rows = []
    for (policy, ent), (sents, key) in zip(jobs, outs):
        valid = {it["item_id"] for it in views[policy][ent.id]}
        for i, s in enumerate(sents):
            mem.db.execute("INSERT INTO sentence VALUES (?,?,?,?,?)", (policy, ent.id, i, s["text"], key))
            for cite in s["cites"]:
                if cite in valid:
                    mem.db.execute("INSERT INTO sentence_cite VALUES (?,?,?,?)",
                                   (policy, ent.id, i, "%s/%s" % (ent.id, cite)))
        rows.append({"policy": policy, "entity": ent.id, "call_key": key, "sentences": sents})
    mem.db.commit()
    write_jsonl(Path(out_dir) / "deliverables.jsonl", rows)
    return rows


def run_mission(schema, llm, data_dir, out_dir, stages, workers: int = 4, seed: int = 2027,
                rel_tol: float = 0.0, writer_policies=POLICIES, backend_config=None):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    docs = load_sources(data_dir)
    if not docs:
        raise SystemExit("no sources in %s: run `python -m concordia fetch` first" % data_dir)
    model = llm.backend.model
    summary = {"backend": llm.backend.name, "model": model, "mode": llm.mode, "started": now_iso(),
               "seed": seed, "rel_tol": rel_tol, "schema": schema.name,
               "sources_sha256": sha256_text("".join(d["sha256"] for d in docs)), "stages": list(stages),
               "backend_config": backend_config or {"model": model}}
    if "read" in stages:
        say("reading %d documents with %s %s" % (len(docs), llm.backend.name, model))
        extractions = stage_read(llm, schema, docs, out_dir, workers)
    else:
        extractions = read_jsonl(out_dir / "extractions.jsonl")
        if not extractions:
            raise SystemExit("no extractions in %s: run the read stage first" % out_dir)
    summary["documents_read"] = len(extractions)
    summary["reader_errors"] = sum(1 for x in extractions if x.get("error"))
    mem = stage_gate(schema, docs, extractions, model, seed=seed, rel_tol=rel_tol)
    if "reconcile" in stages:
        say("reconciling conflicts")
        stage_reconcile(llm, schema, mem, out_dir, workers)
    else:
        for r in read_jsonl(out_dir / "reconciliations.jsonl"):
            mem.db.execute("INSERT OR REPLACE INTO reconciliation VALUES (?,?,?,?,?,?)",
                           (r["group_key"], r["conflict_type"], r["preferred"], r["rationale"],
                            json.dumps(r["decisions"]), r["call_key"]))
    views = stage_views(mem, schema)
    if "write" in stages:
        say("writing fact sheets")
        stage_write(llm, schema, mem, views, out_dir, workers, writer_policies)
    else:
        for r in read_jsonl(out_dir / "deliverables.jsonl"):
            for i, s in enumerate(r["sentences"]):
                mem.db.execute("INSERT OR REPLACE INTO sentence VALUES (?,?,?,?,?)",
                               (r["policy"], r["entity"], i, s["text"], r["call_key"]))
                for cite in s["cites"]:
                    mem.db.execute("INSERT INTO sentence_cite VALUES (?,?,?,?)",
                                   (r["policy"], r["entity"], i, "%s/%s" % (r["entity"], cite)))
        mem.db.commit()
    summary["llm"] = dict(llm.stats)
    db_path = out_dir / "store.sqlite"  # saved first, so that a failure in the evaluation loses nothing
    if db_path.exists():
        db_path.unlink()
    mem.save(db_path)
    refs = read_jsonl(Path(data_dir) / "reference.jsonl")
    if refs:
        write_json(out_dir / "metrics.json", evaluate(mem.db, schema, refs))
    summary["finished"] = now_iso()
    write_json(out_dir / "run.json", summary)
    say("done: %s (llm calls replayed %d, fetched %d, failed %d)" % (
        out_dir, llm.stats["replayed"], llm.stats["fetched"], llm.stats["failed"]))
    return mem, views, summary
