"""Command line: python -m concordia {doctor,fetch,run,export} ...

Typical use on the machine that has internet and the API key:
  python -m concordia doctor --dotenv PATH_TO_.env
  python -m concordia fetch
  python -m concordia run --backend openai --stages read --dotenv PATH_TO_.env
  python -m concordia run --backend ollama --stages read
Offline, from the recorded cache:
  python -m concordia run --backend openai --replay
"""
from __future__ import annotations

import argparse
import platform
import subprocess
import sys
from pathlib import Path

from . import __version__
from .llm import LLM, OllamaBackend, OpenAIBackend, load_api_key, ollama_inventory
from .mission import STAGES, run_mission, slug
from .schema import Schema
from .util import ensure_utf8_stdout, now_iso, say, write_json

ROOT = Path.cwd()
OPENAI_DEFAULT = "gpt-4o-mini-2024-07-18"
OLLAMA_PREFERENCE = ("qwen3:8b", "qwen2.5:7b", "qwen2.5:7b-instruct", "qwen3:14b", "qwen2.5:14b",
                     "llama3.1:8b", "gemma3:12b", "gemma2:9b", "mistral-nemo:latest")


def _gpu():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10)
        return [l.strip() for l in out.stdout.splitlines() if l.strip()] or None
    except Exception:
        return None


def cmd_doctor(a):
    from .sources import _get
    info = {"concordia": __version__, "time": now_iso(), "python": sys.version.split()[0],
            "platform": platform.platform(), "gpu": _gpu()}
    for name, url in (("wikipedia", "https://en.wikipedia.org/w/api.php?action=query&meta=siteinfo&format=json"),
                      ("wikidata", "https://www.wikidata.org/wiki/Special:EntityData/Q513.json")):
        try:
            _get(url, tries=2)
            info[name] = "ok"
        except Exception as e:
            info[name] = "failed: %s" % e
    key = load_api_key(a.dotenv)
    info["openai_key_found"] = bool(key)
    if key:
        import urllib.request
        try:
            req = urllib.request.Request("https://api.openai.com/v1/models/" + OPENAI_DEFAULT,
                                         headers={"Authorization": "Bearer " + key})
            with urllib.request.urlopen(req, timeout=20) as r:
                info["openai_model_access"] = "ok (%s)" % r.status
        except Exception as e:
            info["openai_model_access"] = "failed: %s" % getattr(e, "code", e)
    inv = ollama_inventory(a.ollama_host)
    info["ollama"] = inv or "not running at %s" % a.ollama_host
    write_json(ROOT / "runs" / "doctor.json", info)
    for k, v in info.items():
        if k != "ollama":
            say("%-20s %s" % (k, v))
    if inv:
        say("%-20s %s" % ("ollama version", inv.get("version")))
        for m in inv.get("models", []):
            say("  %-28s %6s GB  %-6s %s" % (m["name"], m["size_gb"], m.get("parameter_size") or "",
                                            ",".join(m.get("capabilities") or [])))
    else:
        say("ollama               not running")
    say("written runs/doctor.json")


MISSIONS = ("wikipedia", "science", "calendar")


def _paths(a):
    """(mission file, data dir, runs dir, cache dir) of the selected mission."""
    base = ROOT if a.mission == "wikipedia" else ROOT / "missions" / a.mission
    spec = Path(a.entities) if a.entities else base / ("entities.json" if a.mission == "wikipedia" else "mission.json")
    data = Path(a.data) if a.data else base / "data"
    return spec, data, base / "runs", base / "cache"


def cmd_fetch(a):
    spec, data, _, _ = _paths(a)
    schema = Schema.load(spec)
    only = set(a.only.split(",")) if a.only else None
    if a.mission == "wikipedia":
        from .sources import fetch_all
        fetch_all(schema, data, only=only)
    elif a.mission == "calendar":
        from .sources_calendar import fetch_calendar
        fetch_calendar(schema, data, only=only)
    else:
        say("the %s mission ships its sources in %s; nothing to fetch" % (a.mission, data))


def cmd_refetch(a):
    """Extract Wikipedia documents again from their recorded revisions, e.g. lyon:de paris:de."""
    if a.mission != "wikipedia":
        raise SystemExit("refetch reads recorded Wikipedia revisions; the %s mission has none" % a.mission)
    _, data, _, _ = _paths(a)
    from .sources import refetch_docs
    refetch_docs(data, a.docs, raw_dir=Path(data) / "raw")


def _ollama_model(a):
    inv = ollama_inventory(a.ollama_host)
    if not inv:
        raise SystemExit("Ollama is not running at %s" % a.ollama_host)
    try:
        version = tuple(int(x) for x in str(inv.get("version", "0")).split("-")[0].split(".")[:3])
    except ValueError:
        version = (0,)
    if version < (0, 5, 0):
        raise SystemExit("Ollama %s is too old for structured outputs; update to 0.5 or later"
                         % inv.get("version"))
    names = [m["name"] for m in inv.get("models", [])]
    model = a.model
    if not model:
        model = next((p for p in OLLAMA_PREFERENCE if p in names), None)
        if not model:
            raise SystemExit("no preferred model installed; run `ollama pull qwen2.5:7b` or pass --model "
                             "(installed: %s)" % ", ".join(names))
    caps = next((m.get("capabilities") or [] for m in inv["models"] if m["name"] == model), [])
    think = None
    if a.think == "off" or (a.think == "auto" and "thinking" in caps):
        think = False
    elif a.think == "on":
        think = True
    return model, think, inv.get("version")


def _recorded_config(runs_dir: Path, backend: str, model):
    """Backend settings of a recorded run, so a replay rebuilds byte-identical requests."""
    from .util import read_json
    runs = sorted(runs_dir.glob(backend + "_*")) if runs_dir.exists() else []
    if model:
        runs = [r for r in runs if r.name == "%s_%s" % (backend, slug(model))]
    runs = [r for r in runs if (r / "run.json").exists()]
    if len(runs) != 1:
        raise SystemExit("cannot pick a recorded %s run (found %d); pass --model" % (backend, len(runs)))
    return read_json(runs[0] / "run.json").get("backend_config", {})


def cmd_run(a):
    ensure_utf8_stdout()
    spec, data, runs_dir, cache_dir = _paths(a)
    schema = Schema.load(spec)
    if a.backend == "openai":
        model = a.model or OPENAI_DEFAULT
        backend = OpenAIBackend(model, None if a.replay else load_api_key(a.dotenv))
        config = {"model": model}
        workers = a.workers or 4
    else:
        if a.replay:
            cfg = _recorded_config(runs_dir, "ollama", a.model)
            model, think, num_ctx = cfg["model"], cfg.get("think"), cfg.get("num_ctx", a.num_ctx)
        else:
            model, think, version = _ollama_model(a)
            num_ctx = a.num_ctx
            say("Ollama %s, model %s, think=%s" % (version, model, think))
        backend = OllamaBackend(model, host=a.ollama_host, num_ctx=num_ctx, think=think)
        config = {"model": model, "think": think, "num_ctx": num_ctx}
        workers = a.workers or 1
    tag = "%s_%s" % (a.backend, slug(model))
    llm = LLM(backend, cache_dir / (tag + ".jsonl"), mode="replay" if a.replay else "record")
    stages = STAGES if a.stages == "all" else tuple(s.strip() for s in a.stages.split(","))
    bad = [s for s in stages if s not in STAGES]
    if bad:
        raise SystemExit("unknown stage(s): %s" % bad)
    run_mission(schema, llm, data, runs_dir / tag, stages, workers=workers, seed=a.seed,
                rel_tol=a.rel_tol, backend_config=config)


def cmd_export(a):
    from .export import export_all
    found = []
    for m in MISSIONS:
        ns = argparse.Namespace(mission=m, entities=None, data=None)
        spec, data, runs_dir, _ = _paths(ns)
        if spec.exists() and runs_dir.exists():
            found.append((Schema.load(spec), data, runs_dir))
    export_all(found, ROOT / a.out)


def main(argv=None):
    ensure_utf8_stdout()
    p = argparse.ArgumentParser(prog="concordia")
    p.add_argument("--mission", choices=MISSIONS, default="wikipedia")
    p.add_argument("--entities", help="mission file (default: the mission's own)")
    p.add_argument("--data", help="data folder (default: the mission's own)")
    p.add_argument("--ollama-host", default="http://localhost:11434")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor")
    d.add_argument("--dotenv")
    f = sub.add_parser("fetch")
    f.add_argument("--only")
    rf = sub.add_parser("refetch", help="extract documents again from their recorded revisions")
    rf.add_argument("docs", nargs="+", help="document ids such as lyon:de")
    r = sub.add_parser("run")
    r.add_argument("--backend", choices=("openai", "ollama"), required=True)
    r.add_argument("--model")
    r.add_argument("--stages", default="all", help="comma list of %s, or all" % ",".join(STAGES))
    r.add_argument("--replay", action="store_true", help="use only the recorded cache; no network")
    r.add_argument("--dotenv")
    r.add_argument("--num-ctx", type=int, default=16384)
    r.add_argument("--think", choices=("auto", "on", "off"), default="auto")
    r.add_argument("--workers", type=int, default=0)
    r.add_argument("--seed", type=int, default=2027)
    r.add_argument("--rel-tol", type=float, default=0.0)
    x = sub.add_parser("export")
    x.add_argument("--out", default="inspector/data/bundle.json")
    a = p.parse_args(argv)
    {"doctor": cmd_doctor, "fetch": cmd_fetch, "refetch": cmd_refetch, "run": cmd_run,
     "export": cmd_export}[a.cmd](a)


if __name__ == "__main__":
    main()
