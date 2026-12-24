#!/usr/bin/env python3
"""github-issue-linker: finds the issue a Work is about.

  stdin  {"items": [{"id": "1", "inputs": {"worktree_path": "<abs>",
                     "branch"?: "...", "scm.pull_request"?: "<url>"}}]}
  stdout {"items": [{"id": "1", "value": "<issue url>"} |
                    {"id": "1", "error": "..."}]}; an item with no determinable
         issue is left out

Order of evidence, first hit wins:
  1. the issues the pull request closes ("Closes #12"), when the Work has one;
  2. an issue number in the branch name (feature/123-title, fix/issue-123).
It never guesses from free text and never links a pull request as an issue.
"""
import json
import re

import _gh

NAME = "github-issue-linker"
BRANCH_RE = re.compile(r"(?:^|[/_-])(?:issue[-_]?)?(\d+)(?:[-_/]|$)")


def closing_issue(worktree, pr_ref):
    args = ["pr", "view", *([pr_ref] if pr_ref else []), "--json", "closingIssuesReferences"]
    proc = _gh.gh_in(worktree, args)
    if proc is None:
        raise LookupError("gh not found on PATH")
    if proc.returncode != 0:
        return None  # no pull request (or no access): fall through to the branch
    for ref in json.loads(proc.stdout).get("closingIssuesReferences") or []:
        if ref.get("url"):
            return ref["url"]
    return None


def issue_from_branch(worktree, branch):
    if not branch:
        return None
    m = BRANCH_RE.search(branch)
    if not m:
        return None
    proc = _gh.gh_in(worktree, ["issue", "view", m.group(1), "--json", "url"])
    if proc is not None and proc.returncode == 0:
        url = json.loads(proc.stdout).get("url") or ""
    else:  # gh missing, not logged in, or not an issue here: ask the public API
        repo = _gh.origin_repo(worktree)
        if not repo:
            return None
        try:
            url = _gh.api(f"repos/{repo[0]}/{repo[1]}/issues/{m.group(1)}").get("html_url") or ""
        except (SystemExit, ValueError):
            return None
    return url if _gh.ISSUE_URL_RE.match(url) else None


def find_issue(inputs):
    worktree = inputs.get("worktree_path")
    if not worktree:
        raise LookupError("missing input: worktree_path")
    return closing_issue(worktree, inputs.get("scm.pull_request")) or issue_from_branch(
        worktree, inputs.get("branch")
    )


def main():
    out = []
    for item in _gh.read_items(NAME):
        try:
            url = find_issue(item.get("inputs") or {})
        except (LookupError, OSError, ValueError) as exc:
            out.append({"id": item["id"], "error": str(exc)})
            continue
        if url:
            out.append({"id": item["id"], "value": url})
    _gh.write_items(out)


if __name__ == "__main__":
    main()
