"""Shared helpers for the github plugin's components.

Every call goes through the `gh` CLI first (it carries the user's
authentication, including private repositories and GitHub Enterprise logins)
and falls back to the public REST API, so components still work for public
repositories on a machine without `gh`.
"""
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

PR_URL_RE = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/pull/(\d+)/?$")
ISSUE_URL_RE = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/issues/(\d+)/?$")


def fail(component, msg):
    print(f"{component}: {msg}", file=sys.stderr)
    sys.exit(1)


def read_stdin(component):
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        fail(component, "invalid input: not a JSON document")
    if not isinstance(data, dict):
        fail(component, "invalid input: not a JSON object")
    return data


def api(endpoint, accept="application/vnd.github+json"):
    """GET a REST endpoint; returns parsed JSON, or text for non-JSON media types."""
    try:
        proc = subprocess.run(
            ["gh", "api", "-H", f"Accept: {accept}", endpoint],
            capture_output=True, text=True, check=True,
        )
        out = proc.stdout
    except (FileNotFoundError, subprocess.CalledProcessError):
        out = _rest(endpoint, accept)
    return json.loads(out) if accept.endswith("json") else out


def _rest(endpoint, accept):
    req = urllib.request.Request(
        f"https://api.github.com/{endpoint}", headers={"Accept": accept}
    )
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as exc:
        raise SystemExit(f"github request failed for {endpoint}: {exc}")


def paginate(endpoint):
    """Collect every page of a list endpoint (100 items per page)."""
    sep = "&" if "?" in endpoint else "?"
    items, page = [], 1
    while True:
        chunk = api(f"{endpoint}{sep}per_page=100&page={page}")
        items.extend(chunk)
        if len(chunk) < 100:
            return items
        page += 1


def gh_in(cwd, args):
    """Run gh inside a directory; returns CompletedProcess without raising."""
    try:
        return subprocess.run(
            ["gh", *args], cwd=cwd, capture_output=True, text=True
        )
    except FileNotFoundError:
        return None


def write(output_dir, relpath, text):
    path = os.path.join(output_dir, relpath)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def quote(text):
    text = (text or "").strip()
    return "\n".join(f"> {line}" if line else ">" for line in text.splitlines()) or ">"


def parse_target(component, inputs, key, regex, label):
    """Return (owner, repo, number) from a delivered link input."""
    url = str(inputs.get(key, "")).strip()
    m = regex.match(url)
    if not m:
        fail(component, f"input {key} is not a GitHub {label} URL: {url!r}")
    owner, repo, number = m.groups()
    return owner, repo, int(number)


def who(user):
    return "@" + user["login"] if user and user.get("login") else "unknown"


def comment_block(heading, author, when, body, comment_id=None, level=3):
    identifier = f" [ID: {comment_id}]" if comment_id is not None else ""
    return f"{'#' * level} {heading}{identifier} by {who(author)} ({when})\n\n{(body or '').strip() or '_(no text)_'}\n"
# Anchored so that only github.com itself counts, however the URL spells it.
REMOTE_RE = re.compile(
    r"^(?:[a-z+]+://)?(?:[^/@]+@)?(?:ssh\.)?github\.com(?::\d+/|:|/)([^/]+)/([^/]+?)(?:\.git)?/?$")


def read_items(component):
    """The items of a Linker request."""
    items = read_stdin(component).get("items")
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get("id") for i in items):
        fail(component, "invalid input: items must be a list of objects with an id")
    return items


def write_items(items):
    """Write a Linker response; an item left out means nothing was found."""
    json.dump({"items": items}, sys.stdout)
    print()


def push_repo(cwd, branch):
    """(owner, repo) of the repository the branch is pushed to, or None.

    Only the remote is taken from configuration: the upstream branch may be
    another branch altogether, such as the base it was created from.
    """
    remote = "origin"
    for key in (f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote"):
        value = git_out(cwd, "config", "--get", key)
        if value and value != ".":
            remote = value
            break
    # A remote may be configured as a URL instead of a name.
    url = git_out(cwd, "remote", "get-url", "--push", remote) or remote
    m = REMOTE_RE.match(url)
    return m.groups() if m else None


def start_commit(cwd, branch, base_branch, base_commit=None):
    """The commit the branch started from, or None when it cannot be told.

    In order: the recorded one, the oldest the branch reflog remembers, the
    merge base. The last is the weakest: once the branch is merged into the
    base it is the branch tip.
    """
    if base_commit and git_out(cwd, "cat-file", "-e", f"{base_commit}^{{commit}}") is not None:
        return base_commit
    log = git_out(cwd, "reflog", "show", "--format=%H", f"refs/heads/{branch}")
    if log:
        return log.splitlines()[-1]
    for base in (base_branch, f"origin/{base_branch}") if base_branch else ():
        found = git_out(cwd, "merge-base", base, f"refs/heads/{branch}")
        if found:
            return found
    return None


def own_commits(cwd, start, branch):
    """Commits made on the branch since start, or None when git cannot say.

    First parent only and no merges, so that merging the base does not adopt
    the commits it brings.
    """
    out = git_out(cwd, "rev-list", "--first-parent", "--no-merges", f"{start}..refs/heads/{branch}")
    return None if out is None else set(out.split())


def rank(pr):
    """Open pull requests outrank finished ones; then the newer number wins."""
    return pr["state"] == "OPEN", pr["number"]


_PR_FIELDS = "number url state isDraft"


def _candidates_field(branch):
    return (
        f"pullRequests(headRefName: {json.dumps(branch, ensure_ascii=False)}, first: 20, "
        "orderBy: {field: CREATED_AT, direction: DESC}) "
        "{ nodes { " + _PR_FIELDS + " headRepository { nameWithOwner } "
        "commits(last: 100) { nodes { commit { oid } } } } }"
    )


def graphql(query):
    """Run one query with the user's gh login.

    Returns (data, {alias: error message}), or None when gh cannot be used, so
    that the caller can fall back to the public REST API.
    """
    try:
        proc = subprocess.run(["gh", "api", "graphql", "-f", f"query={query}"],
                              capture_output=True, text=True)
        body = json.loads(proc.stdout)
    except (FileNotFoundError, ValueError):
        return None
    # gh exits non-zero on partial errors but still prints what it got.
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return None
    errors = {e["path"][0]: e.get("message") or "query failed"
              for e in body.get("errors") or [] if e.get("path")}
    return data, errors


def _node(pr):
    return {"number": pr["number"], "url": pr["url"], "state": pr["state"], "draft": pr["isDraft"]}


def _pick(candidates, head, own):
    """The best candidate from the head repository that carries an own commit."""
    matching = [
        c for c in candidates
        if ((c.get("headRepository") or {}).get("nameWithOwner") or "").lower() == head.lower()
        and own & {n["commit"]["oid"] for n in c["commits"]["nodes"]}
    ]
    return _node(max(matching, key=rank)) if matching else None


def pull_requests(describe, discover):
    """Look up many pull requests at once.

    describe maps a key to (owner, repo, number); discover maps a key to
    (owner, repo, branch, own commits). Returns two dicts over the same keys,
    each value (pull request or None, error or None). A described pull request
    that cannot be read is an error; a branch without one is not.
    """
    if not describe and not discover:
        return {}, {}
    fields, keys = [], {}
    for n, (key, (owner, repo, number)) in enumerate(describe.items()):
        keys[f"d{n}"] = key
        fields.append(f"d{n}: repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) "
                      f"{{ pullRequest(number: {number}) {{ {_PR_FIELDS} }} }}")
    for n, (key, (owner, repo, branch, _)) in enumerate(discover.items()):
        keys[f"f{n}"] = key
        candidates = _candidates_field(branch)
        fields.append(f"f{n}: repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) "
                      f"{{ nameWithOwner {candidates} parent {{ {candidates} }} }}")
    answer = graphql("query { " + " ".join(fields) + " }")
    if answer is None:
        return ({k: _rest_describe(*v) for k, v in describe.items()},
                {k: _rest_discover(*v) for k, v in discover.items()})

    data, errors = answer
    described, discovered = {}, {}
    for alias, key in keys.items():
        repo, error = data.get(alias), errors.get(alias)
        if alias.startswith("d"):
            pr = (repo or {}).get("pullRequest")
            described[key] = (_node(pr), None) if pr else (None, error or "pull request not found")
        elif not repo:
            discovered[key] = (None, error or "repository not found")
        else:
            candidates = repo["pullRequests"]["nodes"]
            candidates += ((repo.get("parent") or {}).get("pullRequests") or {}).get("nodes", [])
            discovered[key] = (_pick(candidates, repo["nameWithOwner"], discover[key][3]), None)
    return described, discovered


def _rest_node(pr):
    state = "MERGED" if pr.get("merged_at") else pr["state"].upper()
    return {"number": pr["number"], "url": pr["html_url"], "state": state, "draft": bool(pr.get("draft"))}


def _rest_describe(owner, repo, number):
    try:
        return _rest_node(api(f"repos/{owner}/{repo}/pulls/{number}")), None
    except (SystemExit, ValueError, KeyError) as exc:
        return None, str(exc) or "pull request not found"


def _rest_discover(owner, repo, branch, own):
    try:
        info = api(f"repos/{owner}/{repo}")
        full = info["full_name"]
        repos = [full] + ([info["parent"]["full_name"]] if info.get("parent") else [])
        head = urllib.parse.quote(f"{full.split('/')[0]}:{branch}", safe=":/")
        candidates = [
            (name, _rest_node(pr))
            for name in repos
            for pr in api(f"repos/{name}/pulls?head={head}&state=all&per_page=20")
            if (((pr.get("head") or {}).get("repo") or {}).get("full_name") or "").lower() == full.lower()
        ]
        # Best first, so that commits are only fetched until one matches.
        for name, pr in sorted(candidates, key=lambda c: rank(c[1]), reverse=True):
            if own & {c["sha"] for c in paginate(f"repos/{name}/pulls/{pr['number']}/commits")}:
                return pr, None
        return None, None
    except (SystemExit, ValueError, KeyError) as exc:
        return None, str(exc) or "lookup failed"


def git_out(cwd, *args):
    try:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def origin_repo(cwd):
    """(owner, repo) of the worktree's origin remote, or None when not GitHub."""
    m = REMOTE_RE.search(git_out(cwd, "remote", "get-url", "origin") or "")
    return m.groups() if m else None


def rest_branch_pull_request(cwd):
    """URL of the pull request whose head is the worktree's branch, via REST.

    Fallback for machines where gh is missing or not logged in; open pull
    requests win over closed or merged ones, like `gh pr view`.
    """
    repo = origin_repo(cwd)
    branch = git_out(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if not repo or not branch or branch == "HEAD":
        return None
    owner, name = repo
    for state in ("open", "all"):
        found = api(f"repos/{owner}/{name}/pulls?head={owner}:{branch}&state={state}&per_page=1")
        if found:
            return found[0]["html_url"]
    return None


def import_pr_description(component, key, folder):
    data = read_stdin(component)
    owner, repo, number = parse_target(
        component, data.get("inputs", {}), key, PR_URL_RE, "pull request"
    )
    pr = api(f"repos/{owner}/{repo}/pulls/{number}")
    labels = ", ".join(l["name"] for l in pr.get("labels", [])) or "none"
    head = pr.get("head", {})
    text = (
        f"# {pr['title']} (#{number})\n\n"
        f"- URL: {pr['html_url']}\n"
        f"- State: {'merged' if pr.get('merged_at') else pr['state']}"
        f"{' (draft)' if pr.get('draft') else ''}\n"
        f"- Author: {who(pr.get('user'))}\n"
        f"- Branch: {head.get('label')} -> {pr.get('base', {}).get('label')}\n"
        f"- Labels: {labels}\n\n"
        f"{(pr.get('body') or '').strip() or '_(no description)_'}\n"
    )
    write(data["output_dir"], f"context/github/{folder}/description.md", text)



def _pr_section(title, blocks):
    body = "\n".join(blocks) if blocks else "_none_\n"
    return f"## {title}\n\n{body}\n"


def review_threads(owner, repo, number, inline):
    """Return complete GraphQL thread membership and state, or None on failure."""
    threads, cursor = [], None
    seen_cursors = set()
    while True:
        after = f", after: {json.dumps(cursor)}" if cursor else ""
        query = (f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) "
                 f"{{ pullRequest(number: {number}) {{ reviewThreads(first: 100{after}) "
                 "{ nodes { id isResolved comments(first: 100) "
                 "{ nodes { id } pageInfo { hasNextPage endCursor } } } "
                 "pageInfo { hasNextPage endCursor } } } } }")
        answer = graphql(query)
        try:
            if answer is None or answer[1]:
                return None
            connection = answer[0]["repository"]["pullRequest"]["reviewThreads"]
            threads.extend(connection["nodes"])
            page = connection["pageInfo"]
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
            if not cursor or cursor in seen_cursors:
                return None
            seen_cursors.add(cursor)
        except (KeyError, TypeError):
            return None

    try:
        by_node = {c["node_id"]: c for c in inline}
        if len(by_node) != len(inline):
            return None
        result, matched = [], set()
        for thread in threads:
            comments = thread["comments"]
            nodes = list(comments["nodes"])
            page = comments["pageInfo"]
            seen_cursors = set()
            while page["hasNextPage"]:
                cursor = page["endCursor"]
                if not cursor or cursor in seen_cursors:
                    return None
                seen_cursors.add(cursor)
                query = (f"query {{ node(id: {json.dumps(thread['id'])}) "
                         f"{{ ... on PullRequestReviewThread {{ comments(first: 100, after: {json.dumps(cursor)}) "
                         "{ nodes { id } pageInfo { hasNextPage endCursor } } } } }")
                answer = graphql(query)
                if answer is None or answer[1]:
                    return None
                comments = answer[0]["node"]["comments"]
                nodes.extend(comments["nodes"])
                page = comments["pageInfo"]
            ids = [node["id"] for node in nodes]
            if not ids or any(node_id not in by_node or node_id in matched for node_id in ids) or len(set(ids)) != len(ids):
                return None
            if not isinstance(thread["isResolved"], bool):
                return None
            matched.update(ids)
            result.append(("resolved" if thread["isResolved"] else "unresolved", [by_node[i] for i in ids]))
        return result if matched == set(by_node) else None
    except (KeyError, TypeError):
        return None


def rest_review_threads(inline):
    """Group REST comments by their reply ancestry, including orphaned replies."""
    by_id = {c["id"]: c for c in inline}
    groups = {}
    for comment in inline:
        current, visited = comment, []
        while current.get("in_reply_to_id") in by_id and current["id"] not in visited:
            visited.append(current["id"])
            current = by_id[current["in_reply_to_id"]]
        if current["id"] in visited:
            root = ("cycle", min(visited[visited.index(current["id"]):]))
        elif current.get("in_reply_to_id") is not None:
            root = ("missing", current["in_reply_to_id"])
        else:
            root = ("comment", current["id"])
        groups.setdefault(root, []).append(comment)
    return [("unknown", comments) for comments in groups.values()]


def inline_thread_block(state, comments):
    comments = sorted(comments, key=lambda c: c.get("created_at") or "")
    first = comments[0]
    location = f"{first['path']}:{first.get('line') or first.get('original_line') or '?'}"
    blocks = [f"### {location} — {state}\n"]
    blocks.extend(comment_block("comment", c.get("user"), c.get("created_at") or "",
                                c.get("body"), c["id"], level=4) for c in comments)
    return "\n".join(blocks)



def import_pr_comments(component, key, folder):
    data = read_stdin(component)
    owner, repo, number = parse_target(
        component, data.get("inputs", {}), key, PR_URL_RE, "pull request"
    )
    base = f"repos/{owner}/{repo}"
    reviews = [r for r in paginate(f"{base}/pulls/{number}/reviews")
               if (r.get("body") or "").strip() or r.get("state") != "COMMENTED"]
    inline = paginate(f"{base}/pulls/{number}/comments")
    general = paginate(f"{base}/issues/{number}/comments")
    threads = review_threads(owner, repo, number, inline)
    if threads is None:
        threads = rest_review_threads(inline)
    threads.sort(key=lambda t: min((c.get("created_at") or "") for c in t[1]))

    def when(item, key):
        return item.get(key) or ""

    text = f"# Pull request #{number}: conversation\n\n" + _pr_section(
        "Reviews",
        [comment_block(r["state"].lower().replace("_", " "), r.get("user"),
                           when(r, "submitted_at"), r.get("body"), r["id"])
         for r in sorted(reviews, key=lambda r: when(r, "submitted_at"))],
    ) + _pr_section(
        "Inline comments",
        [inline_thread_block(state, comments) for state, comments in threads],
    ) + _pr_section(
        "General comments",
        [comment_block("comment", c.get("user"), when(c, "created_at"), c.get("body"), c["id"])
         for c in sorted(general, key=lambda c: when(c, "created_at"))],
    )
    write(data["output_dir"], f"context/github/{folder}/comments.md", text)



def import_pr_diff(component, key, folder):
    data = read_stdin(component)
    owner, repo, number = parse_target(
        component, data.get("inputs", {}), key, PR_URL_RE, "pull request"
    )
    diff = api(f"repos/{owner}/{repo}/pulls/{number}", accept="application/vnd.github.diff")
    write(data["output_dir"], f"context/github/{folder}/changes.diff", diff)
