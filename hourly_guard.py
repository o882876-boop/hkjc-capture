"""At most one successful capture per HK clock hour, despite retry ticks."""
import json
from datetime import datetime
from pathlib import Path

from odds_basic import HK


def already_captured(directory, race_date, venue, now):
    slot = now.astimezone(HK).strftime('%Y-%m-%dT%H')
    stamps = []
    for path in (Path(directory)/f'{race_date}_{venue}').glob('*.json'):
        snap = json.loads(path.read_text())
        stamps.append(datetime.fromisoformat(snap['captured_at']).astimezone(HK))
    if not stamps:
        return False
    latest = max(stamps)
    return latest.strftime('%Y-%m-%dT%H') == slot or latest > now
