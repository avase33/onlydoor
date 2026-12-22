from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, report
from .aws import build
from .doors import _match, _paths, check
from .plan import Plan, PlanError
from .policy import PolicyError, load
from .reach import INTERNET, Reach


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="onlydoor", description="Find every route from the internet to sensitive data in a Terraform plan.",
                                epilog="Exit codes: 0 no holes, 1 holes found, 2 could not run, 3 blind spots with --strict.")
    p.add_argument("plan", type=Path, help="output of: terraform show -json plan.bin")
    p.add_argument("--policy", type=Path, default=Path("onlydoor.yaml"))
    p.add_argument("--format", choices=("text", "markdown", "json", "html"), default="text")
    p.add_argument("--out", type=Path, help="write to a file instead of the screen")
    p.add_argument("--strict", action="store_true", help="also fail when something could not be checked")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)
    try:
        policy = load(a.policy)
        plan = Plan(json.loads(a.plan.read_text(encoding="utf-8")))
        cloud = build(plan, policy.sensitive)
        if not cloud.sensitive:
            raise PolicyError("nothing in this plan matches the sensitive list, so there is nothing to check")
        result = check(cloud, policy.doors)
    except (PlanError, PolicyError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if a.format == "html":
        paths = [(INTERNET, *(e.target for e in s)) for s in _paths(Reach(cloud).edges(), cloud.sensitive)[0]]
        body = report.page(result, plan.blind, [x for x in paths if any(_match(x, d) for d in policy.doors)])
    else:
        body = {"text": report.text, "markdown": report.markdown, "json": report.dump}[a.format](result, plan.blind)
    if a.out:
        a.out.write_text(body, encoding="utf-8")
    else:
        sys.stdout.write(body)
    return 1 if result.holes else 3 if a.strict and plan.blind else 0


if __name__ == "__main__":
    raise SystemExit(main())
