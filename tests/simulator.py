"""A second opinion, written separately from the engine.

The engine works with whole sets of packets. This walks one packet at a time through the network the
way the AWS documentation describes it: security group out, route, network ACLs, security group in,
then the reply. It shares the plain data model with the engine and none of its logic.
"""
import ipaddress

from onlydoor.cloud import Cloud, Endpoint, Subnet

NOT_PUBLIC = [ipaddress.ip_network(n) for n in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3")]


def inside(address, network):
    return address in ipaddress.ip_network(network)


def matches(rule, proto, port):
    return rule.proto[0] <= proto <= rule.proto[1] and rule.ports[0] <= port <= rule.ports[1]


def firewall(cloud, owner, inbound, other, other_ip, proto, port, groups_count):
    for name in owner.groups:
        group = cloud.groups.get(name)
        if group is None:
            continue
        for rule in group.ingress if inbound else group.egress:
            if not matches(rule, proto, port):
                continue
            if rule.peer_group is None and inside(other_ip, rule.peer_cidr):
                return True
            if rule.peer_group is not None and groups_count and other is not None and rule.peer_group in other.groups:
                return True
    return False


def acl(subnet: Subnet, inbound, other_ip, proto, port):
    if subnet.acl is None:
        return True
    for rule in sorted(subnet.acl.ingress if inbound else subnet.acl.egress, key=lambda r: r.number):
        if matches(rule, proto, port) and inside(other_ip, rule.cidr):
            return rule.allow
    return False


def next_hop(cloud, subnet, to_ip):
    """The most specific route wins. The network's own range always has a route."""
    options = [(ipaddress.ip_network(c).prefixlen, 1, "local") for c in cloud.vpcs[subnet.vpc].cidrs if inside(to_ip, c)]
    options += [(ipaddress.ip_network(r.cidr).prefixlen, 0, r.target) for r in subnet.routes if inside(to_ip, r.cidr)]
    return max(options)[2] if options else None


def lands_in(cloud, subnet, to_ip):
    """Which network does a packet end up in after leaving this subnet?"""
    hop = next_hop(cloud, subnet, to_ip)
    if hop == "local":
        return subnet.vpc
    if hop and hop.startswith("peer:"):
        p = cloud.peerings[hop[5:]]
        return p.b if p.a == subnet.vpc else p.a if p.b == subnet.vpc else None
    if hop and hop.startswith("tgw:"):
        for table in cloud.tgws[hop[4:]]:
            if subnet.vpc in table.vpcs:
                options = [(ipaddress.ip_network(c).prefixlen, v is None, v) for c, v in table.routes if inside(to_ip, c)]
                if options:
                    best = max(o[:2] for o in options)
                    return next(o[2] for o in options if o[:2] == best)
        return None
    return None


def answers(target: Endpoint, proto, port, ports):
    if target.kind != "compute" and proto != 6:
        return False
    return ports is None or any(lo <= port <= hi for lo, hi in ports)


def travels(cloud: Cloud, source, target, packet) -> bool:
    proto, s, d, sport, dport = packet
    if proto not in (6, 17) or not (1 <= sport <= 65535 and 1 <= dport <= 65535):
        return False
    src, dst = ipaddress.ip_address(s), ipaddress.ip_address(d)
    t = cloud.endpoints[target]
    homes = [cloud.subnets[n] for n in t.subnets if inside(dst, cloud.subnets[n].cidr)]
    if source == "internet":
        if not t.public or any(src in n for n in NOT_PUBLIC) or not answers(t, proto, dport, t.listens):
            return False
        return any(cloud.vpcs[b.vpc].has_igw and next_hop(cloud, b, src) == "igw" and acl(b, True, src, proto, dport)
                   and firewall(cloud, t, True, None, src, proto, dport, False) and acl(b, False, src, proto, sport) for b in homes)
    me = cloud.endpoints[source]
    if me.kind == "lb" and proto != 6:
        return False
    if not answers(t, proto, dport, cloud.forwards.get((source, target), t.listens)):
        return False
    for a in [cloud.subnets[n] for n in me.subnets if inside(src, cloud.subnets[n].cidr)]:
        for b in homes:
            if a.name == b.name:  # neighbours talk directly: no route table, no network ACL
                if firewall(cloud, me, False, t, dst, proto, dport, True) and firewall(cloud, t, True, me, src, proto, dport, True):
                    return True
                continue
            if lands_in(cloud, a, dst) != b.vpc or lands_in(cloud, b, src) != a.vpc:
                continue
            there, back = next_hop(cloud, a, dst), next_hop(cloud, b, src)
            if there != back:
                continue  # stateful firewalls drop replies that return another way
            by_group = not there.startswith("tgw:") or there[4:] in cloud.tgw_groups
            if not firewall(cloud, me, False, t, dst, proto, dport, by_group) or not firewall(cloud, t, True, me, src, proto, dport, by_group):
                continue
            if not (acl(a, False, dst, proto, dport) and acl(b, True, src, proto, dport) and acl(b, False, src, proto, sport) and acl(a, True, dst, proto, sport)):
                continue
            return True
    return False
