#!/usr/bin/env python3
"""Read Sarafa.pk's full PKR gold card for Karachi. Python 3.10+, no dependencies.

    python readlatestgoldprice.py
    python readlatestgoldprice.py --tool-schema
    python readlatestgoldprice.py --output-schema

Import readlatestgoldprice() into your agent's tool dispatcher. It returns a dict;
use canonical_json(result) for stable, sorted-key JSON serialization.
"""

import json
import math
import re
import socket
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

SOURCE_URL = "https://sarafa.pk/en/"
MAX_HTML_BYTES = 5_000_000
TIMEOUT_SECONDS = 20
PURITIES = ("24K", "22K", "21K", "18K", "16K", "14K", "12K")
WEIGHTS = ("ratti", "masha", "gram_1", "gram_10", "ounce", "tola", "tola_10", "kilogram_1")
GRAMS_IN_TOLA = 11.6638038

TOOL_DEFINITION = {
    "type": "function",
    "name": "readlatestgoldprice",
    "description": (
        "Fetch Sarafa.pk/en/ and return its full Karachi PKR gold card: main 24K "
        "price, local 24K Pathoor price, per-tola prices for 24K/22K/21K/18K/16K/14K/12K, "
        "and each purity's ratti, masha, 1g, 10g, ounce, tola, 10 tola and 1kg prices. "
        "Reproduces the site's expanded-table calculation from its embedded source data. "
        "Returns fixed-schema JSON. Success confirms extraction, not market freshness."
    ),
    "strict": True,
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
}

ERROR_MESSAGES = {
    "HTTP_ERROR": "The source returned an unsuccessful HTTP status.",
    "TIMEOUT": "The source request timed out.",
    "NETWORK_ERROR": "The source could not be reached.",
    "INVALID_RESPONSE": "The source did not return a supported HTML response.",
    "EXTRACTION_FAILED": "The complete gold card or consistent embedded rate data could not be extracted.",
    "INTERNAL_ERROR": "The tool encountered an unexpected internal error.",
}

def _fixed_object(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


_NULLABLE_PRICE = {"type": ["integer", "null"], "minimum": 1}
_SUMMARY_SCHEMA = _fixed_object({p: _NULLABLE_PRICE.copy() for p in PURITIES})
_ROW_SCHEMA = _fixed_object({w: _NULLABLE_PRICE.copy() for w in WEIGHTS})
_DETAIL_SCHEMA = _fixed_object({p: _ROW_SCHEMA for p in PURITIES})

OUTPUT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "status", "source_url", "currency", "unit", "purity_karat",
                 "price", "source_updated_at", "source_timezone", "retrieved_at", "error",
                 "city", "source_data_timestamp", "pathoor_price_per_tola", "gold_rates_per_tola",
                 "detailed_rates_by_purity"],
    "properties": {
        "schema_version": {"const": "2.0"},
        "status": {"enum": ["success", "error"]},
        "source_url": {"const": SOURCE_URL},
        "currency": {"const": "PKR"},
        "unit": {"const": "tola"},
        "purity_karat": {"const": 24},
        "city": {"const": "Karachi"},
        "source_data_timestamp": {"type": ["string", "null"], "format": "date-time"},
        "pathoor_price_per_tola": _NULLABLE_PRICE,
        "gold_rates_per_tola": _SUMMARY_SCHEMA,
        "detailed_rates_by_purity": _DETAIL_SCHEMA,
        "price": {"type": ["integer", "null"], "minimum": 1},
        "source_updated_at": {"type": ["string", "null"]},
        "source_timezone": {"type": "null"},
        "retrieved_at": {"type": "string", "format": "date-time"},
        "error": {"oneOf": [
            {"type": "null"},
            {"type": "object", "additionalProperties": False,
             "required": ["code", "message"], "properties": {
                 "code": {"enum": list(ERROR_MESSAGES)}, "message": {"type": "string"}}},
        ]},
    },
    "allOf": [{
        "if": {"properties": {"status": {"const": "success"}}},
        "then": {"properties": {"price": {"type": "integer", "minimum": 1},
                                "source_updated_at": {"type": "string", "minLength": 1},
                                "error": {"type": "null"}}},
        "else": {"properties": {"price": {"type": "null"},
                                "source_updated_at": {"type": "null"},
                                "error": {"type": "object"}}},
    }],
}

# Enforce complete numeric results on success and complete null results on error.
for _branch, _value_schema in (("then", {"type": "integer", "minimum": 1}),
                               ("else", {"type": "null"})):
    _properties = OUTPUT_SCHEMA["allOf"][0][_branch]["properties"]
    _properties.update({
        "pathoor_price_per_tola": _value_schema,
        "source_data_timestamp": ({"type": "string", "format": "date-time"}
                                  if _branch == "then" else {"type": "null"}),
        "gold_rates_per_tola": _fixed_object({p: _value_schema for p in PURITIES}),
        "detailed_rates_by_purity": _fixed_object({
            p: _fixed_object({w: _value_schema for w in WEIGHTS}) for p in PURITIES}),
    })


class ExtractionError(ValueError):
    pass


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


def parse_gold_price(html):
    """Pure deterministic extraction; fail closed on missing or ambiguous data."""
    _, text = _page_text(html)
    matches = list(_PRICE.finditer(text))
    if len(matches) != 1:
        raise ExtractionError("Missing or ambiguous main price")
    match = matches[0]
    # The home card ends before the city-by-city prices. Never pick a city rate.
    card_tail = text[match.end():].split("Pathoor Gold Rates by City", 1)[0]
    updates = _UPDATED.findall(card_tail)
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
    return int(match.group(1).replace(",", "")), stamp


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
    """Read summary HTML and reproduce the expanded table's exact site logic.

    The site builds the table locally, rather than serving expanded table HTML.
    Ounce and 10-tola values use currencyRates.PKR when available, exactly as
    its frontend does; they are not simple multiples of the Karachi price.
    """
    price, updated = parse_gold_price(html)
    parser, text = _page_text(html)
    card = text[_PRICE.search(text).start():].split("Pathoor Gold Rates by City", 1)[0]
    summary = {"24K": price}
    for purity in PURITIES[1:]:
        matches = re.findall(re.escape(purity) + r"\s*/\s*Tola\s+Rs\.\s*" + _AMOUNT + r"(?![\d,.])", card)
        if len(matches) != 1:
            raise ExtractionError("Missing or ambiguous purity price")
        summary[purity] = int(matches[0].replace(",", ""))
    pathoor_matches = re.findall(r"Pathoor\s*\(local 24K\)\s+Rs\.\s*" + _AMOUNT + r"\s*/\s*Tola", card)
    if len(pathoor_matches) != 1:
        raise ExtractionError("Missing or ambiguous Pathoor price")
    pathoor = int(pathoor_matches[0].replace(",", ""))
    data = _embedded_rates(parser)
    try:
        cities = [x for x in data["goldCities"] if x.get("slug") == "karachi"]
        if len(cities) != 1:
            raise ExtractionError("Missing or ambiguous Karachi base rate")
        base = _number(cities[0]["rate24kTola"])
        currency = data["currencyRates"]["PKR"]
        ounce_base = _number(currency["ounce"]) if currency.get("ounce") else None
        ten_tola_base = _number(currency["tola10"]) if currency.get("tola10") else None
        milliseconds = _number(data["fetchedAt"])
        source_timestamp = datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        details = {}
        for purity in PURITIES:
            factor = int(purity[:-1]) / 24
            tola = _round_site(base * factor)
            if tola != summary[purity]:
                raise ExtractionError("HTML and embedded prices disagree")
            gram = tola / GRAMS_IN_TOLA
            raw = {
                "ratti": tola / 96, "masha": tola / 12,
                "gram_1": gram, "gram_10": 10 * gram,
                "ounce": ounce_base * factor if ounce_base else 31.1034768 * gram,
                "tola": tola,
                "tola_10": ten_tola_base * factor if ten_tola_base else 10 * tola,
                "kilogram_1": 1000 * gram,
            }
            details[purity] = {weight: _round_site(raw[weight]) for weight in WEIGHTS}
        if pathoor != _round_site(_round_site(base - 5500)):
            raise ExtractionError("HTML and embedded Pathoor prices disagree")
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
        raise ExtractionError("Incomplete or inconsistent embedded data") from exc
    return {
        "price": price, "source_updated_at": updated,
        "source_data_timestamp": source_timestamp,
        "pathoor_price_per_tola": pathoor,
        "gold_rates_per_tola": summary,
        "detailed_rates_by_purity": details,
    }


def _fetch_html():
    request = Request(SOURCE_URL, headers={
        "User-Agent": "GoldPriceReader/1.0",
        "Accept": "text/html",
        "Accept-Language": "en",
        "Accept-Encoding": "identity",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    })
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        if response.status != 200 or response.headers.get_content_type() != "text/html":
            raise ValueError("Unexpected response")
        body = response.read(MAX_HTML_BYTES + 1)
        if len(body) > MAX_HTML_BYTES:
            raise ValueError("Response too large")
        return body.decode(response.headers.get_content_charset() or "utf-8", errors="strict")


def readlatestgoldprice():
    """No arguments. Always return the same keys and documented value types."""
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
        "gold_rates_per_tola": {purity: None for purity in PURITIES},
        "detailed_rates_by_purity": {purity: {weight: None for weight in WEIGHTS} for purity in PURITIES},
        "retrieved_at": "",
        "error": None,
    }
    code = None
    try:
        card = parse_gold_card(_fetch_html())
        result.update(status="success", **card)
    except HTTPError:
        code = "HTTP_ERROR"
    except (TimeoutError, socket.timeout):
        code = "TIMEOUT"
    except URLError as exc:
        code = "TIMEOUT" if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "NETWORK_ERROR"
    except ExtractionError:
        code = "EXTRACTION_FAILED"
    except (UnicodeError, ValueError):
        code = "INVALID_RESPONSE"
    except OSError:
        code = "NETWORK_ERROR"
    except Exception:
        code = "INTERNAL_ERROR"
    if code:
        result["error"] = {"code": code, "message": ERROR_MESSAGES[code]}
    result["retrieved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return result


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


if __name__ == "__main__":
    if sys.argv[1:] == ["--tool-schema"]:
        print(canonical_json(TOOL_DEFINITION))
    elif sys.argv[1:] == ["--output-schema"]:
        print(canonical_json(OUTPUT_SCHEMA))
    else:
        if sys.argv[1:]:
            print("Usage: python readlatestgoldprice.py [--tool-schema|--output-schema]", file=sys.stderr)
            raise SystemExit(2)
        output = readlatestgoldprice()
        print(canonical_json(output))
        raise SystemExit(0 if output["status"] == "success" else 1)
