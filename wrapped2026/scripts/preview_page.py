#!/usr/bin/env python3
"""Render one user's AF Wrapped page to a standalone HTML file.

Needs only jinja2 and markupsafe (no portal.conf, no Flask app), so the page
can be checked against real data without running the portal:

    ./preview_page.py <unix_name> [-o preview.html]
    ./preview_page.py --pick top|median|quiet|jupyter
"""

import argparse
import json
import pathlib
import sys

import jinja2

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "portal"))
import wrapped

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AF Wrapped preview: {{ who }}</title>
<style>body{margin:0;padding:0 1rem;background:#fff}{{ css }}</style></head>
<body>{% include "wrapped_stage.html" %}<script>{{ js }}</script></body></html>"""


def pick(users, how):
    batch = sorted(
        (u for u in users.values() if "condor" in u),
        key=lambda u: u["condor"]["core_hours"],
    )
    if how == "top":
        return batch[-1]
    if how == "median":
        return batch[len(batch) // 2]
    if how == "quiet":
        return next(u for u in users.values() if not u["has_activity"])
    return next(u for u in users.values() if "jupyter" in u and "condor" not in u)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("unix_name", nargs="?")
    ap.add_argument("--pick", choices=["top", "median", "quiet", "jupyter"])
    ap.add_argument(
        "--data", default=str(ROOT / "wrapped2026" / "data" / "wrapped2026.json")
    )
    ap.add_argument("-o", "--out", default="wrapped_preview.html")
    ap.add_argument(
        "--stacked",
        action="store_true",
        help="omit the script so every card is visible",
    )
    a = ap.parse_args()
    with open(a.data) as f:
        data = json.load(f)
    me = pick(data["users"], a.pick) if a.pick else data["users"][a.unix_name]
    cards = wrapped.build_cards(me, data["facility"], data["_meta"])
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(ROOT / "portal" / "templates"), autoescape=True
    )
    html = env.from_string(PAGE).render(
        cards=cards,
        year=data["_meta"]["year"],
        who=me["profile"]["unix_name"],
        css=jinja2.utils.markupsafe.Markup(
            (ROOT / "portal/static/css/wrapped.css").read_text()
        ),
        js=""
        if a.stacked
        else jinja2.utils.markupsafe.Markup(
            (ROOT / "portal/static/js/wrapped.js").read_text()
        ),
    )
    pathlib.Path(a.out).write_text(html)
    print(
        f"{a.out}: {len(cards)} cards for {me['profile']['unix_name']}: {[c['id'] for c in cards]}"
    )


if __name__ == "__main__":
    main()
