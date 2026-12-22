"""Real Terraform plans with known answers."""
import json
from pathlib import Path

import pytest

from onlydoor.aws import build
from onlydoor.cli import main
from onlydoor.doors import check
from onlydoor.plan import Plan
from onlydoor.policy import load

HERE = Path(__file__).parent / "cases"
FLAGGED = {"unknown_policy", "through_a_local", "partial_deny", "partly_a_local", "public_acl", "unsupported_data"}  # the right answer includes "this could not be checked"
INDEX = json.loads((HERE / "index.json").read_text())


def run(name):
    policy = load(HERE / "onlydoor.yaml")
    plan = Plan(json.loads((HERE / f"{name}.json").read_text()))
    cloud = build(plan, policy.sensitive)
    return check(cloud, policy.doors), plan, cloud


@pytest.mark.parametrize("name", INDEX)
def test_case(name):
    result, plan, cloud = run(name)
    assert cloud.sensitive
    assert bool(plan.blind) == (name in FLAGGED)
    assert [" > ".join(h.path) for h in result.holes] == ([INDEX[name]["hole"]] if INDEX[name]["hole"] else [])


@pytest.mark.parametrize("name", [n for n, c in INDEX.items() if c["hole"]])
def test_every_hole_has_a_working_fix(name):
    result, _, _ = run(name)
    assert result.fixes and all(f.closes == len(result.holes) for f in result.fixes)


def test_each_copy_keeps_its_own_parts():
    _, _, cloud = run("for_each")
    assert {n: e.subnets for n, e in cloud.endpoints.items() if "app" in n} == {f'aws_instance.app["{c}"]': [f'aws_subnet.each["{c}"]'] for c in ("blue", "green")}


@pytest.mark.parametrize("stage,holes", [("before", []), ("after", ["internet > aws_instance.build > aws_db_instance.customers"])])
def test_shop_example(stage, holes):
    shop = HERE.parent.parent / "examples/shop"
    policy = load(shop / "onlydoor.yaml")
    cloud = build(Plan(json.loads((shop / stage / "plan.json").read_text())), policy.sensitive)
    result = check(cloud, policy.doors)
    assert [" > ".join(h.path) for h in result.holes] == holes
    assert len(result.open_doors) == 1 and {e.name for e in cloud.endpoints.values() if "web" in e.name} == {"aws_instance.web[0]", "aws_instance.web[1]"}
    if holes:
        assert result.fixes[0].remove == ("aws_security_group_rule.db_from_internal (tcp 5432, 10.0.0.0/8)",) and not result.fixes[0].breaks


def test_exit_codes(capsys):
    policy = ["--policy", str(HERE / "onlydoor.yaml")]
    assert main([str(HERE / "jump_host.json"), *policy]) == 1
    assert main([str(HERE / "safe_deny_first.json"), *policy]) == 0
    assert main([str(HERE / "through_a_local.json"), *policy]) == 0
    assert main([str(HERE / "through_a_local.json"), *policy, "--strict"]) == 3
    assert "could not be checked" in capsys.readouterr().out
    assert main([str(HERE / "index.json"), *policy]) == 2
    assert "not a plan" in capsys.readouterr().err


@pytest.mark.parametrize("style", ["text", "markdown", "json", "html"])
def test_reports(style, tmp_path):
    out = tmp_path / "r"
    main([str(HERE / "jump_host.json"), "--policy", str(HERE / "onlydoor.yaml"), "--format", style, "--out", str(out)])
    body = out.read_text()
    assert "aws_instance.jump" in body and "aws_security_group.db" in body


def test_report_page_escapes_names():
    from onlydoor.doors import Hole, Report
    from onlydoor.reach import Edge
    from onlydoor.report import page
    bad = 'x.aws_instance.a["<script>alert(1)</script>"]'
    body = page(Report([Hole((Edge("internet", bad, None, (bad,), (bad,)),), "")], [], []), {bad: bad}, [])
    assert "<script>" not in body


@pytest.mark.parametrize("change", [{"version": 2}, {"sensitive": []}, {"sensitive": [{"tags": {"a": 1}}]}, {"door": []}, {"doors": [{"path": ["aws_lb.x", "y"]}]}, {"doors": [{"path": ["internet", "y"], "ports": ["99999"]}]}])
def test_policy_mistakes_stop_the_run(change):
    from onlydoor.policy import PolicyError, parse
    with pytest.raises(PolicyError):
        parse({"version": 1, "sensitive": [{"tag": {"Data": "customer"}}], **change})


def test_ids_that_are_already_known():
    """After the first apply the plan holds real IDs instead of references."""
    data = json.loads((HERE / "jump_host.json").read_text())
    ids = {}
    for r in data["resource_changes"]:
        r["change"]["actions"] = ["no-op"]
        r["change"]["after"]["id"] = ids[r["address"]] = f"{r['type'][4:]}-{r['name']}"
    fill = {"vpc_id": "aws_vpc.main", "gateway_id": "aws_internet_gateway.main"}
    named = {"aws_instance.jump": {"subnet_id": "aws_subnet.pub", "vpc_security_group_ids": ["aws_security_group.jump"]},
             "aws_db_instance.data": {"vpc_security_group_ids": ["aws_security_group.db"]}, "aws_db_subnet_group.db": {"subnet_ids": ["aws_subnet.priv", "aws_subnet.priv2"]}}
    for r in data["resource_changes"]:
        after, unknown = r["change"]["after"], r["change"]["after_unknown"]
        want = {**{k: v for k, v in fill.items() if unknown.get(k)}, **named.get(r["address"], {})}
        if r["type"] == "aws_route_table_association":
            want = {"subnet_id": f"aws_subnet.{r['name']}", "route_table_id": f"aws_route_table.{r['name']}"}
        if r["type"] == "aws_route":
            want = {"route_table_id": "aws_route_table.pub", "gateway_id": "aws_internet_gateway.main"}
        for k, v in want.items():
            after[k] = [ids[x] for x in v] if isinstance(v, list) else ids[v]
        r["change"]["after_unknown"] = {}
    data["configuration"] = {"root_module": {}}  # prove that references are not needed any more
    policy = load(HERE / "onlydoor.yaml")
    result = check(build(Plan(data), policy.sensitive), policy.doors)
    assert [" > ".join(h.path) for h in result.holes] == [INDEX["jump_host"]["hole"]]
