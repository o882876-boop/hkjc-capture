import copy
import csv
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from post_race_archive import archive, build_record

NOW = datetime.fromisoformat('2026-10-21T23:30:00+08:00')
SOON_AFTER_RACE = datetime.fromisoformat('2026-10-21T18:49:00+08:00')


def fixture(day='2026-10-21', number=1):
    mid = 'MTG_' + day.replace('-', '') + '_0001'
    race = {'no': number, 'status': 'RESULT', 'postTime': day + 'T18:40:00+08:00',
            'raceName_ch': '測試讓賽', 'runners': [
                {'no': '6', 'status': 'Ran', 'name_ch': '部族高手', 'name_en': 'TRIBAL CHIEF',
                 'horse': {'id': 'HK_2024_K123', 'code': 'K123'}, 'winOdds': '2.9', 'finalPosition': 1}]}
    meeting = {'id': mid, 'date': day, 'venueCode': 'HV', 'races': [race]}
    pools = []
    for kind, price, clock in [('PWIN0', '6.2', '07:29:57'), ('PWIN1', '4.7', '18:39:04'),
                               ('WIN', '2.9', '18:41:23'), ('PLA', '1.6', '18:41:23')]:
        pools.append({'id': mid + kind + str(number), 'oddsType': kind, 'status': 'PAYOUT',
                      'lastUpdateTime': day + 'T' + clock + '+08:00', 'leg': {'races': [number]},
                      'oddsNodes': [{'combString': '06', 'oddsValue': price}]})
    return meeting, race, {'raceMeetings': [{'pmPools': pools}]}


class PostRaceArchiveTests(unittest.TestCase):
    def test_real_snapshot_shape_and_signed_drop(self):
        m, r, p = fixture()
        record = build_record(m, r, p, NOW)
        row = record['horses'][0]
        self.assertEqual((row['early_win'], row['late_win'], row['final_win']), (6.2, 4.7, 2.9))
        self.assertEqual(row['early_to_final_pct'], 53.23)
        self.assertEqual(row['late_to_final_pct'], 38.3)
        self.assertEqual(row['horse_code'], 'K123')
        self.assertIn('PWIN0', record['raw_pools'])

    def test_identity_and_timestamp_mismatches_are_rejected(self):
        for mutate in (
            lambda p: p['raceMeetings'][0]['pmPools'][0].update(id='MTG_20261014_0001PWIN01'),
            lambda p: p['raceMeetings'][0]['pmPools'][0]['leg'].update(races=[2]),
            lambda p: p['raceMeetings'][0]['pmPools'][0].update(lastUpdateTime='2026-10-14T07:29:57+08:00'),
        ):
            m, r, p = fixture()
            mutate(p)
            with self.assertRaises(ValueError):
                build_record(m, r, p, NOW)

    def test_missing_early_snapshot_stays_null_with_quality_flag(self):
        m, r, p = fixture()
        p['raceMeetings'][0]['pmPools'] = p['raceMeetings'][0]['pmPools'][1:]
        row = build_record(m, r, p, NOW)['horses'][0]
        self.assertIsNone(row['early_win'])
        self.assertIsNone(row['early_to_final_pct'])
        self.assertIn('PWIN0:unavailable', row['data_warnings'])

    def test_closed_betting_without_payout_retries(self):
        m, r, p = fixture()
        p['raceMeetings'][0]['pmPools'][2]['status'] = 'STOP_SELL'
        with self.assertRaises(ValueError):
            build_record(m, r, p, NOW)

    def test_result_final_price_must_match_pool(self):
        m, r, p = fixture()
        r['runners'][0]['winOdds'] = '9.9'
        with self.assertRaises(ValueError):
            build_record(m, r, p, NOW)

    def test_reserves_are_skipped_and_withdrawals_retained_without_drop(self):
        m, r, p = fixture()
        r['runners'].append({'no': '', 'status': 'Reserved'})
        horse = r['runners'][0]
        horse.update(status='Scratched', finalPosition=None, winOdds='SCR')
        p['raceMeetings'][0]['pmPools'][2]['oddsNodes'][0]['oddsValue'] = 'SCR'
        # Keep one actual starter so this is not an entirely abandoned race.
        starter = copy.deepcopy(horse)
        starter.update(no='2', status='Ran', finalPosition=1, winOdds='2.9')
        starter['horse'] = {'id': 'HK_2024_K456', 'code': 'K456'}
        r['runners'].append(starter)
        p['raceMeetings'][0]['pmPools'][2]['oddsNodes'].append({'combString': '02', 'oddsValue': '2.9'})
        rows = build_record(m, r, p, NOW)['horses']
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]['withdrawn'])
        self.assertIsNone(rows[0]['early_to_final_pct'])

    def add_unplaced_runner(self, race, pools):
        # Mirrors R5/R10 on 2026-11-01: only the first placings were published at first.
        runner = copy.deepcopy(race['runners'][0])
        runner.update(no='2', finalPosition=0, winOdds='9.9')
        runner['horse'] = {'id': 'HK_2024_K456', 'code': 'K456'}
        race['runners'].append(runner)
        pools['raceMeetings'][0]['pmPools'][2]['oddsNodes'].append({'combString': '02', 'oddsValue': '9.9'})

    def test_incomplete_placings_are_retried_not_frozen(self):
        m, r, p = fixture()
        self.add_unplaced_runner(r, p)
        with self.assertRaises(ValueError):
            build_record(m, r, p, SOON_AFTER_RACE)
        with tempfile.TemporaryDirectory() as temp:
            fetch = lambda name, variables: {'raceMeetings': [m]} if name == 'race_meetings' else p
            early = archive(temp, requested_date='2026-10-21', now=SOON_AFTER_RACE, fetch=fetch)
            self.assertFalse(early['saved'])
            self.assertTrue(early['errors'])
            r['runners'][1]['finalPosition'] = 2  # full placings arrive on a later run
            later = archive(temp, requested_date='2026-10-21', now=SOON_AFTER_RACE, fetch=fetch)
            self.assertEqual(len(later['saved']), 1)
            saved = json.loads(Path(later['saved'][0]).read_text(encoding='utf-8'))
            self.assertEqual([h['final_position'] for h in saved['horses']], [1, 2])

    def test_unplaced_runner_is_accepted_after_grace_period(self):
        m, r, p = fixture()
        self.add_unplaced_runner(r, p)
        rows = build_record(m, r, p, NOW)['horses']
        self.assertEqual([h['final_position'] for h in rows], [1, 0])

    def test_withdrawn_runner_does_not_block_archiving(self):
        m, r, p = fixture()
        self.add_unplaced_runner(r, p)
        r['runners'][1].update(status='Scratched', winOdds='SCR')
        p['raceMeetings'][0]['pmPools'][2]['oddsNodes'][1]['oddsValue'] = 'SCR'
        rows = build_record(m, r, p, SOON_AFTER_RACE)['horses']
        self.assertTrue(rows[1]['withdrawn'])

    def test_save_once_then_skip_even_pool_fetch(self):
        m, r, p = fixture()
        with tempfile.TemporaryDirectory() as temp:
            fetch = lambda name, variables: {'raceMeetings': [m]} if name == 'race_meetings' else p
            result = archive(temp, now=NOW, fetch=fetch)
            self.assertEqual(len(result['saved']), 1)
            target = Path(result['saved'][0])
            original = target.read_bytes()
            def second_fetch(name, variables):
                self.assertEqual(name, 'race_meetings')
                return {'raceMeetings': [m]}
            repeat = archive(temp, now=NOW, fetch=second_fetch)
            self.assertEqual(repeat['existing'], 1)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(len(list(Path(temp).glob('*_*/race-*.json'))), 1)
            with (Path(temp) / 'horse-history.csv').open(encoding='utf-8-sig', newline='') as inp:
                self.assertEqual(len(list(csv.DictReader(inp))), 1)

    def test_stale_date_and_international_meeting_are_not_saved(self):
        m, _, _ = fixture()
        with tempfile.TemporaryDirectory() as temp:
            def fetch(name, variables):
                self.assertEqual(name, 'race_meetings')
                return {'raceMeetings': [m]}
            result = archive(temp, requested_date='2026-10-14', now=NOW, fetch=fetch)
            self.assertFalse(result['saved'])
            self.assertTrue(result['errors'])
            m['venueCode'] = 'S1'
            self.assertEqual(archive(temp, now=NOW, fetch=fetch)['eligible'], 0)

    def test_pending_races_are_not_fetched(self):
        m, r, _ = fixture()
        r['status'] = 'STARTED'
        with tempfile.TemporaryDirectory() as temp:
            def fetch(name, variables):
                self.assertEqual(name, 'race_meetings')
                return {'raceMeetings': [m]}
            self.assertEqual(archive(temp, now=NOW, fetch=fetch)['eligible'], 0)

    def test_same_horse_across_race_dates_has_distinct_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            for day in ('2026-10-14', '2026-10-21'):
                m, r, p = fixture(day)
                fetch = lambda name, variables: {'raceMeetings': [m]} if name == 'race_meetings' else p
                self.assertFalse(archive(temp, requested_date=day, now=NOW, fetch=fetch)['errors'])
            with (Path(temp) / 'horse-history.csv').open(encoding='utf-8-sig', newline='') as inp:
                rows = list(csv.DictReader(inp))
            self.assertEqual([r['date'] for r in rows], ['2026-10-14', '2026-10-21'])
            self.assertEqual(rows[0]['horse_id'], rows[1]['horse_id'])


if __name__ == '__main__':
    unittest.main()
