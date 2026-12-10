"""Fetch the calendar mission's sources on a machine with internet access.

For each conference edition: the official pages listed in the mission, joined into
one source (a listed page that shows no dates is replaced by the call or
important-dates pages it links to), and the edition's WikiCFP entry. The
ccf-deadlines entries ship with the mission (data/ccfddl.jsonl). Requests are
sequential and identify the project.
"""
from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request
from html import unescape
from pathlib import Path

from .sources import html_to_text
from .util import now_iso, read_json, read_jsonl, say, sha256_text, write_json, write_jsonl

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36 ConcordiaDemo/0.2 (DASFAA 2027 demonstration; ng_siuhin@iis.sinica.edu.tw)")
_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
          r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)")
DATE_HINT = re.compile(r"%s\.?\s+\d{1,2}|\d{1,2}(?:st|nd|rd|th)?\s+%s|\d{1,2}-%s-\d{4}|\d{4}-\d{2}-\d{2}"
                       % (_MONTH, _MONTH, _MONTH), re.I)
LINK_HINT = re.compile(r"call for (?:research )?papers|important dates|full papers|research (?:papers|track)|dates", re.I)
MAX_TEXT = 20000


def get_html(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        charset = r.headers.get_content_charset() or "utf-8"
        return r.read().decode(charset, "replace"), r.geturl()


def _anchors(html: str, base: str):
    for m in re.finditer(r"<a\s[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", html, re.I | re.S):
        label = " ".join(unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split())
        yield urllib.parse.urljoin(base, unescape(m.group(1))), label


def _dates(text: str) -> int:
    return len(DATE_HINT.findall(text or ""))


def _linked_pages(html: str, base: str, limit: int = 2):
    """Up to `limit` call or important-dates pages linked from a page on the same host that show dates."""
    host = urllib.parse.urlparse(base).netloc
    out, seen = [], set()
    for href, label in _anchors(html, base):
        if urllib.parse.urlparse(href).netloc != host or not LINK_HINT.search(label) or href in seen:
            continue
        seen.add(href)
        try:
            h2, f2 = get_html(href)
        except Exception:
            continue
        t2 = html_to_text(h2)
        if _dates(t2) >= 2:
            out.append((f2, t2))
        if len(out) >= limit:
            break
        time.sleep(0.5)
    return out


def fetch_official(urls):
    """Fetch every listed page of an edition's official site; return (text, [urls used]).

    A listed page that shows fewer than two dates is replaced by up to two call or
    important-dates pages it links to on the same host, or kept as it is if none shows
    dates. Several pages are joined, each under a line naming its address. The text may
    hold no dates if the official site shows none yet."""
    parts = []
    for url in urls:
        try:
            html, final = get_html(url)
        except Exception as e:
            say("  official %s failed: %s" % (url, e))
            continue
        text = html_to_text(html)
        if _dates(text) >= 2:
            parts.append((final, text))
        else:
            parts.extend(_linked_pages(html, final) or [(final, text)])
        time.sleep(0.5)
    parts = [(u, t) for u, t in parts if t]
    if not parts:
        return None, []
    if len(parts) == 1:
        return parts[0][1][:MAX_TEXT], [parts[0][0]]
    return "\n\n".join("Page: %s\n%s" % (u, t) for u, t in parts)[:MAX_TEXT], [u for u, _ in parts]


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", s.lower())


def wikicfp_names_edition(label: str, acronym: str, year: int) -> bool:
    """True if a WikiCFP event name names the edition: 'SIGMOD 2027', 'SIGMOD-2027', 'EDBT/ICDT 2027'."""
    m = re.match(r"^\s*(.+?)[\s'\-]*((?:19|20)\d\d)\s*$", label or "")
    if not m or int(m.group(2)) != int(year):
        return False
    return _norm(acronym) in {_norm(p) for p in re.split(r"/|&|\+|\band\b", m.group(1)) if _norm(p)}


_NAME_STOP = {"international", "conference", "the", "and", "for", "acm", "ieee", "annual", "symposium"}


def _name_words(s: str) -> set:
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", (s or "").lower())} - {w.rstrip("s") for w in _NAME_STOP}


def wikicfp_names_conference(page_text: str, full_name: str, acronym: str = "") -> bool:
    """True if a WikiCFP page is about the mission's conference and not another one with the same
    acronym (WikiCFP's only 'ICDT 2027' is the Conference on Digital Telecommunications): at least half
    of the words of the conference's full name occur in the page's title line, or in its first 2,000
    characters if the title gives no full name."""
    want = _name_words(full_name)
    if not want:
        return True
    lines = [l for l in (page_text or "").split("\n") if l.strip()]
    have = _name_words(lines[0] if lines else "") - _name_words(acronym)
    if len(have) < 2:
        have = _name_words((page_text or "")[:2000])
    return 2 * len(want & have) >= len(want)


def fetch_wikicfp(acronym: str, year: int, full_name: str = ""):
    """Return (text, url, label, seen, rejected) for the WikiCFP event that names the edition.

    Searches by acronym over all years, then by acronym and year. `seen` lists the event
    names the searches returned, so that a missing entry can be told from a failed search;
    `rejected` lists events that name the edition but whose full name is another conference's."""
    seen, rejected, url = [], [], None
    for q in (acronym, "%s %d" % (acronym, year)):
        url = "http://www.wikicfp.com/cfp/servlet/tool.search?q=%s&year=a" % urllib.parse.quote(q)
        try:
            html, final = get_html(url)
        except Exception as e:
            say("  wikicfp search %r failed: %s" % (q, e))
            time.sleep(1.0)
            continue
        for href, label in _anchors(html, final):
            if "event.showcfp" not in href:
                continue
            seen.append(label)
            if wikicfp_names_edition(label, acronym, year) and href not in {r["url"] for r in rejected}:
                time.sleep(1.0)
                try:
                    h2, f2 = get_html(href)
                except Exception as e:
                    say("  wikicfp event %s failed: %s" % (href, e))
                    return None, href, label, seen, rejected
                text = html_to_text(h2)[:MAX_TEXT]
                if wikicfp_names_conference(text, full_name, acronym):
                    return text, f2, label, seen, rejected
                title = text.split("\n", 1)[0]
                rejected.append({"label": label, "url": href, "title": title})
                say("  wikicfp: '%s' is not %s (%s)" % (label, full_name, title))
        time.sleep(1.0)
    say("  wikicfp: no event for '%s %d' among %d results%s" % (
        acronym, year, len(seen), (" (" + ", ".join(seen[:5]) + ")") if seen else ""))
    return None, url, None, seen, rejected


def fetch_calendar(schema, data_dir, only=None) -> dict:
    data_dir = Path(data_dir)
    shipped = read_jsonl(data_dir / "ccfddl.jsonl")
    targets = [e for e in schema.entities if not only or e.id in only]
    ids = {e.id for e in targets}
    docs = [d for d in shipped if d["entity"] in ids]
    log = []
    for n, ent in enumerate(targets, 1):
        say("[%d/%d] %s" % (n, len(targets), ent.title))
        text, used = fetch_official(ent.extra.get("official", []))
        if text:
            docs.append({"doc_id": "%s:official" % ent.id, "entity": ent.id, "lang": "official",
                         "title": "%s official call page" % ent.title, "revid": "fetched " + now_iso()[:10],
                         "url": used[0] if used else None, "urls": used, "text": text,
                         "sha256": sha256_text(text), "retrieved": now_iso()})
        log.append({"entity": ent.id, "channel": "official", "urls": used, "chars": len(text or ""),
                    "date_mentions": _dates(text)})
        time.sleep(1.0)
        text, url, label, seen, rejected = fetch_wikicfp(ent.extra.get("acronym", ent.title.split()[0]),
                                                         int(ent.extra.get("year", 2027)),
                                                         ent.extra.get("full_name", ""))
        if text:
            docs.append({"doc_id": "%s:wikicfp" % ent.id, "entity": ent.id, "lang": "wikicfp",
                         "title": "WikiCFP: %s" % label, "revid": "fetched " + now_iso()[:10], "url": url,
                         "text": text, "sha256": sha256_text(text), "retrieved": now_iso()})
        entry = {"entity": ent.id, "channel": "wikicfp", "url": url, "chars": len(text or ""),
                 "date_mentions": _dates(text), "results_seen": len(seen), "first_results": seen[:8]}
        if rejected:
            entry["rejected_other_conference"] = rejected
        log.append(entry)
        time.sleep(1.0)
    log_path = data_dir / "fetch_log.json"
    if only:
        docs = [d for d in read_jsonl(data_dir / "sources.jsonl") if d["entity"] not in ids] + docs
        if log_path.exists():  # keep what the earlier fetch logged for the other conferences
            log = [e for e in read_json(log_path).get("log", []) if e.get("entity") not in ids] + log
    write_jsonl(data_dir / "sources.jsonl", docs)
    write_json(log_path, {"retrieved": now_iso(), "documents": len(docs), "log": log})
    say("calendar: %d documents (%d shipped from ccf-deadlines)" % (len(docs), len([d for d in docs if d["lang"] == "ccfddl"])))
    return {"documents": len(docs)}
