"""github-pr-linker against real Git repositories and a fake GitHub."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / 'plugins/github/bin'
sys.path.insert(0, str(BIN))
import _gh

GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_SYSTEM': os.devnull,
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}


def url(repo, number):
    return f'https://github.com/{repo}/pull/{number}'


class Repo:
    """A repository with main, and origin pointing at a GitHub URL."""

    def __init__(self, root, origin='me/project'):
        self.path = str(root)
        self.git('init', '-q', '-b', 'main', self.path, cwd='.')
        self.git('remote', 'add', 'origin', f'https://github.com/{origin}.git')
        self.commit('base')

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.path, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git('commit', '-q', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def branch(self, name='topic'):
        """Creates name from HEAD and returns the commit it started at."""
        start = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', '-c', name)
        return start


class GitHub:
    """Answers the Linker's GraphQL query, or its REST requests, from data."""

    def __init__(self):
        self.parents, self.prs = {}, []
        self.queries, self.requests = [], []
        self.rest_only, self.broken = False, set()

    def pr(self, repo, number, commits, state='OPEN', draft=False, head=None, ref='topic'):
        self.prs.append({'repo': repo, 'number': number, 'commits': list(commits), 'state': state,
                         'draft': draft, 'head': head or repo, 'ref': ref})
        return url(repo, number)

    def _node(self, pr):
        return {'number': pr['number'], 'url': url(pr['repo'], pr['number']), 'state': pr['state'],
                'isDraft': pr['draft'], 'headRepository': {'nameWithOwner': pr['head']},
                'commits': {'nodes': [{'commit': {'oid': c}} for c in pr['commits']]}}

    def _candidates(self, repo, ref):
        return {'nodes': [self._node(p) for p in self.prs if p['repo'] == repo and p['ref'] == ref]}

    def graphql(self, query):
        self.queries.append(query)
        if self.rest_only:
            return None
        data, errors = {}, {}
        parts = re.split(r'(?=\b[df]\d+: repository\()', query)[1:]
        for part in parts:
            alias, owner, name = re.match(r'(\w+): repository\(owner: "([^"]*)", name: "([^"]*)"\)', part).groups()
            repo = f'{owner}/{name}'
            if repo in self.broken:
                data[alias], errors[alias] = None, 'Could not resolve to a Repository'
            elif alias.startswith('d'):
                number = int(re.search(r'pullRequest\(number: (\d+)\)', part).group(1))
                found = [p for p in self.prs if p['repo'] == repo and p['number'] == number]
                data[alias] = {'pullRequest': self._node(found[0]) if found else None}
            else:
                ref = json.loads(re.search(r'headRefName: ("(?:[^"\\]|\\.)*")', part).group(1))
                parent = self.parents.get(repo)
                data[alias] = {'nameWithOwner': repo, 'pullRequests': self._candidates(repo, ref),
                               'parent': {'pullRequests': self._candidates(parent, ref)} if parent else None}
        return data, errors

    def _rest_pr(self, pr):
        return {'number': pr['number'], 'html_url': url(pr['repo'], pr['number']), 'draft': pr['draft'],
                'state': 'open' if pr['state'] == 'OPEN' else 'closed',
                'merged_at': '2026-01-01T00:00:00Z' if pr['state'] == 'MERGED' else None,
                'head': {'ref': pr['ref'], 'repo': {'full_name': pr['head']}}}

    def api(self, endpoint, accept='application/vnd.github+json'):
        self.requests.append(endpoint)
        m = re.match(r'repos/([^/]+/[^/?]+)(/.*)?(?:\?.*)?$', endpoint.split('?')[0])
        repo, rest = m.group(1), m.group(2) or ''
        if repo in self.broken:
            raise SystemExit('github request failed: 404')
        if not rest:
            parent = self.parents.get(repo)
            return {'full_name': repo, 'fork': bool(parent), 'parent': {'full_name': parent} if parent else None}
        if rest == '/pulls':
            return [self._rest_pr(p) for p in self.prs if p['repo'] == repo]
        number = int(rest.split('/')[2])
        found = [p for p in self.prs if p['repo'] == repo and p['number'] == number]
        if not found:
            raise SystemExit('github request failed: 404')
        if rest.endswith('/commits'):
            return [{'sha': c} for c in found[0]['commits']] if 'page=1' in endpoint else []
        return self._rest_pr(found[0])


class LinkerTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = Repo(self.root / 'repo')
        self.github = GitHub()

    def item(self, base=None, repo=None, id='1', value=None, may_replace=False, branch='topic'):
        repo = repo or self.repo
        inputs = {'worktree_path': repo.path, 'branch': branch, 'base_branch': 'main'}
        if base:
            inputs['base_commit'] = base
        out = {'id': id, 'inputs': inputs}
        if value:
            out['value'] = value
        if may_replace:
            out['may_replace'] = True
        return out

    def run_linker(self, *items):
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps({'items': list(items)}))), \
                contextlib.redirect_stdout(output), \
                patch.object(_gh, 'graphql', self.github.graphql), \
                patch.object(_gh, 'api', self.github.api):
            runpy.run_path(str(BIN / 'github-pr-linker.py'), run_name='__main__')
        return {i.pop('id'): i for i in json.loads(output.getvalue())['items']}

    def found(self, *items):
        return self.run_linker(*items).get('1')

    def answer(self, number, text, tone, value=True, repo='me/project', final=False):
        out = {'label': f'#{number}', 'status': {'text': text, 'tone': tone}}
        if final:
            out['status']['final'] = True
        if value:
            out['value'] = url(repo, number)
        return out

    def work(self):
        """A branch with one commit of its own: (start, commit)."""
        return self.repo.branch(), self.repo.commit('mine')

    def test_branch_with_commits_and_open_pr(self):
        base, mine = self.work()
        self.github.pr('me/project', 3, [mine])
        self.assertEqual(self.found(self.item(base)), self.answer(3, 'open', 'success'))

    def test_states(self):
        base, mine = self.work()
        for state, draft, text, tone, final in [('OPEN', True, 'draft', 'neutral', False),
                                                ('OPEN', False, 'open', 'success', False),
                                                ('MERGED', False, 'merged', 'info', True),
                                                ('CLOSED', False, 'closed', 'danger', False),
                                                ('CLOSED', True, 'closed', 'danger', False)]:
            self.github.prs = []
            self.github.pr('me/project', 3, [mine], state=state, draft=draft)
            self.assertEqual(self.found(self.item(base)), self.answer(3, text, tone, final=final))

    def test_new_branch_tracking_develop_finds_nothing_and_asks_nothing(self):
        self.repo.git('update-ref', 'refs/remotes/origin/develop', 'HEAD')
        self.repo.git('switch', '-q', '-c', 'topic', '--track', 'origin/develop')
        base = self.repo.git('rev-parse', 'HEAD')
        self.github.pr('me/project', 3, [base], ref='develop')
        self.assertEqual(self.run_linker(self.item(base)), {})
        self.assertEqual(self.github.queries, [])

    def test_old_merged_pr_of_the_same_branch_name(self):
        old = self.repo.commit('old work, already in main')
        base, _ = self.work()
        self.github.pr('me/project', 1, [old], state='MERGED')
        self.assertIsNone(self.found(self.item(base)))

    def test_own_pr_merged_with_a_merge_commit_or_squashed(self):
        base, mine = self.work()
        self.repo.git('switch', '-q', 'main')
        self.repo.git('merge', '-q', '--no-ff', '-m', 'merge', 'topic')
        self.repo.git('switch', '-q', 'topic')
        self.github.pr('me/project', 3, [mine], state='MERGED')
        self.assertEqual(self.found(self.item(base)), self.answer(3, 'merged', 'info', final=True))
        self.repo.git('switch', '-q', 'main')
        self.repo.git('reset', '-q', '--hard', base)
        self.repo.commit('squashed')
        self.assertEqual(self.found(self.item(base)), self.answer(3, 'merged', 'info', final=True))

    def test_local_branch_behind_the_pr_head(self):
        base, mine = self.work()
        self.github.pr('me/project', 3, [mine, 'f' * 40])
        self.assertEqual(self.found(self.item(base)), self.answer(3, 'open', 'success'))

    def test_merging_the_base_does_not_adopt_other_pull_requests(self):
        base, mine = self.work()
        self.repo.git('switch', '-q', 'main')
        other = self.repo.commit('someone else')
        self.repo.git('switch', '-q', 'topic')
        self.repo.git('merge', '-q', '--no-ff', '-m', 'update', 'main')
        self.github.pr('me/project', 3, [mine])
        self.github.pr('me/project', 9, [other])
        self.assertEqual(self.found(self.item(base)), self.answer(3, 'open', 'success'))

    def test_fork_pull_request_in_the_parent(self):
        base, mine = self.work()
        self.github.parents['me/project'] = 'up/project'
        self.github.pr('up/project', 5, [mine], head='me/project')
        self.assertEqual(self.found(self.item(base)), self.answer(5, 'open', 'success', repo='up/project'))

    def test_someone_elses_fork_with_the_same_branch(self):
        base, mine = self.work()
        self.github.pr('me/project', 3, [mine], head='them/project')
        self.assertIsNone(self.found(self.item(base)))

    def test_newer_pull_request_replaces_a_saved_one_that_ranks_lower(self):
        base, first = self.work()
        second = self.repo.commit('more')
        for saved_state in ('CLOSED', 'MERGED'):
            self.github.prs = []
            saved = self.github.pr('me/project', 3, [first], state=saved_state)
            self.github.pr('me/project', 4, [second])
            got = self.found(self.item(base, value=saved, may_replace=True))
            self.assertEqual(got, self.answer(4, 'open', 'success'))

    def test_saved_pull_request_is_kept_unless_outranked(self):
        base, mine = self.work()
        saved = self.github.pr('me/project', 3, [mine])
        self.github.pr('me/project', 4, [mine], state='CLOSED')
        got = self.found(self.item(base, value=saved, may_replace=True))
        self.assertEqual(got, self.answer(3, 'open', 'success', value=False))

    def test_without_may_replace_the_saved_one_is_described(self):
        base, mine = self.work()
        saved = self.github.pr('me/project', 3, [mine], state='CLOSED')
        self.github.pr('me/project', 4, [mine])
        self.assertEqual(self.found(self.item(base, value=saved)), self.answer(3, 'closed', 'danger', value=False))

    def test_description_needs_no_worktree(self):
        saved = self.github.pr('up/project', 7, [])
        got = self.found({'id': '1', 'value': saved, 'inputs': {}})
        self.assertEqual(got, self.answer(7, 'open', 'success', value=False))

    def test_saved_pull_request_is_described_when_discovery_fails(self):
        base, _ = self.work()
        saved = self.github.pr('up/project', 7, [])
        self.github.broken.add('me/project')
        got = self.found(self.item(base, value=saved, may_replace=True))
        self.assertEqual(got, self.answer(7, 'open', 'success', value=False))

    def test_several_items_share_one_request_and_fail_one_by_one(self):
        base, mine = self.work()
        self.github.pr('me/project', 3, [mine])
        gone = Repo(self.root / 'gone', origin='me/gone')
        start = gone.branch()
        gone.commit('x')
        self.github.broken.add('me/gone')
        got = self.run_linker(
            self.item(base, id='a'),
            self.item(start, repo=gone, id='b'),
            {'id': 'c', 'value': url('me/project', 404), 'inputs': {}},
            {'id': 'd', 'value': 'https://gitlab.com/o/r/-/merge_requests/1', 'inputs': {}})
        self.assertEqual(got['a'], self.answer(3, 'open', 'success'))
        for item in 'bcd':
            self.assertEqual(list(got[item]), ['error'], item)
            self.assertTrue(got[item]['error'])
        self.assertEqual(len(self.github.queries), 1)

    def test_rest_fallback(self):
        base, mine = self.work()
        self.github.rest_only = True
        self.github.parents['me/project'] = 'up/project'
        self.github.pr('up/project', 5, [mine], head='me/project')
        self.github.pr('up/project', 6, ['f' * 40], head='me/project')
        saved = self.github.pr('up/project', 2, [], state='MERGED')
        got = self.run_linker(self.item(base, id='a'), {'id': 'b', 'value': saved, 'inputs': {}},
                              {'id': 'c', 'value': url('up/project', 404), 'inputs': {}})
        self.assertEqual(got['a'], self.answer(5, 'open', 'success', repo='up/project'))
        self.assertEqual(got['b'], self.answer(2, 'merged', 'info', value=False, final=True))
        self.assertEqual(list(got['c']), ['error'])

    def test_push_remote_is_the_repository_searched(self):
        base, mine = self.work()
        self.repo.git('remote', 'add', 'mine', 'git@github.com:fork/project.git')
        self.repo.git('config', 'branch.topic.remote', 'origin')
        self.repo.git('config', 'branch.topic.merge', 'refs/heads/develop')
        self.github.pr('fork/project', 3, [mine])
        for key in ('branch.topic.pushRemote', 'remote.pushDefault'):
            self.repo.git('config', key, 'mine')
            self.assertEqual(self.found(self.item(base)), self.answer(3, 'open', 'success', repo='fork/project'), key)
            self.repo.git('config', '--unset', key)
        self.assertIsNone(self.found(self.item(base)))

    def test_remote_elsewhere_finds_nothing(self):
        base, _ = self.work()
        for remote in ('https://gitlab.com/me/project.git', 'https://notgithub.com/me/project.git'):
            self.repo.git('remote', 'set-url', 'origin', remote)
            self.assertEqual(self.run_linker(self.item(base)), {}, remote)
        self.assertEqual(self.github.queries, [])

    def test_start_point_without_a_recorded_base(self):
        _, mine = self.work()
        self.github.pr('me/project', 3, [mine], state='MERGED')
        self.repo.git('switch', '-q', 'main')
        self.repo.git('merge', '-q', '--no-ff', '-m', 'merge', 'topic')
        # The reflog still knows where the branch began.
        self.assertEqual(self.found(self.item())['label'], '#3')
        # Without it, only commits the base lacks count.
        self.repo.git('reflog', 'expire', '--expire=now', '--all')
        self.assertIsNone(self.found(self.item()))
        self.repo.git('switch', '-q', 'topic')
        self.repo.git('reflog', 'expire', '--expire=now', '--all')
        newer = self.repo.commit('after the merge')
        self.repo.git('reflog', 'expire', '--expire=now', '--all')
        self.github.pr('me/project', 4, [newer])
        self.assertEqual(self.found(self.item())['label'], '#4')

    def test_missing_worktree_is_an_item_error(self):
        item = self.item()
        item['inputs']['worktree_path'] = str(self.root / 'nowhere')
        self.assertEqual(list(self.found(item)), ['error'])


class GraphQLTest(unittest.TestCase):
    def graphql(self, stdout=None, missing=False):
        def run(*args, **kwargs):
            if missing:
                raise FileNotFoundError('gh')
            return subprocess.CompletedProcess(args, 1, stdout=stdout, stderr='')
        with patch.object(subprocess, 'run', run):
            return _gh.graphql('query {}')

    def test_partial_errors_keep_their_alias(self):
        body = json.dumps({'data': {'d0': None, 'd1': {}}, 'errors': [{'path': ['d0', 'pullRequest'], 'message': 'no access'}]})
        self.assertEqual(self.graphql(body), ({'d0': None, 'd1': {}}, {'d0': 'no access'}))

    def test_unusable_gh(self):
        self.assertIsNone(self.graphql(missing=True))
        self.assertIsNone(self.graphql(''))
        self.assertIsNone(self.graphql('{"message": "Bad credentials"}'))


if __name__ == '__main__':
    unittest.main()
