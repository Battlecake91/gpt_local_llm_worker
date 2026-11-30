"""Verify an exact GitHub Actions run through a pull request's current checks."""
from __future__ import annotations

import re

from worker.github_run_monitor import GitHubMonitorError, github_cli_json, parse_run_url, read_run

JOB_URL = re.compile(r"(https://github\.com/[\w.-]+/[\w.-]+/actions/runs/[1-9][0-9]{0,18})"
                     r"(?:/job/[1-9][0-9]{0,18})?")
HEAD_SHA = re.compile(r"[a-f0-9]{40}")


def verify_pull_run(checks_url: str, *, client=None) -> tuple[str, str | None]:
    """Return a display state and a run only after GitHub confirms the result."""
    pull_url = checks_url.removesuffix("/checks")
    pull = github_cli_json("pr", "view", pull_url, "--json", "url,headRefOid,statusCheckRollup")
    if not isinstance(pull, dict) or pull.get("url") != pull_url:
        return "unavailable", None
    head = pull.get("headRefOid")
    checks = pull.get("statusCheckRollup")
    if not isinstance(head, str) or not HEAD_SHA.fullmatch(head) or not isinstance(checks, list):
        return "unavailable", None
    if not checks:
        return "missing", None
    runs = set()
    waiting = False
    repository = pull_url.rsplit("/pull/", 1)[0]
    for check in checks:
        if not isinstance(check, dict) or check.get("__typename") != "CheckRun":
            return "ambiguous", None
        url = check.get("detailsUrl")
        match = JOB_URL.fullmatch(url) if isinstance(url, str) else None
        if not match or match[1].rsplit("/actions/runs/", 1)[0] != repository:
            return "ambiguous", None
        runs.add(match[1])
        waiting |= check.get("status") != "COMPLETED"
    if len(runs) != 1:
        return "ambiguous", None
    if waiting:
        return "pending", None
    run, = runs
    try:
        result = read_run(parse_run_url(run), client=client, expected_head=head)
    except GitHubMonitorError:
        return "unavailable", None
    if result["status"] != "completed":
        return "pending", None
    return "verified", run
