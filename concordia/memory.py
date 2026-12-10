"""The shared memory: a SQLite claim store whose writes pass a consistency gate.

Every claim an agent writes is checked, in order, against
  1. the schema (attribute of the entity's type, unit of the attribute),
  2. where-provenance: the quote must occur in the cited source text,
     and the figure must occur in the quote,
  3. a parse check: the figure as written must parse, under the source
     language's number format, to the value the agent reported,
  4. the attribute's domain,
  5. the key constraint: one value per (entity, attribute) -- per
     (entity, attribute, year) for time-varying attributes -- up to the
     precision the sources state (see normalize.compatible), and
  6. denial constraints across attributes of the same entity (flagged).
Checks 1-4 reject a claim; check 5 commits it or records a conflict.
"""
from __future__ import annotations

import difflib
import re
import json
import sqlite3

from .normalize import (compatible, find_dates, locate_figure, parse_date_text, parse_value_text,
                        same_number, yyyymmdd)
from .schema import date_to_ordinal, ordinal_to_iso
from .util import drop_asides, match_key, nfkc

SCHEMA_SQL = """
CREATE TABLE source (
  doc_id TEXT PRIMARY KEY, entity TEXT, lang TEXT, title TEXT, url TEXT,
  revid INTEGER, chars INTEGER, sha256 TEXT);
CREATE TABLE claim (
  claim_id TEXT PRIMARY KEY, seq INTEGER, entity TEXT, attribute TEXT, lang TEXT,
  agent TEXT, model TEXT, doc_id TEXT REFERENCES source(doc_id),
  value_text TEXT, value_reported REAL, unit TEXT, as_of INTEGER, qualifier TEXT, evidence TEXT,
  value REAL, step REAL, approx INTEGER, evidence_match TEXT,
  status TEXT, reason TEXT, detail TEXT, event TEXT, group_key TEXT, call_key TEXT);
CREATE INDEX claim_group ON claim(group_key, status);
CREATE TABLE conflict_edge (
  claim_new TEXT, claim_old TEXT, kind TEXT, group_key TEXT);
CREATE TABLE grp (
  group_key TEXT PRIMARY KEY, entity TEXT, attribute TEXT, as_of INTEGER,
  n_claims INTEGER, n_langs INTEGER, n_clusters INTEGER, status TEXT);
CREATE TABLE cluster (
  group_key TEXT, idx INTEGER, value REAL, step REAL, n_langs INTEGER, langs TEXT,
  PRIMARY KEY (group_key, idx));
CREATE TABLE cluster_member (group_key TEXT, idx INTEGER, claim_id TEXT, also_fits TEXT);
CREATE TABLE reconciliation (
  group_key TEXT PRIMARY KEY, conflict_type TEXT, preferred INTEGER, rationale TEXT,
  decisions TEXT, call_key TEXT);
CREATE TABLE memory_item (
  policy TEXT, item_id TEXT, entity TEXT, attribute TEXT, value REAL, step REAL, unit TEXT,
  as_of INTEGER, qualifier TEXT, flag TEXT, langs TEXT, PRIMARY KEY (policy, item_id));
CREATE TABLE memory_support (policy TEXT, item_id TEXT, claim_id TEXT);
CREATE TABLE sentence (
  policy TEXT, entity TEXT, idx INTEGER, text TEXT, call_key TEXT,
  PRIMARY KEY (policy, entity, idx));
CREATE TABLE sentence_cite (policy TEXT, entity TEXT, idx INTEGER, item_id TEXT);
CREATE VIEW lineage AS
  SELECT s.policy, s.entity, s.idx AS sentence, s.text, mi.item_id, mi.attribute, mi.value,
         mi.flag, c.claim_id, c.lang, c.value_text, c.evidence, src.title, src.url, src.revid
  FROM sentence s
  JOIN sentence_cite sc ON sc.policy = s.policy AND sc.entity = s.entity AND sc.idx = s.idx
  JOIN memory_item mi ON mi.policy = sc.policy AND mi.item_id = sc.item_id
  JOIN memory_support ms ON ms.policy = mi.policy AND ms.item_id = mi.item_id
  JOIN claim c ON c.claim_id = ms.claim_id
  JOIN source src ON src.doc_id = c.doc_id;
"""

REJECT_REASONS = {
    "schema_attribute": "attribute not defined for this entity type",
    "schema_unit": "unit not allowed for this attribute",
    "quote_not_in_source": "the quote does not occur in the cited source",
    "figure_not_in_quote": "the figure does not occur in the quote",
    "unparseable": "the figure as written cannot be parsed as a number",
    "misread_figure": "the reported value differs from the figure as written",
    "out_of_domain": "value outside the attribute's domain",
}


_PIECE_SPLIT = re.compile(r"\s*(?:\.\.\.|…|[:：|·•;])\s*")


def _pieces_in_order(quote: str, doc_key: str) -> bool:
    """A quote stitched from nearby pieces of the source, such as an infobox row written
    'Height: Roof: 828 m' where the source has 'Height:' above 'Roof: 828 m': every piece
    occurs in the source, in order, within a short span."""
    pieces = [match_key(p) for p in _PIECE_SPLIT.split(quote or "")]
    pieces = [p for p in pieces if p]
    if len(pieces) < 2:
        return False
    limit = 2 * sum(len(p) for p in pieces) + 120
    first = doc_key.find(pieces[0])
    while first >= 0:
        pos, ok = first + len(pieces[0]), True
        for p in pieces[1:]:
            j = doc_key.find(p, pos)
            if j < 0 or j + len(p) - first > limit:
                ok = False
                break
            pos = j + len(p)
        if ok:
            return True
        first = doc_key.find(pieces[0], first + 1)
    return False


_ELLIPSIS_ENDS = re.compile(r"^\s*(?:\.\.\.|…)\s*|\s*(?:\.\.\.|…)\s*$")


def abridged_key(text: str) -> str:
    return match_key(drop_asides(nfkc(text or "")))


def _quote_match(quote: str, doc_key: str, doc_abridged: str = ""):
    """How a quote occurs in its source: exact (up to whitespace, case, reference marks and
    layout separators), fuzzy (one stretch covers 85% of it), pieces (nearby pieces in
    order), abridged (exact once parenthetical asides are dropped on both sides), or none."""
    quote = _ELLIPSIS_ENDS.sub("", quote or "")
    q = match_key(quote)
    if not q:
        return "none"
    if q in doc_key:
        return "exact"
    if len(q) >= 12:
        sm = difflib.SequenceMatcher(None, q, doc_key, autojunk=False)
        m = sm.find_longest_match(0, len(q), 0, len(doc_key))
        if m.size >= 0.85 * len(q):
            return "fuzzy"
    if _pieces_in_order(quote, doc_key):
        return "pieces"
    a = abridged_key(quote)
    if len(a) >= 12 and doc_abridged and a in doc_abridged:
        return "abridged"
    return "none"


class SharedMemory:
    def __init__(self, schema, path=":memory:", rel_tol: float = 0.0):
        self.schema = schema
        self.rel_tol = rel_tol
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA_SQL)
        self._doc_key = {}
        self._doc_abridged = {}
        self._doc_lang = {}
        self._seq = 0

    # -- sources ---------------------------------------------------------
    def add_source(self, doc: dict) -> None:
        self.db.execute(
            "INSERT INTO source VALUES (?,?,?,?,?,?,?,?)",
            (doc["doc_id"], doc["entity"], doc["lang"], doc.get("title"), doc.get("url"),
             doc.get("revid"), len(doc.get("text", "")), doc.get("sha256")))
        self._doc_key[doc["doc_id"]] = match_key(doc.get("text", ""))
        self._doc_abridged[doc["doc_id"]] = abridged_key(doc.get("text", ""))
        self._doc_lang[doc["doc_id"]] = doc["lang"]

    # -- the gate ----------------------------------------------------------
    def group_key(self, entity: str, attribute: str, as_of) -> str:
        if self.schema.attributes[attribute].time_varying:
            return "%s|%s|%s" % (entity, attribute, as_of if as_of is not None else "?")
        return "%s|%s" % (entity, attribute)

    def submit(self, claim: dict) -> dict:
        """Run one write through the gate; returns the stored row as a dict."""
        self._seq += 1
        row = dict(claim)
        row.update(seq=self._seq, value=None, step=None, approx=0, evidence_match=None,
                   status="accepted", reason=None, detail=None, event=None, group_key=None)
        verdict = self._check(row)
        if verdict:
            row["status"], row["event"] = "rejected", "reject"
            row["reason"], row["detail"] = verdict
        else:
            if row.get("as_of") is None and self.schema.default_version is not None and \
                    self.schema.attributes[row["attribute"]].time_varying:
                row["as_of"] = self.schema.default_version
            row["group_key"] = self.group_key(row["entity"], row["attribute"], row.get("as_of"))
            clashes = self._key_conflicts(row)
            row["event"] = "conflict" if clashes else "commit"
        self._insert(row)
        if row["status"] == "accepted":
            for old in clashes:
                self.db.execute("INSERT INTO conflict_edge VALUES (?,?,?,?)",
                                (row["claim_id"], old, "key", row["group_key"]))
            for old, dc_id in self._denial_violations(row):
                self.db.execute("INSERT INTO conflict_edge VALUES (?,?,?,?)",
                                (row["claim_id"], old, "dc:" + dc_id, row["group_key"]))
        return row

    def _check(self, row: dict):
        sch = self.schema
        attr = row.get("attribute")
        if attr not in sch.attributes_of(row["entity"]):
            return ("schema_attribute", str(attr))
        factor = sch.unit_factor(attr, row.get("unit"))
        if factor is None:
            return ("schema_unit", "%s not in %s" % (row.get("unit"), sch.allowed_units(attr)))
        doc_key = self._doc_key.get(row["doc_id"], "")
        row["evidence_match"] = _quote_match(row.get("evidence", ""), doc_key,
                                             self._doc_abridged.get(row["doc_id"], ""))
        if row["evidence_match"] == "none":
            return ("quote_not_in_source", "")
        if sch.attributes[attr].dim == "date":
            return self._check_date(row, attr)
        lang = self._doc_lang.get(row["doc_id"], row.get("lang"))
        parsed = locate_figure(row.get("value_text", ""), row.get("evidence", ""), lang, row.get("value_reported"))
        if parsed is None:
            fig = match_key(row.get("value_text", ""))
            if not fig or fig not in match_key(row.get("evidence", "")):
                return ("figure_not_in_quote", row.get("value_text", ""))
            parsed = parse_value_text(row.get("value_text", ""), lang)
            if parsed is None:
                return ("unparseable", row.get("value_text", ""))
        reported = row.get("value_reported")
        if reported is None or not same_number(parsed.value, float(reported)):
            return ("misread_figure", "reported %s, written %r reads %s under %s number format"
                    % (reported, row.get("value_text"), _fmt(parsed.value), lang))
        if sch.attributes[attr].dim == "year":
            row["value"], row["step"] = float(round(parsed.value)), 1.0
        else:
            row["value"], row["step"] = parsed.value * factor, parsed.step * factor
        row["approx"] = int(parsed.approx)
        lo, hi = sch.domain(row["entity"], attr)
        if not (lo <= row["value"] <= hi):
            return ("out_of_domain", "%s not in [%s, %s]" % (_fmt(row["value"]), lo, hi))
        return None

    def _check_date(self, row: dict, attr: str):
        """Dates: a date in the quote must be the reported YYYYMMDD; the agent may rewrite its format."""
        written, quote = row.get("value_text", ""), row.get("evidence", "")
        reported = yyyymmdd(row.get("value_reported"))
        if reported is None:
            return ("unparseable", written)
        in_quote = find_dates(quote)
        if not any(d.matches(reported) for d in in_quote):
            if parse_date_text(written) is not None and match_key(written) and \
                    match_key(written) in match_key(quote):
                return ("misread_figure", "reported %s, written %r" % (row.get("value_reported"), written))
            return ("figure_not_in_quote", written)
        # A date is not a rounding: two dates agree if equal, or within the attribute's day tolerance
        # (one day for a deadline, a time-zone shift; none for the first day of a conference).
        row["value"], row["step"], row["approx"] = (float(date_to_ordinal(reported)),
                                                    float(self.schema.attributes[attr].eval_tol_days), 0)
        lo, hi = self.schema.domain(row["entity"], attr)
        if not (lo <= row["value"] <= hi):
            return ("out_of_domain", "%s not in [%s, %s]" % (reported.isoformat(), ordinal_to_iso(lo),
                                                             ordinal_to_iso(hi)))
        return None

    def _key_conflicts(self, row: dict) -> list:
        olds = self.db.execute(
            "SELECT claim_id, value, step FROM claim WHERE group_key=? AND status='accepted'",
            (row["group_key"],)).fetchall()
        return [o["claim_id"] for o in olds
                if not compatible(row["value"], row["step"], o["value"], o["step"], self.rel_tol)]

    def _denial_violations(self, row: dict):
        out = []
        for dc in self.schema.denials_of(row["entity"]):
            names = [t for t in dc.lhs + dc.rhs if isinstance(t, str) and t in self.schema.attributes]
            if row["attribute"] not in names:
                continue
            others = [n for n in names if n != row["attribute"]]
            if len(others) != 1:
                continue
            same_time = (self.schema.attributes[row["attribute"]].time_varying
                         and self.schema.attributes[others[0]].time_varying)
            for o in self.db.execute(
                    "SELECT claim_id, value, as_of FROM claim WHERE entity=? AND attribute=? AND status='accepted'",
                    (row["entity"], others[0])).fetchall():
                if same_time and o["as_of"] != row.get("as_of"):
                    continue  # versions (years, rounds) are compared only with the same version
                env = {row["attribute"]: row["value"], others[0]: o["value"]}
                if not _holds(dc, env):
                    out.append((o["claim_id"], dc.id))
        return out

    def _insert(self, row: dict) -> None:
        cols = ["claim_id", "seq", "entity", "attribute", "lang", "agent", "model", "doc_id",
                "value_text", "value_reported", "unit", "as_of", "qualifier", "evidence",
                "value", "step", "approx", "evidence_match", "status", "reason", "detail",
                "event", "group_key", "call_key"]
        self.db.execute("INSERT INTO claim (%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))),
                        [row.get(c) for c in cols])

    # -- groups and clusters ------------------------------------------------
    def build_groups(self) -> None:
        """Cluster each group's accepted claims into sets of mutually compatible figures."""
        self.db.execute("DELETE FROM grp")
        self.db.execute("DELETE FROM cluster")
        self.db.execute("DELETE FROM cluster_member")
        keys = [r[0] for r in self.db.execute(
            "SELECT DISTINCT group_key FROM claim WHERE status='accepted' ORDER BY group_key")]
        for key in keys:
            claims = [dict(r) for r in self.db.execute(
                "SELECT claim_id, entity, attribute, as_of, lang, value, step FROM claim "
                "WHERE group_key=? AND status='accepted' ORDER BY step, value, lang, seq", (key,))]
            clusters = []
            for c in claims:
                for cl in clusters:
                    if all(compatible(c["value"], c["step"], m["value"], m["step"], self.rel_tol) for m in cl):
                        cl.append(c)
                        break
                else:
                    clusters.append([c])
            clusters.sort(key=lambda cl: (-len({m["lang"] for m in cl}), cl[0]["step"], cl[0]["value"]))
            for i, cl in enumerate(clusters):
                rep = cl[0]
                langs = sorted({m["lang"] for m in cl})
                self.db.execute("INSERT INTO cluster VALUES (?,?,?,?,?,?)",
                                (key, i, rep["value"], rep["step"], len(langs), ",".join(langs)))
                for m in cl:
                    fits = [j for j, other in enumerate(clusters) if j != i and all(
                        compatible(m["value"], m["step"], o["value"], o["step"], self.rel_tol) for o in other)]
                    self.db.execute("INSERT INTO cluster_member VALUES (?,?,?,?)",
                                    (key, i, m["claim_id"], ",".join(map(str, fits))))
            n_langs = len({c["lang"] for c in claims})
            status = "single" if len(claims) == 1 else ("conflict" if len(clusters) > 1 else "consensus")
            first = claims[0]
            as_of = first["as_of"] if self.schema.attributes[first["attribute"]].time_varying else None
            self.db.execute("INSERT INTO grp VALUES (?,?,?,?,?,?,?,?)",
                            (key, first["entity"], first["attribute"], as_of, len(claims), n_langs,
                             len(clusters), status))
        self.db.commit()

    # -- convenience -------------------------------------------------------
    def rows(self, sql: str, args=()) -> list:
        return [dict(r) for r in self.db.execute(sql, args)]

    def clusters_of(self, key: str) -> list:
        out = []
        for c in self.rows("SELECT * FROM cluster WHERE group_key=? ORDER BY idx", (key,)):
            members = self.rows(
                "SELECT cm.also_fits, cl.* FROM cluster_member cm JOIN claim cl ON cl.claim_id=cm.claim_id "
                "WHERE cm.group_key=? AND cm.idx=? ORDER BY cl.lang, cl.seq", (key, c["idx"]))
            c["members"] = members
            out.append(c)
        return out

    def save(self, path) -> None:
        dest = sqlite3.connect(str(path))
        with dest:
            self.db.backup(dest)
        dest.close()


def _value_of(term, env):
    if isinstance(term, (int, float)):
        return float(term)
    return env[term]


def _holds(dc, env) -> bool:
    def side(tokens):
        if len(tokens) == 1:
            return _value_of(tokens[0], env)
        a, op, b = tokens
        x, y = _value_of(a, env), _value_of(b, env)
        return x / y if op == "/" else (x * y if op == "*" else (x - y if op == "-" else x + y))
    lhs, rhs = side(dc.lhs), side(dc.rhs)
    return {"<=": lhs <= rhs, "<": lhs < rhs, ">=": lhs >= rhs, ">": lhs > rhs}[dc.op]


def _fmt(x: float) -> str:
    return ("%.6g" % x) if abs(x) < 1e6 else ("%.0f" % x)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
