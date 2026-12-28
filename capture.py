"""Capture-only entry point: gate -> fetch WIN/DBL/QIN (+66888) -> raw snapshot -> private repo.

No analysis, workbook or model lives in this repository. Prices and indices are never printed.
"""
import argparse
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from hourly_guard import captured_snapshot
from odds_basic import HK, OddsMap, assess_pools, win_capture_complete, keep_better_win
from schedule_window import WindowClosed, discover, enforce_deadline, is_capture_slot, set_deadline
import snapshot_store as store


def out(key, value):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as handle:
            handle.write(f'{key}={value}\n')


def collect(driver, race_date, venue, first_post, with_indices):
    from fetch_odds import fetch_double_odds, fetch_qin_odds, fetch_win_odds
    win_data, total = fetch_win_odds(driver, race_date, venue)
    for r in range(1, total+1):
        if not win_capture_complete(win_data.get(r, {})):
            try:
                refreshed, _ = fetch_win_odds(driver, race_date, venue, r, r)
            except WindowClosed:
                raise
            except Exception as exc:
                print('第{}場獨贏重試失敗：{}'.format(r, type(exc).__name__), flush=True)
            else:
                keep_better_win(win_data, refreshed)
    if any(not win_data.get(r, {}).get('horses') for r in range(1, total+1)):
        raise RuntimeError('獨贏場次資料缺漏，不保存快照')
    incomplete = [r for r in range(1, total+1) if not win_capture_complete(win_data[r])]
    if incomplete:
        print("W/P報價仍不完整（保留原始缺值）：", incomplete, flush=True)
    dbl_data = fetch_double_odds(driver, race_date, venue, total)
    qin_data = fetch_qin_odds(driver, race_date, venue, total)

    def fill():
        for r in range(1, total+1):
            qin_data.setdefault(r, OddsMap())
        for r in range(1, total):
            dbl_data.setdefault((r, r+1), OddsMap())
    fill()
    quality, _, _ = assess_pools(win_data, qin_data, dbl_data)
    for row in quality:  # retry each incomplete pool once
        if row[3] < row[2]:
            if row[0] == 'QIN':
                r = int(row[1])
                qin_data.update(fetch_qin_odds(driver, race_date, venue, total, r, r))
            else:
                r1, r2 = map(int, row[1].split('-'))
                dbl_data.update(fetch_double_odds(driver, race_date, venue, total, r1, r2))
    fill()
    quality, _, _ = assess_pools(win_data, qin_data, dbl_data)
    if any(row[7] is None or row[7] > 300 for row in quality):
        refreshed, _ = fetch_win_odds(driver, race_date, venue, 1, total)
        keep_better_win(win_data, refreshed)
    indices, status = [], '未啟用'
    if with_indices:
        enforce_deadline()
        from indices_66888 import fetch_indices
        indices, status = fetch_indices(driver, race_date, venue, win_data)
    return win_data, qin_data, dbl_data, indices, status


def notify_rebuild(repo, snapshot_path, token, race_date, venue, first_post):
    marker = snapshot_path.with_suffix('.rebuild-dispatched')
    if marker.exists():
        return
    status = store.dispatch_rebuild(token, race_date, venue, first_post)
    marker.write_text(f'{status}\n', encoding='utf-8')
    store.push_paths(repo, [str(marker.relative_to(repo))], token, 'Record report dispatch')
    print('分析時段：已通知私人 repo 重砌報告 →', status, flush=True)


def archive_settled(token, dry_run):
    """After the window closes: freeze each settled race's final prices (public HKJC GraphQL, no browser)."""
    from datetime import timedelta
    from post_race_archive import archive, graphql
    now = datetime.now(HK)
    allowed = {now.date().isoformat()} | ({(now.date()-timedelta(days=1)).isoformat()} if now.hour < 3 else set())
    meetings = graphql('race_meetings', {'date': None, 'venueCode': None}).get('raceMeetings') or []
    done = [m for m in meetings if m.get('date') in allowed and m.get('venueCode') in ('ST', 'HV')
            and any(r.get('status') == 'RESULT' for r in m.get('races') or [])]
    if not done:
        print('賽後存檔：今日／昨夜冇已派彩場次，略過', flush=True)
        return
    work = Path(tempfile.mkdtemp(prefix='archive-'))
    repo = work/'odds-data'
    if token and not dry_run:
        store.clone_data_branch(token, repo, sparse=['post-race'])
    else:
        repo.mkdir(parents=True)
    result = archive(repo/'post-race')
    print(f"賽後存檔：新增 {len(result['saved'])} 場；已存 {result['existing']} 場；待重試 {len(result['errors'])}", flush=True)
    if result['saved'] and token and not dry_run:
        store.push_paths(repo, ['post-race'], token, 'Archive settled races')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--date', default='')
    parser.add_argument('--venue', default='AUTO', choices=['AUTO', 'ST', 'HV'])
    parser.add_argument('--no-indices', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='只抓取並保存到本機，不推送、不通知')
    args = parser.parse_args()
    now = datetime.now(HK)
    plan = discover(now, args.date or None, args.venue)   # hourly capture: every hour inside the window
    print('閘門:', plan['reason'], flush=True)
    out('run', 'true' if plan['run'] else 'false')
    token = os.environ.get('ODDS_DATA_TOKEN', '')
    if not plan['run']:
        try:
            archive_settled(token, args.dry_run)
        except SystemExit:
            raise
        except Exception as exc:   # archive trouble must not fail the capture workflow
            print('賽後存檔失敗（下次重試）:', type(exc).__name__, str(exc)[:160], flush=True)
        return 0
    race_date, venue, first_post = plan['race_date'], plan['venue'], plan['first_post']
    first = datetime.fromisoformat(first_post)
    set_deadline(first_post)
    if not token and not args.dry_run:
        raise SystemExit('缺少 ODDS_DATA_TOKEN（Secrets），不能推送；未抓取。')
    work = Path(tempfile.mkdtemp(prefix='capture-'))
    repo = work/'odds-data' if token and not args.dry_run else work
    if token and not args.dry_run:
        store.clone_data_branch(token, repo)
    history = repo/'history'
    slot = is_capture_slot(first, now)
    out('slot', 'true' if slot else 'false')
    existing = captured_snapshot(history, race_date, venue, now)
    if existing is not None:
        print('此小時已有成功快照，略過抓價', flush=True)
        out('captured', 'false')
        if slot and not args.dry_run:
            notify_rebuild(repo, existing, token, race_date, venue, first_post)
        return 0
    from fetch_odds import get_driver
    driver = get_driver()
    try:
        win, qin, dbl, indices, status = collect(driver, race_date, venue, first_post, not args.no_indices)
    finally:
        driver.quit()
    snapshot = store.build_snapshot(race_date, venue, win, qin, dbl, indices, status, first_post)
    path = store.write_snapshot(history, snapshot)
    print(f'快照已寫入 {path.name}；場數 {len(win)}；指數行數 {len(indices)}', flush=True)
    out('captured', 'true')
    if args.dry_run:
        print('dry-run：不推送、不通知', flush=True)
        return 0
    store.push_snapshot(repo, path, token)
    if slot:
        notify_rebuild(repo, path, token, race_date, venue, first_post)
    else:
        print('非分析時段：只保存快照，不通知', flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except WindowClosed as exc:
        print(str(exc), flush=True)

