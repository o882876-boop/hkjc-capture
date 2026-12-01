"""At most one successful capture per HK clock hour, despite retry ticks."""
import json
from datetime import datetime
from pathlib import Path

from odds_basic import HK


def captured_snapshot(directory, race_date, venue, now):
    slot = now.astimezone(HK).strftime('%Y-%m-%dT%H')
    latest_path = None
    latest_stamp = None
    for path in (Path(directory) / f'{race_date}_{venue}').glob('*.json'):
        snap = json.loads(path.read_text())
        stamp = datetime.fromisoformat(snap['captured_at']).astimezone(HK)
        if latest_stamp is None or stamp > latest_stamp:
            latest_path, latest_stamp = path, stamp
    if latest_stamp is not None and (latest_stamp.strftime('%Y-%m-%dT%H') == slot or latest_stamp > now):
        return latest_path
    return None


def already_captured(directory, race_date, venue, now):
    return captured_snapshot(directory, race_date, venue, now) is not None
