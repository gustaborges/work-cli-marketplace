import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / 'plugins/github/bin'
sys.path.insert(0, str(BIN))

REPO = {'path': '/r', 'name': 'app', 'git_fetch_urls': ['git@github.com:acme/app.git']}
PAGE = {'data': {'search': {'pageInfo': {'hasNextPage': True, 'endCursor': 'c2'}, 'nodes': [
    {'number': 7, 'title': 'Fix', 'url': 'https://github.com/acme/app/issues/7', 'labels': {'nodes': [{'name': 'bug'}]}}, {}]}}}


class BacklogProviderTest(unittest.TestCase):
    def call(self, request, run):
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps(request))), patch('subprocess.run', run), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            runpy.run_path(str(BIN / 'github-backlog-provider.py'), run_name='__main__')
        return json.loads(output.getvalue())

    def gh(self, stdout='', code=0, stderr=''):
        self.sent = []

        def run(args, **kwargs):
            self.sent.append(kwargs.get('input'))
            return subprocess.CompletedProcess(args, code, stdout, stderr)
        return run

    def test_discover_statuses(self):
        request = {'operation': 'discover', 'repository': REPO, 'repository_config': {}}
        views = self.call(request, self.gh())
        self.assertEqual([v['id'] for v in views['views']], ['open', 'assigned', 'unassigned'])
        self.assertEqual(self.call(request, self.gh(code=1))['status'], 'authentication-required')
        other = {**request, 'repository': {**REPO, 'git_fetch_urls': ['https://gitlab.com/a/b']}}
        self.assertEqual(self.call(other, self.gh())['status'], 'inapplicable')

        def missing(*args, **kwargs):
            raise FileNotFoundError
        self.assertEqual(self.call(request, missing)['status'], 'dependency-unavailable')

    def test_several_remotes_need_a_mapping(self):
        urls = ['https://github.com/acme/a', 'https://github.com/acme/b', 'https://github.com.evil.example/c/d']
        request = {'operation': 'discover', 'repository': {**REPO, 'git_fetch_urls': urls}, 'repository_config': {}}
        self.assertEqual(self.call(request, self.gh())['status'], 'configuration-invalid')
        mapped = {**request, 'repository_config': {'repository': 'acme/b'}}
        self.assertEqual(self.call(mapped, self.gh())['status'], 'applicable')

    def test_list_scopes_search_and_continues(self):
        request = {'operation': 'list', 'repository': REPO, 'view': 'assigned', 'view_config': {'assignee': 'me'},
                   'limit': 2, 'cursor': 'c1', 'search': 'repo:other/x'}
        result = self.call(request, self.gh(json.dumps(PAGE)))
        self.assertEqual(result['items'], [{'id': '7', 'title': 'Fix', 'metadata': 'bug',
                                            'url': 'https://github.com/acme/app/issues/7'}])
        self.assertEqual(result['next_cursor'], 'c2')
        variables = json.loads(self.sent[0])['variables']
        self.assertTrue(variables['q'].startswith('repo:acme/app is:issue'))
        self.assertTrue(variables['q'].endswith('"repo:other/x"'))


if __name__ == '__main__':
    unittest.main()
