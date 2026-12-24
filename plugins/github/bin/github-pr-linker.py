#!/usr/bin/env python3
"""github-pr-linker: finds and describes the pull request of a Work.

  stdin  {"items": [{"id": "1", "value"?: "<url>", "may_replace"?: true,
                     "inputs": {"worktree_path"?, "branch"?, "base_branch"?,
                                "base_commit"?}}]}
  stdout {"items": [{"id": "1", "value"?: "<url>", "label": "#3",
                     "status": {"text": "open", "tone": "success"}} |
                    {"id": "1", "error": "..."}]}

Without a value an item asks for discovery: a pull request is linked only when
its head is this branch in the repository the branch is pushed to and it holds
a commit made on the branch. A branch name alone never matches. With a value
the pull request is described; with may_replace a discovered one that outranks
it (open over finished, then newer) takes its place.
"""
import _gh

NAME = "github-pr-linker"


def discovery(inputs):
    """What to search GitHub for: (query or None, error or None).

    Neither means there is nothing to find, and GitHub is not asked.
    """
    worktree, branch = inputs.get("worktree_path"), inputs.get("branch")
    if not worktree or not branch:
        return None, "missing input: worktree_path and branch are needed"
    if _gh.git_out(worktree, "rev-parse", "--git-dir") is None:
        return None, "the worktree is not a Git repository"
    repo = _gh.push_repo(worktree, branch)
    if not repo:
        return None, None
    start = _gh.start_commit(worktree, branch, inputs.get("base_branch"), inputs.get("base_commit"))
    own = _gh.own_commits(worktree, start, branch) if start else None
    if own is None:
        return None, "could not tell which commits were made on the branch"
    return ((*repo, branch, own), None) if own else (None, None)


def status(pr):
    if pr["state"] == "MERGED":
        return {"text": "merged", "tone": "info", "final": True}
    if pr["state"] == "CLOSED":
        return {"text": "closed", "tone": "danger"}
    if pr["draft"]:
        return {"text": "draft", "tone": "neutral"}
    return {"text": "open", "tone": "success"}


def described(pr):
    return {"label": f"#{pr['number']}", "status": status(pr)}


def main():
    items = _gh.read_items(NAME)
    describe, discover, errors = {}, {}, {}
    for item in items:
        key, value = item["id"], item.get("value")
        if value:
            m = _gh.PR_URL_RE.match(value)
            if not m:
                errors[key] = "not a GitHub pull request URL"
                continue
            owner, repo, number = m.groups()
            describe[key] = (owner, repo, int(number))
            if not item.get("may_replace"):
                continue
        query, error = discovery(item.get("inputs") or {})
        if query:
            discover[key] = query
        elif error and not value:
            errors[key] = error

    saved, found = _gh.pull_requests(describe, discover)

    out = []
    for item in items:
        key = item["id"]
        newer, discover_error = found.get(key, (None, None))
        answer = None
        if key in errors:
            answer = {"error": errors[key]}
        elif key in saved:
            current, error = saved[key]
            if not current:
                answer = {"error": error}
            elif newer and newer["url"].lower() != current["url"].lower() and _gh.rank(newer) > _gh.rank(current):
                answer = {"value": newer["url"], **described(newer)}
            else:
                answer = described(current)
        elif newer:
            answer = {"value": newer["url"], **described(newer)}
        elif discover_error:
            answer = {"error": discover_error}
        if answer:
            out.append({"id": key, **answer})
    _gh.write_items(out)


if __name__ == "__main__":
    main()
