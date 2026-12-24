import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / 'plugins/github/bin'
sys.path.insert(0, str(BIN))
import _gh


def page(nodes, cursor=None):
    return {'nodes': nodes, 'pageInfo': {'hasNextPage': cursor is not None, 'endCursor': cursor}}


def comment(number, parent=None):
    return {'id': number, 'node_id': f'node{number}', 'path': 'file.py', 'line': 10,
            'created_at': f'2024-01-{number:02}', 'body': f'body {number}',
            'user': {'login': 'author'}, 'in_reply_to_id': parent}


class CommentsTest(unittest.TestCase):
    def test_graphql_paginates_threads_and_comments(self):
        first = {'id': 'thread1', 'isResolved': True,
                 'comments': page([{'id': 'node1'}], 'comments-next')}
        second = {'id': 'thread2', 'isResolved': False,
                  'comments': page([{'id': 'node3'}])}
        responses = [
            ({'repository': {'pullRequest': {'reviewThreads': page([first], 'threads-next')}}}, {}),
            ({'repository': {'pullRequest': {'reviewThreads': page([second])}}}, {}),
            ({'node': {'comments': page([{'id': 'node2'}])}}, {}),
        ]
        with patch.object(_gh, 'graphql', side_effect=responses) as query:
            result = _gh.review_threads('owner', 'repo', 12, [comment(1), comment(2, 1), comment(3)])
        self.assertEqual([(state, [c['id'] for c in comments]) for state, comments in result],
                         [('resolved', [1, 2]), ('unresolved', [3])])
        self.assertIn('after: "threads-next"', query.call_args_list[1].args[0])
        self.assertIn('after: "comments-next"', query.call_args_list[2].args[0])

    def test_incomplete_or_failed_graphql_falls_back(self):
        connection = page([{'id': 'thread', 'isResolved': False, 'comments': page([{'id': 'node1'}])}])
        response = ({'repository': {'pullRequest': {'reviewThreads': connection}}}, {})
        for answer in (None, ({}, {'repository': 'error'}), response):
            with self.subTest(answer=answer), patch.object(_gh, 'graphql', return_value=answer):
                self.assertIsNone(_gh.review_threads('owner', 'repo', 12, [comment(1), comment(2, 1)]))
        groups = _gh.rest_review_threads([comment(1), comment(2, 1), comment(3, 99), comment(4, 99)])
        self.assertEqual([(s, [c['id'] for c in cs]) for s, cs in groups],
                         [('unknown', [1, 2]), ('unknown', [3, 4])])

    def test_both_importers_render_ids_threads_and_review_filter(self):
        reviews = [{'id': 20, 'state': 'APPROVED', 'body': '', 'submitted_at': '2024', 'user': None},
                   {'id': 21, 'state': 'COMMENTED', 'body': '', 'submitted_at': '2024'}]
        inline = [comment(2, 1), comment(1), comment(3, 99)]
        general = [{'id': 30, 'body': 'general body', 'created_at': '2024', 'user': None}]
        with tempfile.TemporaryDirectory() as tmp:
            for prefix, key, folder in [('pr', 'scm.pull_request', 'pull-request'),
                                        ('forked-pr', 'scm.forked_pull_request', 'forked-pull-request')]:
                data = {'inputs': {key: 'https://github.com/owner/repo/pull/12'}, 'output_dir': tmp}
                with patch('sys.stdin', io.StringIO(json.dumps(data))), \
                     patch.object(_gh, 'paginate', side_effect=[reviews, inline, general]), \
                     patch.object(_gh, 'graphql', return_value=None), contextlib.redirect_stdout(io.StringIO()):
                    runpy.run_path(str(BIN / f'github-{prefix}-comments-importer.py'), run_name='__main__')
                text = (Path(tmp) / f'context/github/{folder}/comments.md').read_text()
                for number in (20, 1, 2, 3, 30):
                    self.assertIn(f'[ID: {number}]', text)
                self.assertNotIn('[ID: 21]', text)
                self.assertEqual(text.count('### file.py:10 — unknown'), 2)
                self.assertLess(text.index('[ID: 1]'), text.index('[ID: 2]'))
            self.assertEqual((Path(tmp) / 'context/github/pull-request/comments.md').read_text(),
                             (Path(tmp) / 'context/github/forked-pull-request/comments.md').read_text())

    def test_empty_sections(self):
        self.assertEqual(_gh.rest_review_threads([]), [])
        response = ({'repository': {'pullRequest': {'reviewThreads': page([])}}}, {})
        with patch.object(_gh, 'graphql', return_value=response):
            self.assertEqual(_gh.review_threads('owner', 'repo', 12, []), [])
        self.assertIn('_none_', _gh._pr_section('Inline comments', []))


if __name__ == '__main__':
    unittest.main()
