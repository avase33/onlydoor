"""Load onlydoor.yaml: what is sensitive, and which routes are meant to exist."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .doors import Door


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Policy:
    sensitive: list[dict[str, Any]]
    doors: list[Door]


def _mapping(where: str, value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PolicyError(f"{where}: expected a mapping")
    if unknown := set(value) - allowed:
        raise PolicyError(f"{where}: unknown setting {', '.join(sorted(map(str, unknown)))}")
    return value


def _port(where: str, value: Any) -> tuple[int, int]:
    lo, _, hi = str(value).partition("-")
    try:
        span = int(lo), int(hi or lo)
    except ValueError:
        raise PolicyError(f"{where}: {value!r} is not a port") from None
    if not 1 <= span[0] <= span[1] <= 65535:
        raise PolicyError(f"{where}: {value!r} is not a port")
    return span


def parse(data: Any) -> Policy:
    d = _mapping("policy", data, {"version", "sensitive", "doors"})
    if d.get("version") != 1:
        raise PolicyError("policy: version must be 1")
    sensitive = []
    for i, s in enumerate(d.get("sensitive") or []):
        s = _mapping(f"sensitive[{i}]", s, {"tag", "address"})
        if len(s) != 1:
            raise PolicyError(f"sensitive[{i}]: give either tag or address")
        if "tag" in s and (not isinstance(s["tag"], dict) or not s["tag"]):
            raise PolicyError(f"sensitive[{i}].tag: expected name: value")
        sensitive.append(s)
    if not sensitive:
        raise PolicyError("policy: nothing is marked sensitive, so there is nothing to protect")
    doors = []
    for i, raw in enumerate(d.get("doors") or []):
        raw = _mapping(f"doors[{i}]", raw, {"path", "ports"})
        path = raw.get("path")
        if not isinstance(path, list) or len(path) < 2 or path[0] != "internet":
            raise PolicyError(f"doors[{i}].path: a list that starts with internet")
        ports = tuple(_port(f"doors[{i}].ports", p) for p in raw.get("ports") or ["1-65535"])
        doors.append(Door(tuple(map(str, path)), ports))
    return Policy(sensitive, doors)


def load(path: Path) -> Policy:
    return parse(yaml.safe_load(path.read_text(encoding="utf-8")))
