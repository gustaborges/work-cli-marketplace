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
| `github` | an issue backlog provider for `work backlog`; `work start <pull request URL>` / `<issue URL>` starters; pull request linker (manual only: `work link github-pr-linker <url>`; a plain start never guesses a pull request) and issue linker; importers for the pull request description, comments and diff and for the issue (only when the Work has the matching link) |
| `wsp` | repository locator backed by `wsp find` (requires the `wsp` CLI) |

The `github` and `wsp` plugins need `python3`; `github` uses the `gh` CLI when available (needed for
private repositories) and falls back to the public REST API for the starters.

The `github` backlog provider needs a Work release with the `backlog-provider`
role (older releases reject the whole plugin) and an authenticated `gh`. Work also
includes `github-issues@builtin`; with both enabled you see two view groups and
choose a Starter when opening an issue URL, so disable one if you want neither.

Each plugin is a self-contained directory under `plugins/`, listed in
`marketplace.json`.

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
`github.pull_request`, `github.forked_pull_request`, or `github.issue` link, and on demand with `work import`.
Importing again is refused while the file exists; remove it first.
