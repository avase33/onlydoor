# Limits

Version 0.1. No outside review. Read this before you let it guard anything.

## What a clean result means

"No undeclared route" means: in this plan, with the rules below, there is no route that you did not declare. It does not mean the system is secure.

It has been checked against a simulator and against AWS's documented behaviour. **It has not been compared with a live AWS account.**
Plans were made with OpenTofu 1.10 and AWS provider 5.100. Terraform writes the same plan format, but it has not been tested here.

## Modelled

Networks, subnets, route tables, internet gateways, peering, transit gateways, security groups (all three ways to write rules), network ACLs,
elastic IPs, EC2 instances, auto scaling groups with a launch template, ECS services with their own network address, application load balancers,
RDS and Aurora, ElastiCache, S3 bucket policies and public access blocks, and IAM roles that can read buckets.

## Listed as a blind spot when found

- Lambda, EKS, API Gateway, CloudFront, VPN, Direct Connect, Network Firewall, network load balancers, separate network interfaces, and a few others
- IPv6, prefix lists, public bucket ACLs
- Anything wired through a `local` value, because plans do not record what is inside it
- IDs that belong to something outside this plan
- Resources that are marked sensitive but are of a type it does not know

Use `--strict` to fail the build on blind spots.

## Not seen at all

- Anything that is not in the plan: resources made by hand, in another state file or in another account
- Resource types that are neither modelled nor on the list in `aws.py`, unless you marked them sensitive
- Traffic that starts from inside, for example a laptop on the office VPN
- Software bugs, passwords, stolen keys, and what an application does with the data it can reach
- Organisation policies, permission boundaries, and settings that apply to a whole account

## Where it reports too much on purpose

- A server that can be reached is treated as if the attacker controls it, whatever is running on the port
- Conditions on an allow are ignored. A deny with a condition is not counted as protection
- If a policy's text is only known after apply, it is assumed to allow reading the buckets it names

## Size

Routes longer than six steps, or more than 2,000 routes, are cut off, and the report says so. It compares every pair of machines,
so time grows quickly with size: about 5 seconds for 200 servers.

## Found a wrong answer?

Please open an issue with the smallest Terraform that shows it. Remove names, addresses and secrets first.
