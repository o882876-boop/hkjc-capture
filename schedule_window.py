"""HK-time report window from HKJC's published first-race card."""
import argparse
import json
import os
import re
from datetime import datetime, time, timedelta
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

HK = ZoneInfo('Asia/Hong_Kong')
CARD = 'https://racing.hkjc.com/racing/information/Chinese/Racing/RaceCard.aspx'
_deadline = None


class WindowClosed(RuntimeError):
    pass


def set_deadline(value):
    global _deadline
    _deadline = datetime.fromisoformat(value).astimezone(HK) if value else None


def enforce_deadline():
    if _deadline and datetime.now(HK) >= _deadline:
        raise WindowClosed('第一場已到公布開跑時間，停止擷取及發布')


def window(first_post):
    first_post = first_post.astimezone(HK)
    start = datetime.combine(first_post.date()-timedelta(days=1), time(13), HK)
    return start, first_post


def is_open(first_post, now):
    start, end = window(first_post)
    return start <= now.astimezone(HK) < end


def is_capture_slot(first_post, now):
    """Which hours inside the window get a report: hourly 13:00-23:59 the day before,
    then every 3rd hour (02, 05, 08, 11, 14, 17 ...) until the first race."""
    first_post = first_post.astimezone(HK)
    now = now.astimezone(HK)
    if not is_open(first_post, now):
        return False
    if now.date() < first_post.date():
        return True
    return now.hour % 3 == 2


def parse_first_race(html, expected_date=None, expected_venue=None):
    soup = BeautifulSoup(html, 'html.parser')
    # Scope the clock to the actual first-race information, never ads or scripts.
    for el in soup.select('div.f_fs13, div.raceInfo'):
        text = el.get_text(' ', strip=True)
        if not re.search(r'第\s*1\s*場\b|第\s*1\s*場\s*[-－]', text):
            continue
        match = re.search(r'(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日.*?(沙田|跑馬地).*?(\d{1,2}):(\d{2})', text)
        if not match:
            continue
        y,m,d,course,h,minute = match.groups()
        venue = 'ST' if course == '沙田' else 'HV'
        first_post = datetime(int(y),int(m),int(d),int(h),int(minute),tzinfo=HK)
        if expected_date and first_post.date().isoformat() != expected_date:
            raise ValueError('馬會回傳賽事日期不符')
        if expected_venue and expected_venue != 'AUTO' and venue != expected_venue:
            raise ValueError('馬會回傳場地不符')
        return first_post, venue
    raise ValueError('未能確認第一場日期、場地及公布開跑時間；不猜測時間')


def read_card(url):
    with urlopen(Request(url, headers={'User-Agent':'HKJC-Odds-Personal-Report/1.0'}), timeout=25) as response:
        return response.read().decode('utf-8', errors='replace')


def discover(now, requested_date=None, requested_venue='AUTO', fetch=read_card, slots_only=False):
    html = fetch(CARD)
    soup = BeautifulSoup(html, 'html.parser')
    candidates = set()
    try:
        first, venue = parse_first_race(html)
        candidates.add((first.date().isoformat(), venue))
    except ValueError:
        first, venue = None, None
    for a in soup.select('.date_title a[href]'):
        label = a.get_text(' ', strip=True)
        v = 'ST' if '沙田' in label else 'HV' if '跑馬地' in label else None
        q = {k.lower():vals for k,vals in parse_qs(urlparse(urljoin(CARD,a['href'])).query).items()}
        raw = (q.get('racedate') or [''])[0]
        if v and re.fullmatch(r'\d{4}/\d{1,2}/\d{1,2}', raw):
            candidates.add((datetime.strptime(raw,'%Y/%m/%d').date().isoformat(),v))
    if requested_date and requested_venue in ('ST','HV'):
        candidates.add((requested_date,requested_venue))
    for day,v in sorted(candidates):
        if requested_date and day != requested_date:
            continue
        if requested_venue != 'AUTO' and requested_venue != v:
            continue
        if not requested_date and day not in {now.date().isoformat(),(now.date()+timedelta(days=1)).isoformat()}:
            continue
        if first is not None and first.date().isoformat() == day and venue == v:
            post = first
        else:
            url = CARD+'?'+urlencode({'RaceDate':day.replace('-','/'),'Racecourse':v,'RaceNo':1})
            post,_ = parse_first_race(fetch(url),day,v)
        if is_open(post, now) and slots_only and not is_capture_slot(post, now):
            return {'run':False,'reason':'賽前更新時段內，但非排定擷取時間（前一日13:00-23:00每小時；之後每3小時）'}
        if is_open(post, now):
            return {'run':True,'race_date':day,'venue':v,'window_start':window(post)[0].isoformat(),
                    'first_post':post.isoformat(),'source':CARD,'reason':'賽前更新時段內'}
    return {'run':False,'reason':'非賽前更新時段：只在賽日前13:00起至第一場開跑前更新'}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--date',default='')
    parser.add_argument('--venue',default='AUTO',choices=['AUTO','ST','HV'])
    parser.add_argument('--before',default='')
    parser.add_argument('--slots',action='store_true',help='只在排定時段擷取（前一日13:00-23:00每小時，之後每3小時）')
    args=parser.parse_args()
    now=datetime.now(HK)
    if args.before:
        raise SystemExit(0 if now < datetime.fromisoformat(args.before) else 1)
    try:
        result=discover(now,args.date or None,args.venue,slots_only=args.slots)
    except Exception as exc:
        result={'run':False,'reason':'未能核實馬會賽期/開跑時間，安全略過：'+str(exc)[:180]}
    print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a') as out:
            for key in ('run','race_date','venue','window_start','first_post'):
                value=result.get(key,'')
                out.write(key+'='+('true' if value is True else 'false' if value is False else str(value))+'\n')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out:
            out.write('香港時間：'+now.isoformat()+'\n\n'+result['reason']+'\n\n')
            if result.get('run'):
                out.write('時段：'+result['window_start']+' → '+result['first_post']+'（結束時間不包含）\n')


if __name__=='__main__':
    main()
