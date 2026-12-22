"""Exact sets of network packets.

A packet has five numbers: protocol, source address, destination address, source port, destination
port. A Box is a range in each of the five. A Region is a list of boxes. Every firewall rule and
route is a region, so "can this traffic get through?" becomes "is the overlap empty?". There is no
sampling and no guessing: an empty region means no packet exists.
"""
from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass

Range = tuple[int, int]
Box = tuple[Range, Range, Range, Range, Range]
PROTO, SRC, DST, SPORT, DPORT = range(5)
ANY_IP: Range = (0, 2**32 - 1)
PORTS: Range = (1, 65535)
TCP, UDP = 6, 17


def cidr(text: str) -> Range:
    net = ipaddress.ip_network(text, strict=False)
    if net.version != 4:
        raise ValueError(f"{text} is not IPv4")
    return int(net.network_address), int(net.broadcast_address)


def _meet(a: Box, b: Box) -> Box | None:
    out = []
    for (al, ah), (bl, bh) in zip(a, b, strict=True):
        lo, hi = max(al, bl), min(ah, bh)
        if lo > hi:
            return None
        out.append((lo, hi))
    return tuple(out)  # type: ignore[return-value]


def _minus(a: Box, b: Box) -> list[Box]:
    """a without b, as boxes that do not overlap each other."""
    if _meet(a, b) is None:
        return [a]
    out, rest = [], list(a)
    for i, ((al, ah), (bl, bh)) in enumerate(zip(a, b, strict=True)):
        if al < bl:
            out.append((*rest[:i], (al, bl - 1), *rest[i + 1:]))
        if bh < ah:
            out.append((*rest[:i], (bh + 1, ah), *rest[i + 1:]))
        rest[i] = (max(al, bl), min(ah, bh))
    return out  # type: ignore[return-value]


@dataclass(frozen=True)
class Region:
    boxes: tuple[Box, ...] = ()

    @classmethod
    def of(cls, proto: Range = (0, 255), src: Range = ANY_IP, dst: Range = ANY_IP, sport: Range = PORTS, dport: Range = PORTS) -> Region:
        return cls(((proto, src, dst, sport, dport),))

    def __bool__(self) -> bool:
        return bool(self.boxes)

    def __and__(self, other: Region) -> Region:
        return Region(tuple(m for a in self.boxes for b in other.boxes if (m := _meet(a, b))))

    def __sub__(self, other: Region) -> Region:
        left = list(self.boxes)
        for b in other.boxes:
            left = [piece for a in left for piece in _minus(a, b)]
        return Region(tuple(left))

    def __or__(self, other: Region) -> Region:
        return Region(self.boxes + (other - self).boxes)

    def reply(self) -> Region:
        """The answers to these packets: source and destination swapped."""
        return Region(tuple((p, d, s, dp, sp) for p, s, d, sp, dp in self.boxes))

    def has(self, packet: tuple[int, int, int, int, int]) -> bool:
        return any(all(lo <= v <= hi for v, (lo, hi) in zip(packet, box, strict=True)) for box in self.boxes)

    def example(self) -> tuple[int, int, int, int, int]:
        """One packet from the region, with a normal-looking source port when that is possible."""
        def pick(box: Box) -> tuple[int, ...]:
            return tuple(50000 if i == SPORT and lo <= 50000 <= hi else lo for i, (lo, hi) in enumerate(box))
        return min((pick(b) for b in self.boxes), key=lambda p: (p[SPORT] != 50000, p[DPORT], p))  # type: ignore[return-value]

    def ports(self) -> list[Range]:
        return merge(b[DPORT] for b in self.boxes)


def union(regions: Iterable[Region]) -> Region:
    out = Region()
    for r in regions:
        out = out | r
    return out


def merge(ranges: Iterable[Range]) -> list[Range]:
    out: list[Range] = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def show_ports(ranges: list[Range]) -> str:
    if ranges == [PORTS]:
        return "any port"
    return ", ".join(str(lo) if lo == hi else f"{lo}-{hi}" for lo, hi in ranges)
