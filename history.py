"""Past sessions rebuilt from the game's own logs, for the first run. Only ever reads."""
import re
import time
from datetime import datetime, timezone
from pathlib import Path

STAMP = re.compile(rb"<(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")


def verse_marker(line):
    """True: joined the persistent universe. False: left it. None: neither."""
    if b"<Join PU>" in line:
        return True
    if ((b"Channel Disconnected" in line and b"SC_Frontend" not in line)
            or b"Client quitting game" in line or b"Error 30000" in line
            or b"CGame::OnDisconnected" in line):
        return False
    return None


def seconds(stamp):
    """Log times are UTC."""
    return datetime.fromisoformat(stamp.decode()).replace(tzinfo=timezone.utc).timestamp()


def read_log(path):
    """One log as a session, or None if it holds no play. A crash ends at its last line."""
    first = last = joined = None
    verse = 0.0
    with open(path, "rb") as f:
        for line in f:
            stamp = STAMP.match(line)
            if stamp:
                last = stamp[1]
                first = first or last
            if b"-PSOCacheGen" in line:     # the updater building shaders, not play
                return None
            mark = verse_marker(line)
            if mark and joined is None:
                joined = last
            elif mark is False and joined:
                verse += seconds(last) - seconds(joined)
                joined = None
    if first is None:
        return None
    if joined:
        verse += seconds(last) - seconds(joined)
    start, end = seconds(first), seconds(last)
    return {"start": start, "end": end, "client": end - start, "verse": verse, "deaths": 0,
            "uec_start": 0, "uec_end": 0, "places": {}, "ships": {}, "trail": [], "imported": True}


def scan(live, game_running=False):
    """Every past session, oldest first. Skips Game.log while a game may still be writing it."""
    live = Path(live)
    files = list(live.glob("logbackups/*.log"))
    current = live / "Game.log"
    try:
        if not game_running and time.time() - current.stat().st_mtime > 120:
            files.append(current)
    except OSError:
        pass
    found = {}
    for path in files:
        try:
            session = read_log(path)
        except (OSError, ValueError):
            continue
        if session:
            found[session["start"]] = session   # the same log twice counts once
    return [found[k] for k in sorted(found)]
