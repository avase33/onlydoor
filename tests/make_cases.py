"""Write the Terraform for every test case and turn it into a real plan.

    python tests/make_cases.py path/to/tofu-or-terraform

You only need this to change the cases. The plans are stored next to the Terraform.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent / "cases"

HEAD = '''terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}
provider "aws" {
  region                      = "us-east-1"
  access_key                  = "not-a-real-key"
  secret_key                  = "not-a-real-key"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
}
'''


def vpc(n, cidr, igw=True):
    out = f'resource "aws_vpc" "{n}" {{\n  cidr_block = "{cidr}"\n}}\n'
    return out + (f'resource "aws_internet_gateway" "{n}" {{\n  vpc_id = aws_vpc.{n}.id\n}}\n' if igw else "")


def subnet(n, net, cidr, public=False, extra="", az="a"):
    out = f'resource "aws_subnet" "{n}" {{\n  vpc_id = aws_vpc.{net}.id\n  cidr_block = "{cidr}"\n  availability_zone = "us-east-1{az}"\n  {extra}\n}}\n'
    out += f'resource "aws_route_table" "{n}" {{\n  vpc_id = aws_vpc.{net}.id\n}}\nresource "aws_route_table_association" "{n}" {{\n  subnet_id = aws_subnet.{n}.id\n  route_table_id = aws_route_table.{n}.id\n}}\n'
    return out + (route(f"{n}_out", n, "0.0.0.0/0", f"gateway_id = aws_internet_gateway.{net}.id") if public else "")


def route(n, table, cidr, target):
    return f'resource "aws_route" "{n}" {{\n  route_table_id = aws_route_table.{table}.id\n  destination_cidr_block = "{cidr}"\n  {target}\n}}\n'


def allow(port, source, proto="tcp", side="ingress"):
    lo, hi = port if isinstance(port, tuple) else (port, port)
    who = "self = true" if source == "self" else f'cidr_blocks = ["{source}"]' if source[0].isdigit() else f"security_groups = [aws_security_group.{source}.id]"
    return f'  {side} {{\n    from_port = {lo}\n    to_port = {hi}\n    protocol = "{proto}"\n    {who}\n  }}\n'


OUT = allow(0, "0.0.0.0/0", "-1", "egress")


def sg(n, net, *rules):
    return f'resource "aws_security_group" "{n}" {{\n  name = "{n}"\n  vpc_id = aws_vpc.{net}.id\n{"".join(rules)}}}\n'


def server(n, sub, group, extra="associate_public_ip_address = true"):
    return f'resource "aws_instance" "{n}" {{\n  ami = "ami-0123456789abcdef0"\n  instance_type = "t3.micro"\n  subnet_id = aws_subnet.{sub}.id\n  vpc_security_group_ids = [aws_security_group.{group}.id]\n  {extra}\n}}\n'


def db(subs, group="db", extra=""):
    ids = ", ".join(f"aws_subnet.{s}.id" for s in subs)
    return f'''resource "aws_db_subnet_group" "db" {{
  name = "db"
  subnet_ids = [{ids}]
}}
resource "aws_db_instance" "data" {{
  identifier = "data"
  engine = "postgres"
  instance_class = "db.t3.micro"
  allocated_storage = 20
  username = "app"
  password = "example-only"
  skip_final_snapshot = true
  db_subnet_group_name = aws_db_subnet_group.db.name
  vpc_security_group_ids = [aws_security_group.{group}.id]
  tags = {{ Data = "customer" }}
  {extra}
}}
'''


NET = vpc("main", "10.0.0.0/16") + subnet("pub", "main", "10.0.0.0/24", True) + subnet("priv", "main", "10.0.1.0/24") + subnet("priv2", "main", "10.0.2.0/24", az="b")
DB = db(["priv", "priv2"])
JUMP = server("jump", "pub", "jump")
JUMP_SG = sg("jump", "main", allow(22, "0.0.0.0/0"), OUT)
DB_FROM_NET = sg("db", "main", allow(5432, "10.0.0.0/16"))
VIA_JUMP = "internet > aws_instance.jump > aws_db_instance.data"
BUCKET = 'resource "aws_s3_bucket" "data" {\n  bucket = "example-customer-exports"\n  tags = { Data = "customer" }\n}\n'
ROLE = '''resource "aws_iam_role" "jump" {
  name = "jump"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ec2.amazonaws.com" } }] })
}
resource "aws_iam_instance_profile" "jump" {
  name = "jump"
  role = aws_iam_role.jump.name
}
'''
WITH_ROLE = server("jump", "pub", "jump", "associate_public_ip_address = true\n  iam_instance_profile = aws_iam_instance_profile.jump.name")


def two_nets(there=True, back=True):
    out = vpc("a", "10.0.0.0/16") + subnet("pub", "a", "10.0.0.0/24", True) + vpc("b", "10.1.0.0/16", False) + subnet("priv", "b", "10.1.1.0/24") + subnet("priv2", "b", "10.1.2.0/24", az="b")
    out += 'resource "aws_vpc_peering_connection" "ab" {\n  vpc_id = aws_vpc.a.id\n  peer_vpc_id = aws_vpc.b.id\n  auto_accept = true\n}\n'
    via = "vpc_peering_connection_id = aws_vpc_peering_connection.ab.id"
    out += route("there", "pub", "10.1.0.0/16", via) if there else ""
    out += route("back1", "priv", "10.0.0.0/16", via) + route("back2", "priv2", "10.0.0.0/16", via) if back else ""
    return out + sg("jump", "a", allow(22, "0.0.0.0/0"), OUT) + JUMP + sg("db", "b", allow(5432, "10.0.0.0/8")) + DB


def tgw(isolated):
    out = vpc("a", "10.0.0.0/16") + subnet("pub", "a", "10.0.0.0/24", True) + vpc("b", "10.1.0.0/16", False) + subnet("priv", "b", "10.1.1.0/24") + subnet("priv2", "b", "10.1.2.0/24", az="b")
    flag = 'default_route_table_association = "disable"\n  default_route_table_propagation = "disable"' if isolated else ""
    out += f'resource "aws_ec2_transit_gateway" "hub" {{\n  {flag}\n}}\n'
    for v, s in (("a", "pub"), ("b", "priv")):
        out += f'resource "aws_ec2_transit_gateway_vpc_attachment" "{v}" {{\n  vpc_id = aws_vpc.{v}.id\n  subnet_ids = [aws_subnet.{s}.id]\n  transit_gateway_id = aws_ec2_transit_gateway.hub.id\n}}\n'
        if isolated:  # each network has its own table, and neither table knows the other network
            out += f'resource "aws_ec2_transit_gateway_route_table" "{v}" {{\n  transit_gateway_id = aws_ec2_transit_gateway.hub.id\n}}\n'
            for kind in ("association", "propagation"):
                out += f'resource "aws_ec2_transit_gateway_route_table_{kind}" "{v}" {{\n  transit_gateway_attachment_id = aws_ec2_transit_gateway_vpc_attachment.{v}.id\n  transit_gateway_route_table_id = aws_ec2_transit_gateway_route_table.{v}.id\n}}\n'
    via = "transit_gateway_id = aws_ec2_transit_gateway.hub.id"
    out += route("there", "pub", "10.0.0.0/8", via) + route("back1", "priv", "10.0.0.0/8", via) + route("back2", "priv2", "10.0.0.0/8", via)
    return out + sg("jump", "a", allow(22, "0.0.0.0/0"), OUT) + JUMP + sg("db", "b", allow(5432, "10.0.0.0/8")) + DB


def nacl(ingress, egress):
    def rule(side, no, action, cidr, lo, hi, proto="tcp"):
        return f'  {side} {{\n    rule_no = {no}\n    action = "{action}"\n    cidr_block = "{cidr}"\n    protocol = "{proto}"\n    from_port = {lo}\n    to_port = {hi}\n  }}\n'
    return 'resource "aws_network_acl" "pub" {\n  vpc_id = aws_vpc.main.id\n  subnet_ids = [aws_subnet.pub.id]\n' + "".join(rule("ingress", *r) for r in ingress) + "".join(rule("egress", *r) for r in egress) + "}\n"


def lb(extra_listener):
    out = vpc("main", "10.0.0.0/16") + subnet("pub", "main", "10.0.0.0/24", True) + subnet("pub2", "main", "10.0.3.0/24", True, az="b") + subnet("priv", "main", "10.0.1.0/24") + subnet("priv2", "main", "10.0.2.0/24", az="b")
    out += sg("lb", "main", allow(443, "0.0.0.0/0"), allow(8443, "0.0.0.0/0"), OUT) + sg("web", "main", allow(8080, "lb"), OUT) + sg("db", "main", allow(5432, "web")) + server("web", "priv", "web", "")
    out += 'resource "aws_lb" "front" {\n  name = "front"\n  subnets = [aws_subnet.pub.id, aws_subnet.pub2.id]\n  security_groups = [aws_security_group.lb.id]\n}\n'
    out += 'resource "aws_lb_target_group" "web" {\n  name = "web"\n  port = 8080\n  protocol = "HTTP"\n  vpc_id = aws_vpc.main.id\n}\nresource "aws_lb_target_group_attachment" "web" {\n  target_group_arn = aws_lb_target_group.web.arn\n  target_id = aws_instance.web.id\n}\n'
    for p in (443, 8443) if extra_listener else (443,):
        out += f'resource "aws_lb_listener" "p{p}" {{\n  load_balancer_arn = aws_lb.front.arn\n  port = {p}\n  protocol = "HTTP"\n  default_action {{\n    type = "forward"\n    target_group_arn = aws_lb_target_group.web.arn\n  }}\n}}\n'
    return out + DB


BUCKET_OPEN = '''resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.public.json
}
data "aws_iam_policy_document" "public" {
  statement {
    actions = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.data.arn}/*"]
    principals {
      type = "*"
      identifiers = ["*"]
    }
  }
}
'''


def blocked(value):
    return f'resource "aws_s3_bucket_public_access_block" "data" {{\n  bucket = aws_s3_bucket.data.id\n  block_public_acls = {value}\n  block_public_policy = {value}\n  ignore_public_acls = {value}\n  restrict_public_buckets = {value}\n}}\n'


def reads(*statements):
    body = "".join(f'  statement {{\n    effect = "{e}"\n    actions = ["{a}"]\n    resources = ["{where}"]\n  }}\n' for e, a, where in statements)
    return f'data "aws_iam_policy_document" "read" {{\n{body}}}\nresource "aws_iam_role_policy" "read" {{\n  name = "read"\n  role = aws_iam_role.jump.id\n  policy = data.aws_iam_policy_document.read.json\n}}\n'


ASG = '''resource "aws_launch_template" "app" {
  image_id = "ami-0123456789abcdef0"
  instance_type = "t3.micro"
  network_interfaces {
    associate_public_ip_address = true
    security_groups = [aws_security_group.jump.id]
  }
}
resource "aws_autoscaling_group" "app" {
  min_size = 1
  max_size = 2
  vpc_zone_identifier = [aws_subnet.pub.id]
  launch_template {
    id = aws_launch_template.app.id
  }
}
'''
ECS = '''resource "aws_ecs_cluster" "c" {
  name = "c"
}
resource "aws_ecs_task_definition" "api" {
  family = "api"
  network_mode = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu = 256
  memory = 512
  container_definitions = jsonencode([{ name = "api", image = "example/api", portMappings = [{ containerPort = 8080 }] }])
}
resource "aws_ecs_service" "api" {
  name = "api"
  cluster = aws_ecs_cluster.c.id
  task_definition = aws_ecs_task_definition.api.arn
  launch_type = "FARGATE"
  desired_count = 1
  network_configuration {
    subnets = [aws_subnet.pub.id]
    security_groups = [aws_security_group.jump.id]
    assign_public_ip = true
  }
}
'''
FOREACH = '''locals {
  names = toset(["blue", "green"])
}
resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}
resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
}
resource "aws_subnet" "each" {
  for_each = local.names
  vpc_id = aws_vpc.main.id
  cidr_block = each.key == "blue" ? "10.0.0.0/24" : "10.0.1.0/24"
  availability_zone = each.key == "blue" ? "us-east-1a" : "us-east-1b"
}
resource "aws_route_table" "each" {
  for_each = local.names
  vpc_id = aws_vpc.main.id
}
resource "aws_route_table_association" "each" {
  for_each = aws_subnet.each
  subnet_id = each.value.id
  route_table_id = aws_route_table.each[each.key].id
}
resource "aws_route" "out" {
  route_table_id = aws_route_table.each["%s"].id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id = aws_internet_gateway.main.id
}
resource "aws_instance" "app" {
  for_each = aws_subnet.each
  ami = "ami-0123456789abcdef0"
  instance_type = "t3.micro"
  subnet_id = each.value.id
  associate_public_ip_address = each.key == "blue"
  vpc_security_group_ids = [aws_security_group.jump.id]
}
'''
MODULE = {"main.tf": HEAD + '''module "net" {
  source = "./net"
  cidr = "10.0.0.0/16"
}
module "jump" {
  source = "./server"
  subnet = module.net.public
  vpc = module.net.vpc
}
module "store" {
  source = "./store"
  subnets = module.net.private
  vpc = module.net.vpc
  clients = [module.jump.group]
}
''', "net/main.tf": '''variable "cidr" {}
resource "aws_vpc" "this" {
  cidr_block = var.cidr
}
resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
}
resource "aws_subnet" "public" {
  vpc_id = aws_vpc.this.id
  cidr_block = cidrsubnet(var.cidr, 8, 0)
  map_public_ip_on_launch = true
}
resource "aws_subnet" "private" {
  count = 2
  vpc_id = aws_vpc.this.id
  cidr_block = cidrsubnet(var.cidr, 8, count.index + 1)
  availability_zone = ["us-east-1a", "us-east-1b"][count.index]
}
resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}
resource "aws_route_table_association" "public" {
  subnet_id = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}
output "vpc" {
  value = aws_vpc.this.id
}
output "public" {
  value = aws_subnet.public.id
}
output "private" {
  value = aws_subnet.private[*].id
}
''', "server/main.tf": '''variable "subnet" {}
variable "vpc" {}
resource "aws_security_group" "this" {
  vpc_id = var.vpc
}
resource "aws_vpc_security_group_ingress_rule" "ssh" {
  security_group_id = aws_security_group.this.id
  cidr_ipv4 = "0.0.0.0/0"
  ip_protocol = "tcp"
  from_port = 22
  to_port = 22
}
resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.this.id
  cidr_ipv4 = "0.0.0.0/0"
  ip_protocol = "-1"
}
resource "aws_instance" "this" {
  ami = "ami-0123456789abcdef0"
  instance_type = "t3.micro"
  subnet_id = var.subnet
  vpc_security_group_ids = [aws_security_group.this.id]
}
output "group" {
  value = aws_security_group.this.id
}
''', "store/main.tf": '''variable "subnets" {}
variable "vpc" {}
variable "clients" {}
resource "aws_security_group" "db" {
  vpc_id = var.vpc
  ingress {
    from_port = 5432
    to_port = 5432
    protocol = "tcp"
    security_groups = var.clients
  }
}
resource "aws_db_subnet_group" "db" {
  subnet_ids = var.subnets
}
resource "aws_db_instance" "data" {
  engine = "postgres"
  instance_class = "db.t3.micro"
  allocated_storage = 20
  username = "app"
  password = "example-only"
  skip_final_snapshot = true
  db_subnet_group_name = aws_db_subnet_group.db.name
  vpc_security_group_ids = [aws_security_group.db.id]
  tags = { Data = "customer" }
}
'''}
THREE = vpc("a", "10.0.0.0/16") + subnet("pub", "a", "10.0.0.0/24", True) + vpc("b", "10.1.0.0/16", False) + vpc("c", "10.2.0.0/16", False) + subnet("priv", "c", "10.2.1.0/24") + subnet("priv2", "c", "10.2.2.0/24", az="b") + "".join(
    f'resource "aws_vpc_peering_connection" "{x}{y}" {{\n  vpc_id = aws_vpc.{x}.id\n  peer_vpc_id = aws_vpc.{y}.id\n  auto_accept = true\n}}\n' for x, y in ("ab", "bc")) + route(
    "there", "pub", "10.2.0.0/16", "vpc_peering_connection_id = aws_vpc_peering_connection.ab.id") + route("back", "priv", "10.0.0.0/16", "vpc_peering_connection_id = aws_vpc_peering_connection.bc.id") + sg(
    "jump", "a", allow(22, "0.0.0.0/0"), OUT) + JUMP + sg("db", "c", allow(5432, "10.0.0.0/8")) + DB
ANY = "0.0.0.0/0"

POLICY_JSON = '''resource "aws_iam_role_policy" "read" {
  name = "read"
  role = aws_iam_role.jump.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = "s3:GetObject", Resource = "${aws_s3_bucket.data.arn}/*" }] })
}
'''
IN_BUCKET = "${aws_s3_bucket.data.arn}/*"


def role_policy(*statements):
    body = ", ".join(f'{{ Effect = "{effect}", Action = "{action}", Resource = "{where}"{more} }}' for effect, action, where, more in statements)
    return f'resource "aws_iam_role_policy" "read" {{\n  name = "read"\n  role = aws_iam_role.jump.id\n  policy = jsonencode({{ Version = "2012-10-17", Statement = [{body}] }})\n}}\n'


DYNAMIC = '''resource "aws_security_group" "jump" {
  name = "jump"
  vpc_id = aws_vpc.main.id
  dynamic "ingress" {
    for_each = [80, 22]
    content {
      from_port = ingress.value
      to_port = ingress.value
      protocol = "tcp"
      cidr_blocks = ["0.0.0.0/0"]
    }
  }
  egress {
    from_port = 0
    to_port = 0
    protocol = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}
'''
NESTED = {"main.tf": HEAD + '''module "env" {
  source = "./env"
  for_each = toset(["prod"])
  cidr = "10.9.0.0/16"
}
''', "env/main.tf": '''variable "cidr" {}
module "net" {
  source = "../net"
  cidr = var.cidr
}
module "jump" {
  source = "../server"
  subnet = module.net.public
  vpc = module.net.vpc
}
module "store" {
  source = "../store"
  subnets = module.net.private
  vpc = module.net.vpc
  clients = [module.jump.group]
}
''', **{k: v for k, v in MODULE.items() if k != "main.tf"}}
CLUSTER = '''resource "aws_db_subnet_group" "db" {
  name = "db"
  subnet_ids = [aws_subnet.priv.id, aws_subnet.priv2.id]
}
resource "aws_rds_cluster" "data" {
  cluster_identifier = "data"
  engine = "aurora-mysql"
  master_username = "app"
  master_password = "example-only"
  skip_final_snapshot = true
  db_subnet_group_name = aws_db_subnet_group.db.name
  vpc_security_group_ids = [aws_security_group.db.id]
  tags = { Data = "customer" }
}
resource "aws_rds_cluster_instance" "one" {
  cluster_identifier = aws_rds_cluster.data.id
  engine = "aurora-mysql"
  instance_class = "db.t3.medium"
  publicly_accessible = true
}
'''
DEFAULT_TABLE = '''resource "aws_default_route_table" "main" {
  default_route_table_id = aws_vpc.main.default_route_table_id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }
}
resource "aws_subnet" "pub" {
  vpc_id = aws_vpc.main.id
  cidr_block = "10.0.0.0/24"
}
'''
ACL_PARTS = '''resource "aws_network_acl" "pub" {
  vpc_id = aws_vpc.main.id
}
resource "aws_network_acl_association" "pub" {
  network_acl_id = aws_network_acl.pub.id
  subnet_id = aws_subnet.pub.id
}
resource "aws_network_acl_rule" "deny_ssh" {
  network_acl_id = aws_network_acl.pub.id
  rule_number = 50
  protocol = "tcp"
  rule_action = "deny"
  cidr_block = "0.0.0.0/0"
  from_port = 22
  to_port = 22
}
resource "aws_network_acl_rule" "in" {
  network_acl_id = aws_network_acl.pub.id
  rule_number = 100
  protocol = "-1"
  rule_action = "allow"
  cidr_block = "0.0.0.0/0"
}
resource "aws_network_acl_rule" "out" {
  network_acl_id = aws_network_acl.pub.id
  egress = true
  rule_number = 100
  protocol = "-1"
  rule_action = "allow"
  cidr_block = "0.0.0.0/0"
}
'''


def blackhole():
    out = tgw(True).replace('resource "aws_ec2_transit_gateway_route_table_propagation" "a" {', 'resource "aws_ec2_transit_gateway_route_table_propagation" "b_into_a" {\n  transit_gateway_attachment_id = aws_ec2_transit_gateway_vpc_attachment.b.id\n  transit_gateway_route_table_id = aws_ec2_transit_gateway_route_table.a.id\n}\nresource "aws_ec2_transit_gateway_route_table_propagation" "a_into_b" {\n  transit_gateway_attachment_id = aws_ec2_transit_gateway_vpc_attachment.a.id\n  transit_gateway_route_table_id = aws_ec2_transit_gateway_route_table.b.id\n}\nresource "aws_ec2_transit_gateway_route_table_propagation" "a" {')
    return out + "".join(f'resource "aws_ec2_transit_gateway_route" "drop{i}" {{\n  transit_gateway_route_table_id = aws_ec2_transit_gateway_route_table.a.id\n  destination_cidr_block = "10.1.{i}.0/24"\n  blackhole = true\n}}\n' for i in (1, 2))


# name: (the hole that must be found or None, what makes it tricky, Terraform)
CASES = {
    "public_database": ("internet > aws_db_instance.data", "database has a public address in a public subnet",
                        vpc("main", "10.0.0.0/16") + subnet("priv", "main", "10.0.1.0/24", True) + subnet("priv2", "main", "10.0.2.0/24", True, az="b") + sg("db", "main", allow(5432, ANY)) + db(["priv", "priv2"], extra="publicly_accessible = true")),
    "jump_host": (VIA_JUMP, "database trusts the whole network, and one server in it is public", NET + JUMP_SG + JUMP + DB_FROM_NET + DB),
    "public_by_subnet": (VIA_JUMP, "the subnet hands out public addresses, the server never mentions it",
                         vpc("main", "10.0.0.0/16") + subnet("pub", "main", "10.0.0.0/24", True, "map_public_ip_on_launch = true") + subnet("priv", "main", "10.0.1.0/24") + subnet("priv2", "main", "10.0.2.0/24", az="b")
                         + JUMP_SG + server("jump", "pub", "jump", "") + DB_FROM_NET + DB),
    "elastic_ip": (VIA_JUMP, "a separate resource gives the server its public address", NET + JUMP_SG + server("jump", "pub", "jump", "") + 'resource "aws_eip" "jump" {\n  instance = aws_instance.jump.id\n}\n' + DB_FROM_NET + DB),
    "inside_modules": ("internet > module.jump.aws_instance.this > module.store.aws_db_instance.data", "every link goes through module inputs and outputs", MODULE),
    "transit_gateway": (VIA_JUMP, "two networks joined by a transit gateway with default settings", tgw(False)),
    "peering": (VIA_JUMP, "two networks joined by peering with routes both ways", two_nets()),
    "wide_port_range": (VIA_JUMP, "port 5432 is hidden inside a range", NET + JUMP_SG + JUMP + sg("db", "main", allow((1024, 9999), "jump")) + DB),
    "extra_listener": ("internet > aws_lb.front > aws_instance.web > aws_db_instance.data", "the declared door, but a second port was opened on it", lb(True)),
    "role_reads_bucket": ("internet > aws_instance.jump > aws_s3_bucket.data", "no network route at all: the server's role can read the bucket", NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + reads(("Allow", "s3:Get*", IN_BUCKET))),
    "public_bucket": ("internet > aws_s3_bucket.data", "public policy, and the account safety net is switched off", BUCKET + BUCKET_OPEN + blocked("false")),
    "autoscaling": ("internet > aws_autoscaling_group.app > aws_db_instance.data", "the server only exists as a launch template", NET + JUMP_SG + ASG + DB_FROM_NET + DB),
    "containers": ("internet > aws_ecs_service.api > aws_db_instance.data", "a container service with a public address", NET + sg("jump", "main", allow(8080, ANY), OUT) + ECS + DB_FROM_NET + DB),
    "deny_comes_too_late": (VIA_JUMP, "a network ACL denies port 22, but a lower rule number already allowed it", NET + JUMP_SG + JUMP + nacl([(100, "allow", ANY, 0, 0, "-1"), (200, "deny", ANY, 22, 22)], [(100, "allow", ANY, 0, 0, "-1")]) + DB_FROM_NET + DB),
    "attacker_picks_source_port": (VIA_JUMP, "replies may only go to port 443, so the attacker connects from port 443",
                                   NET + JUMP_SG + JUMP + nacl([(100, "allow", ANY, 0, 0, "-1")], [(100, "allow", ANY, 443, 443), (110, "allow", "10.0.0.0/16", 0, 0, "-1")]) + DB_FROM_NET + DB),
    "shared_group": (VIA_JUMP, "one security group trusts itself, and both machines are in it", NET + sg("shared", "main", allow(22, ANY), allow(0, "self", "-1"), OUT) + server("jump", "pub", "shared") + db(["priv", "priv2"], "shared")),
    "two_servers_deep": ("internet > aws_instance.jump > aws_instance.app > aws_db_instance.data", "the database only trusts the app, but the app trusts the jump host",
                         NET + JUMP_SG + JUMP + sg("app", "main", allow(9000, "jump"), OUT) + server("app", "priv", "app", "") + sg("db", "main", allow(5432, "app")) + DB),
    "for_each": ('internet > aws_instance.app["blue"] > aws_db_instance.data', "one of two copies is public", FOREACH % "blue" + JUMP_SG + sg("db", "main", allow(5432, "10.0.0.0/16")) + 'resource "aws_db_subnet_group" "db" {\n  name = "db"\n  subnet_ids = [for s in aws_subnet.each : s.id]\n}\n' + DB.split("}\n", 1)[1]),
    # ---------------------------------------------------------------- written after the engine was finished
    "nested_modules": ('internet > module.env["prod"].module.jump.aws_instance.this > module.env["prod"].module.store.aws_db_instance.data', "modules inside a module that uses for_each", NESTED),
    "default_route_table": (VIA_JUMP, "the internet route sits in the network's default route table", vpc("main", "10.0.0.0/16") + DEFAULT_TABLE + subnet("priv", "main", "10.0.1.0/24") + subnet("priv2", "main", "10.0.2.0/24", az="b") + JUMP_SG + JUMP + DB_FROM_NET + DB),
    "dynamic_rules": (VIA_JUMP, "firewall rules come out of a loop", NET + DYNAMIC + JUMP + DB_FROM_NET + DB),
    "managed_policy": ("internet > aws_instance.jump > aws_s3_bucket.data", "a policy written by AWS gives access to every bucket", NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + 'resource "aws_iam_role_policy_attachment" "s3" {\n  role = aws_iam_role.jump.name\n  policy_arn = "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"\n}\n'),
    "unknown_policy": ("internet > aws_instance.jump > aws_s3_bucket.data", "the policy text is unknown until apply, so it must be reported and flagged", NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + POLICY_JSON),
    "public_cluster": ("internet > aws_rds_cluster.data", "the cluster looks private, one member is public", vpc("main", "10.0.0.0/16") + subnet("priv", "main", "10.0.1.0/24", True) + subnet("priv2", "main", "10.0.2.0/24", True, az="b") + sg("db", "main", allow(3306, ANY)) + CLUSTER),
    "conditional_deny": ("internet > aws_instance.jump > aws_s3_bucket.data", "the deny only applies to plain http, so the role can still read",
                         NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + role_policy(("Allow", "s3:GetObject", "arn:aws:s3:::example-customer-exports/*", ""), ("Deny", "s3:*", "*", ', Condition = { Bool = { "aws:SecureTransport" = "false" } }'))),
    "part_of_a_bucket": ("internet > aws_instance.jump > aws_s3_bucket.data", "the role may read one folder of the bucket",
                         NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + role_policy(("Allow", "s3:GetObject", "arn:aws:s3:::example-customer-exports/monthly/*", ""))),
    "partial_deny": ("internet > aws_instance.jump > aws_s3_bucket.data", "only one folder is denied, and the plan does not say which, so it must be reported and flagged",
                     NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + reads(("Allow", "s3:GetObject", IN_BUCKET), ("Deny", "s3:GetObject", "${aws_s3_bucket.data.arn}/private/*"))),
    "built_in_route_table": (VIA_JUMP, "the internet route is added to the table every network is born with",
                             vpc("main", "10.0.0.0/16") + 'resource "aws_route" "out" {\n  route_table_id = aws_vpc.main.main_route_table_id\n  destination_cidr_block = "0.0.0.0/0"\n  gateway_id = aws_internet_gateway.main.id\n}\nresource "aws_subnet" "pub" {\n  vpc_id = aws_vpc.main.id\n  cidr_block = "10.0.0.0/24"\n}\n'
                             + subnet("priv", "main", "10.0.1.0/24") + subnet("priv2", "main", "10.0.2.0/24", az="b") + JUMP_SG + JUMP + DB_FROM_NET + DB),
    "linked_to_built_in_table": (VIA_JUMP, "the network's main table was replaced by a closed one, but one subnet is linked back to the open one",
                                 vpc("main", "10.0.0.0/16") + 'resource "aws_route" "out" {\n  route_table_id = aws_vpc.main.default_route_table_id\n  destination_cidr_block = "0.0.0.0/0"\n  gateway_id = aws_internet_gateway.main.id\n}\nresource "aws_route_table" "closed" {\n  vpc_id = aws_vpc.main.id\n}\n'
                                 'resource "aws_main_route_table_association" "main" {\n  vpc_id = aws_vpc.main.id\n  route_table_id = aws_route_table.closed.id\n}\nresource "aws_subnet" "pub" {\n  vpc_id = aws_vpc.main.id\n  cidr_block = "10.0.0.0/24"\n}\n'
                                 'resource "aws_route_table_association" "pub" {\n  subnet_id = aws_subnet.pub.id\n  route_table_id = aws_vpc.main.default_route_table_id\n}\n'
                                 + subnet("priv", "main", "10.0.1.0/24") + subnet("priv2", "main", "10.0.2.0/24", az="b") + JUMP_SG + JUMP + DB_FROM_NET + DB),
    "partly_a_local": (None, "one group is named directly, the open one comes through a local value: it must be flagged",
                       NET + JUMP_SG + sg("quiet", "main", OUT) + "locals {\n  group = aws_security_group.jump.id\n}\n" + JUMP.replace("[aws_security_group.jump.id]", "[aws_security_group.quiet.id, local.group]") + DB_FROM_NET + DB),
    "public_acl": (None, "a public bucket ACL is not modelled: it must be flagged",
                   BUCKET + blocked("false") + 'resource "aws_s3_bucket_acl" "data" {\n  bucket = aws_s3_bucket.data.id\n  acl = "public-read"\n}\n'),
    "unsupported_data": (None, "a queue holds customer data and queues are not modelled: it must be flagged",
                         NET + sg("db", "main", allow(5432, "10.0.1.0/24")) + DB + 'resource "aws_sqs_queue" "orders" {\n  name = "orders"\n  tags = { Data = "customer" }\n}\n'),
    "through_a_local": (None, "wired through a local value, which plans do not record: it must be flagged, not called clean", NET + JUMP_SG + "locals {\n  group = aws_security_group.jump.id\n}\n" + JUMP.replace("aws_security_group.jump.id", "local.group") + DB_FROM_NET + DB),
    # ---------------------------------------------------------------- safe, however bad they look
    "safe_open_group_private": (None, "database open to 0.0.0.0/0, but it has no public address and nothing public is nearby", NET + sg("db", "main", allow(5432, ANY)) + DB),
    "safe_no_internet_route": (None, "public address and open port, but the subnet has no route to the internet", NET + JUMP_SG + server("jump", "priv", "jump") + DB_FROM_NET + DB),
    "safe_one_way_peering": (None, "peering exists, but the database's network has no route back", two_nets(back=False)),
    "safe_isolated_tgw": (None, "same transit gateway, separate route tables", tgw(True)),
    "safe_deny_first": (None, "the deny rule has the lower number", NET + JUMP_SG + JUMP + nacl([(100, "deny", ANY, 22, 22), (200, "allow", ANY, 0, 0, "-1")], [(100, "allow", ANY, 0, 0, "-1")]) + DB_FROM_NET + DB),
    "safe_no_way_out": (None, "the jump host's group has no egress block, and Terraform then allows nothing out", NET + sg("jump", "main", allow(22, ANY)) + JUMP + DB_FROM_NET + DB),
    "safe_blocked_bucket": (None, "public policy, but public access is blocked", BUCKET + BUCKET_OPEN + blocked("true")),
    "safe_denied_role": (None, "the role allows reading and also denies it, and deny wins", NET + JUMP_SG + WITH_ROLE + ROLE + BUCKET + reads(("Allow", "s3:*", IN_BUCKET), ("Deny", "s3:GetObject", "*"))),
    "safe_peering_chain": (None, "A is peered with B and B with C, but peering does not pass traffic on", THREE),
    "safe_no_public_address": (None, "open port in a public subnet, but the server has no public address", NET + JUMP_SG + server("jump", "pub", "jump", "associate_public_ip_address = false") + DB_FROM_NET + DB),
    "safe_udp_only": (None, "right port number, wrong protocol", NET + JUMP_SG + JUMP + sg("db", "main", allow(5432, "10.0.0.0/16", "udp")) + DB),
    "safe_declared_door": (None, "internet to web to database, exactly as declared", lb(False)),
    "safe_tgw_blackhole": (None, "both sides learn each other's routes, but more specific ones drop the traffic", blackhole()),
    "safe_acl_in_parts": (None, "the network ACL, its rules and its subnet are all separate resources", NET + JUMP_SG + JUMP + ACL_PARTS + DB_FROM_NET + DB),
    "safe_group_not_attached": (None, "a dangerous group exists, but nothing uses it", NET + JUMP_SG + sg("quiet", "main", OUT) + server("jump", "pub", "quiet") + DB_FROM_NET + DB),
    "safe_for_each": (None, "the public copy is in the subnet without internet, the other copy is private", FOREACH % "green" + JUMP_SG + sg("db", "main", allow(5432, "10.0.0.0/16")) + 'resource "aws_db_subnet_group" "db" {\n  name = "db"\n  subnet_ids = [for s in aws_subnet.each : s.id]\n}\n' + DB.split("}\n", 1)[1]),
}


def main() -> None:
    tool = str(Path(sys.argv[1]).resolve())
    only = sys.argv[2:]
    HERE.mkdir(exist_ok=True)
    index = {}
    for name, (hole, why, body) in CASES.items():
        index[name] = {"hole": hole, "why": why}
        if only and name not in only:
            continue
        files = body if isinstance(body, dict) else {"main.tf": HEAD + body}
        with tempfile.TemporaryDirectory() as tmp:
            for path, content in files.items():
                (Path(tmp) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(tmp) / path).write_text(content)
            for args in (["fmt", "-recursive"], ["init", "-no-color"], ["plan", "-no-color", "-out", "p.bin"]):
                done = subprocess.run([tool, *args], cwd=tmp, capture_output=True, text=True, env=dict(os.environ))
                if done.returncode:
                    sys.exit(f"{name}: {done.stdout[-600:]}{done.stderr[-1500:]}")
            plan = json.loads(subprocess.run([tool, "show", "-json", "p.bin"], cwd=tmp, capture_output=True, text=True, check=True).stdout)
            neat = {path: (Path(tmp) / path).read_text() for path in files}
        plan.pop("planned_values", None)  # repeats resource_changes
        (HERE / f"{name}.json").write_text(json.dumps(plan, separators=(",", ":")) + "\n")
        (HERE / f"{name}.tf").write_text(f"# {why}\n" + "\n".join((f"# file: {path}\n" if len(neat) > 1 else "") + t for path, t in neat.items()))
        print(name)
    (HERE / "index.json").write_text(json.dumps(index, indent=2) + "\n")


if __name__ == "__main__":
    main()
