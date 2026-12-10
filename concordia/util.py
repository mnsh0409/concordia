"""Small helpers shared by every Concordia module (standard library only)."""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path


def canonical(obj) -> str:
    """Deterministic JSON text used for hashing requests and records."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path):
    with Path(path).open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, obj, indent=1) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
        f.write("\n")


def read_jsonl(path) -> list:
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def append_jsonl(path, obj) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def write_jsonl(path, rows) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


_REF_MARK = re.compile(r"\[(?:\d+|[a-zA-Z]|注\s*\d+|note\s*\d+|Anm\.\s*\d+|n\s*\d+)\]")
_LAYOUT = re.compile(r"[:|·•]")
_ASIDE = re.compile(r"\([^()]*\)")


def match_key(text: str) -> str:
    """Normal form used to test whether a quote occurs in a source text.

    NFKC, lower case, reference markers such as [1] removed, the separators
    ':', '|', '·' and '•' removed, and every whitespace character dropped, so
    that line breaks, infobox layout and the spaces that separate CJK text from
    numbers do not decide whether a quote matches.
    """
    t = nfkc(text).lower()
    t = _REF_MARK.sub("", t)
    t = t.replace("−", "-").replace("–", "-").replace("—", "-")
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = _LAYOUT.sub("", t)  # label and cell separators that page layouts and agents place differently
    return "".join(t.split())


def drop_asides(text: str) -> str:
    """The text without parenthetical asides, (...) and （...）, which quotes often leave out."""
    prev = None
    while prev != text:
        prev, text = text, _ASIDE.sub("", text)
    return text


def say(message: str) -> None:
    """Print progress without failing on consoles that cannot show CJK text."""
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        message.encode(enc)
    except (UnicodeEncodeError, LookupError):
        message = message.encode("ascii", "replace").decode("ascii")
    print(message, flush=True)


def ensure_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
