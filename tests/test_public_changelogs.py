"""Public notes stay version-bound and optional; no real game or model is used."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from addon_files import StewardError
from addon_files import write_json
from portable_steward.change_history import note_coverage, with_cached_notes
from public_changelogs import CACHE_SECONDS, ELLESMERE, LIMIT, READER_VERSION, cache_path, enrich, select, valid_capture
from public_summary import generate

quiet = lambda *a, **kw: None


class PublicChangelogsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.rows = [{'version': v, 'notes': 'Changes for ' + v} for v in ('9.9.3', '9.9.2', '9.9.1', '9.9', '9.8.9', '9.8.8', '9.8.7')]
        self.entry = {'name':'EllesmereUI','from_version':'v9.8.8','to_version':'v9.9.2',
                      'url':'https://github.com/EllesmereGaming/EllesmereUI/releases/tag/v9.9.2',
                      'notes':'Read patch notes: '+ELLESMERE+'.','status':'captured','truncated':False}

    def test_exact_interval_omits_old_and_newer_releases(self):
        selected = select(self.rows, 'v9.8.8', 'v9.9.2')
        self.assertEqual(selected['versions'], ['9.8.9', '9.9', '9.9.1', '9.9.2'])
        self.assertEqual(selected['coverage'], 'published_interval')
        self.assertNotIn('9.9.3', selected['notes'])
        self.assertNotIn('9.8.8', selected['notes'])

    def test_long_interval_capture_keeps_the_target_release_and_drops_the_oldest_first(self):
        rows = [{'version': '9.9.2', 'notes': 'TARGET: the selected release'},
                {'version': '9.9.1', 'notes': 'Newest skipped release'},
                {'version': '9.9', 'notes': 'old ' * (LIMIT // 4)}, {'version': '9.8.8', 'notes': 'installed'}]
        selected = select(rows, '9.8.8', '9.9.2')
        # 9.9 was dropped from the saved text, so the capture cannot claim the interval or list 9.9.
        self.assertEqual((selected['coverage'], selected['versions']), ('target_release_only', ['9.9.1', '9.9.2']))
        self.assertTrue(valid_capture(selected, '9.8.8', '9.9.2'))
        for versions in (['9.9.1'], ['9.9.1', '9.9.2', '9.9.3'], ['9.8.8', '9.9.2'], ['9.9.2', '9.9.2']):
            with self.subTest(versions):  # No target, a later release, outside the interval, or a duplicate.
                self.assertFalse(valid_capture(selected | {'versions': versions}, '9.8.8', '9.9.2'))
        self.assertTrue(valid_capture(selected, None, '9.9.2'))
        view = note_coverage({**self.entry, 'linked_notes': selected})
        self.assertEqual(view['coverage'], 'exact_release')
        self.assertTrue(selected['truncated'])
        self.assertLessEqual(len(selected['notes']), LIMIT)
        self.assertTrue(selected['notes'].endswith('Version 9.9.2\nTARGET: the selected release'))
        self.assertIn('Version 9.9.1\nNewest skipped release', selected['notes'])
        self.assertIn('Earlier release notes omitted', selected['notes'])
        self.assertNotIn('old old', selected['notes'])

    def test_missing_boundary_is_target_only_and_missing_target_is_not_invented(self):
        selected = select(self.rows, '9.7', '9.9.2')
        self.assertEqual(selected['versions'], ['9.9.2'])
        self.assertEqual(selected['coverage'], 'target_release_only')
        with self.assertRaises(StewardError): select(self.rows, '9.8.8', '10.0')

    def test_empty_published_notes_never_complete_an_interval_or_hide_a_duplicate(self):
        gap = [{'version': '4.0', 'notes': ''}, {'version': '3.0', 'notes': 'Changes for 3.0'},
               {'version': '2.0', 'notes': '  '}, {'version': '1.0', 'notes': 'Changes for 1.0'}]
        selected = select(gap, '1.0', '3.0')
        self.assertEqual((selected['coverage'], selected['versions']), ('target_release_only', ['3.0']))
        self.assertEqual(selected['notes'], 'Version 3.0\nChanges for 3.0')
        view = note_coverage({**self.entry, 'from_version': '1.0', 'to_version': '3.0', 'linked_notes': selected})
        self.assertEqual(view['coverage'], 'exact_release')
        self.assertIn('Intermediate versions are not covered', view['coverage_reason'])
        # Only cards inside (start, end] matter: an empty start or later card leaves the interval complete.
        complete = select(gap, '2.0', '3.0')
        self.assertEqual((complete['coverage'], complete['versions']), ('published_interval', ['3.0']))
        self.assertNotIn('4.0', select(gap + [{'version': '3.5', 'notes': 'Later'}], '2.0', '3.0')['notes'])
        empty_copies = (self.rows + [{'version': '9.9.2', 'notes': ''}], self.rows + [{'version': 'v9.9.0', 'notes': ''}],
                        [{'version': '3.0', 'notes': ''}, {'version': '3.0', 'notes': 'Changes for 3.0'}])
        for rows, start, end in zip(empty_copies, ('9.8.8', '9.8.8', '1.0'), ('9.9.2', '9.9.2', '3.0')):
            with self.assertRaisesRegex(StewardError, 'more than once'):
                select(rows, start, end)
        with self.assertRaisesRegex(StewardError, 'did not identify notes for this exact version'):
            select([{'version': '3.0', 'notes': ' '}, {'version': '1.0', 'notes': 'Changes for 1.0'}], '1.0', '3.0')

    def test_fetches_only_explicit_supported_link_and_reuses_capture(self):
        with patch('public_changelogs.read_ellesmere', return_value=select(self.rows,'9.8.8','9.9.2')) as fetch:
            first = enrich([self.entry], self.home, lambda *a, **kw: None)[0]
            again = enrich([self.entry], self.home, lambda *a, **kw: None)[0]
            fetch.assert_called_once()
            self.assertEqual(first, again)
            self.assertIn('Version 9.8.9', first['notes'])
            unlinked = dict(self.entry, notes='See https://127.0.0.1/private and https://evil.example/')
            self.assertEqual(enrich([unlinked],self.home,lambda *a, **kw: None),[unlinked])
            fetch.assert_called_once()

    def test_failure_keeps_original_notes_and_actionable_source(self):
        with patch('public_changelogs.read_ellesmere', side_effect=StewardError('Open the publisher page')):
            row = enrich([self.entry],self.home,lambda *a, **kw: None)[0]
        self.assertEqual(row['notes'],self.entry['notes'])
        self.assertEqual(row['linked_notes']['status'],'unavailable')

    def test_both_interfaces_model_runner_gets_linked_notes_without_private_fields(self):
        private = dict(self.entry, private_path='C:/PRIVATE', saved_variables='SECRET')
        with patch('public_changelogs.read_ellesmere', return_value=select(self.rows,'9.8.8','9.9.2')), patch('public_summary.structured', return_value=(200,{'summary':'Readable brief'})) as model:
            code, result = generate([private],self.home/'scratch',lambda *a, **kw: None)
        self.assertEqual(code,200)
        prompt = model.call_args.args[0]
        self.assertIn('Changes for 9.8.9',prompt)
        self.assertIn(ELLESMERE,prompt)
        self.assertNotIn('SECRET',prompt)
        self.assertNotIn('C:/PRIVATE',prompt)
        self.assertEqual(result['reader_version'],1)

    def test_reader_errors_do_not_expose_local_paths_to_a_brief(self):
        with patch('public_changelogs.read_ellesmere', side_effect=OSError('C:/PRIVATE/secret/file')):
            row = enrich([self.entry],self.home,lambda *a, **kw: None)[0]
        self.assertNotIn('PRIVATE',str(row))

    def capture(self, start='9.8.8', end='9.9.2', rows=None):
        return select(rows or self.rows, start, end) | {'fetched_at': '2026-11-26T00:00:00+00:00'}

    def assert_not_an_interval(self, row, coverage='external_link'):
        view = note_coverage(row)
        self.assertEqual(view['coverage'], coverage)
        self.assertNotIn('versions', view)
        self.assertEqual(view['release_url'], self.entry['url'])
        return view

    def test_duplicate_version_labels_never_combine_products(self):
        duplicate_target = self.rows + [{'version': 'v9.9.2', 'notes': 'Another product 9.9.2'}]
        duplicate_between = self.rows + [{'version': '9.9.0', 'notes': 'Another product 9.9'}]
        for rows in (duplicate_target, duplicate_between):
            with self.assertRaisesRegex(StewardError, 'Open the publisher page'):
                select(rows, '9.8.8', '9.9.2')
            with patch('public_changelogs.read_ellesmere', side_effect=lambda home, start, end: select(rows, start, end)):
                row = enrich([self.entry], self.home, quiet)[0]
            self.assertEqual(row['notes'], self.entry['notes'])
            self.assertEqual(row['linked_notes']['status'], 'unavailable')
            self.assertIn('Open the publisher page', row['linked_notes']['message'])
            self.assertNotIn('Another product', str(row))
            self.assertEqual(self.assert_not_an_interval(row)['url'], ELLESMERE)
            self.assertFalse(cache_path(self.home, '9.8.8', '9.9.2').exists())
        # A duplicate outside the selected interval is not part of this release's notes.
        later = self.rows + [{'version': '9.9.3', 'notes': 'Another product 9.9.3'}]
        self.assertEqual(select(later, '9.8.8', '9.9.2')['versions'], ['9.8.9', '9.9', '9.9.1', '9.9.2'])

    def test_deleted_or_unreadable_page_keeps_notes_and_publisher_link(self):
        gone = [{'version': '9.9.3', 'notes': 'Only a newer card remains'}]
        failures = (lambda home, start, end: select(gone, start, end), lambda home, start, end: select([], start, end),
                    OSError(r'C:\Users\PRIVATE\AppData\publisher-scratch'))
        for failure in failures:
            with patch('public_changelogs.read_ellesmere', side_effect=failure):
                row = enrich([self.entry], self.home, quiet)[0]
            self.assertEqual(row['notes'], self.entry['notes'])
            self.assertIn('Open the publisher page', row['linked_notes']['message'])
            self.assertNotIn('PRIVATE', json.dumps(row))
            view = self.assert_not_an_interval(row)
            self.assertEqual(view['url'], ELLESMERE)
            self.assertIn('Follow the publisher link', view['coverage_reason'])
        # A release with no notes of its own still keeps its public release link.
        bare = dict(self.entry, notes='', url=ELLESMERE)
        with patch('public_changelogs.read_ellesmere', side_effect=StewardError('Open the publisher page')):
            row = enrich([bare], self.home, quiet)[0]
        self.assertEqual((note_coverage(row)['coverage'], note_coverage(row)['url']), ('external_link', ELLESMERE))
        self.assertEqual(note_coverage({'notes': '', 'url': ''})['coverage'], 'uncaptured')

    def test_stale_or_foreign_caches_are_refetched_not_reused(self):
        path = cache_path(self.home, 'v9.8.8', 'v9.9.2')
        fresh = self.capture()
        foreign = {'another page': fresh | {'url': 'https://example.com/patch-notes'},
                   'another reader': fresh | {'reader_version': READER_VERSION + 1},
                   'another target': self.capture('9.8.8', '9.9.1'),
                   'an unbounded interval': fresh | {'versions': ['9.8.7', '9.8.8', '9.9.2']},
                   'an older cache shape': {k: fresh[k] for k in ('url', 'coverage', 'notes')}}
        for label, cached in foreign.items():
            with self.subTest(label):
                write_json(path, cached | {'notes': 'LEFTOVER ' + label})
                with patch('public_changelogs.read_ellesmere', return_value=fresh) as fetch:
                    row = enrich([self.entry], self.home, quiet)[0]
                fetch.assert_called_once()
                self.assertNotIn('LEFTOVER', row['notes'])
                self.assertEqual(note_coverage(row)['coverage'], 'published_interval')
        expired = time.time() - CACHE_SECONDS - 60
        os.utime(path, (expired, expired))
        with patch('public_changelogs.read_ellesmere', side_effect=StewardError('Open the publisher page')) as fetch:
            row = enrich([self.entry], self.home, quiet)[0]
        fetch.assert_called_once()
        self.assertEqual(row['linked_notes']['status'], 'unavailable')
        self.assert_not_an_interval(row)
        # The expired file is not fresh evidence for a new read, yet the capture the user reviewed is still
        # kept with a later selection and its history.
        write_json(path, fresh)
        os.utime(path, (expired, expired))
        with patch('public_changelogs.read_ellesmere', return_value=fresh) as fetch:
            enrich([self.entry], self.home, quiet)
        fetch.assert_called_once()
        os.utime(path, (expired, expired))
        kept = with_cached_notes(self.home, self.entry)
        self.assertEqual((kept['linked_notes'], note_coverage(kept)['coverage']), (fresh, 'published_interval'))
        # A different installed version is a different interval with its own capture.
        with patch('public_changelogs.read_ellesmere', return_value=self.capture('9.8.9', '9.9.2')) as fetch:
            row = enrich([dict(self.entry, from_version='v9.8.9')], self.home, quiet)[0]
        fetch.assert_called_once_with(self.home, 'v9.8.9', 'v9.9.2')
        self.assertEqual(row['linked_notes']['versions'], ['9.9', '9.9.1', '9.9.2'])
        # The reader itself returning another target's notes is not attached either.
        os.utime(path, (expired, expired))
        with patch('public_changelogs.read_ellesmere', return_value=self.capture('9.8.8', '9.9.3')):
            row = enrich([self.entry], self.home, quiet)[0]
        self.assertNotIn('Changes for 9.9.3', row['notes'])
        self.assert_not_an_interval(row)

    def test_latest_release_excerpt_is_never_a_skipped_version_changelog(self):
        target_only = self.capture('9.7', '9.9.2')
        with patch('public_changelogs.read_ellesmere', return_value=target_only):
            row = enrich([dict(self.entry, from_version='v9.7')], self.home, quiet)[0]
        view = note_coverage(row)
        self.assertEqual((view['coverage'], view['versions']), ('exact_release', ['9.9.2']))
        self.assertIn('Intermediate versions are not covered', view['coverage_reason'])
        self.assertIn('Read patch notes', view['notes'])  # The release's own text is kept, then the capture.
        # A claimed interval is checked against the versions it lists and the release it describes.
        claims = (dict(target_only, coverage='published_interval', versions=['9.9.2', '9.9.3']),
                  dict(target_only, coverage='published_interval'), dict(target_only, coverage='complete'))
        for linked in claims:
            self.assertNotEqual(note_coverage(dict(row, linked_notes=linked, from_version=None))['coverage'],
                                'published_interval')
        excerpt = note_coverage({**self.entry, 'notes': 'x' * 7000, 'truncated': True})
        self.assertEqual(excerpt['coverage'], 'exact_release')
        self.assertTrue(excerpt['truncated'])
        self.assertIn('excerpt', excerpt['coverage_reason'])

    def test_brief_cites_sources_states_coverage_and_returns_no_hold(self):
        entries = [self.entry, {'name': 'Other', 'from_version': '1.0', 'to_version': '1.1', 'status': 'captured',
                                'url': 'https://github.com/example/other/releases/tag/1.1', 'truncated': True,
                                'notes': 'Latest release only'}]
        with patch('public_changelogs.read_ellesmere', return_value=self.capture()), \
             patch('public_summary.structured', return_value=(200, {'summary': 'EllesmereUI and Other changed.'})) as model:
            code, result = generate(entries, self.home / 'scratch', quiet)
        self.assertEqual(code, 200)
        prompt = model.call_args.args[0]
        public = json.loads(prompt[prompt.index('\n[') + 1:])
        self.assertEqual([(e['coverage'], e['source_url']) for e in public],
                         [('published_interval', ELLESMERE), ('exact_release', entries[1]['url'])])
        for rule in ('Cite each addon', 'Never call exact_release', 'not every skipped intermediate version',
                     'could not be retrieved', 'Do not invent changes', 'claim a confirmed effect', 'or prescribe holds'):
            self.assertIn(rule, prompt)
        # The brief is text only: it carries no hold field or hold action, and generate() writes no hold.
        self.assertEqual(set(result), {'summary', 'entries', 'sources', 'reader_version'})
        keys = lambda v: ([k for k in v] + [x for i in v.values() for x in keys(i)] if isinstance(v, dict)
                          else [x for i in v for x in keys(i)] if isinstance(v, list) else [])
        self.assertEqual([k for k in keys(result) if 'hold' in k.lower() or 'action' in k.lower()], [])
        self.assertEqual([(s['coverage'], s['url'], s.get('versions')) for s in result['sources']],
                         [('published_interval', ELLESMERE, ['9.8.9', '9.9', '9.9.1', '9.9.2']),
                          ('exact_release', entries[1]['url'], None)])
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ['publisher-notes'])

    def test_brief_sources_describe_only_the_excerpt_the_model_was_given(self):
        rows = [{'version': '9.9.2', 'notes': 'TARGET: the selected release'},
                {'version': '9.9.1', 'notes': 'Newest skipped release'}, {'version': '9.9', 'notes': 'Middle release'},
                {'version': '9.8.9', 'notes': 'old ' * 1225}, {'version': '9.8.8', 'notes': 'installed'}]
        others = [{'name': f'Other {i}', 'from_version': '1.0', 'to_version': '1.1', 'status': 'captured', 'truncated': False,
                   'url': f'https://github.com/example/other{i}/releases/tag/1.1', 'notes': 'Fixed the bag bar.'}
                  for i in range(19)]
        with patch('public_changelogs.read_ellesmere', return_value=self.capture(rows=rows)), \
             patch('public_summary.structured', return_value=(200, {'summary': 'Brief'})) as model:
            code, result = generate([self.entry, *others], self.home / 'scratch', quiet)
        self.assertEqual(code, 200)
        budget = 100000 // 20
        row = result['entries'][0]
        self.assertGreater(len(row['notes']), budget)
        # History's longer excerpt still holds every release, so the saved row may claim the interval.
        history = note_coverage(row)
        self.assertEqual((history['coverage'], history['versions']), ('published_interval', ['9.8.9', '9.9', '9.9.1', '9.9.2']))
        prompt = model.call_args.args[0]
        shown = json.loads(prompt[prompt.index('\n[') + 1:])[0]
        self.assertLessEqual(len(shown['notes']), budget)
        self.assertNotIn('old old', shown['notes'])
        self.assertIn('Version 9.9.2\nTARGET: the selected release', shown['notes'])
        # The brief's model saw no 9.8.9 notes, so neither its source nor its prompt claims them.
        source = result['sources'][0]
        self.assertEqual((source['coverage'], source['versions']), ('exact_release', ['9.9', '9.9.1', '9.9.2']))
        self.assertEqual((shown['coverage'], shown['truncated']), ('exact_release', True))
        self.assertEqual(shown['linked_source']['versions'], ['9.9', '9.9.1', '9.9.2'])
        self.assertNotEqual(shown['linked_source']['coverage'], 'published_interval')
        self.assertEqual(shown['source_url'], ELLESMERE)


if __name__ == '__main__': unittest.main()
