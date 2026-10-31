"""Build the architecture-map page (HTML with one inline SVG) from a layout table."""
import html
import re
import sys
from pathlib import Path

ICONS = Path(sys.argv[1])
OUT = Path(sys.argv[2])

W, H = 1550, 1000


def esc(s):
    return html.escape(s, quote=True)


# ---------------------------------------------------------------- icons -> <symbol>
ALLOWED = {"path", "circle", "rect", "line", "polyline", "polygon", "ellipse"}


def symbol(name):
    raw = (ICONS / f"{name}.svg").read_text()
    body = re.search(r"<svg[^>]*>(.*)</svg>", raw, re.S).group(1)
    els = re.findall(r"<(\w+)([^>]*)/>", body)
    parts = []
    for tag, attrs in els:
        if tag not in ALLOWED:
            raise ValueError(f"{name}: unexpected <{tag}>")
        if re.search(r"on\w+=|href|style", attrs):
            raise ValueError(f"{name}: unexpected attribute")
        parts.append(f"<{tag} {' '.join(attrs.split())}/>")
    return (f'<symbol id="i-{name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round">{"".join(parts)}</symbol>')


# ---------------------------------------------------------------- layout
# groups: key, title, sub, x, y, w, h, color var, phase
GROUPS = [
    ("data", "DATA LAYER", "collect · store · never overwrite", 20, 20, 580, 300, "data", 1),
    ("know", "KNOWLEDGE LAYER", "what the agents read: exact facts and context", 630, 20, 380, 300, "know", 1),
    ("trig", "TRIGGER LAYER", "what starts a cycle, and the rules on it", 1040, 20, 460, 300, "trig", 1),
    ("rec", "RECORDS & OBSERVABILITY", "the system of record", 20, 380, 520, 250, "rec", 1),
    ("dec", "DECISION & EXECUTION", "paper only", 940, 380, 350, 250, "dec", 1),
    ("out", "OUTPUT", "to you", 1326, 380, 174, 250, "out", 1),
    ("tool", "SPECIALISTS' TOOLBOX", "the predictor calls these itself only in phases 1–2", 20, 688, 510, 300, "tool", 1),
    ("spec", "SPECIALIST LAYER", "each owns its categories, tools and cases · returns a Report", 570, 688, 560, 300, "spec", 3),
    ("learn", "LEARNING LAYER", "measure before trusting", 1160, 688, 340, 300, "learn", 1),
]

# cards: id, group-color, icon, title, sub lines, x, y, w, h, phase, badge (None|'yours'|'want'), style
CARDS = [
    # data
    ("prices", "data", "coins", "Gold prices", ["TT bar · Rawa", "spot · USD/PKR"], 36, 76, 128, 104, 1, "yours", ""),
    ("assoc", "data", "landmark", "Association rate", ["sarafa card", "+ press reader"], 176, 76, 128, 104, 1, "want", ""),
    ("newsrc", "data", "newspaper", "News & wires", ["BR · APP RSS", "GDELT search"], 316, 76, 128, 104, 1, "want", ""),
    ("voices", "data", "megaphone", "Voices & macro", ["YouTube · WhatsApp", "SBP · FRED · crypto"], 456, 76, 128, 104, 2, "want", ""),
    ("collect", "data", "timer", "Collectors", ["every 15–30 min · fail closed", "robots.txt and terms respected"], 36, 214, 260, 92, 1, None, ""),
    ("store", "data", "database", "Store", ["append-only · source and time", "on every value · available_at"], 324, 214, 260, 92, 1, None, ""),
    # knowledge
    # memory sits bottom-left, right above the "exact facts" arrow it feeds
    ("graph", "know", "network", "Knowledge graph", ["conflicts · banks · drivers", "→ what moves gold"], 646, 76, 166, 108, 5, None, ""),
    ("registry", "know", "list-checks", "Registries", ["categories · metrics", "sources · forecasters"], 828, 76, 166, 108, 1, None, ""),
    ("memory", "know", "brain", "Memory & fact readers", ["prices · lessons · cases", "calls / snapshots · store as-of"], 646, 196, 166, 108, 1, None, ""),
    ("context", "know", "layers", "Context builder", ["prompt pack · 2 stages", "hashed into snapshot"], 828, 196, 166, 108, 1, None, ""),
    # triggers
    ("sched", "trig", "calendar-clock", "Scheduler", ["daily review", "after the fixing"], 1056, 76, 136, 108, 1, None, ""),
    ("events", "trig", "zap", "Event triggers", ["sharp move · breaking", "news · wake-ups"], 1202, 76, 136, 108, 2, None, ""),
    ("you", "trig", "smartphone", "You", ["Telegram commands", "status · pause · veto"], 1348, 76, 136, 108, 1, None, ""),
    ("runner", "trig", "terminal", "Session runner", ["claude -p on your Max plan", "budget governor"], 1056, 214, 210, 92, 1, None, ""),
    ("guard", "trig", "shield-check", "Guardrails", ["paper only · prices from tools", "write-once · no orders"], 1290, 214, 210, 92, 1, None, ""),
    # tools
    ("readers", "tool", "rss", "Source readers", ["news · macro", "calendars · voices"], 36, 742, 152, 108, 1, None, ""),
    ("analysis", "tool", "chart-candlestick", "Analysis tools", ["candles · indicators", "patterns · chart image"], 198, 742, 152, 108, 2, "want", ""),
    ("workshop", "tool", "wrench", "Tool workshop", ["specialists build tools", "tests → your review"], 360, 742, 154, 108, 3, None, ""),
    # decision
    ("jev", "dec", "scale", "Decision model", ["Jev: yes/no stamps", "per scenario"], 956, 432, 150, 84, 5, None, ""),
    ("checks", "dec", "crosshair", "Checks engine", ["stops · targets", "after-sale watch"], 1132, 432, 150, 84, 1, None, ""),
    ("predict", "dec", "file-check", "Prediction", ["entry · target · stop · size", "snapshot · write-once"], 956, 540, 150, 84, 1, None, ""),
    ("ledger", "dec", "wallet", "Paper ledger", ["fills at TT bar", "+ Rs 2,000 packing"], 1132, 540, 150, 84, 2, None, ""),
    # output (row layout)
    ("tg", "out", "send", "Telegram", ["reports · alerts"], 1340, 432, 150, 56, 1, "want", "row"),
    ("dash", "out", "layout-dashboard", "Dashboard", ["phone page"], 1340, 498, 150, 56, 2, None, "row"),
    ("yourcall", "out", "user", "Your call", ["real buys: you"], 1340, 564, 150, 56, 1, None, "row"),
    # records
    ("runlog", "rec", "scroll-text", "Run log", ["every ask, report, message", "and stamp · hash-chained"], 36, 436, 240, 84, 1, None, ""),
    ("chain", "rec", "link", "Write-once records", ["predictions, reports, snapshots, cases", "hashed · OpenTimestamps"], 288, 436, 240, 84, 1, None, ""),
    ("archive", "rec", "archive", "Run archive", ["claude -p transcripts kept", "viewer optional (LangSmith)"], 36, 532, 240, 84, 1, None, ""),
    ("health", "rec", "heart-pulse", "Heartbeat & backups", ["healthchecks.io alerts", "GitHub pulls encrypted backups"], 288, 532, 240, 84, 1, None, ""),
    # specialists: a 4-column grid, 124 wide with 10 px gaps; the last slot holds the memory note
    ("s_news", "spec", "newspaper", "News", ["geopolitics", "breaking · crypto"], 586, 742, 124, 100, 3, None, ""),
    ("s_voices", "spec", "megaphone", "Market voices", ["YouTubers, traders", "with track records"], 720, 742, 124, 100, 3, None, ""),
    ("s_tech", "spec", "trending-up", "Technicals", ["candles & patterns", "local + world, days"], 854, 742, 124, 100, 3, None, ""),
    ("s_macro", "spec", "globe", "Macro", ["Fed · inflation", "dollar, over months"], 988, 742, 124, 100, 3, None, ""),
    ("s_local", "spec", "store", "Local market", ["Karachi fixing", "rupee · Eid demand"], 586, 856, 124, 100, 3, None, ""),
    ("s_memory", "spec", "history", "Memory analyst", ["past-call context", "post-mortems"], 720, 856, 124, 100, 4, None, ""),
    ("s_threads", "spec", "messages-square", "Threads", ["cross-questioned,", "this cycle only"], 854, 856, 124, 100, 4, None, "dashed"),
    # learning
    ("score", "learn", "gauge", "Scoreboard", ["Brier · calibration", "P(E) vs climatology"], 1176, 742, 152, 104, 1, None, ""),
    ("tracks", "learn", "badge-check", "Track records", ["every forecaster", "scored once"], 1340, 742, 152, 104, 3, None, ""),
    ("trust", "learn", "sliders-horizontal", "Trust weights", ["who to trust in", "which situation"], 1176, 858, 152, 104, 5, None, ""),
    ("harness", "learn", "flask-conical", "Harness", ["replay · regression", "training data"], 1340, 858, 152, 104, 5, None, ""),
]

# orchestrator (special card)
ORCH = dict(x=600, y=400, w=280, h=210)

# arrows: id, path d, kind (main|soft|loop), label, label x, y, anchor, phase, marker at start too?
ARROWS = [
    ("a_fetch", "M100,180 V197 M240,180 V197 M380,180 V197 M520,180 V197 M100,197 H520 M166,197 V210", "main", "fetch", 176, 210, "start", 1, False),
    ("a_append", "M296,260 H320", "main", "", 0, 0, "start", 1, False),
    ("a_read", "M454,306 V344 H10 V800 H16", "main", "read as of the cutoff", 232, 338, "middle", 1, False),
    ("a_ctx", "M700,320 V396", "soft", "context (blind stage first)", 708, 362, "start", 1, False),
    ("a_facts", "M660,320 V396", "main", "exact facts · all phases", 652, 362, "end", 1, False),
    ("a_t1", "M1124,184 V210", "main", "", 0, 0, "start", 1, False),
    ("a_t2", "M1270,184 L1238,210", "main", "", 0, 0, "start", 2, False),
    ("a_t3", "M1416,184 V210", "main", "commands", 1424, 202, "start", 1, False),
    ("a_t45", "M1266,260 H1286", "main", "", 0, 0, "start", 1, False),
    ("a_start", "M1395,306 V340 H860 V396", "main", "starts a cycle · cutoff fixed", 1130, 334, "middle", 1, False),
    ("a_jev", "M880,474 H952", "main", "stamps", 916, 466, "middle", 5, True),
    ("a_write", "M880,582 H952", "main", "writes", 916, 574, "middle", 1, False),
    ("a_order", "M1106,582 H1128", "main", "", 0, 0, "start", 2, False),
    ("a_exit", "M1207,516 V536", "main", "exits", 1215, 530, "start", 2, False),
    ("a_alerts", "M1282,460 H1336", "main", "alerts", 1304, 452, "middle", 1, False),
    ("a_pnl", "M1282,547 H1336", "main", "P&L", 1304, 539, "middle", 2, False),
    ("a_outcomes", "M1207,624 V684", "main", "outcomes", 1215, 660, "start", 1, False),
    ("a_scores", "M1420,688 V634", "soft", "scores", 1428, 664, "start", 2, False),
    ("a_learnloop", "M1500,720 H1522 V8 H990 V16", "loop", "", 0, 0, "middle", 1, False),
    ("a_spec_down", "M640,610 V684", "main", "ask", 632, 652, "end", 3, False),
    ("a_spec_up", "M720,684 V614", "main", "digest", 728, 652, "start", 3, False),
    ("a_log", "M600,505 H544", "soft", "logged", 572, 497, "middle", 1, False),
    ("a_direct", "M612,610 V650 H300 V684", "main", "phases 1–2: the predictor calls source readers and analysis tools itself", 420, 644, "middle", "until-2", True),
    ("a_uses", "M530,800 H566", "main", "calls", 548, 792, "middle", 3, True),
]

# contract band
BAND = dict(x=570, y=640, w=560, h=0)

GROUP_FILL = {}


def text_width(s, size, bold=False):
    return len(s) * size * (0.6 if bold else 0.54)


problems = []


def card_svg(c):
    cid, color, icon, title, sub, x, y, w, h, phase, badge, style = c
    out = [f'<g class="card c-{color} ph-{phase}" data-id="{cid}">']
    dash = ' stroke-dasharray="5 4"' if style == "dashed" else ""
    out.append(f'<rect class="card-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="10"{dash}/>')
    if style == "row":
        out.append(f'<use href="#i-{icon}" class="ico" x="{x + 10}" y="{y + 16}" width="24" height="24"/>')
        out.append(f'<text class="t-title" x="{x + 42}" y="{y + 25}">{esc(title)}</text>')
        out.append(f'<text class="t-sub" x="{x + 42}" y="{y + 42}">{esc(sub[0])}</text>')
    else:
        cx = x + w / 2
        compact = h < 96
        iy, isz, ty, sy = (y + 8, 24, y + 49, y + 64) if compact else (y + 12, 26, y + 58, y + 75)
        out.append(f'<use href="#i-{icon}" class="ico" x="{cx - isz / 2}" y="{iy}" width="{isz}" height="{isz}"/>')
        out.append(f'<text class="t-title" x="{cx}" y="{ty}" text-anchor="middle">{esc(title)}</text>')
        for n, line in enumerate(sub):
            out.append(f'<text class="t-sub" x="{cx}" y="{sy + n * 13.5}" text-anchor="middle">{esc(line)}</text>')
    # phase chip: top right (bottom right on row cards, where the title runs long)
    chx, chy = (x + w - 30, y + h - 21) if style == "row" else (x + w - 30, y + 8)
    out.append(f'<rect class="chip chip-p{phase}" x="{chx}" y="{chy}" width="22" height="14" rx="7"/>')
    out.append(f'<text class="t-chip chip-t{phase}" x="{chx + 11}" y="{chy + 10.5}" text-anchor="middle">P{phase}</text>')
    bx = x + w - 16 if style == "row" else x + 15
    if badge == "yours":
        out.append(f'<circle class="badge-yours" cx="{bx}" cy="{y + 15}" r="7"/>'
                   f'<path class="badge-tick" d="M{bx - 3.5},{y + 15} l2.5,2.5 l4.5,-5"/>')
    elif badge == "want":
        out.append(f'<path class="badge-want" d="M{bx},{y + 8} l7,7 l-7,7 l-7,-7 z"/>')
    out.append("</g>")
    return "".join(out)


def group_svg(g):
    key, title, sub, x, y, w, h, color, phase = g
    return (f'<g class="group c-{color} ph-{phase}">'
            f'<rect class="group-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
            f'<text class="t-group" x="{x + 16}" y="{y + 28}">{esc(title)}</text>'
            f'<text class="t-gsub" x="{x + 16}" y="{y + 44}">{esc(sub)}</text></g>')


def arrow_svg(a):
    aid, d, kind, label, lx, ly, anchor, phase, both = a
    start = ' marker-start="url(#arrow-start)"' if both else ""
    marker = "arrow-soft" if kind == "soft" else ("arrow-loop" if kind == "loop" else "arrow")
    pcls = f"ph-{phase}" if isinstance(phase, int) else phase
    out = [f'<g class="arr arr-{kind} {pcls}">',
           f'<path d="{d}" marker-end="url(#{marker})"{start}/>']
    if label:
        out.append(f'<text class="t-arrow" x="{lx}" y="{ly}" text-anchor="{anchor}">{esc(label)}</text>')
    out.append("</g>")
    return "".join(out)


def orch_svg():
    x, y, w, h = ORCH["x"], ORCH["y"], ORCH["w"], ORCH["h"]
    cx = x + w / 2
    chips = [("P1", "one agent"), ("P3", "+ specialists"), ("P4", "+ threads"), ("P5", "+ Jev")]
    cw = (w - 24 - 3 * 6) / 4
    chip_svg = []
    for n, (p, t) in enumerate(chips):
        chx = x + 12 + n * (cw + 6)
        ph = p[1]
        chip_svg.append(f'<g class="ph-{ph}"><rect class="orch-chip" x="{chx:.1f}" y="{y + h - 42}" width="{cw:.1f}" height="30" rx="8"/>'
                        f'<text class="t-ochip-p" x="{chx + cw / 2:.1f}" y="{y + h - 30}" text-anchor="middle">{p}</text>'
                        f'<text class="t-ochip" x="{chx + cw / 2:.1f}" y="{y + h - 18}" text-anchor="middle">{esc(t)}</text></g>')
    return (f'<g class="orch">'
            f'<rect class="orch-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="16"/>'
            f'<circle class="orch-ring" cx="{cx}" cy="{y + 36}" r="25"/>'
            f'<use href="#i-refresh-cw" class="orch-ico" x="{cx - 14}" y="{y + 22}" width="28" height="28"/>'
            f'<text class="t-orch" x="{cx}" y="{y + 84}" text-anchor="middle">Predictor → Orchestrator</text>'
            f'<text class="t-orch-sub" x="{cx}" y="{y + 101}" text-anchor="middle">one name all the way · the master loop</text>'
            f'<text class="t-loop" x="{cx}" y="{y + 122}" text-anchor="middle">ask → digests → blind view → reveal</text>'
            f'<text class="t-loop" x="{cx}" y="{y + 137}" text-anchor="middle">→ cross-question → Jev → write</text>'
            # the one tool it owns (Idea 7): cross-specialist, built in the workshop, locked until the blind view
            f'<text class="t-otool ph-3" x="{cx}" y="{y + 156}" text-anchor="middle">its own tool (P3): remaining move after costs</text>'
            + "".join(chip_svg) + "</g>")


def memo_svg():
    """The specialists' own memory (research 10 §5): a note in the free slot of the specialist grid."""
    x, y, w, h = 988, 856, 124, 100
    lines = ["write-once block", "in each Report", "surface or deep", "pass each run"]
    return (f'<g class="memo ph-3"><rect class="strip-box" x="{x}" y="{y}" width="{w}" height="{h}" rx="10"/>'
            f'<text class="t-memo-h" x="{x + 12}" y="{y + 22}">OWN MEMORY</text>'
            # phase chip bottom right, as on the row cards, so the heading has room
            f'<rect class="chip chip-p3" x="{x + w - 30}" y="{y + h - 21}" width="22" height="14" rx="7"/>'
            f'<text class="t-chip chip-t3" x="{x + w - 19}" y="{y + h - 10.5}" text-anchor="middle">P3</text>'
            + "".join(f'<text class="t-sub" x="{x + 12}" y="{y + 42 + n * 15}">{esc(t)}</text>' for n, t in enumerate(lines))
            + "</g>")


def band_svg():
    return ('<g class="band ph-1"><rect class="band-box" x="772" y="642" width="358" height="30" rx="15"/>'
            '<text class="t-band" x="951" y="661.5" text-anchor="middle">MCP GATEWAY · ONE CONTRACT · Request → Report</text></g>'
            '<g class="ph-1"><rect class="strip-box" x="36" y="866" width="478" height="104" rx="10"/>'
            '<text class="t-strip-h" x="50" y="888">INSIDE THE TOOLBOX</text>'
            '<text class="t-strip" x="50" y="908">readers  news · series · calendar · videos</text>'
            '<text class="t-strip" x="50" y="926">analysis candles · indicators · patterns · chart</text>'
            '<text class="t-strip" x="50" y="944">         volatility · cost calculator</text>'
            '<text class="t-strip" x="50" y="962">built    one owner each · you approve first</text></g>'
            '<g class="arr arr-loop ph-1"><text class="t-loop-label" transform="rotate(-90 1541 360)" x="1541" y="360" '
            'text-anchor="middle">learning loop · approved lessons and trust weights</text></g>')


icon_names = sorted({c[2] for c in CARDS} | {"refresh-cw"})
defs = "".join(symbol(n) for n in icon_names)
markers = (
    '<marker id="arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
    '<path class="mk-main" d="M0,0 L10,5 L0,10 z"/></marker>'
    '<marker id="arrow-start" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
    '<path class="mk-main" d="M0,0 L10,5 L0,10 z"/></marker>'
    '<marker id="arrow-soft" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
    '<path class="mk-soft" d="M0,0 L10,5 L0,10 z"/></marker>'
    '<marker id="arrow-loop" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
    '<path class="mk-loop" d="M0,0 L10,5 L0,10 z"/></marker>'
)

svg = (f'<svg id="map" data-show="5" viewBox="0 0 {W} {H}" role="img" aria-label="Architecture map of the gold paper-trading system: '
       f'collectors fill an append-only store; a scheduler or event starts a cycle; the orchestrator reads exact facts in every phase '
       f'and a two-stage context, writes a blind view first, asks tools and specialist agents (a memory analyst from phase 4) through '
       f'one contract; from phase 3 specialists open cases on slow-burning events, code measures the move since each opened, and '
       f'the orchestrator sees open cases only after its blind view and owns one tool for the move left after costs; '
       f'it asks the Jev decision model for stamps, writes a prediction with its snapshot; a paper ledger and checks '
       f'engine produce outcomes; the learning layer scores everything and feeds lessons and trust weights back.">'
       f'<defs>{defs}{markers}</defs>'
       + "".join(group_svg(g) for g in GROUPS)
       + band_svg()
       + "".join(arrow_svg(a) for a in ARROWS)
       + orch_svg()
       + memo_svg()
       + "".join(card_svg(c) for c in CARDS)
       + "</svg>")


page = Path(sys.argv[3]).read_text().replace("<!--SVG-->", svg)
OUT.write_text(page)
print("wrote", OUT, len(page), "bytes;", len(CARDS), "cards;", len(ARROWS), "arrows")
