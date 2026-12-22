"""Show the result as text, Markdown, JSON or a single web page."""
from __future__ import annotations

import html
import json
from typing import Any

from .doors import Hole, Report
from .reach import INTERNET, Edge
from .region import show_ports

ARROW = " > "


def _proto(e: Edge) -> str:
    if e.region is None:
        return "permission"
    kinds = {b[0][0] for b in e.region.boxes}
    return ("tcp" if kinds == {6} else "udp" if kinds == {17} else "tcp and udp") + " " + show_ports(e.region.ports())


def headline(r: Report, blind: dict[str, str] | None = None) -> str:
    n = len(r.holes)
    if not n and (blind or r.truncated):
        return "No undeclared route found, but some things could not be checked."
    return "No undeclared route from the internet to sensitive data." if not n else f"{n} undeclared route{'s' * (n != 1)} from the internet to sensitive data."


def _title(h: Hole) -> str:
    return ARROW.join(h.path) + (f"  (extra ports: {h.entry_ports})" if h.behind_door else "")


def _fix_lines(r: Report) -> list[str]:
    out = []
    for f in r.fixes[:5]:
        line = " and ".join(f"take the public address away from {x[7:]}" if x.startswith("public:") else f"remove {x}" for x in f.remove)
        out.append(line + (f". This also closes a door you declared: {'; '.join(f.breaks)}. Narrow the rule instead" if f.breaks else ""))
    return out


def text(r: Report, blind: dict[str, str], limit: int = 10) -> str:
    out = [headline(r, blind), ""]
    for i, h in enumerate(r.holes[:limit], 1):
        out.append(f"HOLE {i}  {_title(h)}")
        for n, e in enumerate(h.steps, 1):
            out.append(f"  {n}. {e.source} > {e.target}   {_proto(e)}")
            out += [f"       {w}" for w in e.why]
        out.append("")
    if len(r.holes) > limit:
        out += [f"... and {len(r.holes) - limit} more. Use --format json to see all of them.", ""]
    if r.fixes:
        out += ["FIX  any one of these closes every hole (checked by running the whole analysis again)"] + [f"  - {x}" for x in _fix_lines(r)] + [""]
    if r.open_doors:
        out += ["DOORS open, as declared"] + [f"  {ARROW.join(d.path)}  ports {show_ports(list(d.ports))}" for d in r.open_doors] + [""]
    if r.detours:
        out += [f"Not listed: {r.detours} longer way{'s' * (r.detours != 1)} around, through a server that already reaches the same data directly.", ""]
    if r.missing_doors:
        out += ["DOORS declared, but no such route exists"] + [f"  {ARROW.join(d.path)}" for d in r.missing_doors] + [""]
    if r.truncated:
        out += ["Stopped early: there are more or longer routes than this run looked at.", ""]
    if blind:
        out += [f"BLIND SPOTS  {len(blind)} thing{'s' * (len(blind) != 1)} this run could not check"] + [f"  {k}: {v}" for k, v in sorted(blind.items())] + [""]
    return "\n".join(out).rstrip() + "\n"


def markdown(r: Report, blind: dict[str, str]) -> str:
    out = [f"### onlydoor: {headline(r, blind)}", ""]
    for h in r.holes[:10]:
        out += [f"**`{_title(h)}`**", ""]
        out += [f"{n}. `{e.source}` to `{e.target}`, {_proto(e)}\n" + "\n".join(f"   - {w}" for w in e.why) for n, e in enumerate(h.steps, 1)] + [""]
    if r.fixes:
        out += ["**Any one of these closes every hole:**", ""] + [f"- {x}" for x in _fix_lines(r)] + [""]
    if blind:
        out += [f"<details><summary>{len(blind)} blind spots</summary>", ""] + [f"- `{k}`: {v}" for k, v in sorted(blind.items())] + ["", "</details>"]
    return "\n".join(out).rstrip() + "\n"


def as_dict(r: Report, blind: dict[str, str]) -> dict[str, Any]:
    return {
        "holes": [{"path": list(h.path), "entry_ports": h.entry_ports, "steps": [{"from": e.source, "to": e.target, "traffic": _proto(e), "why": list(e.why)} for e in h.steps]} for h in r.holes],
        "fixes": [{"remove": list(f.remove), "breaks": list(f.breaks)} for f in r.fixes],
        "doors": {"open": [list(d.path) for d in r.open_doors], "missing": [list(d.path) for d in r.missing_doors]},
        "blind_spots": blind, "truncated": r.truncated, "detours": r.detours}


CSS = """:root{--ink:#17211d;--soft:#5b6963;--line:#cfd8d3;--red:#b3261e;--green:#0f6b4a;--bg:#f3f5f3}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif}
main{max-width:1000px;margin:0 auto;padding:32px 20px 60px}h1{font-size:28px;margin:0 0 20px;line-height:1.2}h2{font-size:18px;margin:32px 0 8px}
h1.bad{color:var(--red)}h1.good{color:var(--green)}.map{overflow-x:auto;background:#fff;border:1px solid var(--line);border-radius:6px}
svg{display:block;font:14px ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif}li{margin:6px 0}code{font:14px ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere}
article{background:#fff;border:1px solid var(--line);border-radius:6px;padding:14px 18px;margin:10px 0}article h3{font-size:16px;margin:0 0 6px;overflow-wrap:anywhere}article p{margin:2px 0;color:var(--soft)}"""


def _short(name: str) -> tuple[str, str]:
    parts = name.split(".")
    if name == INTERNET:
        return "internet", ""
    return ".".join(parts[-1:]), parts[-2].removeprefix("aws_").replace("_", " ")


def svg(r: Report, all_paths: list[tuple[str, ...]] | None = None) -> str:
    """Places in columns by distance from the internet. Red is a hole, green is a declared door."""
    holes = {p for h in r.holes for p in zip(h.path, h.path[1:], strict=False)}
    doors = {p for path in all_paths or [] for p in zip(path, path[1:], strict=False)}
    level: dict[str, int] = {INTERNET: 0}
    for path in sorted([*(h.path for h in r.holes), *(all_paths or [])], key=len):
        for i, n in enumerate(path):
            level[n] = max(level.get(n, 0), i)
    # An arrow that skips a column gets an empty lane there, so it never runs behind a box.
    lanes = {pair: [("", *pair, i) for i in range(level[pair[0]] + 1, level[pair[1]])] for pair in sorted(doors | holes)}
    columns: dict[int, list[Any]] = {}
    for n, i in level.items():
        columns.setdefault(i, []).append(n)
    for lane in lanes.values():
        for stop in lane:
            columns[stop[3]].insert(0, stop)
    last = max(columns)
    gap_x, gap_y, h = 64, 30, 58
    w = max(150, min(190, (912 - last * gap_x) // (last + 1)))
    height = max(sum(h if isinstance(n, str) else 24 for n in ns) + gap_y * (len(ns) + 1) for ns in columns.values())
    at: dict[Any, tuple[float, float]] = {}
    for i, ns in columns.items():
        y = (height - sum(h if isinstance(n, str) else 24 for n in ns) - gap_y * (len(ns) - 1)) / 2
        for n in ns:
            at[n] = (24 + i * (w + gap_x), y + (h if isinstance(n, str) else 24) / 2)
            y += (h if isinstance(n, str) else 24) + gap_y
    width = 48 + (last + 1) * w + last * gap_x
    out = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{html.escape(headline(r))}">',
           '<defs>' + "".join(f'<marker id="{i}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="14" markerHeight="14" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 0L10 5L0 10z" fill="{c}"/></marker>' for i, c in (("r", "#b3261e"), ("g", "#0f6b4a"))) + '</defs>']
    for pair in sorted(doors | holes, key=lambda p: (p in holes, p)):
        both = pair in doors and pair in holes
        for red in [False, True] if both else [pair in holes]:
            dy = 0 if not both else 9 if red else -9
            x, y = at[pair[0]][0] + w, at[pair[0]][1] + dy
            d = f"M{x} {y}"
            for stop in [*lanes[pair], pair[1]]:
                nx, ny = at[stop][0], at[stop][1] + dy
                d += f" C{x + gap_x / 2} {y} {nx - gap_x / 2} {ny} {nx - 2 * (stop == pair[1])} {ny}"
                x, y = nx + w, ny
                if stop != pair[1]:
                    d += f" L{x} {y}"
            out.append(f'<path d="{d}" fill="none" stroke="{"#b3261e" if red else "#0f6b4a"}" stroke-width="{3 if red else 2}" marker-end="url(#{"r" if red else "g"})"/>')
    boxes = {n: (x, y - h / 2) for n, (x, y) in at.items() if isinstance(n, str)}
    for n, (x, y) in boxes.items():
        a, b = _short(n)
        a = a if len(a) * 8 < w - 20 else a[:(w - 36) // 8] + ".."
        out.append(f'<g><title>{html.escape(n)}</title><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="#fff" stroke="#17211d" stroke-width="1.5"/>'
                   f'<text x="{x + 12}" y="{y + (25 if b else 35)}" font-weight="650" fill="#17211d">{html.escape(a)}</text>' + (f'<text x="{x + 12}" y="{y + 45}" fill="#5b6963">{html.escape(b)}</text>' if b else "") + "</g>")
    return "".join(out) + "</svg>"


def page(r: Report, blind: dict[str, str], door_paths: list[tuple[str, ...]]) -> str:
    e = html.escape
    out = [f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>onlydoor</title><style>{CSS}</style><main>',
           f'<h1 class="{"bad" if r.holes else "good"}">{e(headline(r, blind))}</h1>']
    if r.holes or door_paths:
        out.append(f'<div class="map">{svg(r, door_paths)}</div>')
    if r.fixes:
        out.append("<h2>Any one of these closes every hole</h2><ul>" + "".join(f"<li><code>{e(x)}</code></li>" for x in _fix_lines(r)) + "</ul>")
    if r.holes:
        out.append("<h2>Holes, step by step</h2>")
    for h in r.holes[:50]:
        steps = "".join(f"<li><code>{e(s.source)}</code> to <code>{e(s.target)}</code>, {e(_proto(s))}" + "".join(f"<p>{e(w)}</p>" for w in s.why) + "</li>" for s in h.steps)
        out.append(f"<article><h3>{e(_title(h))}</h3><ol>{steps}</ol></article>")
    if blind:
        out.append(f"<h2>Blind spots ({len(blind)})</h2><ul>" + "".join(f"<li><code>{e(k)}</code>: {e(v)}</li>" for k, v in sorted(blind.items())) + "</ul>")
    return "".join(out) + "</main></html>\n"


def dump(r: Report, blind: dict[str, str]) -> str:
    return json.dumps(as_dict(r, blind), indent=2) + "\n"
