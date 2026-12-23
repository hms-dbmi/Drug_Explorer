#!/usr/bin/env python3
"""Summarize a CloudFormation change set and stop on dangerous changes.

    aws cloudformation describe-change-set ... --output json > changeset.json
    python3 infra/txgnn_changeset.py changeset.json --protect LoadBalancer,Repository

Writes a table of the changes (logical ID, type, action, replacement) to
stdout and, in GitHub Actions, to the job summary ($GITHUB_STEP_SUMMARY). No
physical IDs or ARNs are printed.

Exits 3 (and the deploy stops) if any change is a Remove, or if a resource
named in --protect would be replaced (Replacement True or Conditional).
Used by .github/workflows/txgnn-deploy.yml; see "How a change reaches production"
in infra/txgnn.md.
"""
import json
import os
import sys


def main(argv):
    if not argv or argv[0].startswith("-"):
        sys.exit("usage: txgnn_changeset.py CHANGESET_JSON [--protect ID,ID,...]")
    path, protected = argv[0], set()
    if "--protect" in argv:
        protected = {p for p in argv[argv.index("--protect") + 1].split(",") if p}

    with open(path) as f:
        change_set = json.load(f)
    if change_set.get("NextToken"):
        print("::error::The change set has more changes than one page; review it in the console.")
        return 3

    rows, problems = [], []
    for change in change_set.get("Changes", []):
        rc = change.get("ResourceChange", {})
        logical, action = rc.get("LogicalResourceId", "?"), rc.get("Action", "?")
        replacement = rc.get("Replacement") or "-"
        rows.append((logical, rc.get("ResourceType", "?"), action, replacement))
        if action == "Remove":
            problems.append(f"{logical} would be removed")
        elif logical in protected and replacement in ("True", "Conditional"):
            problems.append(f"{logical} would be replaced (Replacement: {replacement})")

    table = ["| Resource | Type | Action | Replacement |", "|---|---|---|---|"]
    table += [f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} |" for r in rows] or ["| (no resource changes) | | | |"]
    title = f"### Change set {change_set.get('ChangeSetName', '')} on {change_set.get('StackName', '')}"
    report = [title, "", *table, ""]
    if problems:
        report += ["**Stopped:** " + "; ".join(problems) + ".",
                   "Not executed. Review the change set, then deploy by hand if it is intended "
                   "(infra/txgnn.md, \"Manual fallback\").", ""]
    text = "\n".join(report)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text + "\n")

    if problems:
        for p in problems:
            print(f"::error::Deploy stopped: {p}. The change set was not executed.")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
