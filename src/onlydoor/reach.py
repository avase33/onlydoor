"""Work out exactly which packets can travel from one place to another."""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from .cloud import Acl, Cloud, Endpoint, Group, Rule, Subnet
from .region import ANY_IP, TCP, UDP, Range, Region, cidr, union

INTERNET = "internet"
LIVE = Region.of((TCP, TCP)) | Region.of((UDP, UDP))
_PRIVATE = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3")
OUTSIDE = Region.of() - union(Region.of(src=cidr(c)) for c in _PRIVATE)


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    region: Region | None             # None for a permission, which has no packets
    why: tuple[str, ...]
    keys: tuple[str, ...]             # rules this step depends on


def _acl(acl: Acl | None, inbound: bool) -> Region:
    if acl is None:
        return Region.of()
    left, allowed = Region.of(), Region()
    for r in sorted(acl.ingress if inbound else acl.egress, key=lambda r: r.number):
        hit = Region.of(r.proto, dport=r.ports, **{"src" if inbound else "dst": cidr(r.cidr)})
        if r.allow:
            allowed = allowed | (left & hit)
        left = left - hit
    return allowed


class Reach:
    def __init__(self, cloud: Cloud, off: frozenset[str] = frozenset()) -> None:
        self.c, self.off = cloud, off

    # ------------------------------------------------------------------ firewalls
    def _rule(self, r: Rule, inbound: bool, peer: Endpoint | None, by_group: bool) -> Region:
        if r.key in self.off:
            return Region()
        if r.peer_group is not None:
            if not (peer and by_group and r.peer_group in peer.groups):
                return Region()
            return Region.of(r.proto, dport=r.ports)
        return Region.of(r.proto, dport=r.ports, **{"src" if inbound else "dst": cidr(r.peer_cidr or "")})

    def _groups(self, owner: Endpoint, inbound: bool, peer: Endpoint | None, by_group: bool) -> Region:
        rules = [r for g in owner.groups for r in _side(self.c.groups.get(g), inbound)]
        return union(self._rule(r, inbound, peer, by_group) for r in rules)

    # ------------------------------------------------------------------ routes
    def _routed(self, subnet: Subnet, to: str) -> Region:
        """Packets that leave `subnet` towards the given target. The most specific route wins."""
        table = [(cidr(c), "local") for c in self.c.vpcs[subnet.vpc].cidrs]
        table += [(cidr(r.cidr), r.target) for r in subnet.routes if r.key not in self.off]
        table.sort(key=lambda e: (e[0][1] - e[0][0], e[1] != "local"))
        left, out = Region.of(), Region()
        for span, target in table:
            hit = left & Region.of(dst=span)
            if target == to:
                out = out | hit
            left = left - hit
        return out

    def _tgw(self, name: str, source: str, target: str) -> Region:
        out = Region()
        for table in self.c.tgws.get(name, ()):
            if source not in table.vpcs:
                continue
            left = Region.of()
            for span, vpc in sorted(((cidr(c), v) for c, v in table.routes), key=lambda e: (e[0][1] - e[0][0], e[1] is not None)):
                hit = left & Region.of(dst=span)
                if vpc == target:
                    out = out | hit
                left = left - hit
        return out

    def _between(self, a: Subnet, b: Subnet) -> list[tuple[Region, bool, str, tuple[str, ...]]]:
        """Ways to get packets from a to b with a working way back: (packets, groups visible, label, keys)."""
        if a.name == b.name:
            return [(Region.of(), True, "", ())]  # neighbours in one subnet never use the route table
        if a.vpc == b.vpc:
            return [(self._routed(a, "local") & self._routed(b, "local").reply(), True, "", ())]
        ways = []
        for p in self.c.peerings.values():
            if {p.a, p.b} == {a.vpc, b.vpc} and p.name not in self.off:
                there, back = self._routed(a, f"peer:{p.name}"), self._routed(b, f"peer:{p.name}").reply()
                ways.append((there & back, True, f"crosses {p.name}", (p.name,)))
        for name in self.c.tgws:
            if name not in self.off:
                there = self._routed(a, f"tgw:{name}") & self._tgw(name, a.vpc, b.vpc)
                back = self._routed(b, f"tgw:{name}") & self._tgw(name, b.vpc, a.vpc)
                ways.append((there & back.reply(), name in self.c.tgw_groups, f"crosses {name}", (name,)))
        return ways

    # ------------------------------------------------------------------ steps
    def step(self, source: str, target: str) -> Edge | None:
        """Everything that can go from source to target in one hop."""
        t = self.c.endpoints[target]
        # Databases and load balancers only answer TCP. A server might answer anything.
        proto = (0, 255) if t.kind == "compute" else (TCP, TCP)
        listens = union(Region.of(proto, dport=p) for p in t.listens) if t.listens is not None else Region.of(proto)
        total, best = Region(), None
        if source == INTERNET:
            if not t.public or f"public:{target}" in self.off:
                return None
            for name in t.subnets:
                sub = self.c.subnets[name]
                if not self.c.vpcs[sub.vpc].has_igw:
                    continue
                r = LIVE & OUTSIDE & Region.of(dst=cidr(sub.cidr)) & listens & self._routed(sub, "igw").reply()
                r = r & _acl(sub.acl, True) & _acl(sub.acl, False).reply() & self._groups(t, True, None, False)
                if r and best is None:
                    best = (r, None, sub, "", (f"public:{target}",))
                total = total | r
        else:
            s = self.c.endpoints[source]
            if (forward := self.c.forwards.get((source, target))) is not None:
                listens = union(Region.of((TCP, TCP), dport=p) for p in forward)
            for a in (self.c.subnets[n] for n in s.subnets):
                for b in (self.c.subnets[n] for n in t.subnets):
                    for way, by_group, label, keys in self._between(a, b):
                        r = LIVE & Region.of(src=cidr(a.cidr), dst=cidr(b.cidr)) & listens & way
                        if a.name != b.name:
                            r = r & _acl(a.acl, False) & _acl(b.acl, True) & _acl(b.acl, False).reply() & _acl(a.acl, True).reply()
                        r = r & self._groups(s, False, t, by_group) & self._groups(t, True, s, by_group)
                        if r and best is None:
                            best = (r, a, b, label, keys)
                        total = total | r
        if not total or best is None:
            return None
        why, keys = self._explain(source, t, *best)
        return Edge(source, target, total, why, keys)

    def _explain(self, source: str, t: Endpoint, region: Region, a: Subnet | None, b: Subnet, label: str, keys: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Follow one example packet and list the rules that let it through."""
        packet = region.example()
        why, used = [], list(keys)
        if source == INTERNET:
            why.append(f"{t.name} has a public address ({t.public})")
            path, there, back = ["igw"], packet, (packet[0], packet[2], packet[1], packet[4], packet[3])
            ends = [(b, back)]
        else:
            path = [r.target for r in (a.routes if a else [])]
            there, back = packet, (packet[0], packet[2], packet[1], packet[4], packet[3])
            ends = [(a, there), (b, back)] if a else []
        if label:
            why.append(label)
        if source == INTERNET or label:
            for sub, pkt in ends:
                for r in sorted(sub.routes, key=lambda r: -ipaddress.ip_network(r.cidr).prefixlen):
                    if r.key not in self.off and cidr(r.cidr)[0] <= pkt[2] <= cidr(r.cidr)[1] and (r.target in path or source != INTERNET):
                        why.append(f"route {r.cidr} in {r.key}")
                        used.append(r.key)
                        break
        peer = self.c.endpoints.get(source)
        by_group = not any(label == f"crosses {name}" for name in self.c.tgws.keys() - self.c.tgw_groups)
        if peer:
            for r in self._matching(peer, False, t, by_group, there):
                why.append(f"{r.key} lets it out")
                used.append(r.key)
                break
        for r in self._matching(t, True, peer, by_group, there):
            why.append(f"{r.key} lets it in")
            used.append(r.key)
            break
        return tuple(why), tuple(dict.fromkeys(used))

    def _matching(self, owner: Endpoint, inbound: bool, peer: Endpoint | None, by_group: bool, packet: tuple[int, int, int, int, int]) -> list[Rule]:
        rules = [r for g in owner.groups for r in _side(self.c.groups.get(g), inbound)]
        return [r for r in rules if self._rule(r, inbound, peer, by_group).has(packet)]

    def edges(self) -> list[Edge]:
        out = []
        names = list(self.c.endpoints)
        for source in (INTERNET, *names):
            kind = "internet" if source == INTERNET else self.c.endpoints[source].kind
            if kind == "data":
                continue  # a database is where a route ends
            for target in names:
                if source == target or (kind == "lb" and (source, target) not in self.c.forwards):
                    continue
                if e := self.step(source, target):
                    out.append(e)
        out += [Edge(g.source, g.bucket, None, g.why, g.keys) for g in self.c.grants if not self.off & set(g.keys)]
        return out


def _side(g: Group | None, inbound: bool) -> list[Rule]:
    return [] if g is None else g.ingress if inbound else g.egress


__all__ = ["ANY_IP", "INTERNET", "Edge", "Range", "Reach"]
