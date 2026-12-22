# The pull request: "let the build server deploy to the shop network".
# It adds no firewall rule and opens nothing to the internet.

resource "aws_vpc_peering_connection" "build_to_shop" {
  vpc_id      = aws_vpc.build.id
  peer_vpc_id = aws_vpc.shop.id
  auto_accept = true
}

resource "aws_route" "build_to_shop" {
  route_table_id            = aws_route_table.build.id
  destination_cidr_block    = aws_vpc.shop.cidr_block
  vpc_peering_connection_id = aws_vpc_peering_connection.build_to_shop.id
}

resource "aws_route" "shop_to_build" {
  route_table_id            = aws_route_table.private.id
  destination_cidr_block    = aws_vpc.build.cidr_block
  vpc_peering_connection_id = aws_vpc_peering_connection.build_to_shop.id
}
