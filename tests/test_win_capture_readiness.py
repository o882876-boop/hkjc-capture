import unittest
from unittest import mock
from bs4 import BeautifulSoup
from selenium.common.exceptions import TimeoutException

import capture
import fetch_odds
from odds_basic import OddsMap, keep_better_win, win_capture_complete, win_capture_score


def html(pairs):
    rows = ''.join(f'<tr class="rc-odds-row"><td class="rc-no">{i}</td>'
                   f'<td class="horseName">Horse {i}</td><td class="rc-odds"><a>{w}</a></td>'
                   f'<td class="rc-odds"><a>{p}</a></td></tr>'
                   for i, (w, p) in enumerate(pairs, 1))
    return '<span class="race-no-item">1</span><table class="rc-odds-table">'+rows+'</table>'


def parsed(pairs):
    return fetch_odds.parse_win_table(BeautifulSoup(html(pairs), 'html.parser'))


class WinReadinessTests(unittest.TestCase):
    def test_skeleton_is_not_ready(self):
        blank = parsed([('', ''), ('', '')])
        self.assertEqual(win_capture_score(blank), (2, 0, 0))
        self.assertFalse(win_capture_complete(blank))

    def test_wait_for_slower_prices(self):
        blank_html = html([('', ''), ('', '')])
        ready_html = html([('3.4', '2.2'), ('5.2', '2.8')])
        driver = mock.Mock(current_url='https://bet.hkjc.com/ch/racing/wp/2026-12-29/HV/1')
        def poll(predicate):
            driver.page_source = blank_html
            self.assertFalse(predicate(driver))
            driver.page_source = ready_html
            return predicate(driver)
        with mock.patch.object(fetch_odds, 'wait_and_parse', return_value=BeautifulSoup(blank_html, 'html.parser')), \
             mock.patch.object(fetch_odds, 'WebDriverWait') as wait, \
             mock.patch.object(fetch_odds, 'enforce_deadline'):
            wait.return_value.until.side_effect = poll
            win, total = fetch_odds.fetch_win_odds(driver, '2026-12-29', 'HV')
            self.assertEqual(total, 1)
            self.assertTrue(win_capture_complete(win[1]))
            self.assertEqual(win[1]['horses']['2']['win'], 5.2)

    def test_timeout_preserves_best_partial_and_does_not_fabricate(self):
        blank_html = html([('', ''), ('', '')])
        partial_html = html([('3.4', '2.2'), ('', '')])
        driver = mock.Mock(current_url='https://bet.hkjc.com/ch/racing/wp/2026-12-29/HV/1')
        def poll(predicate):
            driver.page_source = partial_html
            self.assertFalse(predicate(driver))
            driver.page_source = blank_html
            self.assertFalse(predicate(driver))
            raise TimeoutException()
        with mock.patch.object(fetch_odds, 'wait_and_parse', return_value=BeautifulSoup(blank_html, 'html.parser')), \
             mock.patch.object(fetch_odds, 'WebDriverWait') as wait, \
             mock.patch.object(fetch_odds, 'enforce_deadline'):
            wait.return_value.until.side_effect = poll
            win, _ = fetch_odds.fetch_win_odds(driver, '2026-12-29', 'HV')
        self.assertEqual(win[1]['horses']['1']['win'], 3.4)
        self.assertIsNone(win[1]['horses']['2']['win'])
        self.assertFalse(win_capture_complete(win[1]))

    def test_withdrawal_is_not_a_missing_price(self):
        self.assertTrue(win_capture_complete(parsed([('4.4', '2.5'), ('SCR', '')])))

    def test_retry_does_not_downgrade_or_merge(self):
        complete = parsed([('3.5','2.1'), ('4.9','2.5')])
        blank = parsed([('', ''), ('', ''), ('', '')])
        partial = parsed([('3.2','2.0'), ('','')])
        win = {1: complete}
        keep_better_win(win, {1: blank})
        keep_better_win(win, {1: partial})
        self.assertIs(win[1], complete)
        recovered = parsed([('3.2','2.0'), ('5.2','2.6')])
        win = {1: partial}
        keep_better_win(win, {1: recovered})
        self.assertIs(win[1], recovered)

    def test_collect_retries_nonempty_blank_wp_race(self):
        good = parsed([('3.2','2.0'), ('5.2','2.6')])
        blank = parsed([('', ''), ('', '')])
        q = OddsMap()
        q.add(('1','2'),'5.0')
        with mock.patch.object(fetch_odds,'fetch_win_odds', side_effect=[({1:blank},1),({1:good},1)]) as fetch, \
             mock.patch.object(fetch_odds,'fetch_double_odds',return_value={}), \
             mock.patch.object(fetch_odds,'fetch_qin_odds',return_value={1:q}):
            win, _, _, _, _ = capture.collect(mock.Mock(), '2026-12-29', 'HV', '2026-12-29T18:40:00+08:00', False)
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(win_capture_complete(win[1]))


if __name__ == '__main__':
    unittest.main()
