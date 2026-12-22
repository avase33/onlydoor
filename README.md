# onlydoor

Finds every route from the internet to your sensitive data in a Terraform plan, before you deploy it.

You write down the doors you meant to open. onlydoor works out the routes that would really exist, and stops the build if there is another one.

![A report with one hole in red and the declared door in green](docs/report.png)

## The problem

Most security checks look at one line at a time: is this port open, is this bucket public. A leak is often made of several lines
that are each fine alone.

The example in this repo is an online shop. Someone opens a pull request that connects the build server's network to the shop's network:
one peering connection and two routes. No firewall rule changes and nothing new is opened to the internet.

But the database already had an old rule, "let in anything from 10.0.0.0/8". The build server has a public address and is now inside that range.
So the internet can reach the build server, and the build server can reach the customer database.

```
$ onlydoor examples/shop/after/plan.json --policy examples/shop/onlydoor.yaml

1 undeclared route from the internet to sensitive data.

HOLE 1  internet > aws_instance.build > aws_db_instance.customers
  1. internet > aws_instance.build   tcp 22
       aws_instance.build has a public address (associate_public_ip_address = true)
       route 0.0.0.0/0 in aws_route.build_out
       aws_security_group.build ingress (tcp 22, 0.0.0.0/0) lets it in
  2. aws_instance.build > aws_db_instance.customers   tcp 5432
       crosses aws_vpc_peering_connection.build_to_shop
       route 10.0.0.0/16 in aws_route.build_to_shop
       route 10.50.0.0/16 in aws_route.shop_to_build
       aws_security_group.build egress (all traffic, 0.0.0.0/0) lets it out
       aws_security_group_rule.db_from_internal (tcp 5432, 10.0.0.0/8) lets it in

FIX  any one of these closes every hole (checked by running the whole analysis again)
  - remove aws_security_group_rule.db_from_internal (tcp 5432, 10.0.0.0/8)
  - ...
```

## Try it

Needs Python 3.11 or newer. No AWS account and no Terraform: the example plans are included.

```bash
git clone https://github.com/avase33/onlydoor && cd onlydoor
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

onlydoor examples/shop/before/plan.json --policy examples/shop/onlydoor.yaml     # before the pull request: clean
onlydoor examples/shop/after/plan.json  --policy examples/shop/onlydoor.yaml     # after it: one hole
onlydoor examples/shop/after/plan.json  --policy examples/shop/onlydoor.yaml --format html --out report.html
```

## Use it on your own Terraform

1. Say what is sensitive and which routes are meant to exist, in `onlydoor.yaml`:

   ```yaml
   version: 1

   sensitive:
     - tag: {Data: customer}          # or  - address: aws_db_instance.customers

   doors:
     - path: [internet, aws_lb.shop, "aws_instance.web*", aws_db_instance.customers]
       ports: [443]
   ```

2. Give it a plan:

   ```bash
   terraform plan -out plan.bin
   terraform show -json plan.bin > plan.json
   onlydoor plan.json
   ```

A plan file can contain passwords. Do not commit it or upload it as a build artifact.

| Exit code | Meaning |
|---|---|
| 0 | No undeclared route found |
| 1 | At least one hole |
| 2 | It could not run (bad plan, bad policy, or nothing in the plan is marked sensitive) |
| 3 | Only with `--strict`: no hole, but something could not be checked |

[docs/CI.md](docs/CI.md) has a GitHub Actions workflow that puts the result on the pull request.

## How it works

1. **Read the plan.** Before the first deploy most IDs are "known after apply", so the plan does not say which firewall group a server uses.
   onlydoor follows the references in the configuration instead, through modules, `count` and `for_each`.
2. **Work out what can pass.** For each pair of machines it calculates the exact set of packets that get through: security groups,
   network ACLs (replies too), route tables, peering, transit gateways and public addresses. It is set arithmetic, not sampling.
3. **Join the steps.** Internet to server, server to server, server to data. A role that can read a bucket counts as a step as well.
4. **Compare with your doors.** Anything left over is a hole.
5. **Check the fix.** It switches a rule off and runs everything again. A fix is listed only if every hole closes and your declared doors still work.
   If no such fix exists, it tells you which door would break.

More in [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md).

## Does it work?

**Against a second opinion.** `tests/simulator.py` answers the same question in a different way: it takes one packet and walks it through the network, rule by rule.
On 20,000 random networks (11.2 million packets) the two agreed every time. An early version did not: this test found that it was
using the route table for traffic inside one subnet.

**On real plans.** 49 small Terraform setups, each turned into a real plan with OpenTofu and the AWS provider:

| | Cases | Correct |
|---|---|---|
| There is a hole | 29 | 29 found, each with a working fix |
| It looks bad but is safe | 16 | 16 stayed quiet |
| It cannot be checked | 4 | 4 said so |

These cases were written alongside the tool, and seven of them exist because it got them wrong first. So the table shows what is covered today.
It is not a promise about every setup.

**Sabotage.** Breaking the engine on purpose in 18 ways (for example, reading ACL rules backwards) made the tests fail 18 times.

**Speed.** The shop example takes about 0.15 seconds. A made-up network with 200 servers takes about 5 seconds on a 2-core machine.

```bash
pytest -q                          # everything, about 15 seconds
python tests/compare.py 20000      # the long comparison, about 5 minutes on 2 cores
```

## What it does not do

It reads one Terraform plan for AWS. It has never been compared with a live AWS network, only with the simulator and with AWS's documented rules.
It does not know about vulnerabilities, stolen passwords or anything created outside that plan. Lambda, EKS, VPN, IPv6 and a few others are not modelled yet.

When it meets something it cannot follow, it lists it as a blind spot instead of calling it safe. Read [docs/LIMITS.md](docs/LIMITS.md) before relying on it.

## Related tools

AWS Network Access Analyzer and Reachability Analyzer answer similar questions for networks that are **already deployed**, and they know far more about AWS.
Use them too. Checkov, Trivy and similar scanners check single settings in Terraform and cover many more services.
onlydoor sits in between: whole routes, before anything exists.

## Code map

| File | Job |
|---|---|
| `region.py` | Exact sets of packets: and, minus, or |
| `plan.py` | Reads the plan and follows references |
| `aws.py` | Turns AWS resources into a plain model |
| `cloud.py` | That model |
| `reach.py` | What gets from A to B, and why |
| `doors.py` | Routes, holes and fixes |
| `report.py` | Text, Markdown, JSON and web page |

MIT licence.
