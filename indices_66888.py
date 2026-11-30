"""Optional, low-frequency reader of the public rendered 66888 page.

No private feed, encryption key, account, login or challenge handling is used.
Availability of a public page is not a redistribution licence.
"""
import re
import time
from urllib.robotparser import RobotFileParser
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from bs4 import BeautifulSoup
from odds_basic import now_hk
from schedule_window import WindowClosed, enforce_deadline


PAGE_TIMEOUT = 40      # 單頁載入逾時（秒）
TOTAL_BUDGET = 300     # 66888 全部場次的總時間預算（秒）


def parse_indices(html):
    soup = BeautifulSoup(html, 'html.parser')
    result = {}
    for row in soup.select('#tb-rank-wp-q tr[data-horse-no]'):
        h = row.get('data-horse-no', '')
        name = row.select_one('.horse-name')
        if not h.isdigit() or not name:
            continue
        values = []
        for selector in ('.rank-index-win-value', '.rank-index-place-value'):
            el = row.select_one(selector)
            text = el.get_text(strip=True) if el else ''
            values.append(float(text) if re.fullmatch(r'\d+(?:\.\d+)?', text) else None)
        if any(v is not None for v in values):
            result[h] = {'name': name.get_text(strip=True), 'win_index': values[0],
                         'place_index': values[1]}
    return result


def fetch_indices(driver, race_date, venue, win_data):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    rows = []
    # Fail closed on a robots policy fetch error; 404 means no robots policy.
    try:
        rp = RobotFileParser()
        try:
            with urlopen(Request('https://66888.hk/robots.txt', headers={'User-Agent': 'HKJCOddsPersonalReport'}), timeout=10) as response:
                rp.parse(response.read().decode('utf-8', errors='replace').splitlines())
        except HTTPError as exc:
            if exc.code != 404:
                raise
            rp.parse([])
        if not rp.can_fetch('HKJCOddsPersonalReport', '/raceid/'+race_date.replace('-', '')+'-'+venue+'-01'):
            return [], 'robots.txt 不允許此擷取'
    except Exception as exc:
        return [], 'robots.txt 未能核實: '+str(exc)[:160]
    def normal(s):
        return re.sub(r'\s+', '', s)
    # Selenium 預設頁面載入逾時為 300 秒；11 場逐場開網頁一卡就會拖過 job 時限（2026-11-28 實例），
    # 令整份報告及快照遺失。限制單頁逾時，並設整體時間預算，超時其餘場次標記略過，其他數據照存。
    try:
        driver.set_page_load_timeout(PAGE_TIMEOUT)
        driver.set_script_timeout(PAGE_TIMEOUT)
    except Exception:
        pass
    deadline = time.monotonic() + TOTAL_BUDGET
    for race, info in sorted(win_data.items()):
        enforce_deadline()
        if time.monotonic() > deadline:
            rows.append([race, '', '', None, None, '', now_hk(),
                         f'https://66888.hk/raceid/{race_date.replace("-", "")}-{venue}-{race:02d}',
                         '逾時略過（66888 擷取超過時間預算）'])
            continue
        url = f'https://66888.hk/raceid/{race_date.replace("-", "")}-{venue}-{race:02d}'
        stamp, status = now_hk(), '未有資料'
        try:
            driver.get(url)
            def blocked():
                body = driver.find_element(By.TAG_NAME, 'body').text.lower()
                return any(x in body for x in ('verify you are human', 'checking your browser',
                                               'access denied', 'unusual traffic', '驗證您是人類'))
            if blocked():
                return rows, '網站要求驗證，已停止'
            # The table may render before the selected-date control finishes updating.
            # Wait for both so an initial placeholder is not mistaken for another meeting.
            WebDriverWait(driver, 25).until(lambda d:
                race_date in d.find_element(By.ID, 'meetingDateTrigger').text
                and len(parse_indices(d.page_source)) > 0)
            body = driver.find_element(By.TAG_NAME, 'body').text
            if any(x in body.lower() for x in ('verify you are human', 'checking your browser', 'access denied')):
                return rows, '網站要求驗證，已停止'
            # Confirm selected meeting date before joining by race/horse number.
            selected = driver.find_element(By.ID, 'meetingDateTrigger').text
            if race_date not in selected:
                raise ValueError('頁面日期與請求不符')
            parsed = parse_indices(driver.page_source)
            stamp, status = now_hk(), '已擷取'
            for h, horse in info['horses'].items():
                if horse.get('win_status') == 'withdrawn':
                    rows.append([race, h, horse['name'], None, None, '', stamp, url, '退出'])
                    continue
                idx = parsed.get(h)
                if not idx or normal(idx['name']) != normal(horse['name']):
                    rows.append([race, h, horse['name'], None, None, '', stamp, url, '缺漏或馬名不符'])
                    continue
                rows.append([race, h, horse['name'], idx['win_index'], idx['place_index'],
                             '粉紅' if max(v for v in (idx['win_index'], idx['place_index']) if v is not None) >= 87 else '',
                             stamp, url, status])
        except WindowClosed:
            raise
        except Exception as exc:
            try:
                if blocked():
                    return rows, '網站要求驗證，已停止'
            except Exception:
                pass
            rows.append([race, '', '', None, None, '', stamp, url, '未能擷取: '+str(exc)[:140]])
        time.sleep(2)
    return rows, '僅讀取公開頁面；指數原值獨立列示，並非名次。未確認長期擷取/轉載授權。'
