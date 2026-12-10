# Concordia (DASFAA 2027 demo)

Concordia is a shared memory for teams of LLM agents in which every write passes a
consistency gate. Three missions run the same gate on different schemas: five reader agents
(English, Chinese, Japanese, German and French) read the Wikipedia articles on 48 places;
four agents read PubMed abstracts of later papers about ten clinical trials; three agents read the official call
pages and aggregators of twelve 2027 conferences. The gate checks each claim before it is
committed:

1. **Schema:** the attribute belongs to the entity's type and the unit to the attribute.
2. **Where-provenance:** the quote occurs in the cited source, up to whitespace, case, reference
   marks and layout separators, or with small omissions: one contiguous stretch of the source
   covers 85% of the quote, the quote's pieces occur nearby and in order, or it matches once
   parenthetical asides are dropped from both the quote and the source. The figure must occur
   in the quote.
3. **Parse check:** the figure as the source writes it (8.848,86 / 1,400万 / 0·87 / 15–18 November
   2027), parsed under the source's number or date format, equals the value the agent reported.
4. **Domain:** the value lies in the attribute's range.
5. **Key constraint with stated precision:** one value per (entity, attribute, version), where the
   version is a population's year or a deadline's submission round; two figures conflict only if
   they cannot be roundings of one value (dates: the same day, or one day apart for a deadline).
6. **Denial constraints** across attributes (prominence <= elevation; abstract <= paper deadline
   <= notification <= camera-ready in the same round).

The first four checks reject a write; figures that conflict under check 5 are all kept, and
violations of check 6 are flagged. A reconciler agent then labels each conflict (survey or date,
definition, extraction error, source disagreement), qualifies each cluster of compatible figures and names a preferred
figure where the quotes allow. The Concordia view drops a cluster only for an extraction error and
gives a source disagreement to the cluster backed by most agents (a tie is flagged as disputed),
whatever the reconciler preferred. Writer agents compose fact sheets
from four memory views (append-only, last writer wins, majority vote, Concordia), and
every sentence traces back through the memory to the agent, the quote and the source revision.

## Try it

The inspector runs in the browser, with nothing to install: https://mnsh0409.github.io/concordia.
It holds the six recorded runs (three missions, GPT-4o-mini and qwen2.5:7b-instruct). Pick a mission,
a model and an entity to see its rejected writes, its conflicts with their quotes, its denial
flags, the fact sheets of the four memory views and the lineage of every sentence. A captioned
screencast (5 minutes, no sound) walks through the three missions:
https://mnsh0409.github.io/concordia/concordia-screencast.mp4.

## Requirements

Python 3.8 or later, standard library only. Fetching needs internet access; the OpenAI
backend needs an API key; the Ollama backend needs Ollama 0.5 or later running locally.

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

Every LLM call is stored in `cache\<backend>_<model>.jsonl` inside the mission folder. A repeated
command only calls the model for requests it has not seen.

## Replaying offline

```powershell
python -m concordia run --backend openai --replay
python -m concordia run --backend ollama --replay
python -m concordia --mission science run --backend openai --replay
python -m concordia --mission calendar run --backend ollama --replay
```

A replay needs no key, no network and no running Ollama. It rebuilds the run's extractions,
reconciliations, fact sheets and `metrics.json` byte for byte, and `store.sqlite` with the same
contents (its bytes depend on the SQLite version), in `runs\<backend>_<model>\` of the mission's
folder. Useful SQL on `store.sqlite`: `SELECT * FROM
lineage` (sentence to claim to source), `SELECT * FROM grp WHERE status='conflict'`, `SELECT reason,
COUNT(*) FROM claim WHERE status='rejected' GROUP BY reason`. The commands are the same on Linux and
macOS (with `/` in paths); the `.bat` scripts are for Windows.

## Live demonstration

`refetch_calendar.bat` fetches the conference pages again and runs every stage on a copy of the
calendar mission in `live\`, so the recorded runs stay as they are, then builds an inspector for
the new run, `live\concordia_inspector_live.html`:

```powershell
.\refetch_calendar.bat ollama
.\refetch_calendar.bat openai <path to .env>
```

Calls whose input did not change are replayed from the copied cache, so only pages that changed
are read again; the script stops if no official call page could be fetched (no network). With
`openai`, a key in the environment variable `OPENAI_API_KEY` also works. To add a conference, add its entry to `live\missions\calendar\mission.json` (`id`,
`title`, `"type": "edition"`, `full_name`, `acronym`, `year` and the `official` call-page URLs, as in
the shipped entries) and run the script again; its sources are the official page and, if listed,
WikiCFP (the ccf-deadlines data ship with the mission), and it has no reference values.

## Layout

| Path | Contents |
|---|---|
| `entities.json` | the Wikipedia mission: languages, attributes, domains, denial constraints, 48 entities |
| `missions/science/`, `missions/calendar/` | the other two missions, each with `mission.json`, `data/`, `cache/` and `runs/` |
| `concordia/` | the system (gate in `memory.py`, number and date formats in `normalize.py`, agents in `agents.py`, memory views in `policies.py`) |
| `data/` | fetched Wikipedia sources (CC BY-SA 4.0, with URL and revision id) and Wikidata reference values (CC0) |
| `cache/` | recorded LLM calls |
| `runs/` | one folder per backend and model: extractions, reconciliations, fact sheets, `metrics.json`, `store.sqlite` |
| `inspector/` | the inspector (`index.html`); `python -m concordia export` writes its data, and `python tools/build_inspector.py` makes the single-file inspector `docs/index.html` |
| `docs/` | the single-file inspector, served by GitHub Pages |
| `tests/` | `python -m unittest discover -s tests` (synthetic fixtures only) |
| `record_*.bat` | the recording scripts (Windows) |
| `refetch_calendar.bat`, `live/` | the live demonstration and its working copy (ignored by Git) |
| `LICENSE` | MIT License, for the code |

## Data and licenses

The code is under the MIT License. The data keep the terms of their sources:

- Wikipedia text in `data/` and in the recorded calls in `cache/`: CC BY-SA 4.0. Every document
  carries its article URL and revision id. The Wikidata reference values are CC0.
- PubMed abstracts in `missions/science/data/` and in that mission's recorded calls: copyright
  of their publishers. They are included only so that the recorded runs replay offline; the
  inspector shows only the sentences that the agents quoted, each linked to its PubMed record.
- Conference call pages and WikiCFP pages in `missions/calendar/data/` and in that mission's
  recorded calls: copyright of their owners, included for the same reason. The ccf-deadlines
  entries come from that project's public repository, under its license.

Reference values (Wikidata, the trials' primary reports, the official call pages) are used only to
evaluate the memory, never shown to the agents.
