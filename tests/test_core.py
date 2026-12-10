"""Tests on a synthetic, test-only fixture (no real Wikipedia text, no network).

Run from the project folder:  python -m unittest discover -s tests -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from concordia.llm import LLM, MissingCall, StubBackend  # noqa: E402
from concordia.mission import run_mission  # noqa: E402
from concordia.normalize import compatible, find_dates, locate_figure, parse_value_text  # noqa: E402
from concordia.schema import Schema  # noqa: E402
from concordia.sources import html_to_text  # noqa: E402
from concordia.util import write_jsonl  # noqa: E402

SCHEMA = {
    "name": "test",
    "languages": ["en", "de", "ja"],
    "language_names": {"en": "English", "de": "German", "ja": "Japanese"},
    "attributes": json.loads(Path(__file__).resolve().parents[1].joinpath("entities.json")
                             .read_text(encoding="utf-8"))["attributes"],
    "types": {
        "mountain": {"domain": {"elevation": [0, 8900], "prominence": [0, 8900]},
                     "denial": [{"id": "dc_prominence", "lhs": ["prominence"], "op": "<=",
                                 "rhs": ["elevation"], "text": "prominence <= elevation"}]},
        "city": {"domain": {"population": [1000, 50000000], "area": [1, 20000]},
                 "denial": [{"id": "dc_density", "lhs": ["population", "/", "area"], "op": "<=",
                             "rhs": [50000], "text": "density"}]},
    },
    "entities": [{"id": "testberg", "title": "Testberg", "type": "mountain"},
                 {"id": "testcity", "title": "Testcity", "type": "city"}],
}

DOCS = {
    ("testberg", "en"): "Elevation: 8,848.86 m (29,031.7 ft)\nTestberg's summit is 8,848.86 m above sea level (2020 survey).",
    ("testberg", "de"): "Höhe: 8.848 m\nDer Testberg ist 8.848 m hoch (Vermessung 1955).",
    ("testberg", "ja"): "標高: 8,848.86 m\nテスト山の標高は8,848.86メートル。",
    ("testcity", "en"): "Population: 2,102,650 (2023)\nArea: 105.4 km2",
    ("testcity", "de"): "Einwohner: 2.102.650 (2023)\nFläche: 105,40 km²",
    ("testcity", "ja"): "人口: 1,200万人 (2023年)\n面積: 105.4 km2",
}

CLAIMS = {
    ("testberg", "en"): [dict(attribute="elevation", value_text="8,848.86", value=8848.86, unit="m", as_of=2020,
                              qualifier="", evidence="Elevation: 8,848.86 m (29,031.7 ft)")],
    ("testberg", "de"): [dict(attribute="elevation", value_text="8.848", value=8.848, unit="m", as_of=0,
                              qualifier="", evidence="Höhe: 8.848 m"),
                         dict(attribute="elevation", value_text="8.848", value=8848, unit="m", as_of=1955,
                              qualifier="", evidence="Der Testberg ist 8.848 m hoch (Vermessung 1955).")],
    ("testberg", "ja"): [dict(attribute="elevation", value_text="8,848.86", value=8848.86, unit="m", as_of=0,
                              qualifier="", evidence="標高: 8,848.86 m"),
                         dict(attribute="prominence", value_text="9,999", value=9999, unit="m", as_of=0,
                              qualifier="", evidence="this sentence is not in the source")],
    ("testcity", "en"): [dict(attribute="population", value_text="2,102,650", value=2102650, unit="count",
                              as_of=2023, qualifier="", evidence="Population: 2,102,650 (2023)"),
                         dict(attribute="area", value_text="105.4", value=105.4, unit="km2", as_of=0,
                              qualifier="", evidence="Area: 105.4 km2")],
    ("testcity", "de"): [dict(attribute="population", value_text="2.102.650", value=2102650, unit="count",
                              as_of=2023, qualifier="", evidence="Einwohner: 2.102.650 (2023)")],
    ("testcity", "ja"): [dict(attribute="population", value_text="1,200万", value=12000000, unit="count",
                              as_of=2023, qualifier="metropolitan area",
                              evidence="人口: 1,200万人 (2023年)")],
}


def stub_respond(request):
    msgs = request["messages"]
    name = request["schema_name"]
    if name == "claims":
        user = msgs[1]["content"]
        for (ent, lang), claims in CLAIMS.items():
            if ("Entity: " + ent.capitalize()) in user and DOCS[(ent, lang)].splitlines()[0] in user:
                return json.dumps({"claims": claims})
        return json.dumps({"claims": []})
    if name == "reconciliation":
        n = msgs[1]["content"].count("Cluster ")
        return json.dumps({"conflict_type": "definition",
                           "clusters": [{"index": i, "keep": True, "qualifier": "q%d" % i} for i in range(n)],
                           "preferred_index": 0, "rationale": "stub"})
    return json.dumps({"sentences": [{"text": "A stub sentence [m1].", "cites": ["m1"]}]})


class NumberTests(unittest.TestCase):
    def test_unchecked_figures_keep_their_precision(self):
        # Last writer wins is scored with the precision a figure was written with, like the checked views.
        from concordia.evaluate import is_correct, stated_figure
        schema = Schema.load(Path(__file__).resolve().parents[1] / "entities.json")
        opened = {"attribute": "opened", "value_reported": 2004.0, "unit": "year", "value": 2004.0, "step": 1.0}
        ref = [{"value": 2005.0, "step": 1.0}]
        self.assertEqual(stated_figure(schema, opened), (2004.0, 1.0))
        self.assertEqual(is_correct(*stated_figure(schema, opened), ref, schema.attributes["opened"]),
                         is_correct(2004.0, 1.0, ref, schema.attributes["opened"]))
        # A write the gate rejected keeps the decimals it was reported with, in the canonical unit.
        feet = {"attribute": "prominence", "value_reported": 6143.68, "unit": "ft", "value": None, "step": None}
        value, step = stated_figure(schema, feet)
        self.assertAlmostEqual(value, 6143.68 * 0.3048)
        self.assertAlmostEqual(step, 0.01 * 0.3048)

    def test_locales(self):
        self.assertAlmostEqual(parse_value_text("8.848,86", "de").value, 8848.86)
        self.assertAlmostEqual(parse_value_text("8 848,86", "fr").value, 8848.86)
        self.assertEqual(parse_value_text("8.848", "de").value, 8848)
        self.assertEqual(parse_value_text("1,400万", "ja").value, 14000000)
        self.assertEqual(parse_value_text("3万1500", "ja").value, 31500)
        self.assertEqual(parse_value_text("3,9 Mio.", "de").value, 3900000)

    def test_compatibility(self):
        self.assertTrue(compatible(8850, 10, 8848.86, 0.01))
        self.assertFalse(compatible(8848, 1, 8848.86, 0.01))
        self.assertTrue(compatible(29029 * 0.3048, 0.3048, 8848, 1))

    def test_locate_figure(self):
        def at(vt, quote, lang, reported):
            p = locate_figure(vt, quote, lang, reported)
            return None if p is None else p.value
        self.assertEqual(at("27 796 000 hab. (2021)", "avec 27 796 000 habitants, en 2021", "fr", 27796000), 27796000)
        self.assertEqual(at("105,40 km²", "von 105,40 Quadratkilometern", "de", 105.4), 105.4)
        self.assertEqual(at("508.0 m", "a 508-meter (1,667 ft) skyscraper", "en", 508), 508)
        self.assertEqual(at("November 3, 2014", "opened on November 3, 2014;", "en", 2014), 2014)
        self.assertEqual(at("827,83 km2", "Superficie: 82 783 ha = 827,83 km2", "fr", 827.83), 827.83)
        self.assertEqual(at("20,310 ft", "at 20,310 feet (6,190 m) high", "en", 6190.0), 20310)  # misread
        self.assertEqual(at("0·87", "(HR 0·87, 95% CI 0·77-0·98)", "analysis", 0.87), 0.87)
        self.assertIsNone(at("2012年5月22日", "同年5月22日正式啟用。", "zh", 2012))

    def test_dates(self):
        def days(text):
            return [(d.year, d.month, d.day) for d in find_dates(text)]
        self.assertEqual(days("ICDE Copenhagen, Denmark - May 17 -21, 2027"), [(2027, 5, 17)])
        self.assertEqual(days("Conference Dates 15\u201318 November 2027"), [(2027, 11, 15)])
        self.assertEqual(days("29 June \u2013 2 July 2027"), [(2027, 6, 29)])
        self.assertEqual(days("Paper submission: 4-Feb-2026 | deadline: '2026-08-04 23:59:59'"),
                         [(2026, 2, 4), (2026, 8, 4)])
        self.assertEqual(days("2026\u5e7412\u670810\u65e5; Dec 10; May 2027"), [(2026, 12, 10), (None, 12, 10)])


class HtmlTests(unittest.TestCase):
    def test_infobox_and_refs(self):
        html = ('<table class="infobox"><tr><th>Elevation</th><td>8,848.86 m<sup class="reference">[1]</sup>'
                '</td></tr></table><p>It is high.<span class="mw-editsection">edit</span></p>')
        self.assertEqual(html_to_text(html), "Elevation: 8,848.86 m\nIt is high.")

    def test_parallel_lines_in_a_row(self):
        # German infobox of a French commune: label and value cells of two lines each pair line by line.
        html = ('<table class="infobox"><tr><td>Höhe</td><td>162–312 m</td></tr>'
                '<tr><td>Fläche<br />– Aire urbaine</td><td>47,87 km²<br />6.019 km<sup>2</sup></td></tr>'
                '<tr><td>Koordinaten</td><td>45° 46′ N<br />4° 50′ O</td></tr></table>')
        self.assertEqual(html_to_text(html), "Höhe | 162–312 m\nFläche | 47,87 km²\n– Aire urbaine | 6.019 km2\n"
                                             "Koordinaten | 45° 46′ N\n4° 50′ O")
        # A split that would cut a tag in two leaves the row as it was.
        cut = '<table><tr><td>A<br>B</td><td><span>1<br>2</span></td></tr></table>'
        self.assertEqual(html_to_text(cut), "A\nB | 1\n2")

    def test_struck_through(self):
        html = ('<p>Paper submission: <s>20 November 2026</s> 4 December 2026</p>'
                '<p><span style="text-decoration: line-through">Jan 1</span> Jan 8<del></del></p>')
        self.assertEqual(html_to_text(html), "Paper submission: [struck through: 20 November 2026] 4 December 2026\n"
                                             "[struck through: Jan 1] Jan 8")


class CalendarFetchTests(unittest.TestCase):
    PAGES = {
        "https://conf.test/": '<p>Conf 2027, June 2-5, 2027.</p><a href="/dates.html">Important Dates</a>',
        "https://conf.test/dates.html": '<p>Paper: May 1, 2026</p><p>Notification: July 1, 2026</p>',
        "https://conf.test/cfp.html": '<p>Abstract: April 24, 2026</p><p>Paper: 1-May-2026</p>',
    }

    def setUp(self):
        from concordia import sources_calendar as sc
        self.sc, self.saved = sc, (sc.get_html, sc.time.sleep)
        sc.get_html = lambda url, timeout=30: (self.PAGES[url], url)
        sc.time.sleep = lambda s: None

    def tearDown(self):
        self.sc.get_html, self.sc.time.sleep = self.saved

    def test_pages_joined_and_links_followed(self):
        text, used = self.sc.fetch_official(["https://conf.test/cfp.html", "https://conf.test/"])
        self.assertEqual(used, ["https://conf.test/cfp.html", "https://conf.test/dates.html"])
        self.assertIn("Page: https://conf.test/dates.html\nPaper: May 1, 2026", text)

    def test_wikicfp_names(self):
        f = self.sc.wikicfp_names_edition
        self.assertTrue(f("SIGMOD 2027", "SIGMOD", 2027) and f("EDBT/ICDT 2027", "ICDT", 2027))
        self.assertFalse(f("SIGMOD 2026", "SIGMOD", 2027) or f("ICDM 2027", "ICDE", 2027))

    def test_wikicfp_other_conference(self):
        g = self.sc.wikicfp_names_conference
        self.assertFalse(g("ICDT 2027: The Twenty-Second International Conference on Digital Telecommunications\nHome",
                           "International Conference on Database Theory", "ICDT"))
        for title, full, acr in (
                ("DASFAA 2027: Database Systems for Advanced Applications", "Database Systems for Advanced Applications", "DASFAA"),
                ("WSDM 2027: 20th ACM International Conference on Web Search and Data Mining",
                 "ACM International Conference on Web Search and Data Mining", "WSDM"),
                ("PAKDD 2027: 31st Pacific-Asia Conference on Knowledge Discovery and Data Mining",
                 "Pacific-Asia Conference on Knowledge Discovery and Data Mining", "PAKDD"),
                ("ICDM 2027: International Conference on Data Mining", "IEEE International Conference on Data Mining", "ICDM")):
            self.assertTrue(g(title + "\nHome", full, acr), title)
        # The fetcher skips the other conference and reports it.
        self.PAGES = dict(self.PAGES, **{
            "http://www.wikicfp.com/cfp/servlet/tool.search?q=ICDT&year=a":
                '<a href="/cfp/servlet/event.showcfp?eventid=1">ICDT 2027</a>',
            "http://www.wikicfp.com/cfp/servlet/tool.search?q=ICDT%202027&year=a":
                '<a href="/cfp/servlet/event.showcfp?eventid=1">ICDT 2027</a>',
            "http://www.wikicfp.com/cfp/servlet/event.showcfp?eventid=1":
                '<h1>ICDT 2027: The Twenty-Second International Conference on Digital Telecommunications</h1>'
                '<p>Submission Deadline: Dec 28, 2026</p>'})
        text, url, label, seen, rejected = self.sc.fetch_wikicfp("ICDT", 2027, "International Conference on Database Theory")
        self.assertIsNone(text)
        self.assertEqual([r["label"] for r in rejected], ["ICDT 2027"])


class MissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        rows = []
        for (ent, lang), text in DOCS.items():
            rows.append({"doc_id": "%s:%s" % (ent, lang), "entity": ent, "lang": lang, "title": ent + "-" + lang,
                         "revid": 1, "url": "about:blank", "text": text, "sha256": "x"})
        write_jsonl(self.tmp / "data" / "sources.jsonl", rows)
        write_jsonl(self.tmp / "data" / "reference.jsonl", [
            {"entity": "testberg", "attribute": "elevation", "value": 8848.86, "step": 0.01, "rank": "preferred"},
            {"entity": "testcity", "attribute": "area", "value": 105.4, "step": 0.1, "rank": "normal"}])
        self.schema = Schema(SCHEMA)

    def test_pipeline(self):
        llm = LLM(StubBackend(stub_respond), self.tmp / "cache.jsonl", mode="record")
        mem, views, summary = run_mission(self.schema, llm, self.tmp / "data", self.tmp / "run",
                                          ("read", "gate", "reconcile", "write"), workers=2)
        rej = {r["reason"] for r in mem.rows("SELECT reason FROM claim WHERE status='rejected'")}
        self.assertEqual(rej, {"misread_figure", "quote_not_in_source"})
        groups = {g["group_key"]: g for g in mem.rows("SELECT * FROM grp")}
        self.assertEqual(groups["testberg|elevation"]["status"], "conflict")
        self.assertEqual(groups["testberg|elevation"]["n_clusters"], 2)
        self.assertEqual(groups["testcity|population|2023"]["status"], "conflict")
        self.assertEqual(groups["testcity|area"]["status"], "single")
        dc = mem.rows("SELECT * FROM conflict_edge WHERE kind LIKE 'dc:%'")
        self.assertEqual(len(dc), 1)
        conc = views["concordia"]["testberg"]
        self.assertEqual(sorted(i["flag"] for i in conc), ["alternative", "preferred"])
        lww = views["lww"]["testberg"]
        self.assertEqual(len([i for i in lww if i["attribute"] == "elevation"]), 1)
        self.assertGreater(len(mem.rows("SELECT * FROM lineage")), 0)
        from concordia.util import read_json
        metrics = read_json(self.tmp / "run" / "metrics.json")
        self.assertEqual(metrics["accuracy"]["pairs"], 2)
        self.assertEqual(metrics["accuracy"]["policies"]["concordia"].get("correct"), 2)
        self.assertEqual(metrics["gate"]["rejected"], {"misread_figure": 1, "quote_not_in_source": 1})
        from concordia.export import export_run
        exported = export_run(self.tmp / "run")
        self.assertEqual(len(exported["claims"]), 9)
        self.assertIn("concordia", exported["views"])
        # replay reproduces the run without calling the backend
        calls_before = llm.stats["fetched"]
        llm2 = LLM(StubBackend(lambda r: (_ for _ in ()).throw(AssertionError("network"))),
                   self.tmp / "cache.jsonl", mode="replay")
        mem2, _, _ = run_mission(self.schema, llm2, self.tmp / "data", self.tmp / "run2",
                                 ("read", "gate", "reconcile", "write"), workers=1)
        self.assertEqual(llm2.stats["fetched"], 0)
        self.assertGreater(calls_before, 0)
        a = mem.rows("SELECT claim_id, status, reason, value FROM claim ORDER BY claim_id")
        b = mem2.rows("SELECT claim_id, status, reason, value FROM claim ORDER BY claim_id")
        self.assertEqual(a, b)

    def test_replay_missing(self):
        llm = LLM(StubBackend(stub_respond), self.tmp / "empty.jsonl", mode="replay")
        with self.assertRaises(MissingCall):
            llm.call("reader", [{"role": "user", "content": "x"}], "claims", {})

    def test_identical_calls_at_once_are_fetched_once(self):
        # Two writers whose memory views are identical send the same request at the same moment. The
        # second must wait for the first answer, or the cache holds two answers to one request and a
        # replay cannot give both writers what they got when recorded.
        import itertools
        import threading
        import time
        counter = itertools.count()

        def slow(request):
            time.sleep(0.2)
            return json.dumps({"answer": next(counter)})
        llm = LLM(StubBackend(slow), self.tmp / "race.jsonl", mode="record")
        out = []
        threads = [threading.Thread(target=lambda: out.append(
            llm.call("writer", [{"role": "user", "content": "same"}], "sheet", {})[0])) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(out, [{"answer": 0}] * 3)
        self.assertEqual(llm.stats["fetched"], 1)
        self.assertEqual(len((self.tmp / "race.jsonl").read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()


class MissionKindsTests(unittest.TestCase):
    """Dates with rounds (calendar) and ratio/duration figures (science) through the gate."""

    def _mem(self, path):
        from concordia.memory import SharedMemory
        schema = Schema.load(Path(__file__).resolve().parents[1] / path)
        return schema, SharedMemory(schema)

    def test_calendar_dates_rounds_and_denials(self):
        schema, mem = self._mem("missions/calendar/mission.json")
        text = ("Round 1: abstract December 3, 2026; paper December 10, 2026; notification Feb 8, 2027.\n"
                "Round 2 paper 2027-03-01 23:59:59. Notification Dec 1, 2026.")
        mem.add_source({"doc_id": "pods27:official", "entity": "pods27", "lang": "official", "title": "t", "text": text})
        mem.add_source({"doc_id": "pods27:wikicfp", "entity": "pods27", "lang": "wikicfp", "title": "t",
                        "text": "Submission Deadline Dec 11, 2026 ... Submission Deadline Dec 3, 2026"})

        def claim(cid, doc, attr, vt, v, ev, rnd):
            return mem.submit({"claim_id": cid, "entity": "pods27", "attribute": attr, "lang": doc.split(":")[1],
                               "doc_id": doc, "value_text": vt, "value_reported": v, "unit": "date",
                               "as_of": rnd, "evidence": ev})
        ok = claim("c1", "pods27:official", "paper_deadline", "December 10, 2026", 20261210,
                   "paper December 10, 2026", 1)
        self.assertEqual(ok["status"], "accepted")
        bad = claim("c2", "pods27:official", "abstract_deadline", "December 3, 2026", 20261103,
                    "abstract December 3, 2026", 1)
        self.assertEqual(bad["reason"], "misread_figure")
        near = claim("c3", "pods27:wikicfp", "paper_deadline", "Dec 11, 2026", 20261211,
                     "Submission Deadline Dec 11, 2026", 1)
        self.assertEqual(near["event"], "commit")          # one day apart: a time-zone shift, not a conflict
        far = claim("c4", "pods27:wikicfp", "paper_deadline", "Dec 3, 2026", 20261203,
                    "Submission Deadline Dec 3, 2026", 1)
        self.assertEqual(far["event"], "conflict")
        r2 = claim("c5", "pods27:official", "paper_deadline", "2027-03-01", 20270301,
                   "Round 2 paper 2027-03-01 23:59:59.", 2)
        self.assertEqual(r2["event"], "commit")            # another round is another version
        claim("c6", "pods27:official", "notification", "Dec 1, 2026", 20261201, "Notification Dec 1, 2026.", 1)
        dcs = mem.rows("SELECT * FROM conflict_edge WHERE kind LIKE 'dc:%'")
        self.assertEqual({(d["claim_new"], d["claim_old"]) for d in dcs}, {("c6", "c1"), ("c6", "c3"), ("c6", "c4")})

    def test_science_ratio_and_duration(self):
        schema, mem = self._mem("missions/science/mission.json")
        mem.add_source({"doc_id": "sprint:meta", "entity": "sprint", "lang": "meta", "title": "t",
                        "text": "Over a median of 39 months (hazard ratio, 0.75; 95% CI 0.64-0.89) among 9361 adults."})
        a = mem.submit({"claim_id": "c1", "entity": "sprint", "attribute": "followup", "lang": "meta",
                        "doc_id": "sprint:meta", "value_text": "39", "value_reported": 39, "unit": "months",
                        "evidence": "Over a median of 39 months"})
        self.assertAlmostEqual(a["value"], 3.25)
        b = mem.submit({"claim_id": "c2", "entity": "sprint", "attribute": "primary_hr", "lang": "meta",
                        "doc_id": "sprint:meta", "value_text": "0.75", "value_reported": 0.75, "unit": "ratio",
                        "evidence": "hazard ratio, 0.75; 95% CI 0.64-0.89"})
        self.assertEqual((b["status"], b["step"]), ("accepted", 0.01))
        c = mem.submit({"claim_id": "c3", "entity": "sprint", "attribute": "enrollment", "lang": "meta",
                        "doc_id": "sprint:meta", "value_text": "9361", "value_reported": 9631, "unit": "count",
                        "evidence": "among 9361 adults"})
        self.assertEqual(c["reason"], "misread_figure")
