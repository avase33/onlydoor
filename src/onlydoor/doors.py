"""Compare every route that exists with the routes you meant to open."""
from __future__ import annotations

import fnmatch
import itertools
from dataclasses import dataclass, field

from .cloud import Cloud
from .reach import INTERNET, Edge, Reach
from .region import PORTS, Range, Region, show_ports, union

MAX_HOPS = 6


@dataclass(frozen=True)
class Door:
    path: tuple[str, ...]
    ports: tuple[Range, ...] = (PORTS,)


@dataclass(frozen=True)
class Hole:
    steps: tuple[Edge, ...]
    entry_ports: str
    behind_door: bool = False         # same places as a declared door, but through extra ports

    @property
    def path(self) -> tuple[str, ...]:
        return (self.steps[0].source, *(e.target for e in self.steps))


@dataclass(frozen=True)
class Fix:
    remove: tuple[str, ...]
    closes: int
    breaks: tuple[str, ...] = ()      # declared doors that would stop working


@dataclass
class Report:
    holes: list[Hole]
    open_doors: list[Door]
    missing_doors: list[Door]
    fixes: list[Fix] = field(default_factory=list)
    truncated: bool = False
    detours: int = 0                  # longer ways around that add nothing


def _paths(edges: list[Edge], goals: set[str], limit: int = 2000) -> tuple[list[tuple[Edge, ...]], bool]:
    """All routes from the internet to a goal that visit no place twice, shortest first."""
    nexts: dict[str, list[Edge]] = {}
    for e in edges:
        nexts.setdefault(e.source, []).append(e)
    found: list[tuple[Edge, ...]] = []
    layer: list[tuple[Edge, ...]] = [(e,) for e in nexts.get(INTERNET, ())]
    for _ in range(MAX_HOPS):
        following = []
        for path in layer:
            last = path[-1].target
            if last in goals:
                found.append(path)
                if len(found) >= limit:
                    return found, True
                continue
            seen = {INTERNET, *(e.target for e in path)}
            following += [(*path, e) for e in nexts.get(last, ()) if e.target not in seen]
        if len(following) > 50 * limit:
            return found, True
        layer = following
    return found, any(p[-1].target not in goals and nexts.get(p[-1].target) for p in layer)


def _match(path: tuple[str, ...], door: Door) -> bool:
    return len(path) == len(door.path) and all(fnmatch.fnmatchcase(a, _escape(b)) for a, b in zip(path, door.path, strict=True))


def _escape(pattern: str) -> str:
    return pattern.replace("[", "[[]")  # aws_instance.web[0] is an address, not a character class


def _is_detour(steps: tuple[Edge, ...], direct: set[tuple[str, str]]) -> bool:
    """True if an earlier stop can already reach the same data in one step.

    That shorter route is judged on its own, as a hole or as a declared door, so the longer one adds
    nothing an attacker does not already have.
    """
    return any((e.target, steps[-1].target) in direct for e in steps[:-2])


def find(cloud: Cloud, doors: list[Door], off: frozenset[str] = frozenset()) -> tuple[list[Hole], list[Door], bool, int]:
    edges = Reach(cloud, off).edges()
    routes, cut = _paths(edges, cloud.sensitive)
    direct = {(e.source, e.target) for e in edges}
    holes, used, detours = [], [], 0
    for steps in routes:
        path = (INTERNET, *(e.target for e in steps))
        matching = [d for d in doors if _match(path, d)]
        entry = steps[0].region
        used += [d for d in matching if d not in used and (entry is None or entry & union(Region.of(dport=p) for p in d.ports))]
        if matching:
            if entry is None:
                continue
            extra = entry - union(Region.of(dport=p) for d in matching for p in d.ports)
            if not extra:
                continue
            holes.append(Hole(steps, show_ports(extra.ports()), True))
        elif _is_detour(steps, direct):
            detours += 1
        else:
            holes.append(Hole(steps, show_ports(entry.ports()) if entry else ""))
    return holes, used, cut, detours


def check(cloud: Cloud, doors: list[Door]) -> Report:
    holes, used, cut, detours = find(cloud, doors)
    report = Report(holes, used, [d for d in doors if d not in used], truncated=cut, detours=detours)
    if holes:
        report.fixes = _fixes(cloud, doors, holes, used)
    return report


def _fixes(cloud: Cloud, doors: list[Door], holes: list[Hole], used: list[Door]) -> list[Fix]:
    """Try switching rules off and run the whole check again. A fix is only listed if the rerun is clean."""
    counts: dict[str, int] = {}
    for h in holes:
        for key in {k for e in h.steps for k in e.keys}:
            counts[key] = counts.get(key, 0) + 1
    # Closest to the data first, and firewall rules before routes: usually the smallest change.
    last = {k for h in holes for k in h.steps[-1].keys}
    order = sorted(counts, key=lambda k: (-counts[k], k not in last, "security_group" not in k, " egress" in k, k))[:40]

    def attempt(keys: tuple[str, ...]) -> Fix | None:
        left, still, _, _ = find(cloud, doors, frozenset(keys))
        if left:
            return None
        return Fix(keys, len(holes), tuple(" > ".join(d.path) for d in used if d not in still))

    singles = [f for k in order if (f := attempt((k,)))]
    good = [f for f in singles if not f.breaks]
    if good:
        return good
    pairs = [f for pair in itertools.combinations(order[:12], 2) if (f := attempt(pair)) and not f.breaks]
    return pairs[:3] or singles
