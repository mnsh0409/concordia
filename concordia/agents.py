"""The three agent roles: language readers, the reconciler and the writer.

Each role is one prompt plus a strict JSON schema, so every backend returns
machine-checkable output. Sentinels (0 for an unknown year, "" for no
qualifier) keep the schemas free of null unions, which some local runtimes
handle poorly.
"""
from __future__ import annotations

from .normalize import format_value
from .schema import UNIT_LABEL, ordinal_to_iso


def display_value(schema, attribute, value, step) -> str:
    if value is None:
        return "?"
    if schema.attributes[attribute].dim == "date":
        return ordinal_to_iso(value)
    return format_value(value, step)

READER_SYSTEM = """You are the {lang_name} reader in a team of agents that compiles fact sheets. \
You read one excerpt of the {lang_name} Wikipedia article about an entity and write the figures it \
states into the team's shared memory.

Rules:
- Use only the excerpt. Do not use your own knowledge.
- Extract figures only for these attributes:
{attr_lines}
- Write one claim per figure. If the excerpt gives several figures for one attribute (different \
years, definitions or sources), write each as its own claim.
- value_text: copy the figure exactly as written in the excerpt, with its digits, separators and \
any multiplier word or character (for example 8.848,86 or 1,400万 or 2,1 millions). Do not include the unit.
- value: the same figure as a plain number after applying any multiplier, in the unit you report. \
Do not convert units.
- unit: the unit the excerpt uses for this figure, from the allowed list.
- as_of: the year the figure refers to if the excerpt says so (for example a census or survey \
year), otherwise 0.
- qualifier: a short English note if the excerpt qualifies the figure (for example \
'architectural height', 'city proper', 'metropolitan area', 'including the Kagera'), otherwise "".
- evidence: copy one sentence or table row from the excerpt, verbatim, that contains value_text \
(at most 300 characters).
- If the excerpt states no figure for an attribute, write nothing for it."""

READER_USER = """Entity: {title} ({lang_name} article: {local_title})
Excerpt from {lang_name} Wikipedia, revision {revid}:
<<<
{text}
>>>"""


GENERIC_READER_SYSTEM = """{intro}

Rules:
- Use only the {source_kind}. Do not use your own knowledge.
- Extract figures only for these attributes:
{attr_lines}
- Write one claim per figure. If the {source_kind} gives several figures for one attribute \
({several}), write each as its own claim.
- value_text: copy the figure exactly as written in the {source_kind}{value_text_extra}. Do not include the unit.
- value: {value_rule}
- unit: the unit the {source_kind} uses for this figure, from the allowed list.
- as_of: {as_of_rule}
- qualifier: a short English note if the {source_kind} qualifies the figure (for example \
{qualifier_examples}), otherwise "".
- evidence: copy one sentence, line or table row from the {source_kind}, verbatim, that contains \
value_text (at most 300 characters).
- If the {source_kind} states no figure for an attribute, write nothing for it."""

GENERIC_READER_USER = """Entity: {title}{entity_note}
{lang_name} source: {local_title}
<<<
{text}
>>>"""


def reader_messages(schema, entity, doc, attr_lines, max_chars):
    lang_name = schema.language_names.get(doc["lang"], doc["lang"])
    if not schema.reader:  # the Wikipedia mission
        return [
            {"role": "system", "content": READER_SYSTEM.format(lang_name=lang_name, attr_lines=attr_lines)},
            {"role": "user", "content": READER_USER.format(
                title=entity.title, lang_name=lang_name, local_title=doc["title"], revid=doc.get("revid"),
                text=doc["text"][:max_chars])}]
    r = dict(schema.reader)
    system = GENERIC_READER_SYSTEM.format(
        intro=r["intro"].format(channel_name=lang_name), source_kind=r["source_kind"], attr_lines=attr_lines,
        several=r["several"], value_text_extra=r.get("value_text_extra", ""), value_rule=r["value_rule"],
        as_of_rule=r["as_of_rule"], qualifier_examples=r["qualifier_examples"])
    note = r.get("entity_note", "").format(**entity.extra) if r.get("entity_note") else ""
    user = GENERIC_READER_USER.format(title=entity.title, entity_note=note, lang_name=lang_name,
                                      local_title=doc["title"], text=doc["text"][:max_chars])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def reader_schema(attributes, units):
    claim = {"type": "object", "additionalProperties": False,
             "required": ["attribute", "value_text", "value", "unit", "as_of", "qualifier", "evidence"],
             "properties": {"attribute": {"type": "string", "enum": list(attributes)},
                            "value_text": {"type": "string"},
                            "value": {"type": "number"},
                            "unit": {"type": "string", "enum": list(units)},
                            "as_of": {"type": "integer"},
                            "qualifier": {"type": "string"},
                            "evidence": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["claims"],
            "properties": {"claims": {"type": "array", "items": claim}}}


def run_reader(llm, schema, entity, doc, max_chars=None):
    if max_chars is None:  # a mission may raise it for long pages; 10,000 keeps the Wikipedia prompts unchanged
        max_chars = int(schema.reader.get("max_chars", 10000)) if schema.reader else 10000
    attrs = schema.attributes_of(entity.id)
    units = sorted({u for a in attrs for u in schema.allowed_units(a)})
    attr_lines = "\n".join("  - %s: %s (allowed units: %s)" % (
        a, schema.attributes[a].describe, ", ".join(schema.allowed_units(a))) for a in attrs)
    messages = reader_messages(schema, entity, doc, attr_lines, max_chars)
    out, key = llm.call("reader", messages, "claims", reader_schema(attrs, units), max_tokens=2500)
    claims = out.get("claims") if isinstance(out, dict) else None
    if not isinstance(claims, list):
        return [], key, "unparsed output"
    clean = []
    for c in claims:
        if not isinstance(c, dict):
            continue
        clean.append({"attribute": c.get("attribute"), "value_text": str(c.get("value_text", "")),
                      "value_reported": _num(c.get("value")), "unit": c.get("unit"),
                      "as_of": c.get("as_of") if isinstance(c.get("as_of"), int) and c.get("as_of") > 0 else None,
                      "qualifier": (c.get("qualifier") or "").strip() or None,
                      "evidence": str(c.get("evidence", ""))})
    return clean, key, None


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


RECONCILER_SYSTEM = """You reconcile a team's shared memory. {agents_phrase} wrote figures for the same attribute of the same entity, and the figures \
cannot all be roundings of one value. Using only the quotes, decide why they differ and what the \
memory should keep.

conflict_type:
- "survey_or_date": the figures come from different measurements, surveys or dates.
- "definition": the figures measure different things (for example {definition_examples}).
- "extraction_error": a quote does not support the figure attributed to it (wrong unit, misread \
number, a figure about something else).
- "source_disagreement": the sources state different figures for the same thing without saying why.

For every cluster set keep=false only if its quotes do not support it. Give each kept cluster a \
qualifier of at most six English words that tells a reader how it differs from the others (for \
example '2020 survey', 'tip height', 'metropolitan area'), or "" for the plain main figure. Set \
preferred_index to the cluster a careful editor would state as the main figure, or -1 if the \
quotes give no basis to choose. Write a one- or two-sentence rationale in English."""


def reconciler_schema(n_clusters: int):
    return {"type": "object", "additionalProperties": False,
            "required": ["conflict_type", "clusters", "preferred_index", "rationale"],
            "properties": {
                "conflict_type": {"type": "string", "enum": ["survey_or_date", "definition",
                                                             "extraction_error", "source_disagreement"]},
                "clusters": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["index", "keep", "qualifier"],
                    "properties": {"index": {"type": "integer"}, "keep": {"type": "boolean"},
                                   "qualifier": {"type": "string"}}}},
                "preferred_index": {"type": "integer"},
                "rationale": {"type": "string"}}}


def run_reconciler(llm, schema, entity, attribute, clusters, lang_names):
    attr = schema.attributes[attribute]
    unit = UNIT_LABEL.get(attr.unit, attr.unit)
    lines = ["Entity: %s" % entity.title,
             "Attribute: %s (%s), canonical unit %s" % (attribute, attr.describe, unit or "none"), ""]
    for c in clusters:
        lines.append("Cluster %d: %s %s, supported by %s" % (
            c["idx"], display_value(schema, attribute, c["value"], c["step"]), unit, ", ".join(
                lang_names.get(l, l) for l in c["langs"].split(","))))
        for m in c["members"]:
            extra = []
            if m.get("as_of"):
                extra.append("%s %s" % (schema.as_of_label, m["as_of"]))  # 'year' for Wikipedia
            if m.get("qualifier"):
                extra.append("agent note: %s" % m["qualifier"])
            lines.append('  - %s reader wrote "%s" %s%s; quote: "%s"' % (
                lang_names.get(m["lang"], m["lang"]), m["value_text"], m["unit"],
                (" (" + "; ".join(extra) + ")") if extra else "", m["evidence"]))
        lines.append("")
    r = schema.reader
    system = RECONCILER_SYSTEM.format(
        agents_phrase=r.get("agents_phrase", "Agents that read different language \
editions of Wikipedia"),
        definition_examples=r.get("definition_examples", "architectural versus tip height, \
city proper versus metropolitan area, a river with or without a headwater"))
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": "\n".join(lines).strip()}]
    out, key = llm.call("reconciler", messages, "reconciliation", reconciler_schema(len(clusters)),
                        max_tokens=800)
    return out, key


WRITER_SYSTEM = """You write a short English fact sheet about one entity for a general reader, \
using only the team's shared memory. Write 2 to 5 sentences. State every figure exactly as it \
appears in the memory, with its unit, and cite the memory item right after it, like [m1]. A \
figure may appear only if it is in an item you cite. If items for the same attribute disagree, or \
an item is marked disputed or alternative, say so and cite each of them. Do not add any figure, \
date or fact that is not in the memory."""


def writer_schema():
    return {"type": "object", "additionalProperties": False, "required": ["sentences"],
            "properties": {"sentences": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["text", "cites"],
                "properties": {"text": {"type": "string"},
                               "cites": {"type": "array", "items": {"type": "string"}}}}}}}


def render_item(item, schema) -> str:
    unit = UNIT_LABEL.get(item["unit"], item["unit"]) if item.get("unit") else ""
    shown = item.get("shown") or display_value(schema, item["attribute"], item["value"], item.get("step") or 1.0)
    parts = ["[%s] %s = %s%s" % (item["item_id"], item["attribute"], shown, (" " + unit) if unit else "")]
    if item.get("as_of"):
        parts.append("%s: %s" % (schema.as_of_label, item["as_of"]))
    if item.get("qualifier"):
        parts.append("note: %s" % item["qualifier"])
    if item.get("flag"):
        parts.append("status: %s" % item["flag"])
    return "; ".join(parts)


def run_writer(llm, schema, entity, items):
    body = "\n".join(render_item(it, schema) for it in items) or "(no items)"
    messages = [{"role": "system", "content": WRITER_SYSTEM},
                {"role": "user", "content": "Entity: %s\nShared memory:\n%s" % (entity.title, body)}]
    out, key = llm.call("writer", messages, "fact_sheet", writer_schema(), max_tokens=900)
    sents = out.get("sentences") if isinstance(out, dict) else None
    if not isinstance(sents, list):
        return [], key
    clean = []
    for s in sents:
        if isinstance(s, dict):
            clean.append({"text": str(s.get("text", "")),
                          "cites": [str(c).strip("[] ") for c in (s.get("cites") or [])]})
    return clean, key
