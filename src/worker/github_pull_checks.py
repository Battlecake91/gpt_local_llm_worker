"""Read a pull request's checks for a single GitHub commit."""
from __future__ import annotations

import re
from typing import Any

from worker.github_run_monitor import github_cli_json

PULL_CHECKS = re.compile(r"https://github\.com/([A-Za-z0-9_-][A-Za-z0-9_.-]*)/"
                         r"([A-Za-z0-9_-][A-Za-z0-9_.-]*)/pull/([1-9][0-9]{0,9})/checks")
JOB_URL = re.compile(r"(https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[1-9][0-9]{0,18})"
                     r"(?:/job/[1-9][0-9]{0,18})?")
HEAD_SHA = re.compile(r"[a-f0-9]{40}")
PULL_QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      url headRefOid
      commits(last: 1) { nodes { commit {
        oid
        statusCheckRollup {
          state
          contexts(first: 100) {
            pageInfo { hasNextPage }
            nodes {
              __typename
              ... on CheckRun {
                name status conclusion detailsUrl isRequired(pullRequestNumber: $number)
              }
              ... on StatusContext {
                context state isRequired(pullRequestNumber: $number)
              }
            }
          }
        }
      } } }
    }
  }
}
"""


def parse_pull_checks(payload: Any, checks_url: str) -> dict:
    fallback = {"state": "unavailable", "head_sha": None, "checks": []}
    try:
        if payload.get("errors"):
            return fallback
        pull = payload["data"]["repository"]["pullRequest"]
        head = pull["headRefOid"]
        commit, = pull["commits"]["nodes"]
        commit = commit["commit"]
        if pull["url"] != checks_url.removesuffix("/checks") or not HEAD_SHA.fullmatch(head) or commit["oid"] != head:
            return fallback
        rollup = commit["statusCheckRollup"]
        if rollup is None:
            return {"state": "missing", "head_sha": head, "checks": []}
        contexts = rollup["contexts"]
        rollup_state = rollup["state"]
        rows = contexts["nodes"]
        if (not isinstance(rows, list) or len(rows) > 100
                or rollup_state not in ("ERROR", "EXPECTED", "FAILURE", "PENDING", "SUCCESS")
                or type(contexts["pageInfo"]["hasNextPage"]) is not bool):
            return fallback
        checks = [parse_check(row, checks_url) for row in rows]
    except (AttributeError, KeyError, TypeError, ValueError):
        return fallback
    result = {"head_sha": head, "checks": checks}
    if contexts["pageInfo"]["hasNextPage"]:
        return {**result, "state": "incomplete"}
    if not checks:
        return {**result, "state": "missing"}

    required = [check for check in checks if check["required"]]
    evaluated = {check["state"] for check in required or checks}
    # A rollup may still be pending even when the visible rows look complete.
    if "pending" in evaluated or rollup_state == "EXPECTED" or (not required and rollup_state == "PENDING"):
        state = "pending"
    elif "failure" in evaluated:
        state = "failure"
    elif evaluated == {"success"} and (required or rollup_state == "SUCCESS"):
        state = "success"
    else:
        state = "unknown"
    return {**result, "state": state}


def parse_check(row, checks_url):
    kind, required = row["__typename"], row["isRequired"]
    if type(required) is not bool:
        raise ValueError("invalid_check_requirement")
    run_url = None
    if kind == "CheckRun":
        name = row["name"]
        status = row["status"]
        outcome = row["conclusion"] if status == "COMPLETED" else "PENDING"
        match = JOB_URL.fullmatch(row.get("detailsUrl") or "")
        if match and match[1].rsplit("/actions/runs/", 1)[0] == checks_url.rsplit("/pull/", 1)[0]:
            run_url = match[1]
    elif kind == "StatusContext":
        name, outcome = row["context"], row["state"]
    else:
        raise ValueError("unsupported_check_kind")
    if not isinstance(name, str) or not isinstance(outcome, str):
        raise ValueError("invalid_check")
    state = {
        "SUCCESS": "success", "FAILURE": "failure", "ERROR": "failure", "TIMED_OUT": "failure",
        "PENDING": "pending", "EXPECTED": "pending", "NEUTRAL": "neutral",
        "SKIPPED": "skipped", "CANCELLED": "cancelled",
    }.get(outcome, "unknown")
    return {"name": name[:160], "state": state, "required": required, "run_url": run_url}


def read_pull_checks(checks_url: str) -> dict:
    address = PULL_CHECKS.fullmatch(checks_url)
    if address is None or int(address[3]) > 2**31 - 1:
        return {"state": "unavailable", "head_sha": None, "checks": []}
    payload = github_cli_json(
        "api", "graphql", "--hostname", "github.com", "-f", "query=" + PULL_QUERY,
        "-f", "owner=" + address[1], "-f", "repo=" + address[2], "-F", "number=" + address[3],
    )
    return parse_pull_checks(payload, checks_url)
