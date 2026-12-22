# How it works

## 1. What does this attribute point at?

Before the first deploy, a plan says things like this about a server:

```
vpc_security_group_ids: (known after apply)
```

The same file also holds the configuration, and that says the attribute refers to `module.net.web_group`. onlydoor follows it: to the module's output,
to the resource behind it, or back up through a variable to whoever called the module. With `count` and `for_each` it keeps the copies apart,
so `app["blue"]` is matched with `subnet["blue"]`.

Once a resource exists the plan has real IDs, and those are used directly.

If a reference cannot be followed, the attribute goes on the blind spot list. The usual reason is a `local`: plans do not record what is inside one.

## 2. Sets of packets

A packet is five numbers: protocol, source address, destination address, source port, destination port. A firewall rule is a range for each number,
which makes it a box in five dimensions. A list of rules is a pile of boxes.

Two operations do nearly all the work:

- **and**: a packet has to pass this list *and* that one
- **minus**: everything this rule allows, minus what an earlier rule already denied

Network ACLs need the second one, because the rule with the lowest number wins. Routes need it as well, because the most specific route wins.

The result is exact. "Port 5432 is allowed by a range 5000-6000, unless the source is in 10.0.3.0/24" comes out as exactly that.

## 3. One step

`Reach.step(a, b)` asks whether `a` can open a connection to `b`. All of these must hold at once:

| Check | Detail |
|---|---|
| Out of `a` | Its security group lets the traffic out. Terraform removes the AWS default, so no egress block means nothing gets out |
| Leave the subnet | The network ACL allows it, **and** the reply can come back |
| Find the way | The most specific route points to the same network, a peering connection or a transit gateway |
| And back | The other side has a route back. One-way peering carries no connection |
| Enter the subnet | Network ACL again, both ways |
| Into `b` | Its security group lets it in, by address or by group name |

Neighbours in the same subnet skip the route table and the network ACL, as in AWS.

From the internet it also needs a public address, an internet gateway and a route out, because the reply uses that route.

A small detail that matters: network ACLs do not remember connections, so people allow replies to certain ports only.
The attacker chooses the source port, so "replies may only go to port 443" stops nobody. They connect *from* port 443.

Permissions are steps as well. If a server's role can read the bucket, that is a way to the data with no network route at all.

## 4. Routes, doors and holes

Steps are joined into routes from the internet to anything marked sensitive, up to six steps.

- A route that matches a declared door, on the declared ports, is fine.
- A route through the same places on **extra** ports is a hole.
- Every other route is a hole.

One kind is counted but not listed: a longer way around through a server that can already reach the same data directly. The shorter route is judged by itself.

## 5. Fixes

For every rule, route or address on a hole, onlydoor switches it off and runs the whole analysis again. It lists the change only if no hole is left
and every declared door still works. If no single change is enough it tries pairs. If nothing works without closing a door, it says which door would close.

## 6. Why there is a simulator

A mistake in set arithmetic is easy to make and hard to see. So the tests include a second, much simpler program that shares no logic with the engine.
It takes one packet and walks it through each check in order.

The tests build random networks, ask both programs about random packets, and also test the corners of every box the engine calls open.
Any difference is a bug in one of them.

What this cannot catch: a wrong belief about AWS that both programs share.
