"""Build the pipeline walkthrough page: the architecture map (with data-layer stages) + steps + player."""
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from pipeline_steps import STEPS  # noqa: E402

ICONS = Path(sys.argv[1])
OUT = Path(sys.argv[2])
TEMPLATE = Path(sys.argv[3])
W, H = 1550, 1000
ALLOWED = {"path", "circle", "rect", "line", "polyline", "polygon", "ellipse"}


def esc(s):
    return html.escape(s, quote=True)


def symbol(name):
    raw = (ICONS / f"{name}.svg").read_text()
    body = re.search(r"<svg[^>]*>(.*)</svg>", raw, re.S).group(1)
    parts = []
    for tag, attrs in re.findall(r"<(\w+)([^>]*)/>", body):
        if tag not in ALLOWED or re.search(r"on\w+=|href|style", attrs):
            raise ValueError(f"{name}: unexpected content")
        parts.append(f"<{tag} {' '.join(attrs.split())}/>")
    return (f'<symbol id="i-{name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round">{"".join(parts)}</symbol>')


GROUPS = [
    ("data", "DATA LAYER", "fetch → check → normalise → filter → store", 20, 20, 580, 300, "data"),
    ("know", "KNOWLEDGE LAYER", "what agents read · nothing stored after the cutoff", 630, 20, 380, 300, "know"),
    ("trig", "TRIGGER LAYER", "what starts a cycle, and the rules on it", 1040, 20, 460, 300, "trig"),
    ("rec", "RECORDS & OBSERVABILITY", "the system of record", 20, 380, 520, 250, "rec"),
    ("dec", "DECISION & EXECUTION", "paper only", 940, 380, 350, 250, "dec"),
    ("out", "OUTPUT", "to you", 1326, 380, 174, 250, "out"),
    ("tool", "TOOLBOX & WORKSHOP", "every tool has exactly one owner", 20, 688, 510, 300, "tool"),
    ("spec", "SPECIALIST LAYER", "code picks the pass: surface, or deep when something happened", 570, 688, 560, 300, "spec"),
    ("learn", "LEARNING LAYER", "measure before trusting", 1160, 688, 340, 300, "learn"),
]

# id, color, icon, title, sub lines, x, y, w, h, style ('' = stacked, 'row' = icon left)
CARDS = [
    ("src_prices", "data", "coins", "Gold prices", ["your two price tools"], 36, 74, 128, 78, ""),
    ("src_assoc", "data", "landmark", "Association", ["press reader · 1×/day"], 176, 74, 128, 78, ""),
    ("src_news", "data", "newspaper", "News & wires", ["BR · APP · GDELT"], 316, 74, 128, 78, ""),
    ("src_voices", "data", "megaphone", "Voices & macro", ["YouTube · WhatsApp"], 456, 74, 128, 78, ""),
    ("p_fetch", "data", "download", "Fetch", ["each source on its own timer · all at once · robots.txt obeyed"], 36, 162, 548, 28, "bar"),
    ("p_check", "data", "check-check", "Check", ["errors · freshness"], 36, 202, 174, 46, "row"),
    ("p_norm", "data", "ruler", "Normalise", ["UTC · units · per tola"], 222, 202, 174, 46, "row"),
    ("p_filter", "data", "filter", "Filter", ["dedupe · tag · relevance"], 408, 202, 176, 46, "row"),
    ("store", "data", "database", "Store", ["append-only · raw copies · available_at"], 36, 260, 268, 46, "row"),
    ("index", "data", "search", "Index", ["full-text · tags"], 316, 260, 128, 46, "row"),
    ("detector", "data", "radar", "Detector", ["moves · news"], 456, 260, 128, 46, "row"),
    ("memory", "know", "brain", "Memory & fact readers", ["prices · lessons · cases", "calls / snapshots · scores"], 646, 76, 166, 108, ""),
    ("registry", "know", "list-checks", "Registries", ["categories · metrics", "producers · rules"], 828, 76, 166, 108, ""),
    ("graph", "know", "network", "Knowledge graph", ["events · drivers", "→ what moves gold"], 646, 196, 166, 108, ""),
    ("context", "know", "layers", "Context builder", ["prompt pack · 2 stages", "hashed into snapshot"], 828, 196, 166, 108, ""),
    ("sched", "trig", "calendar-clock", "Scheduler", ["daily review", "after the fixing"], 1056, 76, 136, 108, ""),
    ("events", "trig", "zap", "Event triggers", ["sharp move · breaking", "news · wake-ups"], 1202, 76, 136, 108, ""),
    ("you", "trig", "smartphone", "You", ["Telegram commands", "approve · veto"], 1348, 76, 136, 108, ""),
    ("runner", "trig", "terminal", "Session runner", ["claude -p on your Max plan", "budget governor"], 1056, 214, 210, 92, ""),
    ("guard", "trig", "shield-check", "Guardrails", ["paper only · prices from tools", "write-once · no orders"], 1290, 214, 210, 92, ""),
    ("runlog", "rec", "scroll-text", "Run log", ["every ask, report, message", "and stamp · hash-chained"], 36, 436, 240, 84, ""),
    ("chain", "rec", "link", "Write-once records", ["predictions · snapshots · reports", "hashed · OpenTimestamps"], 288, 436, 240, 84, ""),
    ("archive", "rec", "archive", "Run archive", ["session transcripts kept", "for replay and training"], 36, 532, 240, 84, ""),
    ("health", "rec", "heart-pulse", "Heartbeat & backups", ["healthchecks.io alerts", "encrypted off-site backups"], 288, 532, 240, 84, ""),
    ("jev", "dec", "scale", "Decision model", ["Jev: yes/no stamps", "per scenario"], 956, 432, 150, 84, ""),
    ("checks", "dec", "crosshair", "Checks engine", ["stops · targets", "after-sale watch"], 1132, 432, 150, 84, ""),
    ("predict", "dec", "file-check", "Prediction", ["entry · target · stop", "snapshot · write-once"], 956, 540, 150, 84, ""),
    ("ledger", "dec", "wallet", "Paper ledger", ["fills at TT bar", "+ Rs 2,000 packing"], 1132, 540, 150, 84, ""),
    ("tg", "out", "send", "Telegram", ["reports · alerts"], 1340, 432, 150, 56, "row"),
    ("dash", "out", "layout-dashboard", "Dashboard", ["phone page"], 1340, 498, 150, 56, "row"),
    ("yourcall", "out", "user", "Your call", ["real buys: you"], 1340, 564, 150, 56, "row"),
    ("readers", "tool", "database", "Source readers", ["news · macro series", "calendar · videos"], 36, 742, 152, 104, ""),
    ("analysis", "tool", "chart-candlestick", "Analysis tools", ["candles · indicators", "patterns · chart image"], 198, 742, 152, 104, ""),
    ("workshop", "tool", "hammer", "Tool workshop", ["sandbox · tests", "your approval"], 360, 742, 154, 104, ""),
    ("s_news", "spec", "newspaper", "News", ["geopolitics", "breaking news", "crypto"], 586, 744, 99, 122, ""),
    ("s_voices", "spec", "megaphone", "Voices", ["YouTubers", "traders · banks", "track records"], 693, 744, 99, 122, ""),
    ("s_tech", "spec", "trending-up", "Technicals", ["candles", "patterns", "local + world"], 800, 744, 99, 122, ""),
    ("s_macro", "spec", "globe", "Macro", ["Fed · dollar", "inflation", "stocks · crypto"], 907, 744, 99, 122, ""),
    ("s_local", "spec", "store", "Local", ["Karachi fixing", "rupee · premium", "demand"], 1014, 744, 99, 122, ""),
    ("s_memory", "spec", "history", "Memory analyst", ["context on past calls · phase 4"], 586, 884, 262, 52, "row"),
    ("s_threads", "spec", "messages-square", "Threads", ["cross-questioned · this cycle only"], 856, 884, 257, 52, "row dashed"),
    ("score", "learn", "gauge", "Scoreboard", ["Brier · calibration", "P(E) vs climatology"], 1176, 742, 152, 104, ""),
    ("tracks", "learn", "badge-check", "Track records", ["every forecaster", "scored once"], 1340, 742, 152, 104, ""),
    ("trust", "learn", "sliders-horizontal", "Trust weights", ["who to trust in", "which situation"], 1176, 858, 152, 104, ""),
    ("harness", "learn", "flask-conical", "Harness", ["replay · regression", "training data"], 1340, 858, 152, 104, ""),
]
ORCH = dict(x=600, y=400, w=280, h=210)

# faint structural arrows (the architecture); live flows are drawn by the player on top
STATIC = [
    "M100,152 V158", "M240,152 V158", "M380,152 V158", "M520,152 V158",
    "M123,190 V198", "M210,225 H218", "M396,225 H404",
    "M496,248 V254 H170 V256", "M304,283 H312", "M444,283 H452",
    "M700,320 V396", "M1124,184 V210", "M1270,184 L1238,210", "M1416,184 V210", "M1266,260 H1286",
    "M1395,306 V340 H860 V396", "M600,505 H544", "M880,474 H952", "M880,582 H952", "M1106,582 H1128",
    "M1207,516 V536", "M1282,460 H1336", "M1282,547 H1336", "M1207,624 V684", "M1420,688 V634",
    "M640,610 V684", "M720,684 V614", "M530,800 H566", "M1500,720 H1522 V8 H990 V16",
]


def card_svg(c):
    cid, color, icon, title, sub, x, y, w, h, style = c
    dash = ' stroke-dasharray="5 4"' if "dashed" in style else ""
    out = [f'<g class="card node c-{color}" id="n-{cid}" data-id="{cid}">',
           f'<rect class="card-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="10"{dash}/>']
    if style == "bar":
        cy = y + h / 2
        out.append(f'<use href="#i-{icon}" class="ico" x="{x + 10}" y="{cy - 9}" width="18" height="18"/>')
        out.append(f'<text class="t-title" x="{x + 36}" y="{cy + 5}">{esc(title)}</text>')
        out.append(f'<text class="t-sub" x="{x + 90}" y="{cy + 4.5}">{esc(sub[0])}</text>')
    elif "row" in style:
        cy = y + h / 2
        out.append(f'<use href="#i-{icon}" class="ico" x="{x + 10}" y="{cy - 12}" width="24" height="24"/>')
        out.append(f'<text class="t-title" x="{x + 42}" y="{cy - 2}">{esc(title)}</text>')
        out.append(f'<text class="t-sub" x="{x + 42}" y="{cy + 13}">{esc(sub[0])}</text>')
    else:
        cx = x + w / 2
        compact = h < 100
        iy, isz, ty, sy = (y + 8, 24, y + 49, y + 64) if compact else (y + 12, 26, y + 58, y + 75)
        out.append(f'<use href="#i-{icon}" class="ico" x="{cx - isz / 2}" y="{iy}" width="{isz}" height="{isz}"/>')
        out.append(f'<text class="t-title" x="{cx}" y="{ty}" text-anchor="middle">{esc(title)}</text>')
        for n, line in enumerate(sub):
            out.append(f'<text class="t-sub" x="{cx}" y="{sy + n * 13.5}" text-anchor="middle">{esc(line)}</text>')
    # live badge, top right (filled in by the player)
    bx, by = (x + w - 8, y + (h - 16) / 2) if style == "bar" else (x + w - 6, y - 8)
    out.append(f'<g class="badge" data-badge="{cid}" transform="translate({bx},{by})" hidden>'
               f'<rect class="badge-box" x="-60" y="0" width="60" height="16" rx="8"/>'
               f'<text class="t-badge" x="-30" y="11.5" text-anchor="middle"></text></g>')
    out.append("</g>")
    return "".join(out)


def group_svg(g):
    key, title, sub, x, y, w, h, color = g
    return (f'<g class="group c-{color}" id="g-{key}">'
            f'<rect class="group-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
            f'<text class="t-group" x="{x + 16}" y="{y + 25}">{esc(title)}</text>'
            f'<text class="t-gsub" x="{x + 16}" y="{y + 40}">{esc(sub)}</text></g>')


def orch_svg():
    x, y, w, h = ORCH["x"], ORCH["y"], ORCH["w"], ORCH["h"]
    cx = x + w / 2
    return (f'<g class="orch node" id="n-orch" data-id="orch">'
            f'<rect class="orch-box card-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
            f'<circle class="orch-ring" cx="{cx}" cy="{y + 40}" r="25"/>'
            f'<use href="#i-refresh-cw" class="orch-ico" x="{cx - 14}" y="{y + 26}" width="28" height="28"/>'
            f'<text class="t-orch" x="{cx}" y="{y + 90}" text-anchor="middle">Orchestrator</text>'
            f'<text class="t-orch-sub" x="{cx}" y="{y + 108}" text-anchor="middle">the predictor · the master loop</text>'
            f'<text class="t-loop" x="{cx}" y="{y + 132}" text-anchor="middle">ask → digests → blind view → reveal</text>'
            f'<text class="t-loop" x="{cx}" y="{y + 148}" text-anchor="middle">→ question → reason → Jev → write</text>'
            f'<rect class="orch-status-box" x="{x + 14}" y="{y + h - 44}" width="{w - 28}" height="30" rx="8"/>'
            f'<text class="t-orch-status" id="orch-status" x="{cx}" y="{y + h - 24.5}" text-anchor="middle">waiting for a trigger</text>'
            f'<g class="badge" data-badge="orch" transform="translate({x + w - 10},{y - 8})" hidden>'
            f'<rect class="badge-box" x="-60" y="0" width="60" height="16" rx="8"/>'
            f'<text class="t-badge" x="-30" y="11.5" text-anchor="middle"></text></g></g>')


def band_svg():
    return ('<g class="band node" id="n-gateway" data-id="gateway"><rect class="band-box" x="772" y="642" width="358" height="30" rx="15"/>'
            '<text class="t-band" x="951" y="661.5" text-anchor="middle">MCP GATEWAY · ONE CONTRACT · Request → Report</text></g>'
            '<g><rect class="strip-box" x="36" y="862" width="478" height="108" rx="10"/>'
            '<text class="t-strip-h" x="50" y="884">OWNERS</text>'
            '<text class="t-strip" x="50" y="904">specialists  source readers · analysis · domain tools</text>'
            '<text class="t-strip" x="50" y="922">orchestrator cross-specialist tools nobody else owns,</text>'
            '<text class="t-strip" x="50" y="940">             e.g. remaining move after costs</text>'
            '<text class="t-strip" x="50" y="958">you          approve every new tool before it is used</text></g>')


icons = sorted({c[2] for c in CARDS} | {"refresh-cw"})
defs = "".join(symbol(n) for n in icons) + (
    '<marker id="arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
    '<path class="mk-static" d="M0,0 L10,5 L0,10 z"/></marker>'
    '<marker id="arrow-flow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
    '<path class="mk-flow" d="M0,0 L10,5 L0,10 z"/></marker>'
    '<marker id="arrow-reply" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
    '<path class="mk-reply" d="M0,0 L10,5 L0,10 z"/></marker>')
svg = (f'<svg id="map" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet" role="img" '
       f'aria-label="Animated map of one prediction cycle. The camera follows the run through the data, knowledge, specialist, '
       f'orchestrator, decision, record and learning layers; the panel beside it describes each step.">'
       f'<defs>{defs}</defs>'
       + "".join(group_svg(g) for g in GROUPS)
       + '<g class="static">' + "".join(f'<path d="{d}" marker-end="url(#arrow)"/>' for d in STATIC) + "</g>"
       + '<g id="flows"></g>'
       + band_svg() + orch_svg() + "".join(card_svg(c) for c in CARDS)
       + '<g id="flow-labels"></g></svg>')

ids = {c[0] for c in CARDS} | {"orch", "gateway"}
for n, s in enumerate(STEPS):
    for k in s.get("active", []) + [x for f in s.get("flows", []) for x in f[:2]] + list(s.get("set", {})):
        if k not in ids:
            raise SystemExit(f"step {n} ({s['title']}): unknown node {k}")

page = TEMPLATE.read_text().replace("<!--SVG-->", svg).replace("/*STEPS*/[]", json.dumps(STEPS, ensure_ascii=False))
OUT.write_text(page)
print("wrote", OUT, len(page), "bytes;", len(STEPS), "steps")
