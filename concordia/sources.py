"""Fetch the mission's sources: the lead section (with infobox) of each article in
each language edition, and Wikidata reference values for evaluation only.

Run on a machine with internet access. Requests are sequential, identify the
project in the User-Agent and pass maxlag, as Wikimedia's API etiquette asks.
Wikipedia text is CC BY-SA 4.0; every document keeps its URL and revision id.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from .util import now_iso, sha256_text, say

USER_AGENT = ("ConcordiaDemo/0.1 (DASFAA 2027 demonstration; https://github.com/mnsh0409; "
              "ng_siuhin@iis.sinica.edu.tw) python-urllib")

WD_UNITS = {  # Wikidata unit item -> (dimension, factor to canonical unit)
    "Q11573": ("length", 1.0), "Q828224": ("length", 1000.0), "Q3710": ("length", 0.3048),
    "Q253276": ("length", 1609.344), "Q712226": ("area", 1.0), "Q232291": ("area", 2.589988110336),
    "Q35852": ("area", 0.01), "Q25343": ("area", 1e-6), "Q794261": ("flow", 1.0),
    "Q1501173": ("flow", 0.028316846592),
}


def _get(url: str, params=None, timeout: float = 30, tries: int = 5):
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("error", {}).get("code") == "maxlag":
                time.sleep(5)
                continue
            return data
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = repr(e)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError("GET failed (%s): %s" % (last, url[:160]))


def wiki_api(lang: str, params: dict) -> dict:
    p = dict(params, format="json", formatversion=2, maxlag=5)
    return _get("https://%s.wikipedia.org/w/api.php" % lang, p)


def resolve_qid(title_en: str):
    out = wiki_api("en", {"action": "query", "prop": "pageprops", "ppprop": "wikibase_item",
                          "titles": title_en, "redirects": 1})
    pages = out.get("query", {}).get("pages", [])
    if not pages or "pageprops" not in pages[0]:
        return None, None
    return pages[0]["pageprops"].get("wikibase_item"), pages[0].get("title")


def wikidata_entity(qid: str) -> dict:
    out = _get("https://www.wikidata.org/wiki/Special:EntityData/%s.json" % qid)
    ents = out.get("entities", {})
    return ents.get(qid) or next(iter(ents.values()))


def fetch_lead(lang: str, title: str) -> dict:
    out = wiki_api(lang, {"action": "parse", "page": title, "prop": "text|revid", "section": 0,
                          "redirects": 1, "disableeditsection": 1, "disablelimitreport": 1, "disabletoc": 1})
    if "parse" not in out:
        raise RuntimeError("parse failed for %s:%s: %s" % (lang, title, out.get("error", {}).get("info")))
    p = out["parse"]
    return {"title": p.get("title", title), "revid": p.get("revid"), "html": p.get("text", "")}


def fetch_revision(lang: str, revid) -> dict:
    """The lead section of one recorded revision (the parse API renders it with today's templates)."""
    out = wiki_api(lang, {"action": "parse", "oldid": revid, "prop": "text|revid", "section": 0,
                          "disableeditsection": 1, "disablelimitreport": 1, "disabletoc": 1})
    if "parse" not in out:
        raise RuntimeError("parse failed for %s revision %s: %s" % (lang, revid, out.get("error", {}).get("info")))
    p = out["parse"]
    return {"title": p.get("title"), "revid": p.get("revid"), "html": p.get("text", "")}


def refetch_docs(data_dir, doc_ids, raw_dir=None, sleep: float = 0.2) -> list:
    """Extract documents again from the revisions already recorded, for example after a fix to the
    extractor. The revision id stays; text, sha256 and retrieval time change; fetch_log.json says which
    documents were extracted again and whether their text changed."""
    from pathlib import Path
    from .util import read_json, read_jsonl, write_json, write_jsonl
    data_dir = Path(data_dir)
    rows = read_jsonl(data_dir / "sources.jsonl")
    want = set(doc_ids)
    done = []
    for d in rows:
        if d["doc_id"] not in want:
            continue
        lead = fetch_revision(d["lang"], d["revid"])
        if str(lead["revid"]) != str(d["revid"]):
            raise RuntimeError("%s: asked for revision %s, got %s" % (d["doc_id"], d["revid"], lead["revid"]))
        if raw_dir is not None:
            Path(raw_dir).mkdir(parents=True, exist_ok=True)
            (Path(raw_dir) / (d["doc_id"].replace(":", "_") + ".html")).write_text(lead["html"], encoding="utf-8")
        text = html_to_text(lead["html"])
        done.append({"doc_id": d["doc_id"], "revid": d["revid"], "old_sha256": d["sha256"],
                     "sha256": sha256_text(text), "text_changed": text != d["text"]})
        d.update(text=text, sha256=sha256_text(text), retrieved=now_iso())
        say("  %s (revision %s): text %s" % (d["doc_id"], d["revid"], "changed" if done[-1]["text_changed"] else "unchanged"))
        time.sleep(sleep)
    missing = sorted(want - {x["doc_id"] for x in done})
    if missing:
        raise SystemExit("not in sources.jsonl: %s" % ", ".join(missing))
    write_jsonl(data_dir / "sources.jsonl", rows)
    log_path = data_dir / "fetch_log.json"
    log = read_json(log_path) if log_path.exists() else {}
    log.setdefault("extracted_again", []).append({"at": now_iso(), "documents": done})
    write_json(log_path, log)
    say("extracted %d documents again from their recorded revisions" % len(done))
    return done


# -- HTML to text --------------------------------------------------------------
_VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "area", "base", "col", "source", "track", "embed"}
_BLOCK = {"p", "div", "li", "tr", "table", "dd", "dt", "ul", "ol", "caption", "figcaption", "blockquote",
          "h1", "h2", "h3", "h4", "h5", "h6", "section", "tbody", "thead"}
_SKIP_TAGS = {"style", "script", "noscript", "math", "annotation", "semantics"}
_SKIP_CLASSES = {"reference", "mw-editsection", "navbox", "metadata", "ambox", "noprint", "mw-ref",
                 "sistersitebox", "mw-empty-elt", "printfooter", "error", "mw-cite-backlink"}
_STRUCK_TAGS = {"s", "del", "strike"}
STRUCK_OPEN, STRUCK_CLOSE = "[struck through: ", "]"


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.cur, self.stack, self.skip = [], [], [], 0

    def _newline(self):
        text = " ".join("".join(self.cur).split())
        if text:
            self.lines.append(text)
        self.cur = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag == "br" and not self.skip:
                self._newline()
            return
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        style = (a.get("style") or "").replace(" ", "").lower()
        skipping = (self.skip > 0 or tag in _SKIP_TAGS or bool(classes & _SKIP_CLASSES)
                    or "display:none" in style)
        struck = not skipping and (tag in _STRUCK_TAGS or "line-through" in style)
        self.stack.append((tag, skipping, struck))
        if skipping:
            self.skip += 1
            return
        if tag in _BLOCK:
            self._newline()
        if tag in ("td", "th"):
            joined = "".join(self.cur).rstrip()
            if joined and not joined.endswith(":"):
                self.cur.append(" | ")
        if struck:  # a superseded value, such as a deadline before its extension
            self.cur.append(STRUCK_OPEN)

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        while self.stack:
            t, skipping, struck = self.stack.pop()
            if skipping:
                self.skip -= 1
            elif struck:
                self.cur.append(STRUCK_CLOSE)
            if t == tag:
                break
        if self.skip:
            return
        if tag == "th":
            self.cur.append(": ")
        if tag in _BLOCK:
            self._newline()

    def handle_data(self, data):
        if not self.skip:
            self.cur.append(data)

    def text(self) -> str:
        self._newline()
        return "\n".join(self.lines)


_REFS = re.compile(r"\[(?:\d+|[a-z]|注\s*\d+|note\s*\d+|Anm\.\s*\d+|n\s*\d+|注\s*\d+)\]", re.I)

# A table row with a label cell and a value cell that both hold several lines, as in the German infobox
# of a French commune ('Fläche<br>– Aire urbaine' beside '47,87 km²<br>6.019 km²'), pairs its lines:
# the first label goes with the first value, the second with the second. Read cell by cell instead,
# the text would say '– Aire urbaine | 47,87 km²', giving the commune's area to the aire urbaine.
_ROW = re.compile(r"<tr\b[^>]*>((?:(?!<tr\b|</tr\b).)*)</tr\s*>", re.S | re.I)
_CELL = re.compile(r"<(t[dh])\b([^>]*)>(.*?)</\1\s*>", re.S | re.I)
_LINE_SEP = re.compile(r"<br\b[^>]*>", re.I)
_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?(/?)>")


def _visible(fragment: str) -> bool:
    return bool(re.sub(r"<[^>]+>|&nbsp;|&#160;|\s", "", fragment))


def _balanced(fragment: str) -> bool:
    stack = []
    for m in _TAG.finditer(fragment):
        closing, name, self_closing = m.group(1), m.group(2).lower(), m.group(3)
        if name in _VOID or self_closing:
            continue
        if closing:
            if not stack or stack[-1] != name:
                return False
            stack.pop()
        else:
            stack.append(name)
    return not stack


def _cell_lines(inner: str):
    parts = [p for p in _LINE_SEP.split(inner) if _visible(p)]
    return parts if all(_balanced(p) for p in parts) else None


def pair_row_lines(html: str) -> str:
    def fix(m):
        row, inner = m.group(0), m.group(1)
        if re.search(r"<table\b", inner, re.I):
            return row
        cells = _CELL.findall(inner)
        if len(cells) != 2 or _visible(_CELL.sub("", inner)):
            return row
        (t1, a1, c1), (t2, a2, c2) = cells
        l1, l2 = _cell_lines(c1), _cell_lines(c2)
        if not l1 or not l2 or len(l1) < 2 or len(l1) != len(l2):
            return row
        head = row[:row.index(">") + 1]
        return "".join("%s<%s%s>%s</%s><%s%s>%s</%s></tr>" % (head, t1, a1, x, t1, t2, a2, y, t2)
                       for x, y in zip(l1, l2))
    return _ROW.sub(fix, html)


def html_to_text(html: str) -> str:
    ex = _TextExtractor()
    ex.feed(pair_row_lines(html))
    ex.close()
    lines = []
    for line in ex.text().split("\n"):
        line = _REFS.sub("", line).replace(STRUCK_OPEN + STRUCK_CLOSE, "")
        line = re.sub(r"\s+([,.;:、。])", r"\1", line).strip(" |")
        line = " ".join(line.split())
        if line:
            lines.append(line)
    return "\n".join(lines)


# -- Wikidata reference values ---------------------------------------------------
def _year(time_value: str):
    m = re.match(r"([+-]\d+)-", time_value or "")
    return int(m.group(1)) if m else None


def _amount_step(amount: str) -> float:
    s = amount.lstrip("+-")
    if "." in s:
        return 10.0 ** (-len(s.split(".")[1]))
    stripped = s.rstrip("0")
    zeros = len(s) - len(stripped)
    return 10.0 ** zeros if zeros and len(s) >= 4 else 1.0


def reference_values(entity_json: dict, schema, entity_id: str) -> list:
    out = []
    claims = entity_json.get("claims", {})
    for attr in schema.attributes_of(entity_id):
        spec = schema.attributes[attr]
        for st in claims.get(spec.wikidata, []):
            if st.get("rank") == "deprecated":
                continue
            snak = st.get("mainsnak", {})
            dv = snak.get("datavalue", {}).get("value")
            if dv is None:
                continue
            quals = st.get("qualifiers", {})
            as_of = None
            for q in quals.get("P585", []):
                as_of = _year(q.get("datavalue", {}).get("value", {}).get("time"))
            row = {"entity": entity_id, "attribute": attr, "rank": st.get("rank"), "as_of": as_of,
                   "property": spec.wikidata}
            if spec.dim == "year":
                if isinstance(dv, dict) and "time" in dv:
                    row.update(value=float(_year(dv["time"])), step=1.0, unit="year")
                    out.append(row)
                continue
            if not isinstance(dv, dict) or "amount" not in dv:
                continue
            amount = float(dv["amount"])
            step = _amount_step(dv["amount"])
            if "upperBound" in dv and "lowerBound" in dv:
                step = max(step, float(dv["upperBound"]) - float(dv["lowerBound"]))
            unit_qid = (dv.get("unit") or "1").rsplit("/", 1)[-1]
            if spec.dim == "count":
                factor = 1.0
            else:
                dim, factor = WD_UNITS.get(unit_qid, (None, None))
                if factor is None:
                    continue
                if spec.dim == "length_km":
                    factor = factor / 1000.0
            row.update(value=amount * factor, step=step * factor, unit=spec.unit, unit_qid=unit_qid,
                       raw=dv["amount"])
            out.append(row)
    return out


def fetch_all(schema, data_dir, only=None, sleep: float = 0.2) -> dict:
    """Write data/sources.jsonl, data/reference.jsonl and data/entities.json."""
    from pathlib import Path
    from .util import write_json, write_jsonl
    data_dir = Path(data_dir)
    docs, refs, ents, errors = [], [], {}, []
    targets = [e for e in schema.entities if not only or e.id in only]
    for n, ent in enumerate(targets, 1):
        say("[%d/%d] %s" % (n, len(targets), ent.title))
        try:
            qid, _ = resolve_qid(ent.title)
            if not qid:
                raise RuntimeError("no Wikidata item for %s" % ent.title)
            wd = wikidata_entity(qid)
        except Exception as e:  # keep going; the log says what failed
            errors.append({"entity": ent.id, "stage": "wikidata", "error": str(e)})
            continue
        sitelinks = {l: wd.get("sitelinks", {}).get(l + "wiki", {}).get("title") for l in schema.languages}
        labels = {l: wd.get("labels", {}).get(l, {}).get("value") for l in schema.languages}
        ents[ent.id] = {"qid": qid, "title": ent.title, "type": ent.type, "sitelinks": sitelinks, "labels": labels}
        refs.extend(reference_values(wd, schema, ent.id))
        for lang in schema.languages:
            title = sitelinks.get(lang)
            if not title:
                errors.append({"entity": ent.id, "lang": lang, "stage": "sitelink", "error": "no article"})
                continue
            try:
                lead = fetch_lead(lang, title)
            except Exception as e:
                errors.append({"entity": ent.id, "lang": lang, "stage": "parse", "error": str(e)})
                continue
            text = html_to_text(lead["html"])
            url = "https://%s.wikipedia.org/w/index.php?%s" % (
                lang, urllib.parse.urlencode({"title": lead["title"], "oldid": lead["revid"]}))
            docs.append({"doc_id": "%s:%s" % (ent.id, lang), "entity": ent.id, "qid": qid, "lang": lang,
                         "title": lead["title"], "revid": lead["revid"], "url": url, "text": text,
                         "sha256": sha256_text(text), "retrieved": now_iso()})
            time.sleep(sleep)
    if only:  # merge: replace only the entities fetched now
        from .util import read_json, read_jsonl
        fetched = {e.id for e in targets}
        docs = [d for d in read_jsonl(data_dir / "sources.jsonl") if d["entity"] not in fetched] + docs
        refs = [r for r in read_jsonl(data_dir / "reference.jsonl") if r["entity"] not in fetched] + refs
        old = read_json(data_dir / "entities.json") if (data_dir / "entities.json").exists() else {}
        ents = dict({k: v for k, v in old.items() if k not in fetched}, **ents)
    write_jsonl(data_dir / "sources.jsonl", docs)
    write_jsonl(data_dir / "reference.jsonl", refs)
    write_json(data_dir / "entities.json", ents)
    log = {"retrieved": now_iso(), "documents": len(docs), "reference_values": len(refs),
           "entities": len(ents), "errors": errors, "user_agent": USER_AGENT}
    write_json(data_dir / "fetch_log.json", log)
    say("fetched %d documents for %d entities, %d reference values, %d errors"
        % (len(docs), len(ents), len(refs), len(errors)))
    return log
