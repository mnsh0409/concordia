"""Mission schema: channels, entities, attributes, domains and denial constraints."""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from pathlib import Path

from .util import read_json

# Units an agent may report, by dimension, with the factor to the canonical unit.
UNIT_FACTORS = {
    "length_m": {"m": 1.0, "ft": 0.3048, "km": 1000.0},
    "length_km": {"km": 1.0, "mi": 1.609344, "m": 0.001},
    "area_km2": {"km2": 1.0, "mi2": 2.589988110336, "ha": 0.01, "m2": 1e-6},
    "flow": {"m3/s": 1.0, "ft3/s": 0.028316846592},
    "count": {"count": 1.0},
    "year": {"year": 1.0},
    "years": {"years": 1.0, "months": 1.0 / 12.0, "weeks": 7.0 / 365.25, "days": 1.0 / 365.25},
    "ratio": {"ratio": 1.0},
    "date": {"date": 1.0},
}
ALL_UNITS = sorted({u for table in UNIT_FACTORS.values() for u in table})
UNIT_LABEL = {"m": "m", "km": "km", "km2": "km²", "m3/s": "m³/s", "count": "", "year": "",
              "ft": "ft", "mi": "mi", "mi2": "sq mi", "ha": "ha", "m2": "m²", "ft3/s": "ft³/s",
              "years": "years", "months": "months", "weeks": "weeks", "days": "days", "ratio": "", "date": ""}
EXACT_DIMS = {"year", "ratio", "date"}
EPOCH = datetime.date(1970, 1, 1)


def date_to_ordinal(d: datetime.date) -> int:
    return (d - EPOCH).days


def ordinal_to_iso(n: float) -> str:
    return (EPOCH + datetime.timedelta(days=int(round(n)))).isoformat()


@dataclass
class Attribute:
    name: str
    unit: str
    dim: str
    time_varying: bool
    describe: str
    wikidata: str = ""
    eval_rel_tol: float = None
    eval_tol_days: float = None  # dates only: a deadline may be one day off (a time-zone shift)

    def __post_init__(self):
        if self.eval_rel_tol is None:
            self.eval_rel_tol = 0.0 if self.dim in EXACT_DIMS else 0.01
        if self.eval_tol_days is None:
            self.eval_tol_days = 1.0 if self.dim == "date" else 0.0


@dataclass
class Denial:
    id: str
    lhs: list
    op: str
    rhs: list
    text: str


@dataclass
class EntityType:
    name: str
    domain: dict
    denial: list = field(default_factory=list)

    @property
    def attributes(self):
        return list(self.domain)


@dataclass
class Entity:
    id: str
    title: str
    type: str
    extra: dict = field(default_factory=dict)


class Schema:
    def __init__(self, raw: dict):
        self.raw = raw
        self.name = raw.get("name", "mission")
        self.languages = list(raw["languages"])          # the agents' channels (languages or source kinds)
        self.language_names = dict(raw.get("language_names", {}))
        self.channel_kind = raw.get("channel_kind", "language")
        self.reader = dict(raw.get("reader", {}))         # prompt settings for non-Wikipedia missions
        self.as_of_label = raw.get("as_of_label", "year")
        # Version given to a time-varying figure whose version the agent did not state; None keeps
        # it apart ('?'). The calendar sets 1: a deadline with no round belongs to the first round.
        self.default_version = raw.get("default_version")
        self.redistribute_text = bool(raw.get("redistribute_text", True))
        self.attributes = {k: Attribute(name=k, **v) for k, v in raw["attributes"].items()}
        self.types = {}
        for tname, t in raw["types"].items():
            den = [Denial(**d) for d in t.get("denial", [])]
            dom = {}
            for a, r in t["domain"].items():
                if self.attributes[a].dim == "date":
                    r = [date_to_ordinal(datetime.date.fromisoformat(x)) for x in r]
                dom[a] = tuple(r)
            self.types[tname] = EntityType(name=tname, domain=dom, denial=den)
        self.entities = []
        for e in raw["entities"]:
            base = {k: e[k] for k in ("id", "title", "type")}
            self.entities.append(Entity(extra={k: v for k, v in e.items() if k not in base}, **base))
        self.entity_by_id = {e.id: e for e in self.entities}
        for e in self.entities:
            if e.type not in self.types:
                raise ValueError("unknown type %s for %s" % (e.type, e.id))
            for a in self.types[e.type].attributes:
                if a not in self.attributes:
                    raise ValueError("unknown attribute %s" % a)

    @classmethod
    def load(cls, path) -> "Schema":
        return cls(read_json(Path(path)))

    def attributes_of(self, entity_id: str) -> list:
        return self.types[self.entity_by_id[entity_id].type].attributes

    def domain(self, entity_id: str, attribute: str):
        return self.types[self.entity_by_id[entity_id].type].domain.get(attribute)

    def denials_of(self, entity_id: str) -> list:
        return self.types[self.entity_by_id[entity_id].type].denial

    def unit_factor(self, attribute: str, unit: str):
        """Factor to convert `unit` into the attribute's canonical unit, or None."""
        table = UNIT_FACTORS[self.attributes[attribute].dim]
        return table.get(unit)

    def allowed_units(self, attribute: str) -> list:
        return sorted(UNIT_FACTORS[self.attributes[attribute].dim])
