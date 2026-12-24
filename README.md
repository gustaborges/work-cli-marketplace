# Work plugin marketplace

A [Work](https://github.com/gustaborges/work) marketplace. Register it, then
install the plugins you want:

```sh
work plugin marketplace add https://github.com/gustaborges/work-cli-marketplace.git
work plugin add conventions@work
work plugin add github@work
work plugin add wsp@work
```

Registering only records where the catalog lives. `work plugin marketplace
upgrade work` refreshes what is offered; `work plugin update --check` and
`work plugin update github@work` apply a newer version to what you installed.

## Plugins

| Plugin | Components |
| --- | --- |
| `conventions` | Gitflow branch naming convention |
| `github` | an issue backlog provider for `work backlog`; `work start <pull request URL>` / `<issue URL>` starters; pull request linker (finds and describes pull requests, see below) and issue linker; importers for the pull request description, comments and diff and for the issue (only when the Work has the matching link) |
| `wsp` | repository locator backed by `wsp find` (requires the `wsp` CLI) |

The `github` and `wsp` plugins need `python3`; `github` uses the `gh` CLI when available (needed for
private repositories) and falls back to the public REST API for the starters.

The `github` backlog provider needs a Work release with the `backlog-provider`
role (older releases reject the whole plugin) and an authenticated `gh`.

Each plugin is a self-contained directory under `plugins/`, listed in
`marketplace.json`.

## Pull request links

`work refresh`, and the `work resume` and `work archive` lists, use the pull
request linker to link your Works to their pull requests and show each one as
`draft`, `open`, `merged` or `closed`. A plain `work start` never guesses a pull
request.

A pull request is linked only when all of these hold:

- its head is the Work's branch in the repository the branch is pushed to (for a
  fork, the pull request may be in the parent repository);
- it contains a commit made on the Work's branch.

So a branch with no commits of its own has no pull request, even when the branch
name matches one. Among several, an open one wins over a finished one, then the
newest. A link you set with `work link github-pr-linker <url>` is described but
never replaced.

Version 2.0.0 needs a Work CLI with `work refresh`. It publishes and reads the
`scm.pull_request` link instead of `github.pull_request`, so Works that already
hold a `github.pull_request` link are not described or imported from: link them
again, or run `work refresh`.

## Branch naming conventions

`conventions@work/gitflow` offers `feature/{slug}`, `bugfix/{slug}`,
`release/{slug}`, and `hotfix/{slug}`. These patterns provide branch names;
they do not enforce Gitflow's branching or merging workflow.

If you used `github@work/gitflow`, install `conventions@work` and update your
configuration to refer to `conventions@work/gitflow`. The GitHub plugin no
longer supplies the convention.

## What the github importers write

Importers add files beside the worktree, never inside it, and never overwrite:

| Importer | File |
| --- | --- |
| pull request description | `context/github/pull-request/description.md` |
| pull request comments | `context/github/pull-request/comments.md` |
| pull request diff | `context/github/pull-request/changes.diff` |
| forked pull request description | `context/github/forked-pull-request/description.md` |
| forked pull request comments | `context/github/forked-pull-request/comments.md` |
| forked pull request diff | `context/github/forked-pull-request/changes.diff` |
| issue | `context/github/issue/issue.md` |

They run automatically after `work start` when the Work carries a
`scm.pull_request`, `scm.forked_pull_request`, or `github.issue` link, and on demand with `work import`.
Importing again is refused while the file exists; remove it first.
