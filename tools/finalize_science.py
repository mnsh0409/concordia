"""Pick one abstract per trial and channel from candidates.json and write the science mission data."""
import datetime, hashlib, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect_science as C

OUT = C.OUT
PRIMARY = {"sprint": "26551272", "empa_reg": "26378978", "dapa_hf": "31535829", "paradigm_hf": "25176015",
           "leader": "27295427", "fourier": "28304224", "jupiter": "18997196", "aspree": "30221596",
           "select": "37952131", "credence": "30990260"}
OVERRIDE = {("sprint", "followup"): "34010531"}   # the trial's final report, a follow-up publication
REFERENCE = {  # read by hand from each primary report's abstract (PMID above) and the registry record
    "sprint": {"enrollment": [9361], "followup": [(3.26, 0.01)], "primary_hr": [(0.75, 0.01)]},
    "empa_reg": {"enrollment": [7020, 7064], "followup": [(3.1, 0.1)], "primary_hr": [(0.86, 0.01)]},
    "dapa_hf": {"enrollment": [4744], "followup": [(18.2 / 12, 0.1 / 12)], "primary_hr": [(0.74, 0.01)]},
    "paradigm_hf": {"enrollment": [8442], "followup": [(27 / 12, 1 / 12)], "primary_hr": [(0.80, 0.01)]},
    "leader": {"enrollment": [9340, 9341], "followup": [(3.8, 0.1)], "primary_hr": [(0.87, 0.01)]},
    "fourier": {"enrollment": [27564], "followup": [(2.2, 0.1)], "primary_hr": [(0.85, 0.01)]},
    "jupiter": {"enrollment": [17802], "followup": [(1.9, 0.1)], "primary_hr": [(0.56, 0.01)]},
    "aspree": {"enrollment": [19114], "followup": [(4.7, 0.1)], "primary_hr": [(1.01, 0.01)]},
    "select": {"enrollment": [17604], "followup": [(39.8 / 12, 0.1 / 12)], "primary_hr": [(0.80, 0.01)]},
    "credence": {"enrollment": [4401], "followup": [(2.62, 0.01)], "primary_hr": [(0.70, 0.01)]},
}


def main():
    cands = json.loads((OUT / "candidates.json").read_text(encoding="utf-8"))
    extra = {pm for pm in OVERRIDE.values()}
    fetched = {d["pmid"]: d for d in C.efetch(sorted(extra))}
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    docs, refs, log = [], [], []
    for tid, entry in cands.items():
        used = {PRIMARY[tid]}
        for ch in C.CHANNELS:
            pick = None
            if (tid, ch) in OVERRIDE:
                pick = fetched[OVERRIDE[(tid, ch)]]
            else:
                for d in entry[ch]:
                    if d["pmid"] not in used and d["score"] >= 1:
                        pick = d
                        break
            if pick is None:
                log.append("%s/%s: none" % (tid, ch))
                continue
            used.add(pick["pmid"])
            text = pick["title"] + "\n" + pick["abstract"]
            docs.append({"doc_id": "%s:%s" % (tid, ch), "entity": tid, "lang": ch, "title": pick["title"],
                         "revid": int(pick["pmid"]), "url": "https://pubmed.ncbi.nlm.nih.gov/%s/" % pick["pmid"],
                         "pmid": pick["pmid"], "year": pick["year"], "journal": pick["journal"], "doi": pick.get("doi"),
                         "text": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "retrieved": now})
            log.append("%s/%s: %s (%s, %s) %s" % (tid, ch, pick["pmid"], pick["year"], pick["journal"], pick["title"][:70]))
        r = REFERENCE[tid]
        for v in r["enrollment"]:
            refs.append({"entity": tid, "attribute": "enrollment", "value": float(v), "step": 1.0, "rank": "normal",
                         "source": "primary report PMID %s or ClinicalTrials.gov" % PRIMARY[tid]})
        for attr in ("followup", "primary_hr"):
            for v, st in r[attr]:
                refs.append({"entity": tid, "attribute": attr, "value": v, "step": st, "rank": "normal",
                             "source": "primary report PMID %s" % PRIMARY[tid]})
    with open(OUT / "sources.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for d in docs:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    with open(OUT / "reference.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for r in refs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (OUT / "selection_log.txt").write_text("\n".join(log) + "\n", encoding="utf-8")
    print("\n".join(log)); print(len(docs), "documents,", len(refs), "reference values")


if __name__ == "__main__":
    main()
