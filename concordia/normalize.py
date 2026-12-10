"""Locale-aware number parsing, units, stated precision and compatibility.

A figure in a source is a rounding of some true value. Two figures can be
roundings of the same value exactly when they differ by no more than the sum
of their half-steps, where a step is the precision the source states (8,848.86
has step 0.01; 8,850 has step 10). Concordia treats such figures as the same
fact and treats every other pair as a candidate conflict.
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from .util import nfkc

# Languages whose Wikipedia editions write a decimal comma (8.848,86 or 8 848,86).
DECIMAL_COMMA_LANGS = {"de", "fr", "es", "it", "pt", "nl", "ru", "pl", "sv", "fi", "da", "nb", "cs"}

# A number token: digits grouped by spaces or apostrophes in threes ('27 796 000', '1'642', with an
# optional decimal part), or digits joined by points and commas ('8,848.86', '1.234,5'). A comma or
# point followed by a space ends the token, so 'November 3, 2014' holds two numbers.
_NUM = re.compile(r"-?\d{1,3}(?:[ '’]\d{3})+(?:[.,]\d+)?(?!\d)|-?\d+(?:[.,]\d+)*")
_CJK_MULT = {"億": 1e8, "亿": 1e8, "万": 1e4, "萬": 1e4}  # 億 亿 万 萬
_WORD_MULT = [
    (re.compile(r"^(?:million|millions|mio\.?|millionen|mill\.)(?![a-z])"), 1e6),
    (re.compile(r"^(?:billion|billions|milliarde|milliarden|milliard|milliards|mrd\.?)(?![a-z])"), 1e9),
    (re.compile(r"^(?:thousand|tausend)(?![a-z])"), 1e3),
]
_APPROX = re.compile(
    r"(約|约|やく|ca\.|circa|about|approx|around|environ|etwa|rund|~|≈|nearly|almost|"
    r"over|more than|plus de|über|mehr als|超过|超過|以上|余|弱|強)",
    re.IGNORECASE,
)


@dataclass
class ParsedNumber:
    value: float
    step: float
    decimals: int
    approx: bool


def _split_number(token: str, lang: str):
    """Return (value, decimals, trailing_zeros) for one digit group."""
    sign = -1.0 if token.startswith("-") else 1.0
    s = token.lstrip("-").replace(" ", "").replace("'", "").replace("’", "")
    has_comma, has_dot = "," in s, "." in s
    dec = None
    if has_comma and has_dot:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
    elif has_comma:
        if s.count(",") == 1:
            after = s.split(",")[1]
            if lang in DECIMAL_COMMA_LANGS or len(after) != 3:
                dec = ","
    elif has_dot:
        if s.count(".") == 1:
            after = s.split(".")[1]
            if not (lang in DECIMAL_COMMA_LANGS and len(after) == 3):
                dec = "."
    if dec is None:
        int_part, frac = re.sub(r"[.,]", "", s), ""
    else:
        int_part, frac = s.rsplit(dec, 1)
        int_part = re.sub(r"[.,]", "", int_part)
    if not int_part:
        int_part = "0"
    value = sign * float(int_part + ("." + frac if frac else ""))
    trailing = len(int_part) - len(int_part.rstrip("0")) if not frac and int_part != "0" else 0
    return value, len(frac), trailing


def _step(decimals: int, trailing: int, value: float) -> float:
    if decimals > 0:
        return 10.0 ** (-decimals)
    if abs(value) >= 1000 and trailing > 0:
        return 10.0 ** trailing
    return 1.0


def parse_value_text(text: str, lang: str):
    """Parse a figure as written in a source, e.g. '8.848,86', '1,400万', '3,9 Mio.'.

    Returns ParsedNumber or None. Compound CJK numerals such as 3万1500 are summed.
    """
    s = _LANCET.sub(".", nfkc(text or "")).replace("−", "-").replace("–", "-")
    m = _NUM.search(s)
    if not m:
        return None
    total, step, decimals = 0.0, 1.0, 0
    last_mult = None
    i = m.start()
    while True:
        tok = _NUM.match(s, i)
        if not tok:
            break
        value, dec, trailing = _split_number(tok.group(), lang)
        k = tok.end()
        while k < len(s) and s[k] == " ":
            k += 1
        mult = _CJK_MULT.get(s[k]) if k < len(s) else None
        if mult is not None and (last_mult is None or mult < last_mult):
            total += value * mult
            step, decimals = _step(dec, trailing, value) * mult, dec
            last_mult = mult
            i = k + 1
            if i < len(s) and s[i].isdigit():
                continue
            break
        if last_mult is not None:
            total += value
        else:
            total = value
        step, decimals = _step(dec, trailing, value), dec
        i = tok.end()
        break
    if last_mult is None:
        rest = s[i:].strip().lower()
        for pattern, mult in _WORD_MULT:
            if pattern.match(rest):
                total *= mult
                step *= mult
                break
    return ParsedNumber(value=total, step=step, decimals=decimals, approx=bool(_APPROX.search(s)))


_SUPERSCRIPTS = str.maketrans("", "", "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079")


_LANCET = re.compile(r"(?<=\d)[\u00b7\u2022](?=\d)")  # 0·87, the decimal point of The Lancet's journals


def _tokens(text: str):
    """Number tokens of a text; superscript digits (m², km³) are units, not figures."""
    s = _LANCET.sub(".", nfkc((text or "").translate(_SUPERSCRIPTS))).replace("\u2212", "-")
    return s, list(_NUM.finditer(s))


def _span(m, signed: bool):
    start, token = m.start(), m.group()
    if token.startswith("-") and not signed:
        start, token = start + 1, token[1:]  # a range dash, not a minus sign
    return start, token


def _read(s: str, m, lang: str, signed: bool):
    start, token = _span(m, signed)
    return parse_value_text(s[start:start + len(token) + 16], lang)


def locate_figure(value_text: str, quote: str, lang: str, reported=None):
    """Find the agent's figure in the quote and parse it as the source writes it.

    The agent's own figure is the number in value_text that reads as the reported value
    (value_text may also hold a year or a converted figure), else its first number. It is
    located in the quote by its digit sequence, so an agent that reformats '1 642' as
    '1,642' is still matched to the source's own token, which is then parsed under the
    source language's number format (with any multiplier that follows it). If the digits
    do not occur, a quote token that reads as the reported value is taken ('508' for an
    agent's '508.0'). Returns ParsedNumber or None if no token in the quote matches.
    """
    s, own = _tokens(value_text)
    if not own:
        return None
    signed = s.strip().startswith("-")
    chosen = own[0]
    if reported is not None:
        for m in own:
            reads = [_read(s, m, lg, signed) for lg in (lang, "en")]
            if any(p is not None and same_number(p.value, float(reported)) for p in reads):
                chosen = m
                break
    digits = re.sub(r"\D", "", chosen.group())
    q, theirs = _tokens(quote)
    same_digits = [_read(q, m, lang, signed) for m in theirs if re.sub(r"\D", "", m.group()) == digits]
    for p in same_digits:  # '82 783 ha = 827,83 km2': prefer the token that reads as the reported value
        if p is not None and reported is not None and same_number(p.value, float(reported)):
            return p
    if same_digits:
        return same_digits[0]
    if reported is not None:
        for m in theirs:
            p = _read(q, m, lang, signed)
            if p is not None and same_number(p.value, float(reported)):
                return p
    return None


def same_number(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def compatible(a_value: float, a_step: float, b_value: float, b_step: float, rel_tol: float = 0.0) -> bool:
    """True when the two figures can be roundings of one value, or are within rel_tol."""
    gap = abs(a_value - b_value)
    if gap <= (a_step + b_step) / 2.0 + 1e-9 * max(1.0, abs(a_value), abs(b_value)):
        return True
    return rel_tol > 0 and gap <= rel_tol * max(abs(a_value), abs(b_value))


def format_value(value: float, step: float) -> str:
    """Show a canonical value with no more digits than its stated precision."""
    if step >= 1:
        return "{:,.0f}".format(round(value))
    decimals = max(0, min(6, int(round(-__import__("math").log10(step)))))
    return "{:,.{d}f}".format(value, d=decimals)


# -- dates -----------------------------------------------------------------------
_MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
           "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
           "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12}


@dataclass
class ParsedDate:
    year: object
    month: int
    day: int

    def matches(self, d: datetime.date) -> bool:
        return (self.month, self.day) == (d.month, d.day) and (self.year is None or self.year == d.year)


def _valid(y, m, d):
    try:
        datetime.date(y if y else 2000, m, d)
        return True
    except ValueError:
        return False


_MON = (r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
        r"jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)")
_ORD = r"(?:st|nd|rd|th)?"
_TO = r"\s*[-\u2013\u2014~\u301c\uff5e]\s*"
_DATE_FORMS = (
    ("ymd", re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")),
    ("cjk", re.compile(r"(?:(\d{4})\s*\u5e74)?\s*(\d{1,2})\s*\u6708\s*(\d{1,2})\s*\u65e5")),
    ("d-mon-y", re.compile(r"(?<!\d)(\d{1,2})-(%s)-(\d{4})(?!\d)" % _MON, re.I)),
    # May 27, 2027 / May 27-30, 2027 / June 13 - June 19, 2027 / Dec 10
    ("mdy", re.compile(r"\b(%s)\.?\s+(\d{1,2})%s(?:%s(?:%s\.?\s+)?\d{1,2}%s)?(?:,?\s*(\d{4}))?(?!\d)"
                       % (_MON, _ORD, _TO, _MON, _ORD), re.I)),
    # 10 December 2026 / 15-18 November 2027 / 29 June - 2 July 2027 / 6th April - 9th April, 2027
    ("dmy", re.compile(r"(?<!\d)(\d{1,2})%s(?:%s\d{1,2}%s)?\s+(%s)\b\.?(?:%s\d{1,2}%s\s+%s\b\.?)?(?:,?\s*(\d{4}))?(?!\d)"
                       % (_ORD, _TO, _ORD, _MON, _TO, _ORD, _MON), re.I)),
)


def find_dates(text: str):
    """Every date written in a text, in order of position; a range counts as its first day.

    Forms: '2026-12-10', '2026年12月10日', '4-Feb-2026', 'December 10, 2026', 'Dec 10',
    '10 December 2026', 'May 27-30, 2027', '15-18 November 2027', '29 June - 2 July 2027'.
    The year may be missing. Returns a list of ParsedDate.
    """
    return [p for _, _, p in date_spans(text)]


def date_spans(text: str):
    """(start, end, ParsedDate) for every date in nfkc(text), in order of position."""
    s = nfkc(text or "")
    found = []
    for kind, rx in _DATE_FORMS:
        for m in rx.finditer(s):
            g = m.groups()
            if kind in ("ymd", "cjk"):
                y, mo, d = (int(g[0]) if g[0] else None), int(g[1]), int(g[2])
            elif kind == "d-mon-y":
                y, mo, d = int(g[2]), _MONTHS[g[1].lower()], int(g[0])
            elif kind == "mdy":
                y, mo, d = (int(g[2]) if g[2] else None), _MONTHS[g[0].lower()], int(g[1])
            else:
                y, mo, d = (int(g[2]) if g[2] else None), _MONTHS[g[1].lower()], int(g[0])
            if _valid(y, mo, d) and not any(a <= m.start() < b for a, b, _ in found):
                found.append((m.start(), m.end(), ParsedDate(y, mo, d)))
    return sorted(found, key=lambda x: x[0])


def parse_date_text(text: str):
    """The first date written in a text (see find_dates), or None."""
    dates = find_dates(text)
    return dates[0] if dates else None


def yyyymmdd(value):
    """Turn a reported 8-digit date such as 20261210 into a date, or None."""
    try:
        v = int(round(float(value)))
        return datetime.date(v // 10000, (v // 100) % 100, v % 100)
    except (TypeError, ValueError, OverflowError):
        return None
