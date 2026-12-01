import copy
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import capture
import snapshot_store as store
from test_post_race_archive import fixture


def git(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class PrivateRepoRoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.remote = root/'remote.git'
        seed = root/'seed'
        git('init', '-q', '--bare', str(self.remote), cwd=root)
        git('config', 'uploadpack.allowFilter', 'true', cwd=self.remote)
        git('config', 'uploadpack.allowAnySHA1InWant', 'true', cwd=self.remote)
        git('clone', '-q', str(self.remote), str(seed), cwd=root)
        git('checkout', '-q', '-b', 'odds-data', cwd=seed)
        for d in ('history', 'post-race', 'predictions'):
            (seed/d).mkdir()
            (seed/d/'.keep').write_text('x')
        git('add', '-A', cwd=seed)
        git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'seed', cwd=seed)
        git('push', '-q', 'origin', 'odds-data', cwd=seed)
        self.env = mock.patch.dict(os.environ, {'PRIVATE_DATA_URL': 'file://' + str(self.remote)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_archive_settled_pushes_post_race_only(self):
        meeting, race, payload = fixture('2026-10-21', 1)
        day = '2026-10-21'
        def fake_graphql(name, variables):
            return {'raceMeetings': [meeting]} if name == 'race_meetings' else payload
        now = capture.datetime.fromisoformat('2026-10-21T23:30:00+08:00')
        with mock.patch('post_race_archive.graphql', fake_graphql), mock.patch.object(capture, 'datetime') as dt:
            dt.now.return_value = now
            dt.fromisoformat = capture.datetime.fromisoformat
            import post_race_archive
            real_archive = post_race_archive.archive
            with mock.patch('post_race_archive.archive', lambda d, **k: real_archive(d, now=now, fetch=fake_graphql, **k)):
                capture.archive_settled('tok', False)
        verify = Path(self.tmp.name)/'verify'
        git('clone', '-q', '--branch', 'odds-data', str(self.remote), str(verify), cwd=self.tmp.name)
        saved = list((verify/'post-race'/f'{day}_HV').glob('race-*.json'))
        self.assertEqual(len(saved), 1)
        self.assertTrue((verify/'post-race'/'horse-history.csv').exists())

    def test_snapshot_push_roundtrip(self):
        repo = Path(self.tmp.name)/'work'
        store.clone_data_branch('tok', repo)
        snap = store.build_snapshot('2026-10-21', 'HV', {}, {}, {}, [], '', '')
        path = store.write_snapshot(repo/'history', snap)
        self.assertTrue(store.push_snapshot(repo, path, 'tok'))
        verify = Path(self.tmp.name)/'verify2'
        git('clone', '-q', '--branch', 'odds-data', str(self.remote), str(verify), cwd=self.tmp.name)
        self.assertTrue((verify/'history'/'2026-10-21_HV'/path.name).exists())

    def test_dispatch_failure_retries_without_recapturing(self):
        day = '2026-10-21'
        now = capture.datetime.fromisoformat('2026-10-20T14:03:00+08:00')
        first_post = '2026-10-21T19:15:00+08:00'
        plan = dict(run=True, reason='open', race_date=day, venue='HV', first_post=first_post)
        with (
            mock.patch.dict(os.environ, {'ODDS_DATA_TOKEN': 'tok'}),
            mock.patch('sys.argv', ['capture']),
            mock.patch.object(capture, 'datetime', wraps=capture.datetime) as dt,
            mock.patch.object(capture, 'discover', return_value=plan),
            mock.patch.object(capture, 'set_deadline'),
            mock.patch('fetch_odds.get_driver', return_value=mock.Mock()),
            mock.patch.object(capture, 'collect', return_value=({}, {}, {}, [], '')),
            mock.patch.object(store, 'now_hk', return_value=now.isoformat()),
            mock.patch.object(store, 'dispatch_rebuild', side_effect=[TimeoutError(), 204]) as dispatch,
        ):
            dt.now.return_value = now
            with self.assertRaises(TimeoutError):
                capture.main()
            self.assertEqual(capture.main(), 0)
            self.assertEqual(capture.main(), 0)
            self.assertEqual(capture.collect.call_count, 1)
            self.assertEqual(dispatch.call_count, 2)

        verify = Path(self.tmp.name) / 'verify-dispatch'
        git('clone', '-q', '--branch', 'odds-data', str(self.remote), str(verify), cwd=self.tmp.name)
        history = verify / 'history' / f'{day}_HV'
        self.assertEqual(len(list(history.glob('*.json'))), 1)
        self.assertEqual(len(list(history.glob('*.rebuild-dispatched'))), 1)

    def test_missing_repo_secret_fails_loudly(self):
        with mock.patch.dict(os.environ, {'PRIVATE_DATA_URL': '', 'PRIVATE_DATA_REPO': ''}):
            with self.assertRaises(SystemExit):
                store.private_url()


if __name__ == '__main__':
    unittest.main()
