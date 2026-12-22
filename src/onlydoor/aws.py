"""Turn a Terraform plan for AWS into the plain model in cloud.py."""
from __future__ import annotations

import fnmatch
import json
from typing import Any

from .cloud import Acl, AclRule, Cloud, Endpoint, Grant, Group, Peering, Route, Rule, Subnet, TgwTable, Vpc
from .plan import Plan, Resource, collect
from .region import PORTS, Range

DB_PORTS = {"postgres": 5432, "aurora-postgresql": 5432, "mysql": 3306, "aurora-mysql": 3306, "mariadb": 3306, "oracle": 1521, "sqlserver": 1433, "db2": 50000}
# Things that can carry traffic or hold data but are not modelled yet. They are named in the report.
NOT_MODELLED = (
    "aws_vpn_connection", "aws_vpn_gateway", "aws_dx_gateway", "aws_ec2_client_vpn_endpoint", "aws_networkfirewall_firewall", "aws_globalaccelerator_accelerator",
    "aws_vpc_endpoint_service", "aws_lambda_function", "aws_lambda_function_url", "aws_eks_cluster", "aws_eks_node_group", "aws_api_gateway_rest_api", "aws_apigatewayv2_api",
    "aws_opensearch_domain", "aws_redshift_cluster", "aws_dynamodb_table", "aws_efs_file_system", "aws_docdb_cluster", "aws_neptune_cluster", "aws_msk_cluster",
    "aws_network_interface", "aws_spot_instance_request", "aws_default_security_group", "aws_default_network_acl", "aws_vpc_ipv4_cidr_block_association", "aws_elb",
    "aws_vpc_security_group_vpc_association", "aws_network_interface_sg_attachment", "aws_route53_resolver_endpoint", "aws_vpclattice_service", "aws_cloudfront_distribution")
MANAGED = {"AdministratorAccess": (["*"], ["*"]), "PowerUserAccess": (["*"], ["*"]), "AmazonS3FullAccess": (["s3:*"], ["*"]),
           "AmazonS3ReadOnlyAccess": (["s3:Get*", "s3:List*"], ["*"]), "ReadOnlyAccess": (["s3:Get*", "s3:List*"], ["*"])}
HARMLESS = ("AmazonSSMManagedInstanceCore", "CloudWatchAgentServerPolicy", "AmazonEC2ContainerRegistryReadOnly", "AmazonECSTaskExecutionRolePolicy")


def build(plan: Plan, sensitive: list[dict[str, Any]]) -> Cloud:
    return _Builder(plan, sensitive).run()


def _proto(value: Any) -> Range | None:
    text = str(value).lower()
    table: dict[str, Range | None] = {"-1": (0, 255), "all": (0, 255), "tcp": (6, 6), "6": (6, 6), "udp": (17, 17), "17": (17, 17)}
    return table.get(text)


def _ports(proto: Range, lo: Any, hi: Any) -> Range | None:
    if proto == (0, 255) or lo in (None, -1):
        return PORTS
    lo, hi = max(int(lo), 1), min(int(hi if hi is not None else lo), 65535)
    return (lo, hi) if lo <= hi else None


class _Builder:
    def __init__(self, plan: Plan, sensitive: list[dict[str, Any]]) -> None:
        self.p, self.want, self.c = plan, sensitive, Cloud()

    def run(self) -> Cloud:
        self._network()
        self._groups()
        self._acls()
        self._routes()
        self._transit()
        self._compute()
        self._data()
        self._balancers()
        self._buckets()
        self._mark_sensitive()
        for r in self.p.of(*NOT_MODELLED):
            self.p.blind[r.address] = f"{r.type} is not modelled, so routes through it are not checked"
        return self.c

    def _one(self, r: Resource, attr: str, *types: str) -> str | None:
        found = self.p.targets(r, attr, types)
        return found[0].address if found else None

    # ------------------------------------------------------------------ network
    def _network(self) -> None:
        for r in self.p.of("aws_vpc"):
            if not r.get("cidr_block"):
                self.p.blind[r.address] = "address range is only known after apply"
                continue
            self.c.vpcs[r.address] = Vpc(r.address, [r.values["cidr_block"]])
        for r in self.p.of("aws_internet_gateway"):
            for vpc in self.p.targets(r, "vpc_id", ("aws_vpc",)):
                if vpc.address in self.c.vpcs:
                    self.c.vpcs[vpc.address].has_igw = True
        for r in self.p.of("aws_internet_gateway_attachment"):
            for vpc in self.p.targets(r, "vpc_id", ("aws_vpc",)):
                self.c.vpcs[vpc.address].has_igw = True
        for r in self.p.of("aws_subnet"):
            vpc_name = self._one(r, "vpc_id", "aws_vpc")
            if vpc_name not in self.c.vpcs:
                continue
            if not r.get("cidr_block"):
                self.p.blind[r.address] = "address range is only known after apply"
                continue
            self.c.subnets[r.address] = Subnet(r.address, vpc_name, r.values["cidr_block"])
        for r in self.p.of("aws_vpc_peering_connection"):
            a, b = self._one(r, "vpc_id", "aws_vpc"), self._one(r, "peer_vpc_id", "aws_vpc")
            if a and b:
                self.c.peerings[r.address] = Peering(r.address, a, b)

    # ------------------------------------------------------------------ security groups
    def _groups(self) -> None:
        groups = self.p.of("aws_security_group")
        for r in groups:
            self.c.groups[r.address] = Group(r.address)
        for r in groups:
            g = self.c.groups[r.address]
            for side, rules in (("ingress", g.ingress), ("egress", g.egress)):
                # Terraform removes AWS's default "allow all out" rule, so no egress block means no egress.
                blocks = r.values.get(side) or []
                flags = r.unknown.get(side)
                for i, block in enumerate(blocks):
                    flag = flags[i] if isinstance(flags, list) and i < len(flags) else {}
                    self._add_rules(rules, r, side, block, flag if isinstance(flag, dict) else {}, r, side)
                if flags is True and side in r.expr:
                    self.p.blind[f"{r.address}.{side}"] = "rules are only known after apply"
        for r in self.p.of("aws_security_group_rule"):
            for owner in self.p.targets(r, "security_group_id", ("aws_security_group",)):
                side = "ingress" if r.get("type") == "ingress" else "egress"
                rules = getattr(self.c.groups[owner.address], side)
                self._add_rules(rules, r, side, r.values, r.unknown, owner, "source_security_group_id")
        for kind in ("ingress", "egress"):
            for r in self.p.of(f"aws_vpc_security_group_{kind}_rule"):
                for owner in self.p.targets(r, "security_group_id", ("aws_security_group",)):
                    block = {**r.values, "protocol": r.get("ip_protocol"), "cidr_blocks": [r.values["cidr_ipv4"]] if r.get("cidr_ipv4") else [],
                             "ipv6_cidr_blocks": [r.values["cidr_ipv6"]] if r.get("cidr_ipv6") else [], "prefix_list_ids": [r.values["prefix_list_id"]] if r.get("prefix_list_id") else []}
                    self._add_rules(getattr(self.c.groups[owner.address], kind), r, kind, block, r.unknown, owner, "referenced_security_group_id")

    def _add_rules(self, rules: list[Rule], r: Resource, side: str, block: dict[str, Any], flag: dict[str, Any], owner: Resource, ref_attr: str) -> None:
        inline = r is owner
        proto = _proto(block.get("protocol"))
        if proto is None:
            return  # icmp and other protocols do not carry the traffic this tool looks for
        ports = _ports(proto, block.get("from_port"), block.get("to_port"))
        if ports is None:
            return
        label = "all traffic" if proto == (0, 255) else f"{block.get('protocol')} {ports[0]}" + (f"-{ports[1]}" if ports[1] != ports[0] else "")
        where = f"{r.address} {side}" if inline else r.address
        for c in block.get("cidr_blocks") or []:
            if isinstance(c, str):
                rules.append(Rule(f"{where} ({label}, {c})", proto, ports, peer_cidr=c))
        if self.p._has_unknown(flag.get("cidr_blocks")) or self.p._has_unknown(flag.get("cidr_ipv4")):
            self.p.blind[f"{where} ({label})"] = "address range is only known after apply"
        if block.get("ipv6_cidr_blocks"):
            self.p.blind[f"{where} ({label}, IPv6)"] = "IPv6 is not modelled"
        if block.get("prefix_list_ids"):
            self.p.blind[f"{where} ({label}, prefix list)"] = "prefix lists are not modelled"
        peers: list[str] = [owner.address] if block.get("self") else []
        if inline:
            known = [x for x in block.get("security_groups") or [] if isinstance(x, str)]
            for x in known:
                if found_group := self.p.lookup(x, "aws_security_group"):
                    peers.append(found_group.address)
                else:
                    self.p.blind[f"{where} ({label})"] = f"names security group {x}, which is not in this plan"
            if self.p._has_unknown(flag.get("security_groups")):
                # One expression can hold several rules, so this may list a group that belongs to a neighbouring rule.
                found = [x.address for x in self.p.follow(collect(r.expr.get(side)), r) if x.type == "aws_security_group"]
                peers += found
                if not found:
                    self.p.blind[f"{where} ({label})"] = "source group is only known after apply"
        elif r.get(ref_attr) or flag.get(ref_attr):
            peers += [x.address for x in self.p.targets(r, ref_attr, ("aws_security_group",), required=ref_attr in r.expr)]
        for peer in dict.fromkeys(peers):
            rules.append(Rule(f"{where} ({label}, {peer})", proto, ports, peer_group=peer))

    # ------------------------------------------------------------------ network ACLs
    def _acls(self) -> None:
        acls: dict[str, Acl] = {}
        for r in self.p.of("aws_network_acl"):
            acl = acls[r.address] = Acl(r.address)
            for side in ("ingress", "egress"):
                for b in r.values.get(side) or []:
                    self._acl_rule(getattr(acl, side), r.address, b.get("rule_no"), b.get("action"), b)
            for s in self.p.targets(r, "subnet_ids", ("aws_subnet",), required="subnet_ids" in r.expr):
                if s.address in self.c.subnets:
                    self.c.subnets[s.address].acl = acl
        for r in self.p.of("aws_network_acl_rule"):
            name = self._one(r, "network_acl_id", "aws_network_acl")
            if name:
                self._acl_rule(acls[name].egress if r.get("egress") else acls[name].ingress, r.address, r.get("rule_number"), r.get("rule_action"), r.values)
        for r in self.p.of("aws_network_acl_association"):
            acl_name, sub = self._one(r, "network_acl_id", "aws_network_acl"), self._one(r, "subnet_id", "aws_subnet")
            if acl_name and sub in self.c.subnets:
                self.c.subnets[sub].acl = acls[acl_name]

    def _acl_rule(self, rules: list[AclRule], where: str, number: Any, action: Any, b: dict[str, Any]) -> None:
        proto = _proto(b.get("protocol"))
        if not b.get("cidr_block"):
            if b.get("ipv6_cidr_block"):
                self.p.blind[f"{where} (IPv6)"] = "IPv6 is not modelled"
            return
        if proto is None:
            return
        ports = _ports(proto, b.get("from_port"), b.get("to_port"))
        if ports:
            rules.append(AclRule(int(number), str(action).lower() == "allow", b["cidr_block"], proto, ports))

    # ------------------------------------------------------------------ routes
    TARGETS = (("gateway_id", "aws_internet_gateway", "igw"), ("nat_gateway_id", "aws_nat_gateway", "nat"),
               ("vpc_peering_connection_id", "aws_vpc_peering_connection", "peer:"), ("transit_gateway_id", "aws_ec2_transit_gateway", "tgw:"))

    def _routes(self) -> None:
        tables: dict[str, list[Route]] = {}
        for r in self.p.of("aws_route_table", "aws_default_route_table"):
            tables[r.address] = []
            flags = r.unknown.get("route")
            for i, b in enumerate(r.values.get("route") or []):
                flag = flags[i] if isinstance(flags, list) and i < len(flags) else {}
                self._route(tables[r.address], r, b, flag if isinstance(flag, dict) else {}, "route")
        # Every network is born with one table. Subnets use it unless they are given another.
        born = {name: f"{name} built-in route table" for name in self.c.vpcs}
        for r in self.p.of("aws_default_route_table"):
            for v in self.p.targets(r, "default_route_table_id", ("aws_vpc",)):
                born[v.address] = r.address
        for name in born.values():
            tables.setdefault(name, [])
        kinds = ("aws_route_table", "aws_default_route_table", "aws_vpc")
        for r in self.p.of("aws_route"):
            for t in self.p.targets(r, "route_table_id", kinds):
                if (name := born.get(t.address, t.address)) in tables:
                    self._route(tables[name], r, {**r.values, "cidr_block": r.get("destination_cidr_block")}, r.unknown, None)
        main = dict(born)
        for r in self.p.of("aws_main_route_table_association"):
            v, t = self._one(r, "vpc_id", "aws_vpc"), self._one(r, "route_table_id", "aws_route_table")
            if v and t:
                main[v] = t
        for s in self.c.subnets.values():
            s.routes = tables.get(main.get(s.vpc, ""), [])
        for r in self.p.of("aws_route_table_association"):
            t = self._one(r, "route_table_id", *kinds)
            t = born.get(t or "", t)
            for s in self.p.targets(r, "subnet_id", ("aws_subnet",), required="subnet_id" in r.expr):
                if t and s.address in self.c.subnets:
                    self.c.subnets[s.address].routes = tables[t]

    def _route(self, table: list[Route], r: Resource, b: dict[str, Any], flag: dict[str, Any], nested: str | None) -> None:
        if not b.get("cidr_block"):
            if b.get("ipv6_cidr_block") or b.get("destination_ipv6_cidr_block"):
                self.p.blind[f"{r.address} (IPv6 route)"] = "IPv6 is not modelled"
            elif b.get("destination_prefix_list_id") or flag.get("destination_prefix_list_id") or flag.get("cidr_block"):
                self.p.blind[f"{r.address} (route)"] = "destination is a prefix list or only known after apply"
            return
        for attr, kind, prefix in self.TARGETS:
            value, unknown = b.get(attr), flag.get(attr)
            if not value and not unknown:
                continue
            if nested:
                exact = self.p.lookup(value, kind) if value else None
                found = [exact] if exact else [x for x in self.p.follow(collect(r.expr.get(nested)), r) if x.type == kind]
            else:
                found = self.p.targets(r, attr, (kind,), required=attr in r.expr)
            for x in found[:1] if prefix in ("igw", "nat") else found:
                table.append(Route(r.address, b["cidr_block"], prefix if prefix in ("igw", "nat") else prefix + x.address))
            if found:
                return
        self.p.blind[f"{r.address} (route {b['cidr_block']})"] = "goes to something that is not modelled"
        table.append(Route(r.address, b["cidr_block"], "other"))

    # ------------------------------------------------------------------ transit gateways
    def _transit(self) -> None:
        for g in self.p.of("aws_ec2_transit_gateway"):
            attached: dict[str, str] = {}   # attachment -> network
            default = TgwTable()
            tables: dict[str, TgwTable] = {}
            auto_use, auto_learn = (g.get(f"default_route_table_{x}", "enable") == "enable" for x in ("association", "propagation"))
            own = {r.address for r in self.p.of("aws_ec2_transit_gateway_route_table") if self._one(r, "transit_gateway_id", "aws_ec2_transit_gateway") == g.address}
            tables = {name: TgwTable() for name in own}
            for a in self.p.of("aws_ec2_transit_gateway_vpc_attachment"):
                if self._one(a, "transit_gateway_id", "aws_ec2_transit_gateway") != g.address:
                    continue
                vpc = self._one(a, "vpc_id", "aws_vpc")
                if vpc not in self.c.vpcs:
                    continue
                attached[a.address] = vpc
                if auto_use and a.get("transit_gateway_default_route_table_association", True):
                    default.vpcs.add(vpc)
                if auto_learn and a.get("transit_gateway_default_route_table_propagation", True):
                    default.routes += [(c, vpc) for c in self.c.vpcs[vpc].cidrs]
            for kind in ("association", "propagation"):
                for r in self.p.of(f"aws_ec2_transit_gateway_route_table_{kind}"):
                    t = self._one(r, "transit_gateway_route_table_id", "aws_ec2_transit_gateway_route_table")
                    a_name = self._one(r, "transit_gateway_attachment_id", "aws_ec2_transit_gateway_vpc_attachment")
                    if t in tables and a_name in attached:
                        vpc = attached[a_name]
                        if kind == "association":
                            default.vpcs.discard(vpc)
                            tables[t].vpcs.add(vpc)
                        else:
                            tables[t].routes += [(c, vpc) for c in self.c.vpcs[vpc].cidrs]
            for r in self.p.of("aws_ec2_transit_gateway_route"):
                t = self._one(r, "transit_gateway_route_table_id", "aws_ec2_transit_gateway_route_table", "aws_ec2_transit_gateway")
                a_name = None if r.get("blackhole") else self._one(r, "transit_gateway_attachment_id", "aws_ec2_transit_gateway_vpc_attachment")
                table = tables.get(t or "") or (default if t == g.address else None)
                if table and r.get("destination_cidr_block"):
                    table.routes.insert(0, (r.values["destination_cidr_block"], attached.get(a_name or "")))
            self.c.tgws[g.address] = [default, *tables.values()]
            if g.get("security_group_referencing_support") == "enable":
                self.c.tgw_groups.add(g.address)

    # ------------------------------------------------------------------ servers
    def _public(self, r: Resource, subnets: list[str], flag: Any, unknown: bool) -> str | None:
        if flag is True:
            return "associate_public_ip_address = true"
        if flag is None and unknown is not False:
            for s in subnets:
                if self.p.resources[s].get("map_public_ip_on_launch"):
                    return f"{s} gives every server one"
        return None

    def _compute(self) -> None:
        fixed: dict[str, str] = {}
        for r in self.p.of("aws_eip"):
            for x in self.p.targets(r, "instance", ("aws_instance",), required="instance" in r.expr):
                fixed[x.address] = r.address
        for r in self.p.of("aws_eip_association"):
            for x in self.p.targets(r, "instance_id", ("aws_instance",), required="instance_id" in r.expr):
                fixed[x.address] = r.address
        for r in self.p.of("aws_instance"):
            if r.get("network_interface"):
                self.p.blind[r.address] = "uses a separate network interface, which is not modelled"
                continue
            subs = self._subnets(r, "subnet_id")
            groups = self._names(r, "vpc_security_group_ids", "aws_security_group")
            public = fixed.get(r.address) or self._public(r, subs, r.values.get("associate_public_ip_address"), True)
            self._endpoint(r, "compute", subs, groups, public, role=self._role(r, "iam_instance_profile"))
        for r in self.p.of("aws_autoscaling_group"):
            lts = self.p.targets(r, "launch_template", ("aws_launch_template",), required=False) or [x for x in self.p.follow(collect(r.expr), r) if x.type == "aws_launch_template"]
            if not lts:
                self.p.blind[r.address] = "launch template could not be found"
                continue
            lt, subs = lts[0], self._subnets(r, "vpc_zone_identifier")
            nic = (lt.get("network_interfaces") or [{}])[0] or {}
            groups = self._names(lt, "vpc_security_group_ids", "aws_security_group")
            if lt.get("network_interfaces"):
                groups += [x.address for x in self.p.follow(collect(lt.expr.get("network_interfaces")), lt) if x.type == "aws_security_group"]
            flag = nic.get("associate_public_ip_address")
            flag = {"true": True, "false": False}.get(str(flag).lower()) if flag not in (None, "") else None
            self._endpoint(r, "compute", subs, groups, self._public(r, subs, flag, True), role=self._role(lt, "iam_instance_profile"))
        for r in self.p.of("aws_ecs_service"):
            if not r.get("network_configuration"):
                self.p.blind[r.address] = "runs on shared hosts, which is not modelled"
                continue
            refs = self.p.follow(collect(r.expr.get("network_configuration")), r)
            subs = [x.address for x in refs if x.type == "aws_subnet" and x.address in self.c.subnets]
            groups = [x.address for x in refs if x.type == "aws_security_group"]
            if not subs:
                self.p.blind[r.address] = "its subnets could not be found"
            public = "assign_public_ip = true" if r.values["network_configuration"][0].get("assign_public_ip") else None
            tasks = self.p.targets(r, "task_definition", ("aws_ecs_task_definition",), required=False)
            role = self._one(tasks[0], "task_role_arn", "aws_iam_role") if tasks and "task_role_arn" in tasks[0].expr else None
            self._endpoint(r, "compute", subs, groups, public, role=role)

    def _subnets(self, r: Resource, attr: str) -> list[str]:
        subs = [s for s in self._names(r, attr, "aws_subnet") if s in self.c.subnets]
        if not subs and f"{r.address}.{attr}" not in self.p.blind:
            self.p.blind[f"{r.address}.{attr}"] = "its subnet could not be found"
        return subs

    def _names(self, r: Resource, attr: str, *types: str) -> list[str]:
        return [x.address for x in self.p.targets(r, attr, types, required=attr in r.expr or bool(r.values.get(attr)))]

    def _endpoint(self, r: Resource, kind: str, subs: list[str], groups: list[str], public: str | None, listens: list[Range] | None = None, role: str | None = None) -> None:
        if not groups and subs:
            self.p.blind[f"{r.address} (security group)"] = "uses the network's default security group, which is not in this plan"
        if subs:
            self.c.endpoints[r.address] = Endpoint(r.address, kind, subs, groups, public, listens, role)

    def _role(self, r: Resource, attr: str) -> str | None:
        profiles = [x for x in self.p.follow(collect(r.expr.get(attr)), r) if x.type == "aws_iam_instance_profile"]
        value = r.values.get(attr)
        if value and (named := self.p.lookup(value, "aws_iam_instance_profile")):
            profiles.append(named)
        elif value and not profiles:
            self.p.blind[f"{r.address}.{attr}"] = "its role is not in this plan"
        for p in profiles:
            if role := self._one(p, "role", "aws_iam_role"):
                return role
        return None

    # ------------------------------------------------------------------ databases
    def _data(self) -> None:
        for r in self.p.of("aws_db_instance", "aws_rds_cluster", "aws_elasticache_replication_group", "aws_elasticache_cluster"):
            if r.type == "aws_db_instance" and r.get("cluster_identifier"):
                continue
            attr = "subnet_group_name" if r.type.startswith("aws_elasticache") else "db_subnet_group_name"
            subs: list[str] = []
            for g in self.p.targets(r, attr, ("aws_db_subnet_group", "aws_elasticache_subnet_group"), required=attr in r.expr or bool(r.values.get(attr))):
                subs += self._subnets(g, "subnet_ids")
            if not subs:
                self.p.blind[r.address] = "its subnets could not be found"
                continue
            groups = self._names(r, "security_group_ids" if r.type.startswith("aws_elasticache") else "vpc_security_group_ids", "aws_security_group")
            public = "publicly_accessible = true" if r.get("publicly_accessible") else None
            if r.type == "aws_rds_cluster":
                for i in self.p.of("aws_rds_cluster_instance"):
                    if i.get("publicly_accessible") and self._one(i, "cluster_identifier", "aws_rds_cluster") == r.address:
                        public = f"{i.address} is publicly accessible"
            engine = str(r.get("engine", ""))
            default = 6379 if r.type.startswith("aws_elasticache") else next((v for k, v in DB_PORTS.items() if engine.startswith(k)), None)
            port = r.get("port") or default
            self._endpoint(r, "data", subs, groups, public, [(int(port), int(port))] if port else None)

    # ------------------------------------------------------------------ load balancers
    def _balancers(self) -> None:
        for r in self.p.of("aws_lb", "aws_alb"):
            if r.get("load_balancer_type", "application") != "application":
                self.p.blind[r.address] = f"{r.get('load_balancer_type')} load balancers are not modelled"
                continue
            listeners = [x for x in self.p.of("aws_lb_listener", "aws_alb_listener") if self._one(x, "load_balancer_arn", "aws_lb", "aws_alb") == r.address]
            ports = [(int(x.values["port"]), int(x.values["port"])) for x in listeners if x.get("port")]
            subs = self._subnets(r, "subnets")
            groups = self._names(r, "security_groups", "aws_security_group")
            self._endpoint(r, "lb", subs, groups, None if r.get("internal") else "internal = false", ports)
            sources = listeners + [x for x in self.p.of("aws_lb_listener_rule") if self._one(x, "listener_arn", "aws_lb_listener") in {y.address for y in listeners}]
            tgs = {t.address: t for x in sources for t in self.p.follow(collect(x.expr.get("default_action")) + collect(x.expr.get("action")), x) if t.type in ("aws_lb_target_group", "aws_alb_target_group")}
            for x in sources:
                for act in (x.values.get("default_action") or []) + (x.values.get("action") or []):
                    if t := self.p.lookup(act.get("target_group_arn"), "aws_lb_target_group", "aws_alb_target_group"):
                        tgs[t.address] = t
            for tg in tgs.values():
                self._targets(r.address, tg)

    def _targets(self, lb: str, tg: Resource) -> None:
        port = tg.get("port")
        spans = [(int(port), int(port))] if port else [PORTS]
        members: list[tuple[str, list[Range]]] = []
        kinds = ("aws_lb_target_group", "aws_alb_target_group")
        for r in self.p.of("aws_lb_target_group_attachment", "aws_alb_target_group_attachment"):
            if self._one(r, "target_group_arn", *kinds) == tg.address:
                own = [(int(r.values["port"]), int(r.values["port"]))] if r.get("port") else spans
                members += [(x.address, own) for x in self.p.targets(r, "target_id", ("aws_instance",))]
        for r in self.p.of("aws_autoscaling_group"):
            if tg in self.p.targets(r, "target_group_arns", kinds, required=False):
                members.append((r.address, spans))
        for r in self.p.of("aws_autoscaling_attachment"):
            if self._one(r, "lb_target_group_arn", *kinds) == tg.address and (asg := self._one(r, "autoscaling_group_name", "aws_autoscaling_group")):
                members.append((asg, spans))
        for r in self.p.of("aws_ecs_service"):
            if tg in self.p.follow(collect(r.expr.get("load_balancer")), r):
                members.append((r.address, [(int(b["container_port"]),) * 2 for b in r.values.get("load_balancer") or [] if b.get("container_port")] or spans))  # type: ignore[misc]
        for name, ports in members:
            if name in self.c.endpoints and lb in self.c.endpoints:
                self.c.forwards.setdefault((lb, name), []).extend(ports)

    # ------------------------------------------------------------------ buckets and permissions
    def _buckets(self) -> None:
        buckets = {r.address: r for r in self.p.of("aws_s3_bucket")}
        self.c.buckets = set(buckets)
        blocks: dict[str, Resource] = {}
        for r in self.p.of("aws_s3_bucket_public_access_block"):
            if b := self._one(r, "bucket", "aws_s3_bucket"):
                blocks[b] = r
        for r in self.p.of("aws_s3_bucket_policy"):
            b = self._one(r, "bucket", "aws_s3_bucket")
            if not b:
                continue
            block = blocks.get(b)
            if block is None and buckets[b].exists:
                self.p.blind[f"{b} (public access)"] = "the bucket is older than this plan and its public access settings are not in it"
            if block is None or (block.get("block_public_policy") or block.get("restrict_public_buckets")):
                continue  # new buckets block public policies unless that is switched off
            for effect, principals, actions, _, _ in self._statements(r, "policy"):
                if effect == "Allow" and "*" in principals and _reads(actions):
                    self.c.grants.append(Grant("internet", b, (f"{r.address} lets anyone read it", f"{block.address} does not stop public policies"), (r.address,)))
                    break
        for r in self.p.of("aws_s3_bucket_acl"):
            if str(r.get("acl", "")).startswith("public"):
                self.p.blind[r.address] = "public bucket ACLs are not modelled"
        by_role: dict[str, list[tuple[str, Resource | None, str, str]]] = {}
        for r in self.p.of("aws_iam_role_policy"):
            if role := self._one(r, "role", "aws_iam_role"):
                by_role.setdefault(role, []).append((r.address, r, "policy", ""))
        for r in self.p.of("aws_iam_role_policy_attachment"):
            if not (role := self._one(r, "role", "aws_iam_role")):
                continue
            arn = r.get("policy_arn")
            if isinstance(arn, str) and arn.startswith("arn:aws:iam::aws:policy/"):
                by_role.setdefault(role, []).append((r.address, None, "", arn.rsplit("/", 1)[1]))
            else:
                by_role.setdefault(role, []).extend((r.address, p, "policy", "") for p in self.p.targets(r, "policy_arn", ("aws_iam_policy",)))
        for e in list(self.c.endpoints.values()):
            for key, res, attr, managed in by_role.get(e.role or "", ()):
                for b in buckets:
                    why = self._can_read(buckets[b], key, res, attr, managed)
                    if why:
                        self.c.grants.append(Grant(e.name, b, (f"{e.name} runs as {e.role}", why), (key,)))

    def _can_read(self, bucket: Resource, key: str, res: Resource | None, attr: str, managed: str) -> str | None:
        if res is None:
            if managed in MANAGED:
                return f"{key} attaches {managed}"
            if managed not in HARMLESS:
                self.p.blind[key] = f"what {managed} allows is not in the built-in list"
            return None
        statements = self._statements(res, attr)
        if not any(e == "Allow" and _reads(a) and (bucket in refs or _touches(bucket, rs)) for e, _, a, rs, refs in statements):
            return None
        denies = [(rs, refs) for e, _, a, rs, refs in statements if e == "Deny" and _reads(a)]
        if any(_touches(bucket, rs, whole=True) for rs, _ in denies):
            return None
        if any(bucket in refs for _, refs in denies):
            self.p.blind[f"{res.address} (deny)"] = "the plan does not say which files the deny covers, so it is not counted as protection"
        return f"{res.address} allows reading it"

    def _statements(self, r: Resource, attr: str) -> list[tuple[str, list[str], list[str], list[str], list[Resource]]]:
        """(effect, principals, actions, resources, referenced resources). An allow counts even with conditions and a deny only without them, so doubt is reported."""
        text = r.values.get(attr)
        if isinstance(text, str) and text:
            body = json.loads(text).get("Statement", [])
            out = []
            for s in body if isinstance(body, list) else [body]:
                if s.get("Effect") == "Deny" and s.get("Condition"):
                    continue
                who = s.get("Principal")
                who = who.get("AWS", []) if isinstance(who, dict) else who
                if "NotAction" in s or "NotResource" in s or "NotPrincipal" in s:
                    self.p.blind[f"{r.address}.{attr}"] = "uses NotAction, NotResource or NotPrincipal, which is not modelled"
                out.append((s.get("Effect", "Allow"), _list(who), _list(s.get("Action")), _list(s.get("Resource")), []))
            return out
        refs = self.p.follow(collect(r.expr.get(attr)), r)
        docs = [x for x in refs if x.type == "aws_iam_policy_document"]
        if not docs:
            seen = [x for x in refs if x.type == "aws_s3_bucket"]
            if seen:
                self.p.blind[f"{r.address}.{attr}"] = "policy text is only known after apply, so it is assumed to allow reading the buckets it names"
                return [("Allow", ["*"] if r.type == "aws_s3_bucket_policy" else [], ["s3:GetObject"], [], seen)]
            if self.p._has_unknown(r.unknown.get(attr)):
                self.p.blind[f"{r.address}.{attr}"] = "policy text is only known after apply"
            return []
        out = []
        for d in docs:
            for s in d.expr.get("statement", []):
                def const(name: str, s: Any = s) -> list[str]:
                    return _list((s.get(name) or {}).get("constant_value"))
                if const("effect") == ["Deny"] and s.get("condition"):
                    continue
                who = [x for p in s.get("principals", []) for x in _list((p.get("identifiers") or {}).get("constant_value"))]
                if not const("actions") and s.get("actions"):
                    self.p.blind[d.address] = "actions could not be read"
                out.append((const("effect")[0] if const("effect") else "Allow", who, const("actions"), const("resources"), self.p.follow(collect(s.get("resources")), d)))
        return out

    # ------------------------------------------------------------------ what matters
    def _mark_sensitive(self) -> None:
        for name in [*self.c.buckets, *(e.name for e in self.c.endpoints.values())]:
            r = self.p.resources[name]
            tags = {**(r.get("tags_all") or {}), **(r.get("tags") or {})}
            for rule in self.want:
                if "address" in rule and _is(name, rule["address"]):
                    self.c.sensitive.add(name)
                if "tag" in rule and _tagged(tags, rule["tag"]):
                    self.c.sensitive.add(name)
        for r in self.p.resources.values():
            named = any(("address" in rule and _is(r.address, rule["address"])) or ("tag" in rule and _tagged(r.get("tags") or {}, rule["tag"])) for rule in self.want)
            if named and r.mode == "managed" and r.address not in self.c.sensitive:
                self.p.blind[f"{r.address} (sensitive)"] = "is marked sensitive, but routes to it could not be checked"


def _is(address: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(address, pattern.replace("[", "[[]"))


def _tagged(tags: dict[str, Any], want: dict[str, Any]) -> bool:
    return all(str(tags.get(k)) == str(v) for k, v in want.items())


def _touches(bucket: Resource, resources: list[str], whole: bool = False) -> bool:
    """True if any of these ARNs covers files in the bucket. With whole=True it must cover all of them."""
    for arn in resources:
        name, slash, files = arn.rsplit(":::", 1)[-1].partition("/")
        if (slash or name.endswith("*")) and (name == "*" or fnmatch.fnmatchcase(str(bucket.get("bucket")), name)) and (not whole or files in ("", "*")):
            return True
    return False


def _list(value: Any) -> list[str]:
    return [] if value is None else [value] if isinstance(value, str) else [str(x) for x in value]


def _reads(actions: list[str]) -> bool:
    return any(fnmatch.fnmatchcase("s3:getobject", a.lower()) for a in actions)
