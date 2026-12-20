"""Playtime totals and per-session history. Plain JSON, all on this machine.

Totals stay in the old tracker's file and format (~/.local/share/sc_playtime.json), so the
hours carry over and the old widget could still be used.
"""
import json
import os
import shutil
import time
from pathlib import Path

from places import SHARE

RESUME_WITHIN = 600     # a companion restarted within this many seconds continues the session
TRAIL_LENGTH = 200
LOWEST_WINS = {"coldest"}       # every other record is a highest


def write_json(path, data):
    """Write beside the file, then swap in, so a crash never leaves half a file."""
    tmp = path.with_name(path.name + ".new")
    with open(tmp, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Ledger:
    def __init__(self, share=SHARE, now=time.time):
        self.now = now
        self.totals_path = Path(share) / "sc_playtime.json"
        self.dir = Path(share) / "sc-companion"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.current_path = self.dir / "current.json"
        self.history_path = self.dir / "sessions.jsonl"
        self.imported_path = self.dir / "logs-imported.json"    # present once that is settled
        self.arena_path = self.dir / "arena.json"       # apart, as the old tracker would drop it
        self.client = self.verse = self.arena = 0.0
        self.needs_arena = True     # until the old logs' Arena Commander time is in the total
        self.session = None
        self._past = None       # cached summary of finished sessions
        self._load_totals()
        self._load_arena()
        self._recover()

    # totals
    def _load_totals(self):
        try:
            raw = self.totals_path.read_text()
        except FileNotFoundError:
            return
        backup = self.dir / "sc_playtime.before-companion.json"
        if not backup.exists():
            shutil.copy2(self.totals_path, backup)
        try:
            data = json.loads(raw)
            self.client = float(data.get("client_seconds") or data.get("total_seconds") or 0)
            self.verse = float(data.get("verse_seconds") or 0)
        except (ValueError, TypeError, AttributeError):
            # unreadable: keep the bytes for hand repair before anything overwrites them
            shutil.copy2(self.totals_path, self.dir / f"sc_playtime.unreadable-{int(self.now())}.json")

    def _load_arena(self):
        try:
            data = json.loads(self.arena_path.read_text())
            self.arena, self.needs_arena = float(data["arena_seconds"]), not data["logs_read"]
        except (OSError, ValueError, TypeError, KeyError):
            pass        # not there yet, or damaged: the logs fill it again

    def _recover(self):
        try:
            session = json.loads(self.current_path.read_text())
            session["start"], session["end"], session["places"], session["ships"]
        except (OSError, ValueError, TypeError, KeyError):
            return
        self.session = session
        if self.now() - session["end"] > RESUME_WITHIN:
            self.finish()

    # recording
    def add(self, seconds, in_verse, place="", ship="", in_arena=False):
        if self.session is None:
            self.session = {"start": self.now(), "end": self.now(), "client": 0.0, "verse": 0.0,
                            "arena": 0.0, "deaths": 0, "uec_start": 0, "uec_end": 0,
                            "places": {}, "ships": {}, "trail": []}
        s = self.session
        s["end"] = self.now()
        s["client"] += seconds
        self.client += seconds
        if in_arena:
            s["arena"] = s.get("arena", 0.0) + seconds
            self.arena += seconds
        if in_verse:
            s["verse"] += seconds
            self.verse += seconds
            if place:
                s["places"][place] = s["places"].get(place, 0.0) + seconds
                if not s["trail"] or s["trail"][-1][1] != place:
                    s["trail"] = (s["trail"] + [[self.now(), place]])[-TRAIL_LENGTH:]
            if ship:
                s["ships"][ship] = s["ships"].get(ship, 0.0) + seconds

    def record(self, name, value, where=""):
        """Keep the session's best value for `name`, with where it happened."""
        if self.session is not None:
            better(self.session.setdefault("records", {}), name, [value, where])

    def lifetime(self):
        """Records, time per place and ship, deaths and downs over every session."""
        if self._past is None:
            self._past = summary(self.history())
        return summary([self.session], self._past) if self.session else self._past

    def note(self, deaths=0, uec=0, downs=0):
        if self.session is None:
            return
        self.session["deaths"] += deaths
        self.session["downs"] = self.session.get("downs", 0) + downs
        if uec:     # the game reports an unknown balance as 0
            self.session["uec_start"] = self.session["uec_start"] or uec
            self.session["uec_end"] = uec

    def save(self):
        write_json(self.totals_path, {"client_seconds": int(self.client),
                                      "verse_seconds": int(self.verse)})
        write_json(self.arena_path, {"arena_seconds": int(self.arena), "logs_read": not self.needs_arena})
        if self.session:
            write_json(self.current_path, self.session)

    def finish(self):
        """Close the session into the history file."""
        if self.session is None:
            return
        self.save()
        with open(self.history_path, "a") as f:
            f.write(json.dumps(self.session) + "\n")
        self.current_path.unlink(missing_ok=True)
        self.session = self._past = None

    @property
    def needs_import(self):
        return not self.imported_path.exists()

    def import_sessions(self, sessions):
        """First run: add sessions rebuilt from game logs. Returns how many were new.

        Logs and earlier totals cover the same play, so the larger wins; they are never summed.
        """
        if not sessions or not self.needs_import:
            return 0
        known = self.history() + ([self.session] if self.session else [])
        new = [s for s in sessions
               if not any(s["start"] < k["end"] and k["start"] < s["end"] for k in known)]
        before = {"client_seconds": int(self.client), "verse_seconds": int(self.verse)}
        # marker first: after a crash here the import can't run twice and repeat the history
        write_json(self.imported_path, {"at": int(self.now()), "sessions": len(new), "before": before})
        with open(self.history_path, "a") as f:
            f.writelines(json.dumps(s) + "\n" for s in new)
        self._past = None
        self.client = max(self.client, sum(s["client"] for s in known + new))
        self.verse = max(self.verse, sum(s["verse"] for s in known + new))
        self.save()
        return len(new)

    def import_arena(self, sessions):
        """Once: add the Arena Commander time found in old game logs, also for sessions known without it."""
        if not sessions or not self.needs_arena:
            return
        counted = [s for s in self.history() + ([self.session] if self.session else []) if "arena" in s]
        self.arena += sum(s["arena"] for s in sessions
                          if not any(s["start"] < k["end"] and k["start"] < s["end"] for k in counted))
        self.needs_arena = False
        self.save()

    def reset(self):
        """Zero the totals, keeping a dated copy. Session history is untouched."""
        self.save()
        for path, name in ((self.totals_path, "sc_playtime"), (self.arena_path, "arena")):
            shutil.copy2(path, self.dir / f"{name}.before-reset-{int(self.now())}.json")
        self.client = self.verse = self.arena = 0.0
        self.needs_arena = False
        self.save()
        if self.needs_import:   # a reset means zero, so old logs must not refill it
            write_json(self.imported_path, {"at": int(self.now()), "sessions": 0})

    def history(self):
        rows = []
        try:
            with open(self.history_path) as f:
                for line in f:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
        except FileNotFoundError:
            pass
        return rows


def better(records, name, entry):
    old = records.get(name)
    if old is None or (entry[0] < old[0] if name in LOWEST_WINS else entry[0] > old[0]):
        records[name] = entry


def summary(sessions, start=None):
    """Add sessions up, optionally on top of an earlier summary (which is left unchanged)."""
    start = start or {"records": {}, "places": {}, "ships": {}, "deaths": 0, "downs": 0}
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in start.items()}
    for s in sessions:
        out["deaths"] += s.get("deaths", 0)
        out["downs"] += s.get("downs", 0)
        for name, entry in s.get("records", {}).items():
            better(out["records"], name, entry)
        for key in ("places", "ships"):
            for name, secs in s.get(key, {}).items():
                out[key][name] = out[key].get(name, 0) + secs
    return out


def hms(seconds):
    s = int(max(0, seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def hm(seconds):
    m = int(max(0, seconds)) // 60
    if m >= 6000:       # from 100 hours the minutes don't matter, and don't fit the Playtime card
        return f"{m // 60}h"
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def report(ledger):
    """The text the Export button writes."""
    sessions = ledger.history() + ([ledger.session] if ledger.session else [])
    share = ledger.verse / ledger.client * 100 if ledger.client else 0
    out = ["=== Star Citizen playtime ===", time.strftime("Generated %Y-%m-%d %H:%M:%S"), "",
           f"Total client time : {hms(ledger.client)} ({int(ledger.client)} seconds)",
           f"Total verse time  : {hms(ledger.verse)} ({int(ledger.verse)} seconds)",
           f"Arena Commander   : {hms(ledger.arena)} ({int(ledger.arena)} seconds)",
           f"Menu/queue time   : {hms(ledger.client - ledger.verse - ledger.arena)}",
           f"In the verse      : {share:.1f}%"]
    for title, key in (("Places", "places"), ("Ships", "ships")):
        sums = {}
        for s in sessions:
            for name, secs in s.get(key, {}).items():
                sums[name] = sums.get(name, 0) + secs
        if sums:
            out += ["", f"{title}:"]
            out += [f"  {hms(t)}  {n}" for n, t in sorted(sums.items(), key=lambda kv: -kv[1])]
    if sessions:
        out += ["", "Sessions:"]
        for s in sorted(sessions, key=lambda s: s["start"]):
            out.append(f"  {time.strftime('%Y-%m-%d %H:%M', time.localtime(s['start']))}"
                       f"  client {hms(s['client'])}  verse {hms(s['verse'])}")
    return "\n".join(out) + "\n"
