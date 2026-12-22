# modules inside a module that uses for_each
# file: main.tf
terraform {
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
module "env" {
  source   = "./env"
  for_each = toset(["prod"])
  cidr     = "10.9.0.0/16"
}

# file: env/main.tf
variable "cidr" {}
module "net" {
  source = "../net"
  cidr   = var.cidr
}
module "jump" {
  source = "../server"
  subnet = module.net.public
  vpc    = module.net.vpc
}
module "store" {
  source  = "../store"
  subnets = module.net.private
  vpc     = module.net.vpc
  clients = [module.jump.group]
}

# file: net/main.tf
variable "cidr" {}
resource "aws_vpc" "this" {
  cidr_block = var.cidr
}
resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
}
resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = cidrsubnet(var.cidr, 8, 0)
  map_public_ip_on_launch = true
}
resource "aws_subnet" "private" {
  count             = 2
  vpc_id            = aws_vpc.this.id
  cidr_block        = cidrsubnet(var.cidr, 8, count.index + 1)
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
  subnet_id      = aws_subnet.public.id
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

# file: server/main.tf
variable "subnet" {}
variable "vpc" {}
resource "aws_security_group" "this" {
  vpc_id = var.vpc
}
resource "aws_vpc_security_group_ingress_rule" "ssh" {
  security_group_id = aws_security_group.this.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 22
  to_port           = 22
}
resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.this.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}
resource "aws_instance" "this" {
  ami                    = "ami-0123456789abcdef0"
  instance_type          = "t3.micro"
  subnet_id              = var.subnet
  vpc_security_group_ids = [aws_security_group.this.id]
}
output "group" {
  value = aws_security_group.this.id
}

# file: store/main.tf
variable "subnets" {}
variable "vpc" {}
variable "clients" {}
resource "aws_security_group" "db" {
  vpc_id = var.vpc
  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = var.clients
  }
}
resource "aws_db_subnet_group" "db" {
  subnet_ids = var.subnets
}
resource "aws_db_instance" "data" {
  engine                 = "postgres"
  instance_class         = "db.t3.micro"
  allocated_storage      = 20
  username               = "app"
  password               = "example-only"
  skip_final_snapshot    = true
  db_subnet_group_name   = aws_db_subnet_group.db.name
  vpc_security_group_ids = [aws_security_group.db.id]
  tags                   = { Data = "customer" }
}
