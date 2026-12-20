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


def arena_marker(line):
    """True: in Arena Commander. False: not, or it just ended. None: the line doesn't say."""
    rules = line.partition(b'gamerules="')[2]
    if rules and b"Disconnect" not in line:     # a disconnect names the mode that ended, or the next one
        return rules.startswith(b"EA_")
    if rules or b"<Join PU>" in line or verse_marker(line) is False:
        return False
    return None


def seconds(stamp):
    """Log times are UTC."""
    return datetime.fromisoformat(stamp.decode()).replace(tzinfo=timezone.utc).timestamp()


class Stay:
    """Adds up the time between a marker's True and its next False."""

    def __init__(self):
        self.total, self.since = 0.0, None

    def mark(self, inside, stamp):
        if inside and self.since is None:
            self.since = stamp
        elif inside is False and self.since:
            self.total += seconds(stamp) - seconds(self.since)
            self.since = None


def read_log(path):
    """One log as a session, or None if it holds no play. A crash ends at its last line."""
    first = last = None
    verse, arena = Stay(), Stay()
    with open(path, "rb") as f:
        for line in f:
            stamp = STAMP.match(line)
            if stamp:
                last = stamp[1]
                first = first or last
            if b"-PSOCacheGen" in line:     # the updater building shaders, not play
                return None
            verse.mark(verse_marker(line), last)
            arena.mark(arena_marker(line), last)
    if first is None:
        return None
    verse.mark(False, last)
    arena.mark(False, last)
    start, end = seconds(first), seconds(last)
    return {"start": start, "end": end, "client": end - start, "verse": verse.total, "arena": arena.total,
            "deaths": 0, "uec_start": 0, "uec_end": 0, "places": {}, "ships": {}, "trail": [], "imported": True}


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
