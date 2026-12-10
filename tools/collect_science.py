"""Collect the science mission's sources from PubMed (E-utilities) and ClinicalTrials.gov.

For each landmark trial: candidate abstracts per channel (secondary analysis, follow-up report,
meta-analysis, review), the primary report (held out as reference) and the registry record.
Writes candidates.json for review; tools/finalize_science.py then writes the chosen documents to
data/sources.jsonl.
"""
import json, re, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
TOOL = "&tool=concordia-demo&email=ng_siuhin@iis.sinica.edu.tw"
OUT = Path(__file__).resolve().parents[1] / "missions" / "science" / "data"

TRIALS = [
    {"id": "sprint", "acronym": "SPRINT", "terms": "SPRINT AND blood pressure", "nct": "NCT01206062"},
    {"id": "empa_reg", "acronym": "EMPA-REG OUTCOME", "terms": "EMPA-REG AND empagliflozin", "nct": "NCT01131676"},
    {"id": "dapa_hf", "acronym": "DAPA-HF", "terms": "DAPA-HF AND dapagliflozin", "nct": "NCT03036124"},
    {"id": "paradigm_hf", "acronym": "PARADIGM-HF", "terms": "PARADIGM-HF AND sacubitril", "nct": "NCT01035255"},
    {"id": "leader", "acronym": "LEADER", "terms": "LEADER AND liraglutide", "nct": "NCT01179048"},
    {"id": "fourier", "acronym": "FOURIER", "terms": "FOURIER AND evolocumab", "nct": "NCT01764633"},
    {"id": "jupiter", "acronym": "JUPITER", "terms": "JUPITER AND rosuvastatin", "nct": "NCT00239681"},
    {"id": "aspree", "acronym": "ASPREE", "terms": "ASPREE AND aspirin", "nct": "NCT01038583"},
    {"id": "select", "acronym": "SELECT", "terms": "SELECT AND semaglutide AND cardiovascular", "nct": "NCT03574597"},
    {"id": "credence", "acronym": "CREDENCE", "terms": "CREDENCE AND canagliflozin", "nct": "NCT02065791"},
]
CHANNELS = {
    "analysis": '(secondary analysis[Title/Abstract] OR post hoc[Title/Abstract] OR prespecified analysis[Title/Abstract])',
    "followup": '(long-term[Title] OR extended follow-up[Title/Abstract] OR legacy[Title] OR final results[Title] OR extended observational[Title/Abstract])',
    "meta": 'meta-analysis[Publication Type]',
    "review": '(Review[Publication Type] NOT meta-analysis[Publication Type])',
}


def get(url):
    for i in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return r.read()
        except Exception as e:
            time.sleep(2 * (i + 1)); last = e
    raise last


def esearch(term, retmax=12, sort="relevance"):
    q = EUTILS + "esearch.fcgi?db=pubmed&retmode=json&retmax=%d&sort=%s&term=%s%s" % (
        retmax, sort, urllib.parse.quote(term), TOOL)
    time.sleep(0.4)
    return json.loads(get(q))["esearchresult"]["idlist"]


def efetch(pmids):
    if not pmids:
        return []
    q = EUTILS + "efetch.fcgi?db=pubmed&retmode=xml&id=%s%s" % (",".join(pmids), TOOL)
    time.sleep(0.4)
    root = ET.fromstring(get(q))
    out = []
    for art in root.findall(".//PubmedArticle"):
        pmid = art.findtext(".//MedlineCitation/PMID")
        title = "".join(art.find(".//ArticleTitle").itertext()).strip() if art.find(".//ArticleTitle") is not None else ""
        parts = []
        for ab in art.findall(".//Abstract/AbstractText"):
            label = ab.get("Label")
            text = "".join(ab.itertext()).strip()
            parts.append(("%s: %s" % (label, text)) if label else text)
        year = art.findtext(".//JournalIssue/PubDate/Year") or (art.findtext(".//JournalIssue/PubDate/MedlineDate") or "")[:4]
        journal = art.findtext(".//Journal/ISOAbbreviation") or art.findtext(".//Journal/Title")
        doi = None
        for aid in art.findall("./PubmedData/ArticleIdList/ArticleId"):
            if aid.get("IdType") == "doi":
                doi = aid.text
        ptypes = [p.text for p in art.findall(".//PublicationTypeList/PublicationType")]
        out.append({"pmid": pmid, "title": title, "abstract": "\n".join(parts), "year": year, "journal": journal,
                    "doi": doi, "ptypes": ptypes})
    return out


NUM = {
    "enrollment": re.compile(r"\b\d{1,3}(?:[ ,]\d{3})+\b|\b\d{4,6}\b(?=\s*(?:participants|patients|adults|persons|individuals|people|men|women))", re.I),
    "followup": re.compile(r"median (?:follow-up|duration of follow-up)|followed (?:for|up for) a median", re.I),
    "hr": re.compile(r"hazard ratio|\bHR\b", re.I),
}


def score(doc, acronym):
    a = doc["abstract"]
    if not a or acronym.split()[0].lower() not in (doc["title"] + " " + a).lower():
        return -1
    return sum(bool(p.search(a)) for p in NUM.values())


def registry(nct):
    q = "https://clinicaltrials.gov/api/v2/studies/%s?fields=protocolSection.identificationModule,protocolSection.designModule.enrollmentInfo" % nct
    d = json.loads(get(q))
    ps = d["protocolSection"]
    return {"nct": nct, "brief_title": ps["identificationModule"].get("briefTitle"),
            "acronym": ps["identificationModule"].get("acronym"),
            "enrollment": ps["designModule"]["enrollmentInfo"]}


def collect():
    cands = {}
    for t in TRIALS:
        entry = {"registry": registry(t["nct"])}
        prim = esearch('%s AND "N Engl J Med"[Journal] AND Randomized Controlled Trial[Publication Type]' % t["terms"],
                       retmax=8, sort="pub_date")
        entry["primary_candidates"] = [{k: d[k] for k in ("pmid", "title", "year", "journal", "doi")}
                                       for d in efetch(prim)]
        for ch, filt in CHANNELS.items():
            ids = esearch("%s AND %s" % (t["terms"], filt), retmax=10)
            docs = efetch(ids)
            ranked = sorted(docs, key=lambda d: -score(d, t["acronym"]))
            entry[ch] = [dict(d, score=score(d, t["acronym"])) for d in ranked[:4]]
        cands[t["id"]] = entry
        print(t["id"], entry["registry"]["enrollment"], "primary:", [(d["pmid"], d["year"], d["title"][:60]) for d in entry["primary_candidates"][:3]], flush=True)
        for ch in CHANNELS:
            print("   ", ch, [(d["pmid"], d["score"], d["year"]) for d in entry[ch]], flush=True)
    (OUT / "candidates.json").write_text(json.dumps(cands, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    collect()
