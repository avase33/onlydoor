"""Build random clouds, including badly configured ones."""
import ipaddress
import random

from onlydoor.cloud import Acl, AclRule, Cloud, Endpoint, Group, Peering, Route, Rule, Subnet, TgwTable, Vpc

PORT_POINTS = [1, 22, 80, 443, 1023, 1024, 5432, 8080, 32768, 65535]


def span(r):
    a, b = sorted((r.choice(PORT_POINTS), r.choice(PORT_POINTS)))
    return r.choice([(a, a), (a, b), (1, 65535)])


def proto(r):
    return r.choice([(6, 6), (6, 6), (17, 17), (0, 255)])


def make(seed: int) -> Cloud:
    r = random.Random(seed)
    c = Cloud()
    for i in range(r.randint(1, 3)):
        c.vpcs[f"v{i}"] = Vpc(f"v{i}", [f"10.{i}.0.0/16"], r.random() < 0.7)
        for j in range(r.randint(1, 3)):
            c.subnets[f"v{i}s{j}"] = Subnet(f"v{i}s{j}", f"v{i}", f"10.{i}.{j}.0/24")
    ranges = ["0.0.0.0/0", "0.0.0.0/0", "0.0.0.0/1", "10.0.0.0/8", "203.0.113.0/24", "10.0.0.0/15", *(s.cidr for s in c.subnets.values()), *(v.cidrs[0] for v in c.vpcs.values())]
    names = list(c.vpcs)
    for i in range(len(names)):
        for j in range(i):
            if r.random() < 0.6:
                c.peerings[f"p{j}{i}"] = Peering(f"p{j}{i}", names[j], names[i])
    if len(names) > 1 and r.random() < 0.6:
        tables = [TgwTable() for _ in range(r.randint(1, 2))]
        for v in names:
            if r.random() < 0.85:
                r.choice(tables).vpcs.add(v)
        for t in tables:
            for _ in range(r.randint(0, 4)):
                v = r.choice(names)
                t.routes.append((r.choice([c.vpcs[v].cidrs[0], "10.0.0.0/8", f"10.{r.randint(0, 2)}.{r.randint(0, 2)}.0/24"]), r.choice([v, v, None])))
        # Two routes for one range cannot exist in a real table.
        for t in tables:
            t.routes = list({cidr: (cidr, v) for cidr, v in t.routes}.values())
            if r.random() < 0.6:  # often enough, a table that really connects everyone
                t.routes += [(c.vpcs[v].cidrs[0], v) for v in names if c.vpcs[v].cidrs[0] not in {x for x, _ in t.routes}]
        c.tgws["t"] = tables
        if r.random() < 0.4:
            c.tgw_groups.add("t")
    targets = ["igw", "igw", "nat", "other", *(f"peer:{p}" for p in c.peerings), *(["tgw:t"] * 2 if c.tgws else [])]
    for s in c.subnets.values():
        routes = {}
        for k in range(r.randint(0, 5)):
            cidr = r.choice(ranges + ["0.0.0.0/0"])
            if cidr not in c.vpcs[s.vpc].cidrs:
                # Inside a network's own range AWS only accepts appliances as the next stop.
                own = ipaddress.ip_network(cidr).subnet_of(ipaddress.ip_network(c.vpcs[s.vpc].cidrs[0]))
                routes[cidr] = Route(f"{s.name}r{k}", cidr, r.choice(["nat", "other"] if own else targets))
        if c.tgws and r.random() < 0.4:
            routes["10.0.0.0/8"] = Route(f"{s.name}tgw", "10.0.0.0/8", "tgw:t")
        s.routes = list(routes.values())
        if r.random() < 0.5:
            s.acl = Acl(f"{s.name}acl", *([AclRule(n, r.random() < 0.7, r.choice(ranges), proto(r), span(r)) for n in r.sample(range(1, 100), r.randint(1, 4))] for _ in range(2)))
    groups = [f"g{i}" for i in range(r.randint(1, 4))]
    for g in groups:
        def rules(side, g=g):
            return [Rule(f"{g}{side}{k}", proto(r), span(r), **({"peer_cidr": r.choice(ranges)} if r.random() < 0.6 else {"peer_group": r.choice(groups)})) for k in range(r.randint(0, 4))]
        c.groups[g] = Group(g, rules("in"), rules("out") + ([Rule(f"{g}all", peer_cidr="0.0.0.0/0")] if r.random() < 0.6 else []))
    for i in range(r.randint(2, 5)):
        kind = r.choice(["compute", "compute", "data", "lb"])
        home = r.choice(names)
        subs = [s for s in c.subnets if c.subnets[s].vpc == home]
        c.endpoints[f"e{i}"] = Endpoint(f"e{i}", kind, r.sample(subs, r.randint(1, len(subs))), r.sample(groups, r.randint(1, len(groups))), "yes" if r.random() < 0.6 else None,
                                        None if kind == "compute" else [span(r)])
    for a in c.endpoints.values():
        for b in c.endpoints.values():
            if a.kind == "lb" and b.kind == "compute" and r.random() < 0.7:
                c.forwards[(a.name, b.name)] = [span(r)]
    return c


def packets(r: random.Random, c: Cloud, source: str, target: str, count: int):
    """Packets that land on the edges of rules, where mistakes hide."""
    def address(name):
        if name == "internet":
            return int(ipaddress.ip_address(r.choice(["8.8.8.8", "203.0.113.9", "127.255.255.255", "128.0.0.0", "1.0.0.0", "223.255.255.255", "10.0.0.5", "192.167.255.255"])))
        net = ipaddress.ip_network(c.subnets[r.choice(c.endpoints[name].subnets)].cidr)
        return int(net.network_address) + r.choice([0, 1, 77, 255])

    def port():
        return min(65535, max(1, r.choice(PORT_POINTS) + r.choice([-1, 0, 0, 1])))
    for _ in range(count):
        yield r.choice([6, 6, 17]), address(source), address(target), port(), port()
