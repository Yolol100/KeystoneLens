#!/usr/bin/env python3
"""Fail-closed vulnerability lookup for every exact locked PyPI package.

Only public package names and versions are transmitted. Empty complete
results mean no matches returned by OSV, not proof of absence of defects.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen

from test_runtime_lock_parity import parse_requirements

LOCK = Path(__file__).resolve().parents[1] / "runtime/requirements-runtime.lock"
URL = "https://api.osv.dev/v1/querybatch"


def locked_queries() -> list[dict]:
    pins = parse_requirements(LOCK.read_text(encoding="utf-8"), hashed=True)
    if not pins:
        raise ValueError("Runtime lock is empty")
    return [{"package": {"name": name, "ecosystem": "PyPI"}, "version": pin[0]} for name, pin in sorted(pins.items())]


def evaluate(queries: list[dict], payload: object) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Invalid OSV response")
    results = payload["results"]
    if len(results) != len(queries):
        raise ValueError("OSV result count differs from query count")
    entries = []
    for query, result in zip(queries, results, strict=True):
        if not isinstance(result, dict) or set(result) - {"vulns", "next_page_token"}:
            raise ValueError("Unrecognized OSV result")
        if result.get("next_page_token"):
            raise ValueError("OSV results incomplete: pagination required")
        vulns = result.get("vulns", [])
        if not isinstance(vulns, list) or any(not isinstance(v, dict) or not isinstance(v.get("id"), str) or not v["id"] for v in vulns):
            raise ValueError("Invalid vulnerability identifiers")
        entries.append({"package": query["package"]["name"], "version": query["version"], "vulnerabilities": sorted({v["id"] for v in vulns})})
    return {"provider": URL, "packages": entries, "matches": sum(len(e["vulnerabilities"]) for e in entries)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    queries = locked_queries()
    try:
        req = Request(URL, data=json.dumps({"queries": queries}).encode("utf-8"), headers={"Content-Type": "application/json", "Accept": "application/json"}, method="POST")
        with urlopen(req, timeout=20) as response:
            data = response.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("Oversized OSV response")
            result = evaluate(queries, json.loads(data))
    except Exception as error:
        result = {"provider": URL, "status": "BLOCKED", "error": str(error), "query_count": len(queries)}
        if args.report:
            args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result), file=sys.stderr)
        return 2
    result["status"] = "FAIL" if result["matches"] else "PASS"
    if args.report:
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
    return 1 if result["matches"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
