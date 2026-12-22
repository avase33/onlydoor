# the public copy is in the subnet without internet, the other copy is private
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
locals {
  names = toset(["blue", "green"])
}
resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
}
resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
}
resource "aws_subnet" "each" {
  for_each          = local.names
  vpc_id            = aws_vpc.main.id
  cidr_block        = each.key == "blue" ? "10.0.0.0/24" : "10.0.1.0/24"
  availability_zone = each.key == "blue" ? "us-east-1a" : "us-east-1b"
}
resource "aws_route_table" "each" {
  for_each = local.names
  vpc_id   = aws_vpc.main.id
}
resource "aws_route_table_association" "each" {
  for_each       = aws_subnet.each
  subnet_id      = each.value.id
  route_table_id = aws_route_table.each[each.key].id
}
resource "aws_route" "out" {
  route_table_id         = aws_route_table.each["green"].id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.main.id
}
resource "aws_instance" "app" {
  for_each                    = aws_subnet.each
  ami                         = "ami-0123456789abcdef0"
  instance_type               = "t3.micro"
  subnet_id                   = each.value.id
  associate_public_ip_address = each.key == "blue"
  vpc_security_group_ids      = [aws_security_group.jump.id]
}
resource "aws_security_group" "jump" {
  name   = "jump"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}
resource "aws_security_group" "db" {
  name   = "db"
  vpc_id = aws_vpc.main.id
  ingress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/16"]
  }
}
resource "aws_db_subnet_group" "db" {
  name       = "db"
  subnet_ids = [for s in aws_subnet.each : s.id]
}
resource "aws_db_instance" "data" {
  identifier             = "data"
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
