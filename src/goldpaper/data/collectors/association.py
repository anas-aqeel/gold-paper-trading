"""The association-rate reader (Q3): today's APSGJA rate from stored Business Recorder and APP articles.
Owner: builder 'data'.

PHASE1 Price collectors:
- after each Business Recorder or APP fetch, the rate reader scans stored articles for today's association rate; it
  fetches nothing extra (feeds with carries_association_rate in feeds.json);
- it keeps a rate dated today only if rate = 100 × the quoted $/oz + Rs 22,536; a chain break (yesterday + stated
  change ≠ today) only flags it;
- two outlets agree → verified; two agreeing outlets that break the formula → alert "offset re-based", held as
  one-source (unverified) until you've seen it;
- no rate today (Sunday, holiday, suspension) → yesterday's stays in force, marked "previous day" (applied at read time
  by the prices reader, not stored as a new row);
- the association rate is context for the predictor; the TT-bar prices the calls (D1).
Rows: gold.pk.khi.association.tola_24k (and .g10_24k when stated) side level, session_date = today (Karachi), source
the outlet's source_id, observed_at the article's published time (or first_stored_at when unknown).
Research 08: morning posts that repeat yesterday's rate under today's date must be ignored (the formula and chain
checks plus "first article after 11:30 PKT" catch them).

How a reading is kept (the store keeps failing rows with their reason, PHASE1 Data checks):
- formula holds → stored; the writer marks it verified when another outlet already stated the same rate today;
- formula broken, no other outlet agrees → stored as suspect (formula_break), never the rate in force;
- formula broken, another outlet states the same rate → stored unverified with offset_rebased, and an alert opens;
- no quoted $/oz in the article → the formula can't be checked, so nothing is kept (a problem says so).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from goldpaper.contracts import dec, problem
from goldpaper.data.checks import association_chain_ok, association_formula_ok
from goldpaper.data.collectors.base import CollectContext, run_mode
from goldpaper.data.db import read_article
from goldpaper.data.dedupe import normalise_text
from goldpaper.ids import new_id
from goldpaper.timeutil import PKT, karachi_date, parse_utc, to_utc_str
from goldpaper.types import CollectResult, NewsItem, Observation, Problem, RecordId

TOLA = "gold.pk.khi.association.tola_24k"
G10 = "gold.pk.khi.association.g10_24k"
SOURCE_TOOL = "association_press"
EARLIEST_PKT = time(11, 30)
"""Articles before 11:30 PKT are morning reposts of yesterday's rate (research 08): ignored."""
RATE_RANGE = (Decimal("100000"), Decimal("3000000"))     # a per-tola rate (Rs 1 lakh to 30 lakh)
G10_RANGE = (Decimal("80000"), Decimal("2600000"))
USD_OZ_RANGE = (Decimal("500"), Decimal("20000"))

_AMOUNT = r"Rs\.?\s?([0-9][0-9,]*(?:\.[0-9]+)?)"
_TO_AT = re.compile(r"\b(?:to|at)\s+" + _AMOUNT, re.I)
_ANY = re.compile(_AMOUNT, re.I)
_BY = re.compile(r"\bby\s+" + _AMOUNT, re.I)
_USD_OZ = re.compile(r"\$\s?([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:per|an|a|/)\s*(?:troy\s+)?(?:ounce|oz)\b", re.I)
_DOWN = re.compile(r"\b(fell|fall|falls|falling|decreas\w*|declin\w*|drop\w*|dipped|dips?|lost|loses?|plung\w*|"
                   r"slipp?\w*|slid|shed|tumbl\w*|lower\w*|down|reduc\w*|cut)\b", re.I)
_UP = re.compile(r"\b(rose|rise|rises|rising|increas\w*|gain\w*|jump\w*|surg\w*|climb\w*|soar\w*|higher|up|"
                 r"advanc\w*|appreciat\w*|went up|edged up)\b", re.I)
_UNCHANGED = re.compile(r"\b(unchanged|remained stable|remained the same|no change)\b", re.I)
_TEN_GRAM = re.compile(r"\b10[\s-]*(?:gram|grams|gm|g)\b", re.I)
_OTHER_KARAT = re.compile(r"\b(?:22|21|18)[\s-]*(?:karat|carat|k)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\"'])")


@dataclass(frozen=True, slots=True)
class AssociationReading:
    """What one article states. Any figure it doesn't state is None (never computed here)."""
    item_id: RecordId
    source_id: str
    rate_tola: Decimal
    rate_10g: Decimal | None
    change: Decimal | None
    quoted_usd_oz: Decimal | None


def _num(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _in(v: Decimal | None, bounds: tuple[Decimal, Decimal]) -> bool:
    return v is not None and bounds[0] <= v <= bounds[1]


def _price_in(sentence: str, bounds: tuple[Decimal, Decimal]) -> Decimal | None:
    """The price a sentence says the rate went 'to' or was 'at' (the earliest such), else its first big amount."""
    for m in _TO_AT.finditer(sentence):
        v = _num(m.group(1))
        if _in(v, bounds):
            return v
    for m in _ANY.finditer(sentence):
        v = _num(m.group(1))
        if _in(v, bounds):
            return v
    return None


def _change(sentence: str) -> Decimal | None:
    """The stated change: 'by Rs1,300' signed by the nearest movement word before it; 0 when 'unchanged'."""
    m = _BY.search(sentence)
    if m is None:
        return Decimal(0) if _UNCHANGED.search(sentence) else None
    amount = _num(m.group(1))
    if amount is None or amount >= RATE_RANGE[0]:
        return None
    before = sentence[:m.start()]
    down = [x.end() for x in _DOWN.finditer(before)]
    up = [x.end() for x in _UP.finditer(before)]
    if not down and not up:
        return None
    return -amount if (max(down) if down else -1) > (max(up) if up else -1) else amount


def extract_association_rate(title: str, text: str, *, item_id: RecordId, source_id: str) -> AssociationReading | None:
    """Find the 24K per-tola rate, the 10 g rate, the stated change and the quoted international $/oz in one article's
    words ('Rs422,136', 'Rs1,300', '$3,996 per ounce'...). None when the article is not a rate report. Tested on
    tests/fixtures/news/brecorder-latest-news.xml and app-wp-tola.json."""
    body = normalise_text(text or "")
    head = normalise_text(title or "")
    if "gold" not in (head + " " + body).lower() or "tola" not in (head + " " + body).lower():
        return None
    sentences = [s for s in _SENTENCE.split(body) if s.strip()] + ([head] if head else [])
    tola_sents = [s for s in sentences if re.search(r"\btola\b", s, re.I) and not _TEN_GRAM.search(s)
                  and not _OTHER_KARAT.search(s)]
    tola_sents.sort(key=lambda s: 0 if re.search(r"\b24[\s-]*(?:karat|carat|k)\b", s, re.I) else 1)
    rate = change = None
    for s in tola_sents:
        rate = _price_in(s, RATE_RANGE)
        if rate is not None:
            change = _change(s)
            break
    if rate is None:
        return None
    rate_10g = None
    for s in sentences:
        if _TEN_GRAM.search(s) and not _OTHER_KARAT.search(s):
            rate_10g = _price_in(s, G10_RANGE)
            if rate_10g is not None:
                break
    quoted = None
    for m in _USD_OZ.finditer(body + " " + head):
        v = _num(m.group(1))
        if _in(v, USD_OZ_RANGE):
            quoted = v
            break
    return AssociationReading(item_id=item_id, source_id=source_id, rate_tola=rate, rate_10g=rate_10g,
                              change=change, quoted_usd_oz=quoted)


def _whole(v: Decimal) -> str:
    """A rupee figure as stored (metrics scale 0): '422136'."""
    return str(v.quantize(Decimal(1))) if v == v.to_integral_value() else str(v)


class AssociationReader:
    """Collector 'association_reader': reads stored articles only (no fetch, no FetchLog of a web request)."""
    name = "association_reader"

    def __init__(self, day: date | None = None):
        self.day = day
        self.pending_states: list[tuple[str, str, dict]] = []

    def _article_time(self, item: NewsItem) -> str:
        return item.published_at or item.first_stored_at or item.fetched_at

    def collect(self, ctx: CollectContext) -> CollectResult:
        reg, rules = ctx.registries, ctx.settings.rules
        now = ctx.clock.now()
        day = self.day or karachi_date(now)
        mode = run_mode(ctx.settings)
        day_start = datetime.combine(day, time(0, 0), tzinfo=PKT)
        day_end = day_start + timedelta(days=1)
        until = to_utc_str(min(now, day_end - timedelta(seconds=1)))
        carriers = {f["feed_id"] for f in reg.active_feeds() if f.get("carries_association_rate")}
        items = [i for i in ctx.store.news_first_stored_between(to_utc_str(day_start - timedelta(seconds=1)), until,
                                                                mode=mode)
                 if i.feed_id in carriers]
        items.sort(key=lambda i: (self._article_time(i), i.item_id))
        problems: list[Problem] = []

        # What is already stored for the day (re-runs never store an article's reading twice).
        stored = [o for o in ctx.store.observations(TOLA, "level", observed_from=to_utc_str(day_start - timedelta(days=1)),
                                                     observed_to=to_utc_str(day_end + timedelta(days=1)), mode=mode)
                  if o.session_date == day.isoformat()]
        done = {o.extra.get("item_id") for o in stored} | {
            o.extra.get("item_id") for o in ctx.store.observations(
                G10, "level", observed_from=to_utc_str(day_start - timedelta(days=1)),
                observed_to=to_utc_str(day_end + timedelta(days=1)), mode=mode) if o.session_date == day.isoformat()}

        # Read today's articles.
        readings: list[tuple[NewsItem, AssociationReading]] = []
        for item in items:
            if item.item_id in done:
                continue
            at = parse_utc(self._article_time(item)).astimezone(PKT)
            if at.date() != day or at.time() < EARLIEST_PKT:
                continue
            text = read_article(ctx.settings.articles_dir, item.text_ref) or ""
            reading = extract_association_rate(item.title, text, item_id=item.item_id, source_id=item.source_id)
            if reading is None:
                continue
            if reading.quoted_usd_oz is None:
                problems.append(problem("UNKNOWN_VALUE", f"{item.source_id} article {item.fixed_id} states Rs "
                                        f"{_whole(reading.rate_tola)} but no $/oz, so the formula can't be checked; "
                                        "not kept.", field="quoted_usd_oz", source=item.source_id, reg=reg))
                continue
            readings.append((item, reading))

        # The previous session's rate in force (for the chain check).
        before = [o for o in ctx.store.observations(TOLA, "level", observed_to=to_utc_str(day_start), mode=mode)
                  if o.status != "suspect" and (o.session_date or "") < day.isoformat()]
        yesterday = dec(before[-1].value) if before else None

        # Everything said today: (source, rate, formula ok), stored and new.
        said = [(o.source_id, dec(o.value), "formula_break" not in o.flags) for o in stored] + [
            (r.source_id, r.rate_tola, association_formula_ok(r.rate_tola, r.quoted_usd_oz, rules))
            for _, r in readings]

        rows: list[Observation] = []
        for item, r in readings:
            formula_ok = association_formula_ok(r.rate_tola, r.quoted_usd_oz, rules)  # type: ignore[arg-type]
            chain_ok = (association_chain_ok(yesterday, r.change, r.rate_tola)
                        if yesterday is not None and r.change is not None else None)
            flags: list[str] = []
            if not formula_ok:
                flags.append("formula_break")
                if any(src != r.source_id and rate == r.rate_tola and not ok for src, rate, ok in said):
                    flags.append("offset_rebased")
                    self._alert_rebased(day, r, now, rules)
            if chain_ok is False:
                flags.append("chain_break")
            when = self._article_time(item)
            extra = {"item_id": item.item_id, "fixed_id": item.fixed_id, "feed_id": item.feed_id, "url": item.url,
                     "quoted_usd_oz": str(r.quoted_usd_oz), "change": str(r.change) if r.change is not None else None,
                     "formula_ok": formula_ok, "chain_ok": chain_ok,
                     "yesterday": _whole(yesterday) if yesterday is not None else None,
                     "formula": f"100 x quoted $/oz + {rules.association_offset_pkr}"}
            common = dict(asset="gold.pk.24k", side="level", source_id=r.source_id, source_tool=SOURCE_TOOL,
                          source_ts=item.published_at, observed_at=when, fetched_at=item.fetched_at,
                          available_at=item.stored_at or item.fetched_at, session_date=day.isoformat(),
                          fetch_id=item.fetch_id, raw_sha256=item.text_sha256, mode=mode)
            rows.append(Observation(observation_id=new_id("obs", now), name=TOLA, value=_whole(r.rate_tola),
                                    unit="PKR/tola", flags=tuple(flags), extra=extra, **common))
            if r.rate_10g is not None:
                rows.append(Observation(observation_id=new_id("obs", now), name=G10, value=_whole(r.rate_10g),
                                        unit="PKR/10g", flags=tuple(f for f in flags if f != "chain_break"),
                                        extra={**extra, "rate_tola": _whole(r.rate_tola)}, **common))
        if not rows and not stored:
            problems.append(problem("NO_SESSION", f"No association rate for {day.isoformat()} yet; the last one stays "
                                    "in force (previous day).", source="association_reader", reg=reg))
        return CollectResult(observations=tuple(rows), problems=tuple(problems))

    def _alert_rebased(self, day: date, r: AssociationReading, now: datetime, rules) -> None:
        key = f"association_offset_rebased:{day.isoformat()}"
        if any(k == key for _, k, _ in self.pending_states):
            return
        self.pending_states.append(("alert", key, {
            "open": True, "opened_at": to_utc_str(now), "cleared_at": None, "origin": "data.association",
            "text": f"Two outlets agree that the association rate for {day.isoformat()} is Rs {_whole(r.rate_tola)}, "
                    f"but it is not 100 × the quoted ${r.quoted_usd_oz}/oz + Rs {rules.association_offset_pkr}. "
                    "The association may have re-based its offset; the rate is held as one-source until you've seen "
                    "it."}))
