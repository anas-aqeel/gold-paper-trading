"""Sarafa.pk's Karachi PKR gold card (v2 dict): the HTML card, checked against the page's embedded Karachi rate with the
site's own rounding."""

import json
import math
import re
from datetime import datetime, timezone
from html.parser import HTMLParser

from goldpaper.data.http import ExtractionError, fetch_html, page_error_code
from goldpaper.timeutil import to_utc_str

SOURCE_URL = "https://sarafa.pk/en/"
MAX_HTML_BYTES = 5_000_000
USER_AGENT = "GoldPriceReader/1.0"

ERROR_MESSAGES = {
    "HTTP_ERROR": "The source returned an unsuccessful HTTP status.",
    "TIMEOUT": "The source request timed out.",
    "NETWORK_ERROR": "The source could not be reached.",
    "INVALID_RESPONSE": "The source did not return a supported HTML response.",
    "EXTRACTION_FAILED": "The complete gold card or consistent embedded rate data could not be extracted.",
    "INTERNAL_ERROR": "The tool encountered an unexpected internal error.",
}


class _PageText(HTMLParser):
    """Collect visible text and script JSON separately; never execute scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored_tag = None
        self.script_parts = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.script_parts = []
        if self.ignored_tag is None and tag in {"script", "style", "noscript", "template"}:
            self.ignored_tag = tag

    def handle_endtag(self, tag):
        if tag == "script":
            self.scripts.append("".join(self.script_parts))
        if tag == self.ignored_tag:
            self.ignored_tag = None

    def handle_data(self, data):
        if self.ignored_tag == "script":
            self.script_parts.append(data)
        if self.ignored_tag is None:
            self.parts.append(data)


_AMOUNT = r"([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*)"
_PRICE = re.compile(
    r"Gold Rate\s*·\s*\(24K\)\s*/\s*Tola\s*(?:🇵🇰\s*)?PKR\s+Rs\.\s*"
    + _AMOUNT + r"(?![\d,.])"
)
_UPDATED = re.compile(
    r"Last updated:\s*(\d{1,2}-[A-Za-z]{3}-\d{4},\s*\d{1,2}:\d{2}\s*[ap]m)\b",
    re.IGNORECASE,
)


def _page_text(html):
    parser = _PageText()
    parser.feed(html)
    return parser, " ".join(" ".join(parser.parts).split())


def _round_site(value):
    """Sarafa.pk rounds to 200-PKR steps with a 150-PKR upward threshold."""
    if not math.isfinite(value) or value <= 0:
        raise ExtractionError("Invalid numeric rate")
    lower = 200 * math.floor(value / 200)
    rounded = lower + (200 if value - lower >= 150 else 0)
    if rounded <= 0:
        raise ExtractionError("Nonpositive displayed price")
    return rounded


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExtractionError("Invalid numeric type")
    if not math.isfinite(value) or value <= 0:
        raise ExtractionError("Invalid numeric value")
    return value


def _embedded_rates(parser):
    """Decode Next.js JSON data only. No JavaScript execution or eval."""
    candidates = []
    for script in parser.scripts:
        prefix = "self.__next_f.push("
        if not script.startswith(prefix) or not script.endswith(")"):
            continue
        try:
            packet = json.loads(script[len(prefix):-1])
        except json.JSONDecodeError:
            continue
        if not isinstance(packet, list) or len(packet) < 2 or not isinstance(packet[1], str):
            continue
        payload = packet[1]
        for match in re.finditer(r'"ratesData":', payload):
            try:
                data, _ = json.JSONDecoder().raw_decode(payload[match.end():].lstrip())
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and "goldCities" in data and "currencyRates" in data:
                candidates.append(data)
    if not candidates or any(candidate != candidates[0] for candidate in candidates[1:]):
        raise ExtractionError("Missing or ambiguous embedded rate data")
    return candidates[0]


def parse_gold_card(html):
    """The 24K card price, its update time and Pathoor; the card must match the embedded Karachi rate."""
    parser, text = _page_text(html)
    matches = list(_PRICE.finditer(text))
    if len(matches) != 1:
        raise ExtractionError("Missing or ambiguous main price")
    match = matches[0]
    card = text[match.start():].split("Pathoor Gold Rates by City", 1)[0]   # never a city-by-city rate
    updates = _UPDATED.findall(card)
    if len(updates) != 1:
        raise ExtractionError("Missing or ambiguous update timestamp")
    # Validate the site's timestamp without inventing its timezone or relying
    # on the machine's locale for month names.
    stamp = updates[0]
    date = re.fullmatch(r"(\d{1,2})-([A-Za-z]{3})-(\d{4}),\s*(\d{1,2}):(\d{2})\s*([ap]m)", stamp, re.I)
    day, month, year, hour, minute, period = date.groups()
    months = {m: i for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
    try:
        if not 1 <= int(hour) <= 12:
            raise ValueError("Invalid hour")
        datetime(int(year), months[month.lower()], int(day),
                 int(hour) % 12 + (12 if period.lower() == "pm" else 0), int(minute))
    except (ValueError, KeyError) as exc:
        raise ExtractionError("Invalid update timestamp") from exc
    price = int(match.group(1).replace(",", ""))
    pathoor_matches = re.findall(r"Pathoor\s*\(local 24K\)\s+Rs\.\s*" + _AMOUNT + r"\s*/\s*Tola", card)
    if len(pathoor_matches) != 1:
        raise ExtractionError("Missing or ambiguous Pathoor price")
    pathoor = int(pathoor_matches[0].replace(",", ""))
    data = _embedded_rates(parser)
    try:
        cities = [x for x in data["goldCities"] if x.get("slug") == "karachi"]
        if len(cities) != 1:
            raise ExtractionError("Missing or ambiguous Karachi base rate")
        if _round_site(_number(cities[0]["rate24kTola"])) != price:
            raise ExtractionError("HTML and embedded prices disagree")
        source_timestamp = datetime.fromtimestamp(_number(data["fetchedAt"]) / 1000, timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
        raise ExtractionError("Incomplete or inconsistent embedded data") from exc
    return {
        "price": price, "source_updated_at": stamp,
        "source_data_timestamp": source_timestamp,
        "pathoor_price_per_tola": pathoor,
    }


def read(clock):
    """Always the same keys and value types."""
    result = {
        "schema_version": "2.0",
        "status": "error",
        "source_url": SOURCE_URL,
        "currency": "PKR",
        "unit": "tola",
        "purity_karat": 24,
        "city": "Karachi",
        "price": None,
        "source_updated_at": None,
        "source_timezone": None,
        "source_data_timestamp": None,
        "pathoor_price_per_tola": None,
        "retrieved_at": "",
        "error": None,
    }
    try:
        result.update(status="success", **parse_gold_card(fetch_html(SOURCE_URL, USER_AGENT, MAX_HTML_BYTES)))
    except Exception as exc:
        code = page_error_code(exc)
        result["error"] = {"code": code, "message": ERROR_MESSAGES[code]}
    result["retrieved_at"] = to_utc_str(clock.now())
    return result
