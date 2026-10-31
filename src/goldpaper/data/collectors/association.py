"""The association-rate reader (Q3): today's APSGJA rate from stored Business Recorder and APP articles; it fetches
nothing (PHASE1 Price collectors).

- a reading is kept only from an article dated today, at 11:30 PKT or later (earlier posts repeat yesterday's rate),
  that states the quoted $/oz, so the formula 100 × $/oz + Rs 22,536 can be checked;
- formula holds → stored (the writer marks it verified when another outlet stated the same rate today);
- formula broken → stored suspect (formula_break); two outlets breaking it alike → unverified with offset_rebased,
  and an alert "offset re-based";
- a chain break (yesterday + stated change ≠ today) only flags it;
- no rate today → yesterday's stays in force, flagged previous_day by the prices reader (not stored here).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from goldpaper.contracts import dec, problem
from goldpaper.data.checks import ASSOCIATION_SERIES, association_chain_ok, association_formula_ok
from goldpaper.data.collectors.base import CollectContext
from goldpaper.data.db import read_article
from goldpaper.data.dedupe import normalise_text
from goldpaper.data.writer import alert_state
from goldpaper.ids import new_id
from goldpaper.timeutil import PKT, karachi_date, parse_utc, to_utc_str
from goldpaper.types import CollectResult, NewsItem, Observation, RecordId

TOLA, G10 = ASSOCIATION_SERIES
SOURCE_TOOL = "association_press"
EARLIEST_PKT = time(11, 30)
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
    """What one article states; a figure it doesn't state is None (never computed)."""
    item_id: RecordId
    source_id: str
    rate_tola: Decimal
    rate_10g: Decimal | None
    change: Decimal | None
    quoted_usd_oz: Decimal | None


def _num(text: str, bounds: tuple[Decimal, Decimal] | None = None) -> Decimal | None:
    try:
        v = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    return v if bounds is None or bounds[0] <= v <= bounds[1] else None


def _price_in(sentence: str, bounds: tuple[Decimal, Decimal]) -> Decimal | None:
    """The price a sentence says the rate went 'to' or was 'at' (the earliest), else its first amount in bounds."""
    return next((v for rx in (_TO_AT, _ANY) for m in rx.finditer(sentence) if (v := _num(m.group(1), bounds))), None)


def _change(sentence: str) -> Decimal | None:
    """The stated change: 'by Rs1,300' signed by the nearest movement word before it; 0 when 'unchanged'."""
    m = _BY.search(sentence)
    if m is None:
        return Decimal(0) if _UNCHANGED.search(sentence) else None
    amount = _num(m.group(1))
    down = max((x.end() for x in _DOWN.finditer(sentence[:m.start()])), default=-1)
    up = max((x.end() for x in _UP.finditer(sentence[:m.start()])), default=-1)
    if amount is None or amount >= RATE_RANGE[0] or down == up == -1:
        return None
    return -amount if down > up else amount


def extract_association_rate(title: str, text: str, *, item_id: RecordId, source_id: str) -> AssociationReading | None:
    """The 24K per-tola rate, the 10 g rate, the stated change and the quoted $/oz in one article's words; None when
    it is not a rate report."""
    body, head = normalise_text(text), normalise_text(title)
    if "gold" not in f"{head} {body}".lower() or "tola" not in f"{head} {body}".lower():
        return None
    sentences = [s for s in _SENTENCE.split(body) if s.strip()] + ([head] if head else [])
    tola = sorted((s for s in sentences if re.search(r"\btola\b", s, re.I) and not _TEN_GRAM.search(s)
                   and not _OTHER_KARAT.search(s)),
                  key=lambda s: not re.search(r"\b24[\s-]*(?:karat|carat|k)\b", s, re.I))
    found = next(((r, s) for s in tola if (r := _price_in(s, RATE_RANGE)) is not None), None)
    if found is None:
        return None
    rate_10g = next((r for s in sentences if _TEN_GRAM.search(s) and not _OTHER_KARAT.search(s)
                     and (r := _price_in(s, G10_RANGE)) is not None), None)
    quoted = next((v for m in _USD_OZ.finditer(f"{body} {head}") if (v := _num(m.group(1), USD_OZ_RANGE))), None)
    return AssociationReading(item_id=item_id, source_id=source_id, rate_tola=found[0], rate_10g=rate_10g,
                              change=_change(found[1]), quoted_usd_oz=quoted)


def _whole(v: Decimal) -> str:
    """A rupee figure as stored (metrics scale 0): '422136'."""
    return str(v.quantize(Decimal(1))) if v == v.to_integral_value() else str(v)


class AssociationReader:
    """Collector 'association_reader': reads stored articles of carries_association_rate feeds only."""
    name = "association_reader"

    def __init__(self, day: date | None = None):
        self.day = day
        self.pending_states: list[tuple[str, str, dict]] = []

    @staticmethod
    def _time(item: NewsItem) -> str:
        return item.published_at or item.first_stored_at or item.fetched_at

    def _readings(self, ctx: CollectContext, day: date, start: datetime, done: set) -> tuple[list, list]:
        """(item, reading) of today's unread rate articles, and problems for those without a $/oz."""
        now, problems = ctx.clock.now(), []
        carriers = {f["feed_id"] for f in ctx.registries.active_feeds() if f.get("carries_association_rate")}
        items = ctx.store.news_first_stored_between(to_utc_str(start - timedelta(seconds=1)),
                                                    to_utc_str(min(now, start + timedelta(days=1, seconds=-1))),
                                                    mode=ctx.settings.mode)
        readings = []
        for item in sorted(items, key=lambda i: (self._time(i), i.item_id)):
            at = parse_utc(self._time(item)).astimezone(PKT)
            if item.feed_id not in carriers or item.item_id in done or at.date() != day or at.time() < EARLIEST_PKT:
                continue
            text = read_article(ctx.settings.articles_dir, item.text_ref) or ""
            r = extract_association_rate(item.title, text, item_id=item.item_id, source_id=item.source_id)
            if r is not None and r.quoted_usd_oz is None:
                problems.append(problem("UNKNOWN_VALUE", f"{item.source_id} article {item.fixed_id} states Rs "
                                        f"{_whole(r.rate_tola)} but no $/oz, so the formula can't be checked; not "
                                        "kept.", field="quoted_usd_oz", source=item.source_id, reg=ctx.registries))
            elif r is not None:
                readings.append((item, r))
        return readings, problems

    def collect(self, ctx: CollectContext) -> CollectResult:
        rules, now, mode = ctx.settings.rules, ctx.clock.now(), ctx.settings.mode
        day = self.day or karachi_date(now)
        start = datetime.combine(day, time(0, 0), tzinfo=PKT)
        stored = [o for o in ctx.store.observations(TOLA, "level", observed_from=to_utc_str(start),
                                                     observed_to=to_utc_str(start + timedelta(days=1)), mode=mode)
                  if o.session_date == day.isoformat()]     # re-runs never store an article's reading twice
        readings, problems = self._readings(ctx, day, start, {o.extra.get("item_id") for o in stored})
        before = ctx.store.latest_observation(TOLA, "level", observed_by=to_utc_str(start), mode=mode, usable=True)
        yesterday = dec(before.value) if before else None
        said = [(o.source_id, dec(o.value), "formula_break" not in o.flags) for o in stored] + [
            (r.source_id, r.rate_tola, association_formula_ok(r.rate_tola, r.quoted_usd_oz, rules))
            for _, r in readings]
        rows: list[Observation] = []
        for item, r in readings:
            formula_ok = association_formula_ok(r.rate_tola, r.quoted_usd_oz, rules)
            chain_ok = None if yesterday is None or r.change is None else \
                association_chain_ok(yesterday, r.change, r.rate_tola)
            rebased = not formula_ok and any(s != r.source_id and v == r.rate_tola and not ok for s, v, ok in said)
            flags = ["formula_break"] * (not formula_ok) + ["offset_rebased"] * rebased
            key = f"association_offset_rebased:{day.isoformat()}"
            if rebased and all(k != key for _, k, _ in self.pending_states) and (row := alert_state(
                    ctx.store, key, is_open=True, at=to_utc_str(now),
                    text=f"Two outlets agree that the association rate for {day.isoformat()} is Rs "
                         f"{_whole(r.rate_tola)}, but it is not 100 × the quoted ${r.quoted_usd_oz}/oz + Rs "
                         f"{rules.association_offset_pkr}. The association may have re-based its offset; the rate is "
                         "held as one-source until you've seen it.")):
                self.pending_states.append(row)
            extra = {"item_id": item.item_id, "fixed_id": item.fixed_id, "feed_id": item.feed_id, "url": item.url,
                     "quoted_usd_oz": str(r.quoted_usd_oz), "change": None if r.change is None else str(r.change),
                     "formula_ok": formula_ok, "chain_ok": chain_ok,
                     "yesterday": None if yesterday is None else _whole(yesterday),
                     "formula": f"100 x quoted $/oz + {rules.association_offset_pkr}"}
            common = dict(asset="gold.pk.24k", side="level", source_id=r.source_id, source_tool=SOURCE_TOOL,
                          source_ts=item.published_at, observed_at=self._time(item), fetched_at=item.fetched_at,
                          available_at=item.stored_at or item.fetched_at, session_date=day.isoformat(),
                          fetch_id=item.fetch_id, raw_sha256=item.text_sha256, mode=mode)
            rows.append(Observation(observation_id=new_id("obs", now), name=TOLA, value=_whole(r.rate_tola),
                                    unit="PKR/tola", flags=tuple(flags + ["chain_break"] * (chain_ok is False)),
                                    extra=extra, **common))
            if r.rate_10g is not None:
                rows.append(Observation(observation_id=new_id("obs", now), name=G10, value=_whole(r.rate_10g),
                                        unit="PKR/10g", flags=tuple(flags), extra={**extra, "rate_tola":
                                                                                   _whole(r.rate_tola)}, **common))
        if not rows and not stored:
            problems.append(problem("NO_SESSION", f"No association rate for {day.isoformat()} yet; the last one stays "
                                    "in force (previous day).", source="association_reader", reg=ctx.registries))
        return CollectResult(observations=tuple(rows), problems=tuple(problems))
