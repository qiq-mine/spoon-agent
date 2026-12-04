#!/usr/bin/env python3
"""Evaluation runner: submits benchmark cases to a running spoon-agent gateway
and scores outcomes.

Research cases are scored by fetching report artifacts and checking required
sections plus citation counts (independent of agent self-reports).

Code cases can only be scored from the server's own capability report: a task
reaching `completed` proves nothing unless the gateway actually executes
`verify_commands`. `GET /health` exposes `execution_mode` and
`task_verification`; when either is missing the case is failed with the reason
spelled out. A default `spoon-agent serve` process runs linear execution with
no verifier, so it fails the code suite rather than passing it vacuously.

Usage:
    python tests/evals/run_evals.py --base-url http://127.0.0.1:8080 \
        [--suite research|code|all] [--timeout 1800] [--out results.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

CITATION_PATTERN = re.compile(r"https?://\S+|\[\d+\]")
HERE = Path(__file__).parent
TERMINAL = {"completed", "failed", "cancelled"}


def _http(method: str, url: str, body: dict | None = None) -> dict | list:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode())


def submit(base_url: str, case: dict) -> str:
    task = _http(
        "POST",
        f"{base_url}/api/tasks",
        {
            "goal": case["prompt"],
            "scenario": case["scenario"],
            "metadata": {
                "verify_commands": case.get("verify_commands"),
                "report_names": case.get("report_names"),
                "eval_case_id": case["id"],
            },
        },
    )
    return task["id"]  # type: ignore[index]


def wait_terminal(base_url: str, task_id: str, timeout: float) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = _http("GET", f"{base_url}/api/tasks/{task_id}")
        if task["status"] in TERMINAL:  # type: ignore[index]
            return task  # type: ignore[return-value]
        time.sleep(5)
    return {"status": "timeout", "id": task_id}


def score_research(base_url: str, case: dict, task: dict) -> dict:
    result = {"case": case["id"], "status": task.get("status"), "passed": False, "reasons": []}
    if task.get("status") != "completed":
        result["reasons"].append(f"task status {task.get('status')}")
        return result
    artifacts = _http("GET", f"{base_url}/api/tasks/{task['id']}/artifacts")
    names = case.get("report_names", ["report"])
    reports = [a for a in artifacts if any(n in a["name"].lower() for n in names)]  # type: ignore[index]
    if not reports:
        result["reasons"].append("no report artifact")
        return result
    for report in reports:
        try:
            req = urllib.request.Request(
                f"{base_url}/api/tasks/{task['id']}/artifacts/{report['id']}/content"
            )
            with urllib.request.urlopen(req) as resp:
                content = resp.read().decode(errors="replace")
        except Exception as exc:  # noqa: BLE001
            result["reasons"].append(f"fetch failed: {exc}")
            continue
        missing = [s for s in case.get("required_sections", []) if s not in content]
        citations = len(CITATION_PATTERN.findall(content))
        if missing:
            result["reasons"].append(f"missing sections {missing}")
        if citations < case.get("min_citations", 1):
            result["reasons"].append(f"citations {citations} < {case.get('min_citations')}")
        if not missing and citations >= case.get("min_citations", 1):
            result["passed"] = True
            result["citations"] = citations
            return result
    return result


def fetch_capabilities(base_url: str) -> dict:
    """Read what the target gateway actually does before trusting any status."""
    try:
        caps = _http("GET", f"{base_url}/health")
    except Exception as exc:  # noqa: BLE001 - reported as a scoring failure
        return {"error": f"health probe failed: {exc}"}
    return caps if isinstance(caps, dict) else {}


def score_code(case: dict, task: dict, caps: dict) -> dict:
    reasons: list[str] = []
    if caps.get("error"):
        reasons.append(str(caps["error"]))
    if caps.get("execution_mode") != "dag":
        reasons.append(
            f"gateway execution_mode={caps.get('execution_mode')!r}: only the DAG scheduler "
            "runs verify_commands, so a terminal status proves nothing"
        )
    if not caps.get("task_verification"):
        reasons.append("gateway reports task_verification inactive: verify_commands never ran")
    if task.get("status") != "completed":
        reasons.append(f"task status {task.get('status')}")
    return {
        "case": case["id"],
        "status": task.get("status"),
        "passed": not reasons,
        "reasons": reasons,
    }


def run_suite(base_url: str, suite: str, timeout: float) -> list[dict]:
    cases = json.loads((HERE / f"{suite}_cases.json").read_text(encoding="utf-8"))
    caps = fetch_capabilities(base_url)
    print(f"[{suite}] gateway capabilities: {caps}", flush=True)
    results = []
    for case in cases:
        print(f"[{suite}] submit {case['id']}: {case['prompt'][:48]}...", flush=True)
        task_id = submit(base_url, case)
        task = wait_terminal(base_url, task_id, timeout)
        score = (
            score_research(base_url, case, task)
            if suite == "research"
            else score_code(case, task, caps)
        )
        score["task_id"] = task_id
        results.append(score)
        verdict = "PASS" if score["passed"] else "FAIL"
        print(f"[{suite}] {case['id']}: {verdict} {score['reasons']}", flush=True)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--suite", choices=["research", "code", "all"], default="all")
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    suites = ["research", "code"] if args.suite == "all" else [args.suite]
    results: list[dict] = []
    for suite in suites:
        results.extend(run_suite(args.base_url, suite, args.timeout))

    passed = sum(1 for r in results if r["passed"])
    summary = {"total": len(results), "passed": passed, "results": results}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
