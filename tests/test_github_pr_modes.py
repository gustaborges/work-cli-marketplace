import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / 'plugins/github/bin'
sys.path.insert(0, str(BIN))
import _gh

URL = 'https://github.com/example/project/pull/12'
PR = {'html_url': URL, 'title': 'A change', 'state': 'open', 'body': 'Details',
      'head': {'ref': 'topic', 'repo': {'clone_url': 'https://example.test/repo', 'name': 'project'}, 'label': 'example:topic'},
      'base': {'label': 'example:main'}, 'labels': [], 'user': {'login': 'author'}}


class PullRequestModesTest(unittest.TestCase):
    def run_script(self, name, data):
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps(data))), contextlib.redirect_stdout(output):
            runpy.run_path(str(BIN / (name + '.py')), run_name='__main__')
        return output.getvalue()

    def test_starter_publishes_distinct_mode_links(self):
        with patch.object(_gh, 'api', return_value=PR):
            result = json.loads(self.run_script('github-pr-starter', {'arg': URL}))
        self.assertNotIn('links', result)
        self.assertEqual(result['meta'], {'scm.pull_request.number': 12})
        self.assertEqual(result['modes']['contribution']['links'], {'scm.pull_request': URL})
        self.assertEqual(result['modes']['fork']['links'], {'scm.forked_pull_request': URL})

    def test_manifest_gates_and_manual_linker(self):
        manifest = json.loads((BIN.parent / 'plugin.json').read_text())
        components = {c['name']: c for c in manifest['components']}
        self.assertEqual(manifest['version'], '2.0.0')
        linker = components['github-pr-linker']
        self.assertEqual(linker['key'], 'scm.pull_request')
        # A plain start never asks for a pull request; only refresh does.
        self.assertEqual(linker['discover']['on'], [{'event': 'refresh:requested'}])
        self.assertRegex(URL, linker['describe']['pattern'])
        issue = components['github-issue-linker']
        self.assertEqual(issue['discover']['on'], [{'event': 'start:finalized'}])
        self.assertIn('link:scm.pull_request:optional', issue['discover']['inputs'])
        for mode, key in [('pr', 'scm.pull_request'), ('forked-pr', 'scm.forked_pull_request')]:
            for kind in ('description', 'comments', 'diff'):
                c = components[f'github-{mode}-{kind}-importer']
                self.assertEqual(c['inputs'], ['link:' + key])
                self.assertEqual(c['on'], [{'event': 'start:finalized'}])

    def test_issue_linker_answers_item_by_item(self):
        def gh_in(cwd, args):
            if cwd == 'broken':
                return None
            issue = 'https://github.com/example/project/issues/7'
            refs = [{'url': issue}] if args[:3] == ['pr', 'view', URL] else []
            return subprocess.CompletedProcess(args, 0, json.dumps({'closingIssuesReferences': refs}), '')
        items = [{'id': 'a', 'inputs': {'worktree_path': 'w', 'scm.pull_request': URL}},
                 {'id': 'b', 'inputs': {'worktree_path': 'w', 'branch': 'topic'}},
                 {'id': 'c', 'inputs': {'worktree_path': 'broken'}}]
        with patch.object(_gh, 'gh_in', side_effect=gh_in):
            result = json.loads(self.run_script('github-issue-linker', {'items': items}))
        self.assertEqual(result, {'items': [
            {'id': 'a', 'value': 'https://github.com/example/project/issues/7'},
            {'id': 'c', 'error': 'gh not found on PATH'}]})

    def test_importers_write_separate_equivalent_context(self):
        def api(endpoint, accept='application/vnd.github+json'):
            return 'diff content\n' if accept.endswith('diff') else PR
        with tempfile.TemporaryDirectory() as tmp, patch.object(_gh, 'api', side_effect=api), patch.object(_gh, 'paginate', return_value=[]):
            for prefix, key, folder in [('pr', 'scm.pull_request', 'pull-request'), ('forked-pr', 'scm.forked_pull_request', 'forked-pull-request')]:
                for kind in ('description', 'comments', 'diff'):
                    self.run_script(f'github-{prefix}-{kind}-importer', {'inputs': {key: URL}, 'output_dir': tmp})
            base = Path(tmp) / 'context/github'
            for filename in ('description.md', 'comments.md', 'changes.diff'):
                self.assertEqual((base / 'pull-request' / filename).read_text(), (base / 'forked-pull-request' / filename).read_text())
            self.assertIn('# A change (#12)', (base / 'forked-pull-request/description.md').read_text())
            self.assertEqual((base / 'forked-pull-request/changes.diff').read_text(), 'diff content\n')


if __name__ == '__main__':
    unittest.main()
