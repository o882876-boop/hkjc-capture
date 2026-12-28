"""Neutral helpers for capture: odds parsing, price container and the pool completeness gate.
No analysis lives here."""
import math
from datetime import datetime
from itertools import combinations, product
from zoneinfo import ZoneInfo

HK = ZoneInfo('Asia/Hong_Kong')


def now_hk():
    return datetime.now(HK).isoformat(timespec='seconds')


def parse_odds(raw):
    text = str(raw or '').strip()
    if text.strip('()（）').upper() in {'SCR', 'SCRATCHED', '退出', '退賽'}:
        return None, 'withdrawn'
    if any(c in text for c in ('>', '≥', '+')):
        return None, 'capped'
    try:
        value = float(text.replace(',', ''))
    except ValueError:
        return None, 'unavailable'
    if not math.isfinite(value) or value <= 0:
        return None, 'unavailable'
    # Conservative until the provider's exact display-cap semantics are verified.
    if value == 999:
        return None, 'capped'
    return value, 'exact'


class OddsMap(dict):
    def __init__(self):
        super().__init__()
        self.raw = {}
        self.captured_at = now_hk()

    def add(self, pair, text):
        self.raw[pair] = text
        self[pair] = parse_odds(text)[0]


def active_horses(info):
    return {h: v for h, v in info.get('horses', {}).items()
            if h.isdigit() and v.get('win_status') != 'withdrawn'}



def win_capture_score(info):
    # Compare whole-race snapshots, never splice quotes captured at different times.
    horses = {n: h for n, h in info.get('horses', {}).items() if n.isdigit()}
    def exact(h, pool):
        v = h.get(pool)
        return (h.get(pool + '_status') == 'exact' and
                isinstance(v, (float, int)) and math.isfinite(v) and v > 0)
    observed = sum(h.get('win_status') == 'withdrawn' or
                   (exact(h, 'win') and exact(h, 'plc')) for h in horses.values())
    known_win = sum(h.get('win_status') == 'withdrawn' or exact(h, 'win')
                    for h in horses.values())
    return len(horses), known_win, observed


def win_capture_complete(info):
    rows, _, complete = win_capture_score(info)
    return rows > 0 and rows == complete


def keep_better_win(win_data, refreshed):
    for race, candidate in refreshed.items():
        # Prevent a retry from replacing a complete field with blank or fewer rows.
        if all(a >= b for a, b in zip(win_capture_score(candidate),
                                      win_capture_score(win_data.get(race, {})))):
            win_data[race] = candidate


def assess_pools(win_data, qin_data, dbl_data, max_age=300):
    """Observed quotes >=80%, all active WIN known, captures within 5 min.

    Missing, unavailable and capped combinations remain visible in diagnostics.
    Pools failing the gate contribute no anomaly signal.
    """
    rows, good_qin, good_dbl = [], {}, {}
    for pool, mapping in [('QIN', qin_data), ('DBL', dbl_data)]:
        for key, combos in mapping.items():
            races = [key] if pool == 'QIN' else list(key)
            horse_sets = [active_horses(win_data.get(r, {})) for r in races]
            expected_pairs = (set(combinations(sorted(horse_sets[0], key=int), 2))
                              if pool == 'QIN' else set(product(*horse_sets)))
            known_win = all(horse_sets) and all(
                h.get('win') is not None for hs in horse_sets for h in hs.values())
            valid = {p: o for p, o in combos.items() if p in expected_pairs and o is not None}
            seen = sum(p in combos for p in expected_pairs)
            cap = sum(parse_odds(getattr(combos, 'raw', {}).get(p, ''))[1] == 'capped'
                      for p in expected_pairs)
            times = [win_data.get(r, {}).get('captured_at') for r in races]
            times.append(getattr(combos, 'captured_at', None))
            parsed = [datetime.fromisoformat(t) for t in times if t]
            skew = int((max(parsed)-min(parsed)).total_seconds()) if len(parsed) == len(times) else None
            coverage = len(valid)/len(expected_pairs) if expected_pairs else 0
            # A displayed cap is an observed quote, not a scraping failure.
            # Retain the remaining exact pairs even when many longshots are capped.
            observed = (len(valid)+cap)/len(expected_pairs) if expected_pairs else 0
            usable = bool(known_win and observed >= .8 and bool(valid)
                          and skew is not None and skew <= max_age)
            status = ('可比較' if usable and coverage == 1 else '部分有效' if usable else '暫停評分')
            reason = ('封頂組合已剔除，其餘精確組合照計' if usable and cap else
                      '部分報價缺漏；只計有效組合' if usable and observed < 1 else
                      '完整' if usable else
                      '獨贏資料缺漏' if not known_win else
                      '擷取時間差超標或未知' if skew is None or skew > max_age else
                      '有效報價不足80%或沒有精確組合')
            rows.append([pool, '-'.join(map(str, races)), len(expected_pairs), seen,
                         len(valid), cap, round(coverage*100, 1), skew, status,
                         getattr(combos, 'captured_at', ''), round(observed*100, 1), reason])
            if usable:
                (good_qin if pool == 'QIN' else good_dbl)[key] = valid
    return rows, good_qin, good_dbl

