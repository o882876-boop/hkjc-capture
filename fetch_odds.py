"""Selenium readers for the public HKJC betting pages (WIN, DBL, QIN). Capture only."""
import time

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

from odds_basic import OddsMap, now_hk, parse_odds, win_capture_complete, win_capture_score
from schedule_window import enforce_deadline, WindowClosed
from selenium.common.exceptions import TimeoutException


def get_driver():
    options = Options()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--lang=zh-HK")
    options.add_argument("user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36")
    service = Service(ChromeDriverManager().install())
    return webdriver.Chrome(service=service, options=options)


def wait_and_parse(driver, url, wait_class, timeout=20):
    enforce_deadline()
    driver.get(url)
    WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CLASS_NAME, wait_class))
    )
    WebDriverWait(driver, timeout).until(lambda d: any(
        el.text.strip() for el in d.find_elements(By.CSS_SELECTOR,
        '.rc-odds-row .rc-odds, [id^="qb_DBL_"], [id^="qb_QIN_"]')))
    enforce_deadline()
    return BeautifulSoup(driver.page_source, "html.parser")


def validate_page_route(driver, race_date, venue, race):
    expected = '/{}/{}/{}'.format(race_date, venue, race)
    if not driver.current_url.split('?')[0].rstrip('/').endswith(expected):
        raise RuntimeError('賠率頁面跳轉，日期、場地或場次不符: '+driver.current_url)


# ─── 抓獨贏賠率 ────────────────────────────────────────────
def parse_win_table(soup):
    race_name = ""
    name_el = soup.find(class_=lambda c: c and "race-name" in c if c else False)
    if name_el:
        race_name = name_el.get_text(strip=True)

    info = {"race_name": race_name, "horses": {}, "captured_at": now_hk()}
    rows = soup.find_all("tr", class_=lambda c: c and "rc-odds-row" in c if c else False)

    for row in rows:
        no_el   = row.find("td", class_=lambda c: c and "rc-no" in c if c else False)
        name_el = row.find("td", class_=lambda c: c and "horseName" in c if c else False)
        if not no_el or not name_el:
            continue

        h_no   = no_el.get_text(strip=True)
        h_name = name_el.get_text(strip=True)

        odds_tds = row.find_all("td", class_=lambda c: c and "rc-odds" in c if c else False)
        def raw_at(i):
            if i >= len(odds_tds):
                return ''
            el = odds_tds[i].find('a') or odds_tds[i]
            return el.get_text(strip=True)
        wraw, praw = raw_at(0), raw_at(1)
        win_odds, wstatus = parse_odds(wraw)
        plc_odds, pstatus = parse_odds(praw)
        if not h_no.isdigit():
            continue
        info["horses"][h_no] = {
            "name": h_name, "win": win_odds, "plc": plc_odds,
            "win_raw": wraw, "plc_raw": praw, "win_status": wstatus, "plc_status": pstatus}

    return info


def fetch_win_odds(driver, race_date, venue, from_race=None, to_race=None):
    """返回 {race_no: {horse_no: {"name": ..., "win": float}}}"""
    # 先開第1場取得總場數
    url1 = "https://bet.hkjc.com/ch/racing/wp/{}/{}/1".format(race_date, venue)
    soup1 = wait_and_parse(driver, url1, "rc-odds-table")

    # 搵總場數
    tabs = soup1.select('.race-no-item, li.race-tab')
    race_numbers = [int(x.get_text(strip=True)) for x in tabs if x.get_text(strip=True).isdigit()]
    if not race_numbers:
        raise RuntimeError("無法確認總場數，停止；不再預設11場")
    total = max(race_numbers)

    start = from_race if from_race else 1
    end = (to_race if to_race else total) + 1
    print("共 {} 場，抓第{}-{}場獨贏賠率...".format(total, start, end-1))

    win_data = {}

    for race_no in range(start, end):
        enforce_deadline()
        url = "https://bet.hkjc.com/ch/racing/wp/{}/{}/{}".format(race_date, venue, race_no)
        try:
            soup = wait_and_parse(driver, url, "rc-odds-table", timeout=15)
            validate_page_route(driver, race_date, venue, race_no)
        except WindowClosed:
            raise
        except Exception:
            print("  第{}場獨贏載入失敗".format(race_no))
            continue

        # Rows can be rendered while odds cells still contain blanks. Wait for
        # real W/P quotes rather than mistaking the populated names for prices.
        candidate = parse_win_table(soup)
        if not win_capture_complete(candidate):
            best = candidate
            def ready(d):
                nonlocal best
                enforce_deadline()
                validate_page_route(d, race_date, venue, race_no)
                info = parse_win_table(BeautifulSoup(d.page_source, "html.parser"))
                if all(a >= b for a, b in zip(win_capture_score(info), win_capture_score(best))):
                    best = info
                    if win_capture_complete(best):
                        return best
                return False
            try:
                candidate = WebDriverWait(driver, 8, poll_frequency=0.5).until(ready)
            except TimeoutException:
                candidate = best  # Preserve the actual partial capture and its time.
        enforce_deadline()
        validate_page_route(driver, race_date, venue, race_no)
        win_data[race_no] = candidate
        rows, known, complete = win_capture_score(candidate)
        print("  第{}場：{}匹馬；獨贏有效{}；W/P有效{}".format(race_no, rows, known, complete))

    return win_data, total


# ─── 抓孖寶賠率 ────────────────────────────────────────────
def fetch_double_odds(driver, race_date, venue, total_races, from_race=None, to_race=None):
    """
    孖寶係 race1 × race2 組合
    返回 {(race1, race2): {(h1, h2): dbl_odds}}
    孖寶 leg: (1,2), (2,3), ..., (total-1, total)
    """
    dbl_data = {}
    print("\n抓孖寶賠率...")

    dbl_start = from_race if from_race else 1
    dbl_end = (to_race if to_race else total_races)
    for leg_start in range(dbl_start, dbl_end):
        enforce_deadline()
        leg_end = leg_start + 1
        url = "https://bet.hkjc.com/ch/racing/dbl/{}/{}/{}".format(race_date, venue, leg_start)

        try:
            soup = wait_and_parse(driver, url, "iwn-odds-table", timeout=15)
            validate_page_route(driver, race_date, venue, leg_start)
        except Exception:
            print("  孖寶第{}-{}場載入失敗".format(leg_start, leg_end))
            continue

        key = (leg_start, leg_end)
        dbl_data[key] = OddsMap()

        # 表格 id 格式: qb_DBL_{leg_start}_{h1}_{h2} 或 span id="qb_DBL_1_1"
        spans = soup.find_all(id=lambda i: i and i.startswith("qb_DBL_"))
        for span in spans:
            # id 格式: qb_DBL_{row}_{col}
            parts = span["id"].split("_")
            if len(parts) >= 4:
                try:
                    h1 = parts[2]
                    h2 = parts[3]
                    dbl_data[key].add((h1, h2), span.get_text(strip=True))
                except (ValueError, IndexError):
                    pass

        print("  孖寶第{}-{}場：{}個組合".format(leg_start, leg_end, len(dbl_data[key])))

    return dbl_data



# ─── 抓連贏賠率 ────────────────────────────────────────────
def fetch_qin_odds(driver, race_date, venue, total_races, from_race=None, to_race=None):
    """
    連贏係同一場內馬兩兩組合
    返回 {race_no: {(h1, h2): qin_odds}}
    """
    qin_data = {}
    print("\n抓連贏賠率...")

    qin_start = from_race if from_race else 1
    qin_end = (to_race if to_race else total_races) + 1
    for race_no in range(qin_start, qin_end):
        enforce_deadline()
        url = "https://bet.hkjc.com/ch/racing/wpq/{}/{}/{}".format(race_date, venue, race_no)
        try:
            driver.get(url)
            WebDriverWait(driver, 25).until(
                EC.presence_of_element_located((By.CLASS_NAME, "qin-odds-table"))
            )
            time.sleep(6)
            soup = BeautifulSoup(driver.page_source, "html.parser")
            validate_page_route(driver, race_date, venue, race_no)
        except Exception as e:
            print("  連贏第{}場載入失敗: {}".format(race_no, e))
            continue

        qin_data[race_no] = OddsMap()
        spans = soup.find_all(id=lambda i: i and i.startswith("qb_QIN_"))
        for span in spans:
            parts = span["id"].split("_")
            if len(parts) >= 4:
                try:
                    h1 = parts[2]
                    h2 = parts[3]
                    pair = tuple(sorted((h1, h2), key=int))
                    if h1 != h2:
                        qin_data[race_no].add(pair, span.get_text(strip=True))
                except (ValueError, IndexError):
                    pass

        print("  連贏第{}場：{}個組合".format(race_no, len(qin_data[race_no])))
        if len(qin_data[race_no]) == 0:
            all_spans = soup.find_all("span", id=True)
            qb_spans = [s["id"] for s in all_spans if "QIN" in s["id"]]
            print("    DEBUG: 總span數={}, QIN span數={}, 首3個={}".format(
                len(all_spans), len(qb_spans), qb_spans[:3]
            ))

    return qin_data

