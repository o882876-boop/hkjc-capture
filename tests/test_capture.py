import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from hourly_guard import already_captured
from odds_basic import HK, OddsMap, assess_pools
from schedule_window import is_capture_slot
import snapshot_store as store


def win_fixture():
    return {1: {'race_name': 'R1', 'captured_at': '2026-11-28T14:00:01+08:00', 'horses': {
        '1': {'name': 'A', 'win': 2.5, 'plc': 1.3, 'win_raw': '2.5', 'plc_raw': '1.3', 'win_status': 'exact', 'plc_status': 'exact'},
        '2': {'name': 'B', 'win': 4.0, 'plc': 1.6, 'win_raw': '4.0', 'plc_raw': '1.6', 'win_status': 'exact', 'plc_status': 'exact'}}}}


class SnapshotTests(unittest.TestCase):
    def test_schema_matches_private_reader_contract(self):
        q = OddsMap(); q.add(('1', '2'), '3.2')
        snap = store.build_snapshot('2026-11-29', 'ST', win_fixture(), {1: q}, {}, [[1, '1', 'A', 1.0, 2.0, '', 't', 'u', '已擷取']], 'ok', '2026-11-29T12:30:00+08:00')
        self.assertEqual(snap['schema'], 2)
        self.assertEqual(sorted(snap), ['captured_at', 'date', 'dbl', 'first_post', 'index_status', 'indices', 'qin', 'schema', 'venue', 'win'])
        self.assertEqual(snap['qin']['1']['raw'], {'1-2': '3.2'})
        json.dumps(snap, ensure_ascii=False)

    def test_write_and_hourly_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = store.build_snapshot('2026-11-29', 'ST', win_fixture(), {}, {}, [], '', '')
            path = store.write_snapshot(tmp, snap)
            self.assertEqual(path.parent.name, '2026-11-29_ST')
            now = datetime.now(HK)
            self.assertTrue(already_captured(tmp, '2026-11-29', 'ST', now))
            self.assertFalse(already_captured(tmp, '2026-11-29', 'HV', now))

    def test_no_prices_in_log_helpers(self):
        # push/clone helpers must only ever return codes, never command output
        src = Path(store.__file__).read_text()
        self.assertNotIn('result.stdout', src)
        self.assertNotIn('result.stderr', src)


class GateTests(unittest.TestCase):
    def test_slot_rule(self):
        post = datetime.fromisoformat('2026-11-29T12:30:00+08:00')
        hours = lambda day: [h for h in range(24) if is_capture_slot(post, datetime.fromisoformat(f'{day}T{h:02d}:05:00+08:00'))]
        self.assertEqual(hours('2026-11-28'), list(range(13, 24)))
        self.assertEqual(hours('2026-11-29'), [2, 5, 8, 11])


if __name__ == '__main__':
    unittest.main()
