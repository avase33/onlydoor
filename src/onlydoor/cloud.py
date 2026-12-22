"""A small, plain model of the network, separate from Terraform so it can be tested on its own."""
from __future__ import annotations

from dataclasses import dataclass, field

from .region import PORTS, Range

EVERYTHING = "0.0.0.0/0"


@dataclass(frozen=True)
class Rule:
    """One security group rule. The other side is an address range or another security group."""
    key: str                          # what to show, and what to switch off when looking for a fix
    proto: Range = (0, 255)
    ports: Range = PORTS
    peer_cidr: str | None = None
    peer_group: str | None = None


@dataclass
class Group:
    name: str
    ingress: list[Rule] = field(default_factory=list)
    egress: list[Rule] = field(default_factory=list)


@dataclass(frozen=True)
class AclRule:
    number: int
    allow: bool
    cidr: str
    proto: Range = (0, 255)
    ports: Range = PORTS


@dataclass
class Acl:
    name: str
    ingress: list[AclRule] = field(default_factory=list)
    egress: list[AclRule] = field(default_factory=list)


@dataclass(frozen=True)
class Route:
    key: str
    cidr: str
    target: str                       # "igw", "nat", "peer:<name>", "tgw:<name>", "other"


@dataclass
class Vpc:
    name: str
    cidrs: list[str]
    has_igw: bool = False


@dataclass
class Subnet:
    name: str
    vpc: str
    cidr: str
    routes: list[Route] = field(default_factory=list)
    acl: Acl | None = None            # None is the default ACL, which allows everything


@dataclass(frozen=True)
class Peering:
    name: str
    a: str
    b: str


@dataclass
class TgwTable:
    """What a transit gateway does with traffic from the networks that use this table."""
    vpcs: set[str] = field(default_factory=set)              # networks whose traffic uses it
    routes: list[tuple[str, str | None]] = field(default_factory=list)  # (range, network), None drops it


@dataclass
class Endpoint:
    name: str
    kind: str                         # compute | lb | data
    subnets: list[str]
    groups: list[str]
    public: str | None = None         # why it has a public address, or None
    listens: list[Range] | None = None  # None: any port
    role: str | None = None


@dataclass(frozen=True)
class Grant:
    """A permission edge: whoever holds `source` can read `bucket`."""
    source: str                       # endpoint name or "internet"
    bucket: str
    why: tuple[str, ...]
    keys: tuple[str, ...]


@dataclass
class Cloud:
    vpcs: dict[str, Vpc] = field(default_factory=dict)
    subnets: dict[str, Subnet] = field(default_factory=dict)
    groups: dict[str, Group] = field(default_factory=dict)
    peerings: dict[str, Peering] = field(default_factory=dict)
    tgws: dict[str, list[TgwTable]] = field(default_factory=dict)
    tgw_groups: set[str] = field(default_factory=set)        # transit gateways where rules may name groups on the far side
    endpoints: dict[str, Endpoint] = field(default_factory=dict)
    forwards: dict[tuple[str, str], list[Range]] = field(default_factory=dict)  # load balancer -> target: ports
    grants: list[Grant] = field(default_factory=list)
    buckets: set[str] = field(default_factory=set)
    sensitive: set[str] = field(default_factory=set)
