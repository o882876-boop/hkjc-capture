"""Archive each settled local race once, using HKJC's public PWIN snapshots.

No Chrome, login or guessed opening odds. Records are separate from pre-race
history so settled prices cannot enter the existing selection scores.
"""
import argparse
import csv
import gzip
import io
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from odds_basic import HK, parse_odds

ENDPOINT = 'https://info.cld.hkjc.com/graphql/base-get/'
QUERY_DIR = Path(__file__).resolve().parent / 'queries'
KINDS = ('PWIN0', 'PWIN1', 'WIN', 'PLA')
# HKJC can publish only the first placings right after a race; wait before freezing the file.
PLACING_GRACE = timedelta(minutes=30)


def compact_query(query):
    # Equivalent transport whitespace to the public site's GraphQL requests.
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|[_A-Za-z][_0-9A-Za-z]*|\.\.\.|[^\s,]', query)
    return ''.join((' ' if i and re.match(r'[\w]$', tokens[i-1][-1])
                    and re.match(r'\w', token[0]) else '') + token
                   for i, token in enumerate(tokens))


def graphql(query_name, variables):
    query = compact_query((QUERY_DIR / (query_name + '.graphql')).read_text(encoding='utf-8'))
    url = ENDPOINT + '?' + urlencode({'query': query, 'variables': json.dumps(variables, separators=(',', ':'))})
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0',
                                   'Content-Type': 'application/json',
                                   'Origin': 'https://bet.hkjc.com',
                                   'Referer': 'https://bet.hkjc.com/'})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                raw = response.read()
            if raw[:2] == b'\x1f\x8b':
                raw = gzip.decompress(raw)
            payload = json.loads(raw)
            if payload.get('errors') or not isinstance(payload.get('data'), dict):
                raise ValueError('HKJC query failed: ' + str(payload.get('errors'))[:300])
            return payload['data']
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(attempt + 1)


def timestamp(value, day):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.astimezone(HK).date().isoformat() != day:
        raise ValueError('賠率時間與賽日不符: ' + str(value))
    return stamp


def pool_maps(meeting, race_no, payload, captured):
    meetings = payload.get('raceMeetings') or []
    if len(meetings) != 1:
        raise ValueError('未能唯一確認賠率場次')
    pools = meetings[0].get('pmPools') or []
    maps, selected, stamps = {}, {}, {}
    for pool in pools:
        kind = pool.get('oddsType')
        if kind not in KINDS:
            continue
        if kind in selected:
            raise ValueError('重複彩池: ' + kind)
        expected = meeting['id'] + kind + str(race_no)
        if pool.get('id') != expected or (pool.get('leg') or {}).get('races') != [race_no]:
            raise ValueError('馬會回傳其他賽日或場次: ' + str(pool.get('id')))
        # Even unused pools must belong to the requested race; never trust URL alone.
        nodes = pool.get('oddsNodes') or []
        if not nodes:
            continue
        stamp = pool.get('oddsLastUpdateTime') or pool.get('lastUpdateTime')
        parsed = timestamp(stamp, meeting['date'])
        if parsed > captured + timedelta(minutes=2):
            raise ValueError('賠率時間在擷取時間之後')
        mapping = {}
        for node in nodes:
            number = str(node.get('combString', ''))
            if not number.isdigit() or str(int(number)) in mapping:
                raise ValueError('賠率馬號不符或重複')
            mapping[str(int(number))] = str(node.get('oddsValue') or '')
        maps[kind], selected[kind], stamps[kind] = mapping, pool, stamp
    if 'WIN' not in selected or selected['WIN'].get('status') != 'PAYOUT':
        raise ValueError('獨贏彩池尚未正式派彩，待下次重試')
    for kind in ('PWIN0', 'PWIN1'):
        if kind in stamps and datetime.fromisoformat(stamps[kind]) > datetime.fromisoformat(stamps['WIN']):
            raise ValueError('快照時間晚於最終獨贏，停止保存')
    return maps, selected, stamps


def drop_pct(old, new):
    return round((old - new) / old * 100, 2) if old and new else None


def build_record(meeting, race, payload, captured):
    day, venue, number = meeting['date'], meeting['venueCode'], int(race['no'])
    if venue not in ('ST', 'HV') or not meeting['id'].startswith('MTG_' + day.replace('-', '') + '_'):
        raise ValueError('馬會會議識別與賽日或場地不符')
    if race.get('status') != 'RESULT':
        raise ValueError('場次尚未有正式賽果')
    post_time = timestamp(race['postTime'], day)
    maps, pools, stamps = pool_maps(meeting, number, payload, captured)
    rows, seen = [], set()
    for runner in race.get('runners') or []:
        # Reserves can have no ordinary race number at all.
        if str(runner.get('status', '')).upper() in ('RESERVED', 'STANDBY'):
            continue
        no = str(runner['no'])
        if not no.isdigit() or no in seen:
            raise ValueError('出賽名單馬號不符或重複')
        seen.add(no)
        horse = runner.get('horse') or {}
        if not horse.get('id') or not horse.get('code'):
            raise ValueError('缺少馬匹識別，待下次重試')
        raw = {kind: maps.get(kind, {}).get(no, '') for kind in KINDS}
        prices = {kind: parse_odds(value)[0] for kind, value in raw.items()}
        status = {kind: parse_odds(value)[1] for kind, value in raw.items()}
        withdrawn = 'SCR' in str(runner.get('status', '')).upper() or status['WIN'] == 'withdrawn'
        if not withdrawn and status['WIN'] not in ('exact', 'capped'):
            raise ValueError('出賽馬缺少最終獨贏報價: ' + no)
        official, _ = parse_odds(runner.get('winOdds'))
        if not withdrawn and official is not None and prices['WIN'] is not None:
            if not math.isclose(official, prices['WIN'], abs_tol=0.001):
                raise ValueError('賽果與最終賠率不一致: ' + no)
        warnings = [kind + ':' + state for kind, state in status.items() if state != 'exact']
        rows.append({'horse_no': no, 'horse_id': horse['id'], 'horse_code': horse['code'],
                     'name_ch': runner.get('name_ch', ''), 'name_en': runner.get('name_en', ''),
                     'runner_status': runner.get('status'), 'withdrawn': withdrawn,
                     'final_position': runner.get('finalPosition'),
                     'early_win_raw': raw['PWIN0'], 'early_win': prices['PWIN0'],
                     'early_at': stamps.get('PWIN0'),
                     'late_win_raw': raw['PWIN1'], 'late_win': prices['PWIN1'],
                     'late_at': stamps.get('PWIN1'),
                     'final_win_raw': raw['WIN'], 'final_win': prices['WIN'], 'final_at': stamps['WIN'],
                     'final_place_raw': raw['PLA'], 'final_place': prices['PLA'],
                     'early_to_final_pct': None if withdrawn else drop_pct(prices['PWIN0'], prices['WIN']),
                     'late_to_final_pct': None if withdrawn else drop_pct(prices['PWIN1'], prices['WIN']),
                     'data_warnings': warnings})
    if not rows or all(row['withdrawn'] for row in rows):
        raise ValueError('沒有可保存的正式出賽馬')
    # A race is stored once, so incomplete placings must be retried, not frozen.
    unplaced = [row['horse_no'] for row in rows if not row['withdrawn'] and not row['final_position']]
    if unplaced and captured < post_time + PLACING_GRACE:
        raise ValueError('名次尚未齊全(馬號 ' + ','.join(unplaced) + ')，開跑後30分鐘內待下次重試')
    return {'schema_version': 1, 'date': day, 'venue': venue, 'race_no': number,
            'meeting_id': meeting['id'], 'race_status': race['status'],
            'race_name': race.get('raceName_ch', ''), 'published_post_time': race['postTime'],
            'captured_at': captured.isoformat(timespec='seconds'),
            'source': f'https://bet.hkjc.com/ch/racing/pwin/{day}/{venue}/{number}',
            'snapshot_note': 'PWIN0/PWIN1為馬會快照；非最初開盤或固定倒數分鐘，請按原始時間比較。',
            'horses': rows, 'raw_pools': pools}


def export_history(directory):
    """A UTF-8 Excel-readable index; horse_id joins repeat starts without names."""
    rows = []
    for path in sorted(directory.glob('*_*/race-*.json')):
        record = json.loads(path.read_text(encoding='utf-8'))
        for horse in record['horses']:
            row = {key: record[key] for key in ('date', 'venue', 'race_no', 'captured_at')}
            row.update(horse)
            row['data_warnings'] = ';'.join(row['data_warnings'])
            rows.append(row)
    if not rows:
        return
    rows.sort(key=lambda r: (r['horse_id'], r['date'], r['venue'], r['race_no']))
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    target = directory / 'horse-history.csv'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(buffer.getvalue(), encoding='utf-8-sig')
    temporary.replace(target)


def archive(directory, *, requested_date=None, venue='AUTO', now=None, fetch=graphql):
    directory = Path(directory)
    now = now or datetime.now(HK)
    if now.tzinfo is None:
        raise ValueError('擷取時間須包含時區')
    now = now.astimezone(HK)
    allowed = {now.date().isoformat()}
    # Let the existing 00:00/01:00 hourly run catch a delayed last-race result.
    if now.hour < 3:
        allowed.add((now.date() - timedelta(days=1)).isoformat())
    if requested_date:
        datetime.strptime(requested_date, '%Y-%m-%d')
        allowed = {requested_date}
    data = fetch('race_meetings', {'date': requested_date, 'venueCode': None if venue == 'AUTO' else venue})
    saved, existing, errors, eligible = [], 0, [], 0
    for meeting in data.get('raceMeetings') or []:
        if meeting.get('venueCode') not in ('ST', 'HV'):
            continue
        if venue != 'AUTO' and meeting['venueCode'] != venue:
            continue
        if meeting.get('date') not in allowed:
            if requested_date:
                errors.append('要求 ' + requested_date + '，馬會回傳 ' + str(meeting.get('date')))
            continue
        for race in meeting.get('races') or []:
            if race.get('status') != 'RESULT':
                continue
            eligible += 1
            target = directory / (meeting['date'] + '_' + meeting['venueCode']) / f"race-{int(race['no']):02}.json"
            if target.exists():
                prior = json.loads(target.read_text(encoding='utf-8'))
                expected = (meeting['date'], meeting['venueCode'], int(race['no']))
                if (prior['date'], prior['venue'], prior['race_no']) != expected:
                    raise ValueError('已保存檔案識別不符: ' + str(target))
                existing += 1
                continue
            try:
                payload = fetch('race_pools', {'date': meeting['date'], 'venueCode': meeting['venueCode'],
                                             'raceNo': int(race['no']), 'oddsTypes': list(KINDS)})
                record = build_record(meeting, race, payload, now)
                target.parent.mkdir(parents=True, exist_ok=True)
                # Exclusive creation plus workflow concurrency: never overwrite a race.
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                try:
                    os.link(temporary, target)  # Atomic creation; fails if target already exists.
                finally:
                    temporary.unlink(missing_ok=True)
                saved.append(str(target))
            except (ValueError, OSError, KeyError, TypeError) as exc:
                errors.append(f"{meeting['date']} {meeting['venueCode']} R{race['no']}: {exc}")
    if saved or (directory.exists() and not (directory / 'horse-history.csv').exists()):
        export_history(directory)
    return {'saved': saved, 'existing': existing, 'eligible': eligible, 'errors': errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive-dir', default='post-race')
    parser.add_argument('--date', default='')
    parser.add_argument('--venue', default='AUTO', choices=('AUTO', 'ST', 'HV'))
    args = parser.parse_args()
    result = archive(args.archive_dir, requested_date=args.date or None, venue=args.venue)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            out.write('changed=' + ('true' if result['saved'] else 'false') + '\n')
            out.write('saved=' + str(len(result['saved'])) + '\n')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as out:
            out.write(f"\n### 賽後賠率存檔\n\n新增 {len(result['saved'])} 場；已保存略過 {result['existing']} 場。\n")
            for error in result['errors']:
                out.write('\n- 待下次重試：' + error + '\n')
    return 1 if result['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
