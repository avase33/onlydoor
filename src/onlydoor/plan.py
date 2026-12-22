"""Read `terraform show -json` output and answer one question: what does this attribute point at?

Before the first apply almost every ID is "known after apply", so the plan alone does not say which
security group an instance uses. The configuration part of the same file lists what each expression
refers to. This module follows those references through variables, module outputs, count and for_each.
Anything it cannot follow is reported as a blind spot, never treated as safe.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Resource:
    address: str
    type: str
    name: str
    module: str                       # "" or "module.net" or 'module.net["a"].module.x'
    key: Any                          # count index or for_each key
    values: dict[str, Any]
    unknown: dict[str, Any]
    config: dict[str, Any] = field(default_factory=dict)
    mode: str = "managed"
    exists: bool = False              # already there before this plan

    def get(self, attr: str, default: Any = None) -> Any:
        value = self.values.get(attr)
        return default if value is None else value

    def is_unknown(self, attr: str) -> bool:
        return bool(self.unknown.get(attr))

    @property
    def expr(self) -> dict[str, Any]:
        return self.config.get("expressions", {})

    def __hash__(self) -> int:
        return hash(self.address)


class PlanError(ValueError):
    pass


def _module_name(path: str) -> str:
    return re.sub(r"\[[^\]]*\]", "", path)


def collect(expr: Any) -> list[str]:
    """Every reference inside an expression, however deeply nested."""
    if isinstance(expr, dict):
        if isinstance(expr.get("references"), list):
            return list(expr["references"])
        return [r for v in expr.values() for r in collect(v)]
    if isinstance(expr, list):
        return [r for v in expr for r in collect(v)]
    return []


class Plan:
    def __init__(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict) or "resource_changes" not in data or "configuration" not in data:
            raise PlanError("this is not a plan. Create one with: terraform show -json plan.bin > plan.json")
        self.blind: dict[str, str] = {}
        self._lost: set[str] = set()
        self.resources: dict[str, Resource] = {}
        self._modules: dict[str, dict[str, Any]] = {}
        self._walk_config("", data["configuration"].get("root_module", {}))
        for rc in data["resource_changes"]:
            if rc["change"]["actions"] in (["delete"], ["forget"]):
                continue
            self._add(rc, rc["change"].get("after"), rc["change"].get("after_unknown"))
        self._walk_state(((data.get("prior_state") or {}).get("values") or {}).get("root_module") or {})
        # Names repeat across types (a role and its profile are often both called "app"), so the type is part of the key.
        self._known: dict[tuple[str, str], Resource] = {}
        for r in self.resources.values():
            for attr in ("id", "arn", "name", "bucket"):
                value = r.values.get(attr)
                if isinstance(value, str) and (attr in ("id", "arn") or r.type in ("aws_iam_role", "aws_iam_instance_profile", "aws_db_subnet_group", "aws_elasticache_subnet_group", "aws_s3_bucket")):
                    self._known.setdefault((r.type, value), r)

    def lookup(self, value: Any, *types: str) -> Resource | None:
        """Find a resource by an ID, ARN or name that is already known."""
        return next((self._known[t, v] for t in types for v in (str(value), str(value).split("/")[-1]) if (t, v) in self._known), None)

    def _add(self, rc: dict[str, Any], values: Any, unknown: Any) -> None:
        module = rc.get("module_address", "")
        config = self._modules.get(_module_name(module), {}).get("resources", {}).get((rc.get("mode", "managed"), rc["type"], rc["name"]), {})
        self.resources[rc["address"]] = Resource(rc["address"], rc["type"], rc["name"], module, rc.get("index"),
                                                 values if isinstance(values, dict) else {}, unknown if isinstance(unknown, dict) else {}, config, rc.get("mode", "managed"),
                                                 "create" not in (rc.get("change") or {}).get("actions", ()))

    def _walk_state(self, module: dict[str, Any]) -> None:
        for r in module.get("resources", ()):
            if r.get("mode") == "data" and r["address"] not in self.resources:
                self._add({**r, "module_address": module.get("address", "")}, r.get("values"), {})
        for child in module.get("child_modules", ()):
            self._walk_state(child)

    def _walk_config(self, path: str, module: dict[str, Any]) -> None:
        self._modules[path] = {
            "resources": {(r.get("mode", "managed"), r["type"], r["name"]): r for r in module.get("resources", ())},
            "outputs": module.get("outputs", {}), "calls": module.get("module_calls", {}), "variables": module.get("variables", {})}
        for name, call in module.get("module_calls", {}).items():
            self._walk_config(f"{path}.module.{name}".lstrip("."), call.get("module", {}))

    def of(self, *types: str) -> list[Resource]:
        return [r for r in self.resources.values() if r.type in types and r.mode == "managed"]

    # ------------------------------------------------------------------ references
    def targets(self, r: Resource, attr: str, types: tuple[str, ...], *, required: bool = True) -> list[Resource]:
        """Resources of the given types that `attr` points at."""
        value = r.values.get(attr)
        out: list[Resource] = []
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item:
                found = self.lookup(item, *types)
                if found:
                    out.append(found)
                elif required:
                    self.blind[f"{r.address}.{attr}"] = f"points at {item}, which is not in this plan"
        if self._has_unknown(r.unknown.get(attr)) or (not out and value is None and attr in r.expr):
            refs = collect(r.expr.get(attr))
            found_refs = [x for x in self.follow(refs, r) if x.type in types]
            if not found_refs and required and refs:
                self.blind[f"{r.address}.{attr}"] = "could not follow " + ", ".join(sorted({x for x in refs if x.count(".") <= 1})[:3] or refs[:1])
            elif not found_refs and required and self._has_unknown(r.unknown.get(attr)):
                self.blind[f"{r.address}.{attr}"] = "is only known after apply"
            out += found_refs
        return list(dict.fromkeys(out))

    @staticmethod
    def _has_unknown(flag: Any) -> bool:
        if isinstance(flag, dict):
            return any(Plan._has_unknown(v) for v in flag.values())
        if isinstance(flag, list):
            return any(Plan._has_unknown(v) for v in flag)
        return flag is True

    def follow(self, refs: list[str], user: Resource) -> list[Resource]:
        self._lost = set()
        found = list(dict.fromkeys(self._follow(refs, user.module, user.key, user.config, 0)))
        for name in self._lost:
            self.blind[f"{user.address} ({name})"] = "goes through a local value, and plans do not record what is in it"
        return found

    def _follow(self, refs: list[str], module: str, key: Any, config: dict[str, Any], depth: int) -> list[Resource]:
        if depth > 20:
            return []
        out: list[Resource] = []
        # Terraform lists a.b[0].id, a.b[0] and a.b for one reference. Keep the most exact one.
        exact = [r for i, r in enumerate(refs) if not any(p != r and re.match(re.escape(r) + r"[.\[]", p) for p in refs[:i])]
        uses_key = any(r in ("count.index", "each.key", "each.value") or r.startswith("each.value.") for r in refs)
        for ref in exact:
            if ref.startswith("each."):
                if ref.startswith("each.value"):
                    out += self._follow(collect(config.get("for_each_expression")) + ["each.key"], module, key, {}, depth + 1)
            elif ref.startswith("var."):
                out += self._variable(ref.split(".")[1].split("[")[0], module, key, uses_key, depth)
            elif ref.startswith("module."):
                out += self._output(ref, module, key, uses_key, depth)
            elif ref.startswith("local."):
                self._lost.add(ref)
            elif ref.startswith(("count.", "path.", "terraform.", "self.")):
                continue
            else:
                out += self._resource(ref, module, key if uses_key else None)
        return out

    def _resource(self, ref: str, module: str, key: Any) -> list[Resource]:
        m = re.match(r'(data\.)?([a-z0-9_]+)\.([A-Za-z0-9_-]+)(\[(?:"([^"]*)"|(\d+))\])?', ref)
        if not m:
            return []
        base = f"{module}.{m[1] or ''}{m[2]}.{m[3]}".lstrip(".")
        if m[4]:
            wanted = self.resources.get(base + m[4])
            return [wanted] if wanted else []
        same = [r for r in self.resources.values() if r.module == module and re.sub(r"\[[^\]]*\]$", "", r.address) == base]
        if key is not None:
            matching = [r for r in same if r.key == key]
            if matching:
                return matching
        return same

    def _variable(self, name: str, module: str, key: Any, uses_key: bool, depth: int) -> list[Resource]:
        if not module:
            return []
        parent, _, last = module.rpartition("module.")
        parent = parent.rstrip(".")
        m = re.match(r'([^\[]+)(?:\[(?:"([^"]*)"|(\d+))\])?', last)
        assert m
        call = self._modules.get(_module_name(parent), {}).get("calls", {}).get(m[1], {})
        call_key: Any = m[2] if m[2] is not None else int(m[3]) if m[3] else None
        expr = call.get("expressions", {}).get(name)
        found = self._follow(collect(expr), parent, call_key, call, depth + 1) if expr else []
        return [r for r in found if r.key == key] or found if uses_key and key is not None else found

    def _output(self, ref: str, module: str, key: Any, uses_key: bool, depth: int) -> list[Resource]:
        m = re.match(r'module\.([A-Za-z0-9_-]+)(\[(?:"[^"]*"|\d+)\])?\.([A-Za-z0-9_-]+)', ref)
        if not m:
            return []
        child = f"{module}.module.{m[1]}".lstrip(".")
        output = self._modules.get(_module_name(child), {}).get("outputs", {}).get(m[3])
        if not output:
            return []
        paths = {r.module for r in self.resources.values() if r.module == child + (m[2] or "") or (not m[2] and re.fullmatch(re.escape(child) + r"\[[^\]]*\]", r.module))}
        out = [r for p in paths or {child} for r in self._follow(collect(output.get("expression")), p, None, {}, depth + 1)]
        # module.net.subnet_ids[count.index]: the plan does not say which one, so keep the match by key if there is one.
        return [r for r in out if r.key == key] or out if uses_key and key is not None else out
