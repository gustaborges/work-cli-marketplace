#!/usr/bin/env python3
"""github-backlog-provider: open issues of a github.com repository.

Speaks Work's backlog protocol (operations `discover` and `list`) using the
`gh` CLI only: listing needs stable continuation, so there is no REST fallback.
GitHub search stops after 1,000 results.
"""
import json
import re
import subprocess
import sys

import _gh

NAME = "github-backlog-provider"
REMOTE_RE = re.compile(
    r"^(?:(?:https?|git|ssh)://(?:[^@/]+@)?github\.com(?::\d+)?/|(?:[^@/]+@)?github\.com:)"
    r"([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$"
)
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")
REPOSITORY_SCHEMA = {"type": "object", "additionalProperties": False,
                     "properties": {"repository": {"type": "string"}}}
VIEW_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "assignee": {"type": "string", "enum": ["any", "me", "none"]},
    "labels": {"type": "array", "items": {"type": "string"}},
}}
VIEWS = [("open", "Open issues", {}), ("assigned", "Assigned to me", {"assignee": "me"}),
         ("unassigned", "Unassigned issues", {"assignee": "none"})]
QUERY = """query($q: String!, $limit: Int!, $cursor: String) {
  search(query: $q, type: ISSUE, first: $limit, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on Issue { number title url labels(first: 3) { nodes { name } } } }
  }
}"""


class Unavailable(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


def gh(args, stdin=None):
    try:
        proc = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, timeout=25)
    except FileNotFoundError:
        raise Unavailable("dependency-unavailable")
    except subprocess.TimeoutExpired:
        raise Unavailable("execution-failed")
    if proc.returncode != 0:
        auth = "HTTP 401" in proc.stderr or "gh auth login" in proc.stderr
        print(f"{NAME}: {proc.stderr.strip()}", file=sys.stderr)
        raise Unavailable("authentication-required" if auth else "execution-failed")
    return proc.stdout


def select_repository(request):
    """The configured repository, or the only github.com remote."""
    found = {}
    for url in request.get("repository", {}).get("git_fetch_urls") or []:
        match = REMOTE_RE.match(url)
        if match:
            name = "/".join(match.groups())
            found.setdefault(name.lower(), name)
    if not found:
        raise Unavailable("inapplicable")
    configured = (request.get("repository_config") or {}).get("repository")
    if configured:
        if not REPO_RE.match(configured):
            raise Unavailable("configuration-invalid")
        return configured
    if len(found) > 1:
        raise Unavailable("configuration-invalid")
    return next(iter(found.values()))


def quote(text):
    """One literal search term, so user text cannot widen the query."""
    return '"' + text.replace('"', " ").replace("\\", " ") + '"'


def discover(request):
    response = {"repository_schema": REPOSITORY_SCHEMA, "view_schema": VIEW_SCHEMA}
    try:
        select_repository(request)
        try:
            gh(["auth", "status", "--hostname", "github.com"])
        except Unavailable as exc:
            if exc.status == "execution-failed":
                raise Unavailable("authentication-required")
            raise
    except Unavailable as exc:
        return {**response, "status": exc.status}
    return {**response, "status": "applicable", "custom_views": True, "custom_remote_search": True,
            "views": [{"id": i, "title": t, "config": c, "remote_search": True} for i, t, c in VIEWS]}


def list_items(request):
    try:
        repo = select_repository(request)
        config = request.get("view_config") or {}
        terms = [f"repo:{repo}", "is:issue", "is:open", "sort:created-desc"]
        terms += {"me": ["assignee:@me"], "none": ["no:assignee"]}.get(config.get("assignee"), [])
        terms += ["label:" + quote(label) for label in config.get("labels") or []]
        terms += [quote(word) for word in (request.get("search") or "").split()]
        variables = {"q": " ".join(terms), "limit": request["limit"]}
        if request.get("cursor"):
            variables["cursor"] = request["cursor"]
        out = json.loads(gh(["api", "graphql", "--hostname", "github.com", "--input", "-"],
                            stdin=json.dumps({"query": QUERY, "variables": variables})))
        if out.get("errors"):
            raise Unavailable("execution-failed")
    except Unavailable as exc:
        status = "configuration-invalid" if exc.status == "inapplicable" else exc.status
        return {"status": status, "items": []}
    search = out["data"]["search"]
    items = []
    for node in search["nodes"]:
        if not node.get("number"):
            continue
        item = {"id": str(node["number"]), "title": node["title"], "url": node["url"]}
        labels = ", ".join(label["name"] for label in node.get("labels", {}).get("nodes", []))
        if labels:
            item["metadata"] = labels
        items.append(item)
    response = {"status": "ok", "items": items}
    page = search["pageInfo"]
    if page["hasNextPage"] and page["endCursor"]:
        response["next_cursor"] = page["endCursor"]
    return response


def main():
    request = _gh.read_stdin(NAME)
    handler = {"discover": discover, "list": list_items}.get(request.get("operation"))
    if not handler:
        _gh.fail(NAME, "unknown operation")
    json.dump(handler(request), sys.stdout)
    print()


if __name__ == "__main__":
    main()
