# Concordia (DASFAA 2027 demo)

Concordia is a shared memory for teams of LLM agents in which every write goes through a
consistency gate. Three missions run the same gate on different schemas: five reader agents
(English, Chinese, Japanese, German and French) read the Wikipedia articles on 48 places; four
agents read 37 abstracts (36 distinct PubMed records, one review serving two trials) of later papers
about ten clinical trials; three agents read the official call pages and aggregators of twelve 2027
conferences. The gate checks each claim before it is committed:

1. **Schema:** the attribute belongs to the entity's type and the unit to the attribute.
2. **Where-provenance:** the quote occurs in the cited source, up to whitespace, case, reference
   marks and layout separators, or with small omissions: one contiguous stretch of the source
   covers 85% of the quote, the quote's pieces occur nearby and in order, or it matches once
   parenthetical asides are dropped from both the quote and the source. The figure must occur
   in the quote; a date may be written in another format or sit inside a quoted range
   ("February 16 - 18, 2027").
3. **Parse check:** the figure as the source writes it (8.848,86 / 1,400万 / 0·87 / 15–18 November
   2027), parsed under the source's number or date format, equals the value the agent reported.
4. **Domain:** the value lies in the attribute's range.
5. **Key constraint with stated precision:** one value per (entity, attribute, version), where the
   version is a population's year or a deadline's submission round; two figures conflict only if
   they cannot be roundings of one value (dates: the same day, or one day apart for a deadline).
6. **Denial constraints** across attributes, such as prominence <= elevation, or, in the calendar
   mission, abstract deadline <= paper deadline < notification <= camera-ready in the same round
   and camera-ready < conference start (`missions/calendar/mission.json` lists them all).

The first four checks reject a write; figures that conflict under check 5 are all kept, and
violations of check 6 are flagged. A reconciler agent then labels each conflict (survey or date,
definition, extraction error, source disagreement), qualifies each cluster of compatible figures
and names a preferred figure where the quotes allow.

Writer agents compose fact sheets from four memory views. Append-only (every write) and last
writer wins (one value per entity and attribute: the last write) ignore the gate's verdict and
serve as baselines. Majority vote keeps the accepted writes and, in a conflict, the cluster backed
by the most agents, showing a tie as disputed. Concordia keeps the accepted writes and follows the
reconciler: it drops a cluster only for an extraction error; in a survey, date or definition
conflict it shows the reconciler's preferred figure with the others as alternatives; in a source
disagreement it takes the cluster backed by the most agents, whatever the reconciler preferred,
and shows a tie as disputed. A conflict left without a preferred figure is shown as disputed.

Every sentence of a fact sheet cites the memory items it uses, and through them the agents'
claims, their quotes and the source documents. A figure in a sentence that none of its cited items
holds is marked red in the inspector and counted as `unsupported` in `metrics.json`.

## Try it

The inspector runs in the browser, with nothing to install: https://mnsh0409.github.io/concordia
(offline, open `docs/index.html`). It holds the six recorded runs (three missions, GPT-4o-mini and
qwen2.5:7b-instruct). Pick a mission, a model and an entity to see its rejected writes, its
conflicts with their quotes, its denial flags, the fact sheets of the four memory views and the
lineage of every sentence.

The example of the paper's Fig. 1: choose Multilingual Wikipedia, gpt-4o-mini-2024-07-18, Entity
and Denali. Under Shared memory, click Last writer wins, then `m2`: its fact-sheet sentence states
a prominence of 1,872.593664 m, which traces to claim `c0564`, whose quote gives 20,156 feet and
which the gate rejected as a misread figure. Click Concordia to see the two sourced prominences,
6,118 m and 6,140 m, shown as disputed.

A captioned screencast (5 minutes, no sound) walks through the three missions:
https://mnsh0409.github.io/concordia/concordia-screencast.mp4.

## Requirements

Python 3.8 or later, standard library only. Fetching needs internet access; the OpenAI
backend needs an API key; the Ollama backend needs Ollama 0.5 or later running locally.

## Replaying offline

A replay needs no key, no network and no running Ollama. To start:

```powershell
git clone https://github.com/mnsh0409/concordia.git
cd concordia
python -m unittest discover -s tests
```

Then, one command per recorded run:

```powershell
python -m concordia run --backend openai --replay
python -m concordia run --backend ollama --replay
python -m concordia --mission science run --backend openai --replay
python -m concordia --mission science run --backend ollama --replay
python -m concordia --mission calendar run --backend openai --replay
python -m concordia --mission calendar run --backend ollama --replay
```

Each replay rebuilds its run's folder, `runs/<backend>_<model>/` of the mission's folder, from the
recorded calls in `cache/`: the extractions, reconciliations and fact sheets (`*.jsonl`) and
`metrics.json` byte for byte, and `store.sqlite` with the same contents (its bytes depend on the
SQLite version). To compare with the release, run `git status` afterwards: it lists at most each
run's `run.json`, the log of the replay itself, and `store.sqlite`. The first command ends with
`llm calls replayed 523, fetched 0, failed 0`, and its `metrics.json` counts 735 claims, 676 of
them accepted.

Each `store.sqlite` opens in any SQLite client, for example
`sqlite3 runs/openai_gpt-4o-mini-2024-07-18/store.sqlite` (or `python -m sqlite3` with Python 3.12 or
later). Useful SQL: `SELECT * FROM lineage` (sentence to claim to source),
`SELECT * FROM grp WHERE status='conflict'`, `SELECT reason, COUNT(*) FROM claim WHERE
status='rejected' GROUP BY reason`. The commands are the same on Linux and macOS (with `/` in
paths); the `.bat` scripts are for Windows.

## Where the paper's numbers come from

The runs are in `runs/` (Wikipedia), `missions/science/runs/` (clinical trials) and
`missions/calendar/runs/` (conferences), one folder per model. Table 1 comes from each run's
`metrics.json`, with percentages rounded to whole numbers:

| Table 1 | `metrics.json` |
|---|---|
| Claims (rejected) | `gate.claims`; rejected = `gate.claims` - `gate.accepted`, by reason in `gate.rejected` |
| Groups (in conflict) | the sum of `gate.groups`; `gate.groups.conflict`, labeled in `gate.conflict_types` |
| Pairs (reachable) | `accuracy.pairs`; reachable = `accuracy.policies.any_accepted.correct` / pairs |
| Correct, LWW/vote/Conc. | `accuracy.policies.lww`, `.vote`, `.concordia`: `correct` / pairs |
| Wrong alone, LWW/vote/Conc. | the same policies: `wrong` / pairs |

Last writer wins is scored per pair, averaged over which agent writes last, so its counts can be
fractional (12.833 of 30 correct on the trials with GPT-4o-mini). Concordia's wrong preferred
figures shown beside others are `accuracy.policies.concordia.wrong_contested`, and every pair's
outcome is in `accuracy.per_pair`. Fact-sheet figures that no cited item holds are
`deliverables.<view>.unsupported` of `deliverables.<view>.numbers`.

The examples in the paper, in the Wikipedia run with GPT-4o-mini unless noted:

| Example | Where |
|---|---|
| Denali's 20,156 ft reported as 6,143.68 ft (Fig. 1) | claim `c0564`; last writer wins' sentence `idx` 1 for `denali` in table `sentence` |
| Shanghai's 70.5 million, above the domain's 50 million | claim `c0087` |
| The four rejected writes that reworded the sentence they quoted | claims `c0150`, `c0374`, `c0681`, `c0693`; the other 54 rejected writes besides `c0087` are agent errors |
| Lyon's area as three definitions | claims `c0121` to `c0123`, group `lyon\|area` |
| The 33 denial-constraint flags, among them Kilimanjaro's Shira and Mawenzi cones (3,962 m and 5,149 m) written as its elevation, below its prominence | table `conflict_edge`, kinds starting with `dc:`; claims `c0264` and `c0265` against `c0292` |
| SIGMOD's initial and final decision dates | groups `sigmod27\|notification\|1` to `\|4` of the calendar run with GPT-4o-mini |

## Missions

| Mission | Folder | Agents (channels) | Entities | Reference (never shown to agents) |
|---|---|---|---|---|
| Multilingual Wikipedia | `.` (`entities.json`) | en, zh, ja, de, fr Wikipedia readers | 48 places (mountains, rivers, lakes, cities, buildings) | Wikidata |
| Scientific synthesis | `missions/science` | readers of a secondary analysis, a follow-up report, a meta-analysis and a review (PubMed abstracts) | 10 landmark trials | primary report and ClinicalTrials.gov |
| DB conference calendar | `missions/calendar` | readers of the official call page, ccf-deadlines and WikiCFP | 12 conference editions of 2027 | official call pages, checked by hand |

Select a mission with `--mission wikipedia|science|calendar` before the command (default: wikipedia).

## Recording (on a PC with internet, an OpenAI key and Ollama)

Put the key in a file `.env` holding the line `OPENAI_API_KEY=...`, either in this folder (Git
ignores it) or elsewhere, and pass its path to a script. Everything for the reader stage is in one
script. Open PowerShell or cmd in this folder:

```powershell
.\record_read.bat <path to .env>
```

It runs `doctor`, fetches the Wikipedia and calendar sources (once), then the reader stage of all three
missions with GPT (gpt-4o-mini-2024-07-18, temperature 0) and with Ollama. The same steps by hand:

```powershell
python -m concordia doctor --dotenv <.env>
python -m concordia fetch
python -m concordia --mission calendar fetch
python -m concordia --mission science run --backend openai --stages read --dotenv <.env>
python -m concordia --mission science run --backend ollama --stages read
```

Later stages, also in one script (it first fetches the calendar again and re-runs its readers):

```powershell
.\record_stage_b.bat <path to .env>
```

The same steps by hand, for each mission `<m>`:

```powershell
python -m concordia --mission <m> run --backend openai --stages gate,reconcile,write --dotenv <.env>
python -m concordia --mission <m> run --backend ollama --stages gate,reconcile,write
```

Every LLM call is stored in `cache/<backend>_<model>.jsonl` inside the mission folder. A repeated
command only calls the model for requests it has not seen.

### Recording history (for maintainers)

`record_stage_c.bat` runs the gate, the reconciler and the writers of every mission again (after a
change to the Concordia memory view). `record_stage_d.bat` applies two source fixes and re-runs the
Wikipedia and calendar missions: the German Lyon and Paris articles are extracted again from their
recorded revisions with an extractor that reads an infobox row of two-line cells line by line, and
the fetcher rejects a WikiCFP page whose full name is another conference's (WikiCFP's only
"ICDT 2027" is the Conference on Digital Telecommunications). In that recording of the calendar
mission with GPT, two writers whose memory views were identical sent the same request at the same
moment and got two different answers. The cache now keeps one answer per request, the client makes an
identical request wait for the one in flight, and the outputs of that run shipped here are the replay
of its cache. To extract any document again from its recorded revision:

```powershell
python -m concordia refetch lyon:de paris:de
```

## Live demonstration

`refetch_calendar.bat` fetches the conference pages again and runs every stage on a copy of the
calendar mission in `live/`, so the recorded runs stay as they are, then builds an inspector for
the new run, `live/concordia_inspector_live.html`:

```powershell
.\refetch_calendar.bat ollama
.\refetch_calendar.bat openai <path to .env>
```

Calls whose input did not change are replayed from the copied cache, so only pages that changed
are read again; the script stops if no official call page could be fetched (no network). With
`openai`, a key in the environment variable `OPENAI_API_KEY` also works. To add a conference, add its entry to `live/missions/calendar/mission.json` (`id`,
`title`, `"type": "edition"`, `full_name`, `acronym`, `year` and the `official` call-page URLs, as in
the shipped entries) and run the script again; its sources are the official page and, if listed,
WikiCFP (the ccf-deadlines data ship with the mission), and it has no reference values.

## Layout

| Path | Contents |
|---|---|
| `entities.json` | the Wikipedia mission: languages, attributes, domains, denial constraints, 48 entities |
| `missions/science/`, `missions/calendar/` | the other two missions, each with `mission.json`, `data/`, `cache/` and `runs/` |
| `missions/science/data/` | `sources.jsonl` (the abstracts the agents read) and `reference.jsonl` (reference values), which a replay uses, and `selection_log.txt`, the choices `tools/finalize_science.py` made among the candidates that `tools/collect_science.py` fetches from PubMed (the candidates themselves are not published) |
| `concordia/` | the system (gate in `memory.py`, number and date formats in `normalize.py`, agents in `agents.py`, memory views in `policies.py`) |
| `data/` | fetched Wikipedia sources (CC BY-SA 4.0, with URL and revision id), Wikidata reference values (CC0), and `entities.json`, each entity's Wikidata id and article titles as fetched (not the mission file of the same name at the top level) |
| `cache/` | recorded LLM calls |
| `runs/` | one folder per backend and model: extractions, reconciliations, fact sheets, `metrics.json`, `store.sqlite`, and `run.json` (the log of the run) |
| `inspector/` | the inspector (`index.html`); `python -m concordia export` writes its data, `inspector/data/bundle.json` |
| `docs/` | generated: `python tools/build_inspector.py` embeds the bundle in the inspector as `docs/index.html`, served by GitHub Pages, beside the screencast |
| `tests/` | `python -m unittest discover -s tests` (synthetic fixtures only) |
| `record_*.bat` | the recording scripts (Windows) |
| `refetch_calendar.bat`, `live/` | the live demonstration and its working copy (ignored by Git) |
| `LICENSE` | MIT License, for the code |

## Data and licenses

The code is under the MIT License. The data keep the terms of their sources:

- Wikipedia text in `data/`, in the recorded calls in `cache/` and in the inspector: CC BY-SA
  4.0. Every document is pinned by its article URL and revision id. The Wikidata reference values
  are CC0.
- PubMed abstracts in `missions/science/data/sources.jsonl` and in that mission's recorded calls:
  copyright of their publishers. They are included only so that the recorded runs can be inspected
  and replayed offline, and each carries its PMID. The other abstracts used in preparing the
  mission are not published: `tools/collect_science.py` fetches the search candidates again, and
  `tools/finalize_science.py` lists the primary reports' PMIDs with the reference values read from
  them. The inspector shows only the sentences that the agents quoted, each linked to its PubMed
  record.
- Conference call pages and WikiCFP pages in `missions/calendar/data/` and in that mission's
  recorded calls: text snapshots fetched on 6 December 2026, each with its URL, copyright of their
  owners, included for the same reason.
- ccf-deadlines entries in `missions/calendar/data/`: MIT License, copyright 2021 CCFDDL (see
  `missions/calendar/data/ccf-deadlines-LICENSE.txt`), as of commit `800beca` of
  https://github.com/ccfddl/ccf-deadlines, the version current when they were fetched.

If you hold rights in any of these texts and want it removed, please open an issue.

Reference values (Wikidata, the trials' primary reports, the official call pages) are used only to
evaluate the memory, never shown to the agents.
