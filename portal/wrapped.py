"""AF Wrapped: turn one user's precomputed record into a list of story cards.

The data file is built offline by ``wrapped2026/scripts/build_wrapped.py`` (see
``wrapped2026/DESIGN.md``). This module only reads it and decides what to say:
no network, no Flask imports, so it can be unit-tested and previewed on its own.

A card is a dict::

    {"id", "label",          # second line of the plot label, top left
     "headline",             # the one thing the card says (Markup)
     "lines": [Markup],      # supporting sentences
     "figure": Markup|None,  # inline SVG
     "stats": [(key, value)],# ROOT-style stats box, top right
     "note": str|None}       # small print: coverage, assumptions

Blocks a user has no data for produce no card.
"""

import json
import math
import os

from markupsafe import Markup, escape

MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
FULL_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
SUPERSCRIPT = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# plot inks: the ROOT defaults physicists see every day
INK = "#000"
BLUE = "#2f5fd0"
RED = "#d0312d"
GREEN = "#00c000"  # the 1 sigma band
YELLOW = "#ffd500"  # the 2 sigma band
GREY = "#8a8f98"

_cache = {"path": None, "mtime": None, "data": None}


def load(path):
    """Load the wrapped JSON, re-reading only when the file changes."""
    mtime = os.path.getmtime(path)
    if _cache["path"] != path or _cache["mtime"] != mtime:
        with open(path) as f:
            _cache.update(path=path, mtime=mtime, data=json.load(f))
    return _cache["data"]


# --------------------------------------------------------------------------
# formatting
def num(x, digits=0):
    """1234567 -> '1,234,567'."""
    if x is None:
        return "–"
    return f"{x:,.{digits}f}"


def short(x):
    """12879749 -> '12.9 million'; small numbers stay exact."""
    if x is None:
        return "–"
    ax = abs(x)
    if ax >= 1e15:
        mant, exp = f"{x:.1e}".split("e")
        return f"{mant}×10{str(int(exp)).translate(SUPERSCRIPT)}"
    for limit, name in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if ax >= limit:
            return f"{x / limit:.3g} {name}"
    if ax >= 100 or float(x).is_integer():
        return num(round(x))
    return f"{x:.3g}"


def compact(x):
    """Axis labels: 63296 -> '63k', 1024682 -> '1.0M'."""
    for limit, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= limit:
            return (
                f"{x / limit:.2g}{unit}"
                if abs(x) < 10 * limit
                else f"{x / limit:.0f}{unit}"
            )
    return f"{x:.3g}"


def day(iso):
    """'2026-10-19' -> 'October 19'."""
    try:
        return f"{FULL_MONTHS[int(iso[5:7]) - 1]} {int(iso[8:10])}"
    except (TypeError, ValueError, IndexError):
        return iso or "–"


def size(nbytes):
    """Bytes -> '2.6 TB'."""
    if not nbytes:
        return "0 GB"
    for unit, scale in (
        ("PB", 1e15),
        ("TB", 1e12),
        ("GB", 1e9),
        ("MB", 1e6),
        ("kB", 1e3),
    ):
        if abs(nbytes) >= scale:
            return f"{nbytes / scale:.3g} {unit}"
    return f"{nbytes:.0f} bytes"


def counted(n, singular, plural=None):
    """The right form of a counted word: counted(1, 'job') -> 'job'."""
    return singular if n == 1 else (plural or singular + "s")


def hour_label(h):
    return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"


def b(text):
    return Markup("<b>{}</b>").format(text)


def say(template, **kw):
    """Format a sentence; values are escaped, numbers arrive already formatted."""
    return Markup(template).format(**kw)


def rank_phrase(entry, group):
    """'#7 of 331 batch users.' near the top, a percentile otherwise."""
    if not entry:
        return None
    if entry.get("show") == "rank":
        return say(
            "<b>#{r}</b> of {n} {group}.",
            r=entry["rank"],
            n=num(entry["of"]),
            group=group,
        )
    return say(
        "Top <b>{p}%</b> of {n} {group}.",
        p=entry["top_percent"],
        n=num(entry["of"]),
        group=group,
    )


# --------------------------------------------------------------------------
# figures (inline SVG, drawn the way a ROOT canvas would)
def _svg(w, h, body, title):
    return Markup(
        f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{escape(title)}" '
        f'xmlns="http://www.w3.org/2000/svg">{body}</svg>'
    )


def _frame(x0, y0, x1, y1, nx=0):
    """Axis box with inward ticks on all four sides."""
    out = [
        f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="none" stroke="{INK}" stroke-width="1.2"/>'
    ]
    for i in range(1, nx):
        x = x0 + (x1 - x0) * i / nx
        out.append(
            f'<path d="M{x:.1f} {y1}v-6M{x:.1f} {y0}v6" stroke="{INK}" stroke-width="1"/>'
        )
    for i in range(1, 5):
        y = y0 + (y1 - y0) * i / 5
        out.append(
            f'<path d="M{x0} {y:.1f}h6M{x1} {y:.1f}h-6" stroke="{INK}" stroke-width="1"/>'
        )
    return "".join(out)


def histogram(values, labels, title, ytitle, label_every=1, w=560, h=250):
    """Filled step histogram with data points and sqrt(N) error bars."""
    x0, y0, x1, y1 = 46, 14, w - 10, h - 34
    top = max(values) or 1
    n = len(values)
    bw = (x1 - x0) / n
    scale = (y1 - y0) / (top * 1.25)
    path = [f"M{x0} {y1}"]
    pts = []
    for i, v in enumerate(values):
        y = y1 - v * scale
        path.append(f"V{y:.1f}H{x0 + (i + 1) * bw:.1f}")
        if v > 0:
            cx = x0 + (i + 0.5) * bw
            err = min(math.sqrt(v) * scale, 14)
            err = max(err, 2.5)
            pts.append(
                f'<path d="M{cx:.1f} {y - err:.1f}V{y + err:.1f}" stroke="{INK}" stroke-width="1.2"/>'
                f'<circle cx="{cx:.1f}" cy="{y:.1f}" r="2.8" fill="{INK}"/>'
            )
    path.append(f"V{y1}Z")
    ticks = "".join(
        f'<text x="{x0 + (i + 0.5) * bw:.1f}" y="{y1 + 16}" text-anchor="middle">{escape(labels[i])}</text>'
        for i in range(n)
        if i % label_every == 0
    )
    body = (
        f'<path class="wr-grow-y" d="{"".join(path)}" fill="{YELLOW}" stroke="{INK}" stroke-width="1.2" stroke-linejoin="miter"/>'
        + f'<g class="wr-fade">{"".join(pts)}</g>'
        + _frame(x0, y0, x1, y1, n)
        + f'<g font-size="12" fill="{INK}">{ticks}'
        f'<text x="{x0 - 6}" y="{y1 - top * scale + 4:.1f}" text-anchor="end">{escape(compact(top))}</text>'
        f'<text x="{x0 - 6}" y="{y1}" text-anchor="end">0</text>'
        f'<text transform="translate(13 {(y0 + y1) / 2:.0f}) rotate(-90)" text-anchor="middle">{escape(ytitle)}</text></g>'
    )
    return _svg(w, h, body, title)


def event_display(hours, months, title, s=380):
    """The year as a transverse event display.

    Calorimeter towers around the outside are activity by hour of day (midnight
    at the top, clockwise). The twelve tracks in the inner detector are months:
    January points to 12 o'clock, then clockwise, each as long as that month
    was busy. Month initials sit on the outer tracker layer.
    """
    c = s / 2
    r_in, r_cal = s * 0.19, s * 0.255
    out = [
        f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="{GREY}" stroke-width="1"/>'
        for r in (s * 0.065, s * 0.13, r_in)
    ]
    out.append(
        f'<circle cx="{c}" cy="{c}" r="{r_cal}" fill="none" stroke="{INK}" stroke-width="1.5"/>'
    )
    hmax = max(hours) or 1
    for i, v in enumerate(hours):
        if v <= 0:
            continue
        a0 = 2 * math.pi * i / 24 - math.pi / 2
        a1 = 2 * math.pi * (i + 1) / 24 - math.pi / 2
        r1 = r_cal + 3 + (s * 0.12) * v / hmax
        p = [
            (r_cal + 3, a0 + 0.02),
            (r1, a0 + 0.02),
            (r1, a1 - 0.02),
            (r_cal + 3, a1 - 0.02),
        ]
        d = (
            "M"
            + "L".join(
                f"{c + r * math.cos(a):.1f} {c + r * math.sin(a):.1f}" for r, a in p
            )
            + "Z"
        )
        out.append(
            f'<path class="wr-pop" style="--i:{i}" d="{d}" fill="{YELLOW}" stroke="{INK}" stroke-width="1"/>'
        )
    mmax = max(months) or 1
    for i, v in enumerate(months):
        a = 2 * math.pi * i / 12 - math.pi / 2
        lx, ly = (
            c + (r_in + s * 0.035) * math.cos(a),
            c + (r_in + s * 0.035) * math.sin(a),
        )
        out.append(
            f'<text x="{lx:.1f}" y="{ly + 4:.1f}" text-anchor="middle" font-size="11" fill="{INK}">{MONTHS[i][0]}</text>'
        )
        if v <= 0:
            continue
        length = (r_in - 4) * (0.12 + 0.88 * v / mmax)
        ex, ey = c + length * math.cos(a), c + length * math.sin(a)
        qx, qy = (
            c + length * 0.5 * math.cos(a - 0.22),
            c + length * 0.5 * math.sin(a - 0.22),
        )
        out.append(
            f'<path class="wr-draw" pathLength="1" style="--i:{i}" d="M{c} {c}Q{qx:.1f} {qy:.1f} {ex:.1f} {ey:.1f}" fill="none" stroke="{BLUE}" stroke-width="2.2"/>'
        )
    for hlabel, i in (("midnight", 0), ("6 am", 6), ("noon", 12), ("6 pm", 18)):
        a = 2 * math.pi * i / 24 - math.pi / 2
        r = r_cal + s * 0.165
        x, anchor = c + r * math.cos(a), "middle"
        if i == 6:
            x, anchor = s - 2, "end"
        elif i == 18:
            x, anchor = 2, "start"
        out.append(
            f'<text x="{x:.1f}" y="{c + r * math.sin(a) + 4:.1f}" text-anchor="{anchor}" font-size="12" fill="{INK}">{hlabel}</text>'
        )
    return _svg(s, s, "".join(out), title)


def flight(trips, title, w=560, h=230):
    """Chicago to CERN and back, as a great-circle doodle."""
    x0, x1, y = 70, w - 70, 170
    out = [
        f'<path class="wr-fade" d="M{x0} {y}Q{w / 2} {-40} {x1} {y}" fill="none" stroke="{INK}" stroke-width="1.5" stroke-dasharray="7 5"/>',
        f'<path d="M{x1} {y}Q{w / 2} {40} {x0} {y}" fill="none" stroke="{GREY}" stroke-width="1.2" stroke-dasharray="3 5"/>',
        f'<circle cx="{x0}" cy="{y}" r="6" fill="{INK}"/><circle cx="{x1}" cy="{y}" r="6" fill="{INK}"/>',
        f'<text x="{x0}" y="{y + 26}" text-anchor="middle" font-size="15">Chicago</text>',
        f'<text x="{x1}" y="{y + 26}" text-anchor="middle" font-size="15">CERN</text>',
        # a small plane at the top of the arc, nose pointing east
        (
            f'<g class="wr-plane" transform="translate({w / 2} 64)"><path d="M-26 0L18 -5L28 0L18 5Z" fill="{YELLOW}" stroke="{INK}" stroke-width="1.4"/>'
            f'<path d="M-2 -3L-14 -22L-6 -22L8 -4Z M-2 3L-14 22L-6 22L8 4Z M-24 -1L-31 -11L-26 -11L-19 -1Z" fill="{YELLOW}" stroke="{INK}" stroke-width="1.4" stroke-linejoin="round"/></g>'
        ),
        f'<text x="{w / 2}" y="{y - 26}" text-anchor="middle" font-size="22" font-weight="700">× {escape(short(trips))}</text>',
    ]
    return _svg(w, h, "".join(out), title)


def collision(title, s=300):
    """Two beams meet in the middle of a detector."""
    c = s / 2
    out = [
        f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="{GREY}" stroke-width="1"/>'
        for r in (s * 0.2, s * 0.32)
    ]
    out.append(
        f'<circle cx="{c}" cy="{c}" r="{s * 0.44}" fill="none" stroke="{INK}" stroke-width="1.5"/>'
    )
    # deterministic spray of tracks
    for k in range(17):
        a = 0.37 + k * 2.399963  # golden angle
        length = s * (0.16 + 0.26 * ((k * 7) % 10) / 10)
        bend = 0.35 if k % 2 else -0.35
        ex, ey = c + length * math.cos(a), c + length * math.sin(a)
        qx, qy = (
            c + length * 0.55 * math.cos(a + bend),
            c + length * 0.55 * math.sin(a + bend),
        )
        colour = (BLUE, RED, INK)[k % 3]
        out.append(
            f'<path class="wr-draw" pathLength="1" style="--i:{k % 6}" d="M{c} {c}Q{qx:.1f} {qy:.1f} {ex:.1f} {ey:.1f}" fill="none" stroke="{colour}" stroke-width="1.8"/>'
        )
    for a in (0.9, 4.1):  # two calorimeter deposits
        d = [
            (s * 0.445, a - 0.09),
            (s * 0.5, a - 0.09),
            (s * 0.5, a + 0.09),
            (s * 0.445, a + 0.09),
        ]
        out.append(
            '<path d="M'
            + "L".join(
                f"{c + r * math.cos(t):.1f} {c + r * math.sin(t):.1f}" for r, t in d
            )
            + f'Z" fill="{YELLOW}" stroke="{INK}"/>'
        )
    out.append(f'<circle cx="{c}" cy="{c}" r="4" fill="{INK}"/>')
    return _svg(s, s, "".join(out), title)


def chip(model, sub, title, w=300, h=300):
    """A generic processor package with the model name printed on the lid."""
    out = []
    lights = (RED, GREEN, YELLOW, BLUE)
    n = 0
    for i in range(9):
        t = 62 + i * 22
        for d in (
            f"M{t} 22v22",
            f"M{t} {h - 44}v22",
            f"M22 {t}h22",
            f"M{w - 44} {t}h22",
        ):
            # deterministic "random" colour, delay and tempo per pin
            k = (n * 7 + i * 3) % 11
            out.append(
                f'<path class="wr-blink" style="--c:{lights[(n + i) % 4]};--d:{k * 0.17:.2f}s;--t:{1.1 + (k % 5) * 0.23:.2f}s" d="{d}" stroke="{INK}" stroke-width="5"/>'
            )
            n += 1
    out.append(
        f'<rect x="44" y="44" width="{w - 88}" height="{h - 88}" fill="#e9ecf0" stroke="{INK}" stroke-width="2"/>'
    )
    out.append(
        f'<rect x="64" y="64" width="{w - 128}" height="{h - 128}" fill="#fff" stroke="{INK}" stroke-width="1.5"/>'
    )
    out.append(f'<circle cx="76" cy="76" r="4" fill="{INK}"/>')
    words, lines, cur = str(model).split(), [], ""
    for word in words:
        if len(cur) + len(word) + 1 > 15 and cur:
            lines.append(cur)
            cur = word
        else:
            cur = (cur + " " + word).strip()
    lines.append(cur)
    y = h / 2 - 9 * (len(lines) - 1) - 6
    for line in lines[:4]:
        out.append(
            f'<text x="{w / 2}" y="{y:.0f}" text-anchor="middle" font-size="17" font-weight="700">{escape(line)}</text>'
        )
        y += 21
    out.append(
        f'<text x="{w / 2}" y="{y + 4:.0f}" text-anchor="middle" font-size="13">{escape(sub)}</text>'
    )
    return _svg(w, h, "".join(out), title)


def terminal(lines, title, w=560):
    """A terminal window; the one place a monospace face belongs."""
    h = 58 + 26 * len(lines)
    out = [
        f'<rect x="1" y="1" width="{w - 2}" height="{h - 2}" fill="#fff" stroke="{INK}" stroke-width="2"/>',
        f'<path d="M1 30H{w - 1}" stroke="{INK}" stroke-width="2"/>',
        f'<circle cx="18" cy="16" r="5" fill="{RED}" stroke="{INK}"/><circle cx="36" cy="16" r="5" fill="{YELLOW}" stroke="{INK}"/><circle cx="54" cy="16" r="5" fill="{GREEN}" stroke="{INK}"/>',
    ]
    for i, line in enumerate(lines):
        weight = "700" if line.startswith("$") else "400"
        out.append(
            f'<text class="wr-fade" style="--i:{i * 5}" x="18" y="{58 + 26 * i}" font-family="ui-monospace, Menlo, Consolas, monospace" font-size="16" font-weight="{weight}" xml:space="preserve">{escape(line)}</text>'
        )
    return _svg(w, h, "".join(out), title)


def chocolate(bars_n, title, w=420, h=250):
    """A bar of milk chocolate, one corner already missing."""
    brown, dark = "#7b4a2d", "#4e2c18"
    cols, rows, sq = 6, 4, 46
    x0, y0 = 20, 16
    out = [
        f'<rect x="{x0 - 6}" y="{y0 - 6}" width="{cols * sq + 12}" height="{rows * sq + 12}" fill="{dark}" stroke="{INK}" stroke-width="1.5"/>'
    ]
    for r in range(rows):
        for col in range(cols):
            x, y = x0 + col * sq, y0 + r * sq
            out.append(
                f'<rect class="wr-pop" style="--i:{r * cols + col}" x="{x + 3}" y="{y + 3}" width="{sq - 6}" height="{sq - 6}" fill="{brown}" stroke="{INK}" stroke-width="1"/>'
            )
            out.append(
                f'<path d="M{x + 9} {y + sq - 10}V{y + 9}H{x + sq - 10}" fill="none" stroke="#a9744f" stroke-width="2"/>'
            )
    # a bite out of the top right corner: one big arc with tooth marks, plus crumbs
    bx, by = x0 + cols * sq + 6, y0 - 6
    teeth = [
        (bx - 58, by + 8, 17),
        (bx - 46, by + 34, 16),
        (bx - 22, by + 52, 16),
        (bx + 2, by + 60, 15),
    ]
    bite = f'<circle cx="{bx}" cy="{by}" r="50" fill="#fff"/>' + "".join(
        f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="#fff"/>' for cx, cy, rr in teeth
    )
    out.append(f'<g class="wr-fade" style="--i:22">{bite}')
    for cx, cy, rr in (
        (bx - 6, by + 88, 3.5),
        (bx + 14, by + 76, 2.5),
        (bx + 4, by + 104, 2),
    ):
        out.append(
            f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="{brown}" stroke="{INK}" stroke-width="0.8"/>'
        )
    out.append("</g>")
    out.append(
        f'<text x="{x0 + cols * sq + 24}" y="{y0 + rows * sq / 2 + 9}" font-size="26" font-weight="700">× {escape(short(bars_n))}</text>'
    )
    return _svg(w + 110, h - 40, "".join(out), title)


def gauge(frac, left, right, title, w=560, h=96):
    """How full a quota is."""
    frac = max(0.0, min(1.0, frac))
    colour = RED if frac >= 0.9 else YELLOW
    out = [
        f'<rect x="1" y="20" width="{w - 2}" height="34" fill="#fff" stroke="{INK}" stroke-width="1.5"/>',
        f'<rect class="wr-grow-x" x="1" y="20" width="{(w - 2) * frac:.1f}" height="34" fill="{colour}" stroke="{INK}" stroke-width="1.5"/>',
        f'<text x="1" y="78" font-size="15">{escape(left)}</text>',
        f'<text x="{w - 1}" y="78" font-size="15" text-anchor="end">{escape(right)}</text>',
    ]
    for i in range(1, 10):
        out.append(f'<path d="M{1 + (w - 2) * i / 10:.1f} 54v-7" stroke="{INK}"/>')
    return _svg(w, h, "".join(out), title)


def stacked(parts, title, w=560, h=86):
    """One horizontal bar split into labelled parts: [(label, value, colour)]."""
    total = sum(v for _, v, _ in parts) or 1
    x, out = 1.0, []
    for label, v, colour in parts:
        bw = (w - 2) * v / total
        if bw <= 0:
            continue
        out.append(
            f'<rect class="wr-grow-x" style="--i:{len(out)}" x="{x:.1f}" y="1" width="{bw:.1f}" height="38" fill="{colour}" stroke="{INK}" stroke-width="1.2"/>'
        )
        x += bw
    lx = 1
    for label, v, colour in parts:
        txt = f"{label} {100 * v / total:.0f}%"
        out.append(
            f'<rect x="{lx}" y="56" width="12" height="12" fill="{colour}" stroke="{INK}"/>'
            f'<text x="{lx + 18}" y="67" font-size="13" fill="{INK}">{escape(txt)}</text>'
        )
        lx += 30 + 7.4 * len(txt)
    return _svg(w, h, "".join(out), title)


def significance(sigma, title, w=560, h=110):
    """Where a success rate sits on the road to 5 sigma, bands included."""
    x0, x1, y = 20, w - 20, 44
    px = lambda s: x0 + (x1 - x0) * min(s, 5.4) / 5.5
    out = [
        f'<rect x="{px(0):.1f}" y="{y - 16}" width="{px(2) - px(0):.1f}" height="32" fill="{YELLOW}"/>',
        f'<rect x="{px(0):.1f}" y="{y - 16}" width="{px(1) - px(0):.1f}" height="32" fill="{GREEN}"/>',
        f'<path d="M{x0} {y}H{x1}" stroke="{INK}" stroke-width="1.2"/>',
    ]
    for s_ in range(6):
        out.append(
            f'<path d="M{px(s_):.1f} {y - 5}v10" stroke="{INK}"/><text x="{px(s_):.1f}" y="{y + 34}" text-anchor="middle" font-size="12">{s_}σ</text>'
        )
    for s_, name in ((3, "evidence"), (5, "discovery")):
        out.append(
            f'<path d="M{px(s_):.1f} {y - 26}V{y + 16}" stroke="{RED}" stroke-dasharray="4 3" stroke-width="1.4"/>'
            f'<text x="{px(s_):.1f}" y="{y - 30}" text-anchor="middle" font-size="12" fill="{RED}">{name}</text>'
        )
    out.append(
        f'<circle class="wr-wiggle" style="--from:{px(0) - px(sigma):.0f}px" cx="{px(sigma):.1f}" cy="{y}" r="6" fill="{INK}"/>'
    )
    return _svg(w, h, "".join(out), title)


def bars(rows, title, w=560):
    """Horizontal bars: [(label, fraction 0..1, right-hand text)]."""
    out, y = [], 4
    for label, frac, text in rows:
        out.append(
            f'<text x="0" y="{y + 14}" font-size="16" fill="{INK}">{escape(label)}</text>'
            f'<rect class="wr-grow-x" x="1" y="{y + 22}" width="{max(2, (w - 70) * frac):.1f}" height="20" fill="{BLUE}" stroke="{INK}" stroke-width="1.2"/>'
            f'<text x="{w}" y="{y + 38}" text-anchor="end" font-size="16" fill="{INK}">{escape(text)}</text>'
        )
        y += 62
    return _svg(w, y, "".join(out), title)


def ratio_panel(rows, title, w=560):
    """The bottom panel of every ATLAS plot: you / median user, log scale."""
    x0, x1 = 150, w - 16
    lo, hi = -2.0, 3.0  # 0.01x .. 1000x
    px = lambda v: x0 + (x1 - x0) * (min(max(math.log10(v), lo), hi) - lo) / (hi - lo)
    h = 34 + 30 * len(rows)
    out = [_frame(x0, 6, x1, h - 28)]
    out.append(
        f'<path d="M{px(1):.1f} 6V{h - 28}" stroke="{RED}" stroke-dasharray="5 3" stroke-width="1.3"/>'
    )
    for v, lab in (
        (0.01, "0.01"),
        (0.1, "0.1"),
        (1, "1"),
        (10, "10"),
        (100, "100"),
        (1000, "1000"),
    ):
        out.append(
            f'<text x="{px(v):.1f}" y="{h - 12}" text-anchor="middle" font-size="12">{lab}</text>'
        )
    for i, (label, v) in enumerate(rows):
        y = 26 + 30 * i
        out.append(
            f'<text x="{x0 - 10}" y="{y + 4}" text-anchor="end" font-size="13">{escape(label)}</text>'
            f'<g class="wr-slide" style="--from:{px(1) - px(v):.0f}px;--i:{i * 2}"><path d="M{px(v) - 9:.1f} {y}h18" stroke="{INK}" stroke-width="1.2"/>'
            f'<circle cx="{px(v):.1f}" cy="{y}" r="4" fill="{INK}"/></g>'
        )
    return _svg(w, h, "".join(out), title)


# --------------------------------------------------------------------------
# share image: one self-contained 1200x630 SVG per card (the browser turns it
# into a PNG). Plain SVG text only, so it rasterises the same everywhere.
def _wrap(text, width):
    words, lines, cur = text.split(), [], ""
    for word in words:
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        lines.append(cur)
    return lines


def share_svg(card, year):
    W, H = 1200, 630
    fig = str(card["figure"] or "")
    fig = fig[: fig.index("</svg>") + 6] if fig else ""  # first figure only
    text_w = 17 if fig else 32
    head = _wrap(Markup(card["headline"]).striptags(), text_w)
    hsize = 58 if len(head) <= 3 else 50 if len(head) <= 4 else 40
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="Helvetica Neue, Helvetica, Arial, sans-serif">',
        f'<rect width="{W}" height="{H}" fill="#fff"/><rect x="14" y="14" width="{W - 28}" height="{H - 28}" fill="none" stroke="#000" stroke-width="4"/>',
        '<text x="56" y="82" font-size="34" fill="#000"><tspan font-weight="700" font-style="italic">AF Wrapped</tspan> Internal</text>',
        f'<text x="56" y="118" font-size="24" fill="#000">{escape(card["label"])}</text>',
    ]
    y = 220
    for line in head[:5]:
        out.append(
            f'<text x="56" y="{y}" font-size="{hsize}" font-weight="700" fill="#000">{escape(line)}</text>'
        )
        y += hsize * 1.1
    y += 18
    budget = 4 if len(head) <= 3 else 3
    for para in card["lines"][:budget]:
        wrapped_para = _wrap(Markup(para).striptags(), 42 if fig else 70)
        if len(wrapped_para) > 2:
            wrapped_para = wrapped_para[:2]
            wrapped_para[1] = wrapped_para[1].rstrip(",.;: ") + "…"
        if y + 34 * len(wrapped_para) > H - 80:
            break
        for line in wrapped_para:
            out.append(
                f'<text x="56" y="{y:.0f}" font-size="26" fill="#000">{escape(line)}</text>'
            )
            y += 34
        y += 6
    if fig:
        out.append(
            fig.replace(
                "<svg ",
                '<svg x="640" y="150" width="500" height="390" preserveAspectRatio="xMidYMid meet" ',
                1,
            )
        )
    out.append(
        f'<text x="56" y="{H - 44}" font-size="22" fill="#000">UChicago ATLAS Analysis Facility, {year}</text>'
    )
    out.append(
        f'<text x="{W - 56}" y="{H - 44}" font-size="22" fill="#000" text-anchor="end">af.uchicago.edu/wrapped{year}</text>'
    )
    out.append("</svg>")
    return "".join(out)


# --------------------------------------------------------------------------
# cards
SRC_BATCH = "HTCondor job history"
SRC_LOGIN = "Login-node and notebook session monitoring, sampled every five minutes"
BADGE_ICON = {
    "batch-titan": "🏋️",
    "gpu-whisperer": "🎛️",
    "dask-wrangler": "🤠",
    "notebook-native": "📓",
    "marathoner": "🏃",
    "chaos-agent": "🌪️",
    "clean-sheet": "✨",
    "night-owl": "🦉",
    "weekend-warrior": "🛡️",
    "streaker": "🔥",
    "data-hoarder": "🗄️",
    "always-on": "💡",
    "class-of": "🎓",
    "explorer": "🧭",
    "columnar": "🏛️",
    "reproducible": "♻️",
    "tool-caller": "🧰",
}


def _card(cid, label, headline, lines=(), figure=None, stats=(), source=None, how=()):
    """source: where the numbers come from, in plain words. how: the
    assumptions and definitions behind anything computed, shown behind (i)."""
    return {
        "id": cid,
        "label": label,
        "headline": headline,
        "lines": [x for x in lines if x],
        "figure": figure,
        "stats": list(stats),
        "source": source,
        "how": [x for x in how if x],
    }


def build_cards(me, facility, meta):
    """The story for one user, in order."""
    year = meta["year"]
    prof = me["profile"]
    first = (prof.get("name") or prof["unix_name"]).split()[0]
    c, ssh, jup, disk = (
        me.get("condor"),
        me.get("ssh"),
        me.get("jupyter") or {},
        me.get("disk"),
    )
    fun, ranks = me.get("fun") or {}, me.get("ranks") or {}
    k = meta.get("constants") or {}
    through = (meta.get("coverage", {}).get("condor", {}) or {}).get("through", "")
    batch_span = f"Jan–{MONTHS[int(through[5:7]) - 1]}" if through else str(year)
    src_batch = f"{SRC_BATCH}, {batch_span} {year}"
    how_batch = f"Batch numbers cover {batch_span} {year}. Some jobs were never recorded, so every batch figure is a lower bound."
    how_core = "A core-hour is one core held for one hour: each job's wall time multiplied by the cores it was given."
    cards = []

    # 1. intro ------------------------------------------------------------
    since = (prof.get("join_date") or "")[:4]
    batchy = bool(c and c["jobs"] >= 50)
    hours = c["by_hour"] if batchy else (ssh or {}).get("by_hour") or [0] * 24
    months = (c or {}).get("by_month") or [0] * 12
    if me.get("has_activity"):
        cards.append(
            _card(
                "intro",
                f"Run {year}, event {prof['unix_name']}",
                say("{name}, this is your year on the Analysis Facility.", name=first),
                [
                    say(
                        "Outer towers: when in the day you submitted jobs, midnight at the top."
                    )
                    if batchy
                    else say(
                        "Outer towers: when in the day you were logged in, midnight at the top."
                    ),
                    say(
                        "Inner tracks: your jobs per month, January at 12 o’clock, running clockwise."
                    )
                    if any(months)
                    else None,
                    say("On the facility since {y}.", y=since)
                    if since and not prof.get("joined_this_year")
                    else None,
                    say("You joined this year. Welcome.")
                    if prof.get("joined_this_year")
                    else None,
                ],
                event_display(hours, months, "Your year drawn as an event display"),
                source=(src_batch if batchy else SRC_LOGIN),
                how=[
                    "Hours are Chicago time. Tower height is relative to your own busiest hour; track length to your own busiest month."
                ],
            )
        )
    else:
        cards.append(
            _card(
                "intro",
                f"Run {year}, event {prof['unix_name']}",
                say(
                    "{name}, your {y} on the Analysis Facility was a quiet one.",
                    name=first,
                    y=year,
                ),
                [
                    say(
                        "No batch jobs, logins or notebooks under your account this year. The facility kept busy; see the next card."
                    )
                ],
                source="HTCondor job history and login and notebook monitoring",
            )
        )

    # 2. jobs --------------------------------------------------------------
    if c and c["jobs"]:
        busiest = c.get("busiest_day") or {}
        sbj = fun.get("seconds_between_jobs")
        cards.append(
            _card(
                "jobs",
                f"HTCondor, {batch_span} {year}",
                say(
                    "You submitted <b data-count='{raw}'>{n}</b> jobs.",
                    raw=c["jobs"],
                    n=num(c["jobs"]),
                ),
                [
                    say(
                        "That is one every <b>{s}</b> seconds, around the clock.",
                        s=num(sbj, 0 if sbj >= 10 else 1),
                    )
                    if sbj and sbj < 3600
                    else None,
                    say(
                        "Your busiest day was <b>{d}</b>: {n} {jobs}.",
                        jobs=counted(busiest.get("count"), "job"),
                        d=day(busiest.get("date")),
                        n=num(busiest.get("count")),
                    )
                    if busiest
                    else None,
                    say(
                        "Biggest single submission: <b>{n}</b> jobs in one go.",
                        n=num(c["biggest_single_submit"]),
                    )
                    if c.get("biggest_single_submit", 0) > 1
                    else None,
                    rank_phrase(ranks.get("jobs"), "batch users"),
                ],
                histogram(c["by_month"], MONTHS, "Jobs per month", "jobs / month"),
                [
                    ("Entries", num(c["jobs"])),
                    ("Active days", num(c.get("active_days"))),
                    ("Longest streak", f"{c.get('longest_streak_days', 0)} d"),
                ],
                source=src_batch,
                how=[
                    how_batch,
                    "DAGMan manager processes are not counted as jobs.",
                    "“One every N seconds” divides the length of the period by your job count.",
                    "Error bars are √N, because of course they are.",
                ],
            )
        )

    # 3. core-hours --------------------------------------------------------
    if c and c["core_hours"] >= 1:
        trips = fun.get("roundtrip_flights_to_cern")
        cards.append(
            _card(
                "core-hours",
                f"HTCondor, {batch_span} {year}",
                say(
                    "Those jobs used <b data-count='{raw}'>{n}</b> core-hours.",
                    raw=round(c["core_hours"]),
                    n=num(c["core_hours"]),
                ),
                [
                    say(
                        "That is <b>{n}</b> cores running nonstop since January.",
                        n=short(fun["cores_running_nonstop"]),
                    )
                    if fun.get("cores_running_nonstop", 0) >= 1
                    else None,
                    say(
                        "On a single core you would have had to start in <b>{y}</b>.",
                        y=fun["single_core_start_year"],
                    )
                    if fun.get("single_core_start_year", year) < year - 1
                    else None,
                    say(
                        "Or <b>{n}</b> round trips from Chicago to CERN, computing the whole way.",
                        n=short(trips),
                    )
                    if trips
                    else None,
                    say(
                        "Or <b>{n}</b> physics PhDs, back to back.",
                        n=short(fun["physics_phds_back_to_back"]),
                    )
                    if fun.get("physics_phds_back_to_back", 0) >= 0.1
                    else None,
                    say(
                        "You were <b>{p}%</b> of everything the facility computed.",
                        p=f"{fun['facility_share_percent']:.2g}",
                    )
                    if fun.get("facility_share_percent", 0) >= 0.1
                    else None,
                    rank_phrase(ranks.get("core_hours"), "batch users"),
                ],
                flight(trips, "Round trips from Chicago to CERN") if trips else None,
                [
                    ("Longest job", f"{num(c['longest_job_hours'], 1)} h"),
                    (
                        "CPU eff.",
                        f"{100 * c['cpu_efficiency']:.0f}%"
                        if c.get("cpu_efficiency") is not None
                        else "–",
                    ),
                    ("GPU hours", num(c.get("gpu_hours"), 1)),
                ],
                source=src_batch,
                how=[
                    how_core,
                    how_batch,
                    f"A round trip Chicago–Geneva is taken as {k.get('roundtrip_flight_to_cern_hours', 22):.0f} hours in the air.",
                    f"A physics PhD is taken as {k.get('physics_phd_years', 6):.0f} years, the US median (AIP).",
                    "CPU efficiency is CPU time used divided by core-hours held.",
                ],
            )
        )

    # 4. how it went -------------------------------------------------------
    if c and (c["succeeded"] + c["failed"] + c["removed"]) >= 20:
        done = c["succeeded"] + c["failed"]
        fr = c.get("failure_rate") or 0
        if fr >= 0.5:
            head = say(
                "About <b>{p}%</b> of the jobs that finished, failed.",
                p=round(100 * fr),
            )
        else:
            head = say(
                "<b>{p}%</b> of the jobs that finished, finished cleanly.",
                p=f"{100 * (1 - fr):.3g}" if done else "–",
            )
        sig = fun.get("success_significance_sigma")
        fig = stacked(
            [
                ("exit 0", c["succeeded"], GREEN),
                ("non-zero exit", c["failed"], RED),
                ("removed", c["removed"], "#d9dde3"),
            ],
            "Job outcomes",
        )
        lines = []
        if sig is not None:
            verdict = (
                "Discovery."
                if sig >= 5
                else "Evidence, not discovery."
                if sig >= 3
                else "Not yet evidence."
            )
            lines.append(
                say(
                    "As a significance, your jobs succeed at <b>{s}σ</b>. {v}",
                    s=f"{sig:.1f}",
                    v=verdict,
                )
            )
            fig = Markup(fig + significance(sig, "Success rate as a significance"))
        fr_rank = fun.get("failed_jobs_would_rank")
        if fr_rank and c["failed"] >= 1000:
            lines.append(
                say(
                    "Your failed jobs alone would be the <b>#{r}</b> submitter on the facility.",
                    r=fr_rank["rank"],
                )
            )
        codes = c.get("top_failure_exit_codes") or []
        if codes:
            lines.append(
                say(
                    "Most common non-zero exit code: <b>{c}</b> ({n} {jobs}).",
                    jobs=counted(codes[0]["jobs"], "job"),
                    c=codes[0]["code"],
                    n=num(codes[0]["jobs"]),
                )
            )
        if c.get("avg_queue_wait_minutes") is not None:
            lines.append(
                say(
                    "Average wait in the queue: <b>{m}</b> {minutes}.",
                    minutes=counted(round(c["avg_queue_wait_minutes"]), "minute"),
                    m=num(c["avg_queue_wait_minutes"], 0),
                )
            )
        cards.append(
            _card(
                "outcome",
                f"HTCondor, {batch_span} {year}",
                head,
                lines,
                fig,
                [
                    ("exit 0", num(c["succeeded"])),
                    ("exit ≠ 0", num(c["failed"])),
                    ("removed", num(c["removed"])),
                ],
                source=src_batch,
                how=[
                    "“Finished” means the job ran to the end and returned an exit code. “Removed” means it left the queue through condor_rm or a policy; that is not counted as a failure.",
                    "The σ value treats the fraction of finished jobs that exited non-zero as a two-sided Gaussian p-value.",
                    how_batch,
                ],
            )
        )

    # 5. the LHC card ------------------------------------------------------
    if fun.get("higgs_bosons_if_lhc_ran_that_long", 0) >= 1000:
        laps = fun.get("proton_lhc_laps_per_avg_job")
        cards.append(
            _card(
                "lhc",
                "√s = 13.6 TeV, L = 2×10³⁴ cm⁻²s⁻¹",
                say(
                    "Run the LHC for as long as you computed and ATLAS gets <b>{n}</b> Higgs bosons.",
                    n=short(fun["higgs_bosons_if_lhc_ran_that_long"]),
                ),
                [
                    say(
                        "<b>{n}</b> of them decay to four leptons. You would still have to find them.",
                        n=short(fun["of_which_h_to_4l"]),
                    ),
                    say(
                        "That beam time is <b>{f} fb⁻¹</b>: {r} Run 2 datasets.",
                        f=short(fun["integrated_luminosity_fb"]),
                        r=short(fun["run2_datasets"]),
                    )
                    if fun.get("run2_datasets", 0) >= 0.1
                    else None,
                    say(
                        "At one job per bunch crossing, your whole year lasted <b>{ms} ms</b>.",
                        ms=f"{fun['bunch_crossings_ms']:.3g}",
                    )
                    if fun.get("bunch_crossings_ms")
                    else None,
                    say(
                        "While your average job ran ({m} minutes), a proton lapped the LHC <b>{n}</b> times.",
                        m=num(fun.get("avg_job_minutes", 0)),
                        n=short(laps),
                    )
                    if laps
                    else None,
                ],
                collision("A collision in the middle of a detector"),
                source=f"{src_batch}; LHC figures from ATLAS publications",
                how=[
                    "“As long as you computed” is your core-hours counted as beam time.",
                    f"Higgs production: {k.get('higgs_xsec_pb_13p6TeV', 59.9)} pb at 13.6 TeV (Standard Model) at a steady 2×10³⁴ cm⁻²s⁻¹, about 1.2 per second at one interaction point. Produced, not selected.",
                    f"H→4ℓ branching ratio {k.get('br_h_4l', 1.24e-4):.3g} (ℓ = e, μ). Run 2 dataset taken as {k.get('run2_dataset_fb', 140):.0f} fb⁻¹.",
                    "Bunch crossings at 40 MHz; one LHC lap takes 1/11,245 s.",
                ],
            )
        )

    # 6. hardware ----------------------------------------------------------
    hw = (c or {}).get("hardware")
    jg = me.get("jupyter_gpu")
    if hw:
        fav = hw["favorite_cpu"]
        model = (
            (fav.get("cpu_model") or fav["label"])
            .replace("(R)", "")
            .replace(" CPU", "")
            .split(" @")[0]
            .replace("  ", " ")
            .strip()
        )
        lines = [
            say(
                "That is the {gen} generation: <b>{p}%</b> of your core-hours, on {n}-thread servers from {y}.",
                gen=fav["label"],
                p=round(100 * fav["share"]),
                n=fav["threads_per_node"],
                y=fav["in_service"],
            )
        ]
        others = [m for m in hw["cpu_mix"][1:] if m["share"] >= 0.05]
        if others:
            lines.append(
                say(
                    "Then: {rest}.",
                    rest=", ".join(
                        f"{m['label']} ({100 * m['share']:.0f}%)" for m in others
                    ),
                )
            )
        if hw.get("favorite_gpu"):
            g = hw["favorite_gpu"]
            lines.append(
                say(
                    "Your batch GPU jobs ran on <b>{d}</b> cards, mostly in {n}: {h} GPU-hours.",
                    d=g["device"],
                    n=g["favorite_node"],
                    h=num(g["gpu_hours"], 1),
                )
            )
        if jg:
            lines.append(
                say(
                    "In notebooks your favorite GPU was the <b>{p}</b>.",
                    p=jg["favorite"]["product"].replace("-", " "),
                )
            )
        lines.append(
            say(
                "Weighted by core-hours, your hardware went into service in <b>{y}</b>.",
                y=f"{hw['avg_cpu_vintage']:.0f}",
            )
        )
        cards.append(
            _card(
                "hardware",
                f"HTCondor, {batch_span} {year}",
                say("Your favorite CPU was the {cpu}.", cpu=model),
                lines,
                chip(
                    model,
                    f"{fav['threads_per_node']} threads per node",
                    "Your favorite CPU",
                ),
                [
                    ("Workers", num(c.get("distinct_worker_nodes"))),
                    ("Top node", hw.get("favorite_node") or "–"),
                ],
                source=f"{src_batch} and the facility hardware inventory",
                how=[
                    "Each job is assigned the CPU of the worker it ran on; “favorite” is the generation with most of your core-hours.",
                    "“In service” is the year that batch of servers was bought.",
                    how_batch,
                ],
            )
        )
    elif jg:
        pass  # notebook-only users get their GPU line on the interactive card

    # 7. when --------------------------------------------------------------
    src = c if batchy else ssh
    if src and src.get("peak_hour") is not None:
        what = "submitted jobs" if src is c else "were logged in"
        slices = me.get("best_slice_ranks") or {}
        bh = slices.get("batch_hour" if src is c else "ssh_hour")
        lines = [
            say(
                "Your day of the week is <b>{d}</b>. Weekends were {p}% of it.",
                d=DAYS[src["peak_dow"]] if src.get("peak_dow") is not None else "–",
                p=round(100 * src.get("weekend_fraction", 0)),
            )
        ]
        if bh and bh["rank"] <= 10:
            lines.append(
                say(
                    "At <b>{h}</b> you were the #{r} user on the whole facility.",
                    h=hour_label(bh["slot"]),
                    r=bh["rank"],
                )
            )
        wl = fun.get("works_like")
        if wl and wl.get("place") and wl["place"] != "Chicago":
            lines.append(say("Your clock looks like <b>{p}</b>.", p=wl["place"]))
        cards.append(
            _card(
                "when",
                "Hour of day, Chicago time",
                say(
                    "You mostly {what} around <b>{h}</b>.",
                    what=what,
                    h=hour_label(src["peak_hour"]),
                ),
                lines,
                histogram(
                    src["by_hour"],
                    [str(i) for i in range(24)],
                    "Activity by hour of day",
                    "jobs / hour" if src is c else "hours / hour",
                    label_every=3,
                ),
                [
                    ("Peak", hour_label(src["peak_hour"])),
                    ("Weekend", f"{100 * src.get('weekend_fraction', 0):.0f}%"),
                ],
                source=(src_batch if src is c else SRC_LOGIN),
                how=[
                    "Hours are Chicago time, whatever time zone you were in.",
                    "Batch jobs are counted at the moment they were submitted."
                    if src is c
                    else "Logged-in time counts open sessions, busy or not.",
                    "“Your clock looks like…” guesses where your working day would be centred on early afternoon. It is a toy."
                    if wl
                    else None,
                ],
            )
        )

    # 8. interactive -------------------------------------------------------
    jh = sum(v.get("hours", 0) for v in jup.values())
    if (ssh and ssh["hours"] >= 1) or jh >= 1:
        lines, term = [], []
        names = {
            "jupyterlab": "JupyterLab",
            "binderhub": "BinderHub",
            "coffea_casa": "coffea-casa",
        }
        if ssh and ssh["hours"] >= 1:
            node = ssh.get("favorite_login_node", "login")
            head = say(
                "You were logged in for <b data-count='{raw}'>{n}</b> hours.",
                raw=round(ssh["hours"]),
                n=num(ssh["hours"]),
            )
            lines.append(
                say(
                    "That is <b>{w}</b> work-weeks, mostly on {node}.",
                    w=num(fun.get("ssh_work_weeks", 0), 1),
                    node=node,
                )
            )
            if ssh.get("longest_streak_days", 0) >= 5:
                lines.append(
                    say(
                        "Longest streak: <b>{d}</b> {days} in a row.",
                        days=counted(ssh["longest_streak_days"], "day"),
                        d=ssh["longest_streak_days"],
                    )
                )
            term += [
                f"$ ssh {node}.af.uchicago.edu",
                f"  {num(ssh['hours'])} h logged in over {num(ssh.get('active_days'))} days",
            ]
            pct = fun.get("ssh_percent_of_year", 0)
            if pct >= 25:
                term += ["$ who am i", f"  still here, {pct:.0f}% of the year  zzz"]
        else:
            head = say(
                "You spent <b data-count='{raw}'>{n}</b> hours in notebooks.",
                raw=round(jh),
                n=num(jh),
            )
        for key, v in jup.items():
            bit = say(
                "{name}: <b>{h}</b> hours",
                name=names.get(key, key),
                h=num(v.get("hours", 0)),
            )
            if v.get("launches"):
                bit += say(
                    " over {n} {launches}",
                    n=num(v["launches"]),
                    launches=counted(v["launches"], "launch", "launches"),
                )
            lines.append(bit + ".")
            term += [
                f"$ jupyter lab  # {names.get(key, key)}",
                f"  {num(v.get('hours', 0))} h, {num(v.get('launches', 0))} {counted(v.get('launches', 0), 'launch', 'launches')}",
            ]
        if jg:
            top = jg["by_product"][:3]
            lines.append(
                say(
                    "Your top notebook GPUs: {g}.",
                    g=", ".join(
                        f"{x['product'].replace('-', ' ')} ({num(x['gpu_hours_reserved'])} h reserved)"
                        for x in top
                    ),
                )
            )
            term += ["$ nvidia-smi -L", f"  {jg['favorite']['product']}"]
        lp = me.get("login_procs") or {}
        if lp.get("cpu_core_hours", 0) >= 10:
            lines.append(
                say(
                    "On the login nodes themselves you used <b>{h}</b> core-hours since late September.",
                    h=num(lp["cpu_core_hours"]),
                )
            )
        cards.append(
            _card(
                "interactive",
                f"Login nodes and Jupyter, {year}",
                head,
                lines,
                terminal(term[:8], "Your interactive year, as a terminal session")
                if term
                else None,
                [
                    ("SSH days", num((ssh or {}).get("active_days"))),
                    ("Notebook h", num(jh)),
                ],
                source=SRC_LOGIN + ("; notebook session records" if jup else ""),
                how=[
                    "Logged-in hours count five-minute samples in which you had an open session, busy or idle.",
                    "A work-week is 40 hours.",
                    "GPU-hours reserved are GPUs requested multiplied by session length. They say nothing about how hard the GPU worked."
                    if jg
                    else None,
                    "The terminal is a drawing; nobody recorded what you typed.",
                ],
            )
        )

    # 9. services ----------------------------------------------------------
    sx, rn, mc = me.get("servicex"), me.get("reana"), me.get("mcp")
    if sx or rn or mc:
        blocks = []  # (weight, headline, lines); the heaviest leads the card
        if sx:
            events = sx.get("events") or 0
            sx_lines = [
                say(
                    "ServiceX: <b>{r}</b> transform {requests} over {d} {datasets} since July, {e} {events} delivered.",
                    r=num(sx["requests"]),
                    requests=counted(sx["requests"], "request"),
                    d=num(sx.get("distinct_dids")),
                    datasets=counted(sx.get("distinct_dids"), "dataset"),
                    e=short(events),
                    events=counted(events, "event"),
                )
            ]
            # the comparisons only mean something for a real amount of data
            if events >= 1e6 and fun.get("servicex_events_as_seconds_of_lhc"):
                sx_lines.append(
                    say(
                        "That is <b>{s}</b> seconds of LHC bunch crossings.",
                        s=f"{fun['servicex_events_as_seconds_of_lhc']:.3g}",
                    )
                )
            if (sx.get("output_bytes") or 0) >= 1e6 and fun.get("servicex_skim_factor"):
                sx_lines.append(
                    say(
                        "It read {i} and handed you {o}: a skim factor of <b>{f}</b>.",
                        i=size(sx.get("input_bytes")),
                        o=size(sx.get("output_bytes")),
                        f=num(fun["servicex_skim_factor"]),
                    )
                )
            substantial = events >= 1e6 or sx["requests"] >= 50
            blocks.append(
                (
                    3 if substantial else 0,
                    say(
                        "ServiceX delivered you <b>{n}</b> {events}.",
                        n=short(events),
                        events=counted(events, "event"),
                    ),
                    sx_lines,
                )
            )
        if mc:
            mc_lines = [
                say(
                    "Through the facility’s MCP gateway since August, across <b>{t}</b> {tools}.",
                    t=num(mc.get("distinct_tools")),
                    tools=counted(mc.get("distinct_tools"), "tool"),
                )
            ]
            top = (mc.get("top_tools") or [{}])[0]
            if top.get("tool"):
                mc_lines.append(
                    say(
                        "Favorite tool: <b>{t}</b>, {n} {times}.",
                        t=top["tool"],
                        n=num(top["calls"]),
                        times=counted(top["calls"], "time"),
                    )
                )
            blocks.append(
                (
                    2,
                    say(
                        "Your AI agents made <b>{n}</b> tool {calls}.",
                        n=num(mc["tool_calls"]),
                        calls=counted(mc["tool_calls"], "call"),
                    ),
                    mc_lines,
                )
            )
        if rn:
            blocks.append(
                (
                    1,
                    say(
                        "You ran <b>{n}</b> REANA {workflows}.",
                        n=num(rn["workflows"]),
                        workflows=counted(rn["workflows"], "workflow"),
                    ),
                    [
                        say(
                            "REANA: <b>{n}</b> {workflows} since March, {h} hours of running.",
                            n=num(rn["workflows"]),
                            workflows=counted(rn["workflows"], "workflow"),
                            h=num(rn.get("run_hours", 0)),
                        )
                    ],
                )
            )
        blocks.sort(key=lambda blk: -blk[0])
        head = blocks[0][1]
        # every block keeps its first line, even when it leads: that line
        # says since when the service is counted (part of the year)
        lines = [line for _, _, block_lines in blocks for line in block_lines]
        cards.append(
            _card(
                "services",
                f"ServiceX, REANA and MCP, {year}",
                head,
                lines,
                source="Usage records kept by each service",
                how=[
                    "These services kept records for only part of the year: ServiceX since July, REANA since March, the MCP gateway since late August.",
                    "Seconds of bunch crossings: events divided by 40 MHz."
                    if sx
                    else None,
                    "Skim factor: bytes read divided by bytes delivered."
                    if sx
                    else None,
                ],
            )
        )

    # 10. disk -------------------------------------------------------------
    if disk and disk.get("data_bytes"):
        growth = disk.get("data_growth_bytes")
        q = disk.get("quota_used_fraction")
        lines = [
            say(
                "It {verb} by <b>{g}</b> this year.",
                verb="grew" if growth >= 0 else "shrank",
                g=size(abs(growth)),
            )
            if growth
            else None,
            say("You are using <b>{p}%</b> of your quota.", p=round(100 * q))
            if q is not None
            else None,
            rank_phrase(ranks.get("data_bytes"), "users with data"),
        ]
        cards.append(
            _card(
                "disk",
                "/data",
                say("You are keeping <b>{s}</b> on /data.", s=size(disk["data_bytes"])),
                lines,
                gauge(
                    q,
                    f"{size(disk['data_bytes'])} used",
                    f"{size(disk.get('quota_bytes'))} quota",
                    "Share of your /data quota in use",
                )
                if q is not None
                else None,
                source="Disk accounting for /data",
                how=[
                    "Size now, compared with the first week of January.",
                    "Home directories are not included.",
                ],
            )
        )

    # 11. chocolate --------------------------------------------------------
    if fun.get("swiss_chocolate_bars", 0) >= 1:
        wpc = fun.get("watts_per_core")
        mug = fun["mass_equivalent_micrograms"]
        cards.append(
            _card(
                "chocolate",
                "Energy, in units a physicist respects",
                say(
                    "Your jobs burned the energy in <b>{n}</b> bars of Swiss milk chocolate.",
                    n=short(fun["swiss_chocolate_bars"]),
                ),
                [
                    say(
                        "That is <b>{k} kWh</b> of electricity.",
                        k=short(fun.get("energy_kwh") or 0),
                    ),
                    say(
                        "Enough to keep a grad student going for <b>{y}</b> years.",
                        y=short(fun["grad_student_years_on_chocolate"]),
                    )
                    if fun.get("grad_student_years_on_chocolate", 0) >= 0.1
                    else None,
                    say(
                        "By E = mc², your year weighed <b>{m}</b>.",
                        m=f"{mug / 1000:.2g} mg"
                        if mug >= 1000
                        else f"{mug:.0f} µg"
                        if mug >= 10
                        else f"{mug:.2g} µg",
                    ),
                    say(
                        "Or the energy of <b>{n}</b> proton collisions at 13.6 TeV.",
                        n=short(fun["pp_collisions_of_energy"]),
                    ),
                ],
                chocolate(fun["swiss_chocolate_bars"], "A bar of milk chocolate"),
                source=f"{src_batch} and the servers’ own power sensors",
                how=[
                    f"Energy is your core-hours multiplied by {wpc:.1f} W per core: the measured wall power of the servers your jobs ran on, divided by their hardware threads and averaged over the year."
                    if wpc
                    else None,
                    "That includes memory, disks, fans and idle time on those servers. Cooling and power distribution are not included, so the true figure is higher.",
                    "A bar is 100 g of milk chocolate at 535 kcal per 100 g (USDA). A grad student runs on 2,000 kcal a day.",
                ],
            )
        )

    # 12. you / median -----------------------------------------------------
    xm = fun.get("times_the_median_user") or {}
    names = {
        "core_hours": "core-hours",
        "jobs": "jobs",
        "ssh_hours": "login hours",
        "jupyter_hours": "notebook hours",
        "data_bytes": "/data",
    }
    rows = [(names[key], v) for key, v in xm.items() if key in names and v > 0]
    if len(rows) >= 2:
        top_k, top_v = max(
            ((key, v) for key, v in xm.items() if key in names), key=lambda kv: kv[1]
        )
        groups = me.get("group_ranks") or {}
        lines = []
        us_or_ca = prof.get("region") is not None
        for key, noun in (
            ("join_year", "people who joined in {g}"),
            ("institution", "active users at {g}"),
            ("region" if us_or_ca else "country", "active users in {g}"),
            ("timezone", "active users in your time zone ({g})"),
        ):
            g = groups.get(key)
            metric = next(
                (m for m in ("core_hours", "ssh_hours", "jobs") if g and m in g), None
            )
            if metric:
                lines.append(
                    say(
                        "Among " + noun + ", you are <b>#{r}</b> of {n} by {m}.",
                        g=g["group"],
                        r=g[metric]["rank"],
                        n=g[metric]["of"],
                        m=names[metric],
                    )
                )
        cards.append(
            _card(
                "ratio",
                "You / median user",
                say(
                    "In {what}, you were <b>{x}×</b> the typical user.",
                    what=names.get(top_k, top_k),
                    x=short(top_v),
                ),
                lines,
                ratio_panel(rows, "You divided by the median user, log scale"),
                source="All of the above, compared across active users",
                how=[
                    "The typical user is the median among people with a non-zero value for that quantity.",
                    "Ranks within a group are only shown for groups with at least five active members.",
                    "State, country and time zone come from your institution, not from where you were sitting.",
                    "Nobody else can see your numbers; comparisons use totals only.",
                ],
            )
        )

    # 13. badges -----------------------------------------------------------
    badges = me.get("badges") or []
    if badges:
        icon = lambda x: BADGE_ICON.get(x["id"], "🏅")
        cards.append(
            _card(
                "badge",
                f"Class of {year}",
                say(
                    "{i} You are a <b>{t}</b>.", i=icon(badges[0]), t=badges[0]["title"]
                ),
                [say("{w}.", w=badges[0]["why"])]
                + [
                    say("{i} <b>{t}</b>. {w}.", i=icon(x), t=x["title"], w=x["why"])
                    for x in badges[1:6]
                ],
                source="All of the above",
                how=[
                    "Badges are awarded by fixed rules on your own numbers; the reason is printed next to each."
                ],
            )
        )

    # 14. facility ---------------------------------------------------------
    cards.append(
        _card(
            "facility",
            f"UChicago Analysis Facility, {year}",
            say(
                "You were one of <b>{n}</b> people who used the facility this year.",
                n=num(facility["active_users"]),
            )
            if me.get("has_activity")
            else say(
                "<b>{n}</b> people used the facility this year.",
                n=num(facility["active_users"]),
            ),
            [
                say(
                    "Together: <b>{j}</b> batch jobs and <b>{c}</b> core-hours.",
                    j=short(facility["condor_jobs"]),
                    c=short(facility["condor_core_hours"]),
                ),
                say(
                    "<b>{s}</b> hours logged in, {l} notebook launches, {d} on /data.",
                    s=num(facility["ssh_hours"]),
                    l=num(facility.get("jupyter_launches", 0)),
                    d=size(facility["data_bytes"]),
                ),
                say(
                    "From <b>{i}</b> institutions, with {n} new faces.",
                    i=num(facility["active_institutions"]),
                    n=num(facility["new_users_this_year"]),
                ),
                say(
                    "Busiest day: <b>{d}</b>, {n} jobs.",
                    d=day(facility["busiest_condor_day"]["date"]),
                    n=num(facility["busiest_condor_day"]["jobs"]),
                )
                if facility.get("busiest_condor_day")
                else None,
            ],
            histogram(
                facility["condor_jobs_by_month"],
                MONTHS,
                "Facility jobs per month",
                "jobs / month",
            ),
            [
                ("Users", num(facility["active_users"])),
                ("Institutions", num(facility["active_institutions"])),
            ],
            source=f"{src_batch}; login, notebook and disk monitoring",
            how=[
                how_batch,
                "“Used the facility” means at least one batch job, login, notebook or service call this year.",
            ],
        )
    )

    for card in cards:
        card["share_text"] = (
            " ".join(
                [Markup(card["headline"]).striptags()]
                + [Markup(x).striptags() for x in card["lines"]]
            )
            + f" (AF Wrapped {year})"
        )
        card["share_svg"] = Markup(share_svg(card, year))
    return cards
