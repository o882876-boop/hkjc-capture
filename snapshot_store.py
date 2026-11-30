"""Write one raw snapshot (schema 2) and publish it to the private odds-data branch.

Nothing here prints prices or indices; the only things logged are counts and file names.
"""
import json
import os
import subprocess
import tempfile
import time
import base64
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from odds_basic import HK, now_hk

DATA_BRANCH = 'odds-data'


def private_url():
    """Private repo comes from a secret (owner/name), never from the code. PRIVATE_DATA_URL is for tests."""
    if os.environ.get('PRIVATE_DATA_URL'):
        return os.environ['PRIVATE_DATA_URL']
    repo = os.environ.get('PRIVATE_DATA_REPO', '').strip()
    if not repo or repo.count('/') != 1:
        raise SystemExit('缺少 PRIVATE_DATA_REPO（Secrets，格式 owner/name）；未抓取。')
    return f'https://github.com/{repo}.git'


def pool_json(mapping):
    return {str(k): {'captured_at': getattr(v, 'captured_at', ''),
                     'raw': {'-'.join(p): t for p, t in getattr(v, 'raw', {}).items()}}
            for k, v in mapping.items()}


def build_snapshot(race_date, venue, win_data, qin_data, dbl_data, indices, index_status, first_post):
    return {'schema': 2, 'date': race_date, 'venue': venue, 'captured_at': now_hk(),
            'win': win_data, 'qin': pool_json(qin_data), 'dbl': pool_json(dbl_data),
            'indices': indices or [], 'index_status': index_status, 'first_post': first_post}


def write_snapshot(history_dir, snapshot):
    folder = Path(history_dir) / f"{snapshot['date']}_{snapshot['venue']}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (datetime.now(HK).strftime('%Y%m%dT%H%M%S%f') + '.json')
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)
    return path


def _git(args, cwd, token=None, check=True):
    cmd = ['git']
    if token:  # header, not URL: the token never appears in a remote URL or in git's error text
        basic = base64.b64encode(f'x-access-token:{token}'.encode()).decode()
        print(f'::add-mask::{basic}', flush=True)
        cmd += ['-c', f'http.extraheader=Authorization: Basic {basic}']
    return subprocess.run(cmd + args, cwd=cwd, check=check, capture_output=True, text=True)


def clone_data_branch(token, directory, sparse=None):
    """Shallow clone of the private data branch; `sparse` limits the checkout to those folders."""
    cmd = ['clone', '--depth', '1', '--branch', DATA_BRANCH, '--no-tags']
    if sparse:
        cmd += ['--filter=blob:none', '--sparse']
    result = _git(cmd + [private_url(), str(directory)], cwd='.', token=token, check=False)
    if result.returncode:
        raise RuntimeError('未能複製私人資料分支（只顯示結果碼，不顯示內容）: '+str(result.returncode))
    if sparse:
        _git(['sparse-checkout', 'set', *sparse], directory, token)
    return Path(directory)


def push_snapshot(repo_dir, path, token, attempts=5):
    return push_paths(repo_dir, [os.path.relpath(path, repo_dir)], token, 'Capture odds snapshot', attempts)


def push_paths(repo_dir, paths, token, message, attempts=5):
    _git(['config', 'user.name', 'hkjc-capture[bot]'], repo_dir)
    _git(['config', 'user.email', 'hkjc-capture@users.noreply.github.com'], repo_dir)
    _git(['add', *paths], repo_dir)
    if _git(['diff', '--cached', '--quiet'], repo_dir, check=False).returncode == 0:
        return False   # nothing new
    _git(['commit', '-q', '-m', message], repo_dir)
    for attempt in range(1, attempts+1):
        pull = _git(['pull', '--rebase', '-q', 'origin', DATA_BRANCH], repo_dir, token, check=False)
        push = _git(['push', '-q', 'origin', f'HEAD:{DATA_BRANCH}'], repo_dir, token, check=False) if pull.returncode == 0 else pull
        if push.returncode == 0:
            return True
        time.sleep(attempt*5)
    raise RuntimeError('推送快照到私人 repo 失敗（已重試，不顯示內容）')


def dispatch_rebuild(token, race_date, venue, first_post):
    body = json.dumps({'event_type': 'snapshot-ready',
                       'client_payload': {'race_date': race_date, 'venue': venue, 'first_post': first_post}}).encode()
    request = Request(f'https://api.github.com/repos/{os.environ["PRIVATE_DATA_REPO"].strip()}/dispatches', data=body, method='POST',
                      headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                               'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json'})
    with urlopen(request, timeout=30) as response:
        return response.status
