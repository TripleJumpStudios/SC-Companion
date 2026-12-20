#!/usr/bin/python3
"""Star Citizen side window: where you are, ship, vitals, contract and playtime.

  companion.py          normal use; closes itself after the game and launcher are gone
  companion.py --demo   made-up data, nothing read from or written to the real files

Unofficial fan tool; not endorsed or supported by RSI or Cloud Imperium Games.
"""
import argparse
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

# Native Wayland gives a window no way to stay on top or restore its position; XWayland does.
if os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QLockFile, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
                             QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
                             QWidget)

import history
import telemetry as tel
from icons import AMBER, DIM, GREEN, RED, TEAL, Icon, Shields, app_image
from places import LOCK_DIR, SHARE, WINDOWS
from playtime import Ledger, hm, hms, report

try:
    from build_info import URL, VERSION     # written by build.py
except ImportError:
    URL, VERSION = "", "from source"

ABOUT = """SC Companion {version}

An unofficial, independent fan tool. Not endorsed or supported by Roberts Space Industries or \
Cloud Imperium Games.

It only reads: Star Citizen's local telemetry, the game's logs, and the telemetry passphrase in your \
game profile. It never sends game actions, and nothing leaves this computer.

It keeps your playtime, places, ships and records in:
{share}
and its settings in:
{config}
Delete those to remove everything it stored.

Support and privacy questions: {url}"""

DRUNK = ("Sober", "Tipsy", "Drunk", "Overdose")
STYLE = """
* { font-family: 'Inter', 'Segoe UI', 'Noto Sans', sans-serif; font-size: 13px; color: #dde5ec; }
QWidget#root, QWidget#body, QScrollArea { background: #11161b; border: none; }
QFrame#card { background: #1a2128; border-radius: 8px; }
QLabel#title { color: #8593a0; font-size: 12px; font-weight: 600; }
QLabel#dim { color: #8593a0; }
QLabel#small { color: #8593a0; font-size: 11px; }
QLabel#big { font-size: 21px; font-weight: 600; }
QLabel#mid { font-size: 15px; font-weight: 600; }
QPushButton { background: #232c35; border: none; border-radius: 5px; padding: 5px 10px; }
QPushButton:hover { background: #2e3a45; }
QPushButton:checked { color: #5cc8d6; }
QScrollBar:vertical { background: transparent; width: 6px; }
QScrollBar::handle:vertical { background: #2e3a45; border-radius: 3px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""


def distance(m):
    for size, unit in ((1e9, "Gm"), (1e6, "Mm"), (1e3, "km")):
        if abs(m) >= size:
            return f"{m / size:,.1f} {unit}"
    return f"{m:,.0f} m"


def clock(seconds):
    s = int(max(0, seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def short_place(chain):
    return chain.split(" › ")[-1]


def velocity(v):
    return f"{v:,.0f} m/s" if v < 1e5 else f"{distance(v)}/s"


# what the logbook lists, in order: key, name, how to write the value
RECORDS = (("speed", "Top speed", velocity),
           ("g", "Peak G", lambda v: f"{v:.1f} G"),
           ("heart", "Highest heart rate", lambda v: f"{v:.0f} bpm"),
           ("jump", "Longest quantum jump", distance),
           ("hottest", "Hottest place", lambda v: f"{v:.0f} °C"),
           ("coldest", "Coldest place", lambda v: f"{v:.0f} °C"),
           ("drunk", "Drunkest", lambda v: DRUNK[max(0, min(3, int(v)))]))


class Tile(QWidget):
    """An icon with its value and name beneath."""

    def __init__(self, kind, name):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 2)
        box.setSpacing(1)
        self.icon, self.number = Icon(kind), QLabel()
        self.number.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        box.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addWidget(self.number)
        box.addWidget(QLabel(name, objectName="small", alignment=Qt.AlignmentFlag.AlignHCenter))

    def set(self, value, text):
        self.setVisible(value is not None)
        if value is not None:
            self.icon.set(value)
            self.number.setText(text.format(value))


class Bar(QWidget):
    """Name, thin bar, percentage. Amber at 50% or less, red at 20% or less."""

    def __init__(self, name):
        super().__init__()
        self.value = 0.0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.name, self.number = QLabel(name, objectName="dim"), QLabel()
        self.name.setFixedWidth(68)
        self.number.setFixedWidth(40)
        self.number.setAlignment(Qt.AlignmentFlag.AlignRight)
        row.addWidget(self.name)
        row.addStretch(1)
        row.addWidget(self.number)

    def set(self, value):
        self.value = max(0.0, min(1.0, value))
        self.number.setText(f"{self.value * 100:.0f}%")
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        x, w, y = 74, self.width() - 74 - 46, self.height() // 2 - 2
        p.setBrush(QColor("#2a343e"))
        p.drawRoundedRect(x, y, w, 5, 2.5, 2.5)
        p.setBrush(QColor(RED if self.value <= 0.2 else AMBER if self.value <= 0.5 else TEAL))
        if self.value > 0:
            p.drawRoundedRect(x, y, max(5, int(w * self.value)), 5, 2.5, 2.5)


class Card(QFrame):
    def __init__(self, title):
        super().__init__(objectName="card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(12, 9, 12, 11)
        self.box.setSpacing(4)
        self.box.addWidget(QLabel(title, objectName="title"))
        self.bars = {}

    def label(self, name=None):
        widget = QLabel(objectName=name)
        widget.setWordWrap(True)
        widget.setTextFormat(Qt.TextFormat.PlainText)   # game text is never treated as markup
        self.box.addWidget(widget)
        return widget

    def set_bars(self, values):
        for name, value in values.items():
            if name not in self.bars:
                self.bars[name] = Bar(name)
                self.box.addWidget(self.bars[name])
            self.bars[name].set(value)
        for name, bar in self.bars.items():
            bar.setVisible(name in values)


def put(label, text, colour=None):
    """Set text, hiding the label when there is nothing to say."""
    label.setText(text)
    label.setVisible(bool(text))
    label.setStyleSheet(f"color: {colour};" if colour else "")


class Window(QWidget):
    def __init__(self, watcher, ledger, settings, demo=False):
        super().__init__(objectName="root")
        self.watcher, self.ledger, self.settings, self.demo = watcher, ledger, settings, demo
        self.last_tick = self.last_save = time.monotonic()
        self.seen = demo            # only auto-close after the game or launcher was there
        self.gone_since = self.game_gone_since = None
        self.deaths_seen, self.downs_seen = watcher.deaths, watcher.downs
        self.jump_from = None       # distance left when the current quantum jump was first seen
        self.logbook_at = 0.0
        self.place,self.place_since = "", time.monotonic()
        self.scanned = None         # past sessions, once the background read is done
        self.import_note = ""

        self.setWindowTitle("SC Companion" + (" (demo)" if demo else ""))
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(300)
        self._build()
        self.resize(350, 860)
        if settings.value("geometry") is not None:
            self.restoreGeometry(settings.value("geometry"))
        pinned = settings.value("pinned", True, type=bool)
        self.pin.setChecked(pinned)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, pinned)
        self.pin.toggled.connect(self._pin)

        self.logs_from = watcher.live
        self._read_old_logs()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(250)
        self.animating = QTimer(self)
        self.animating.timeout.connect(self.animate)
        self.animated_at = time.monotonic()
        self.motion.setChecked(settings.value("motion", True, type=bool))
        self._motion(self.motion.isChecked())
        self.motion.toggled.connect(self._motion)
        self.tick()

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)
        head = QHBoxLayout()
        self.state, self.player = QLabel(objectName="mid"), QLabel(objectName="dim")
        self.player.setTextFormat(Qt.TextFormat.PlainText)
        self.pin = QPushButton("On top", checkable=True)
        self.motion = QPushButton("Motion", checkable=True)
        self.motion.setToolTip("Animate the icons")
        self.logbook = QPushButton("Logbook", checkable=True)
        self.logbook.toggled.connect(lambda _on: self.tick())
        head.addWidget(self.state)
        head.addStretch(1)
        head.addWidget(self.player)
        outer.addLayout(head)
        buttons = QHBoxLayout()
        buttons.addWidget(self.logbook)
        buttons.addStretch(1)
        buttons.addWidget(self.motion)
        buttons.addWidget(self.pin)
        outer.addLayout(buttons)
        self.hint = QLabel(objectName="dim")
        self.hint.setWordWrap(True)
        outer.addWidget(self.hint)
        self.enter_pass = QPushButton("Enter passphrase…")
        self.enter_pass.clicked.connect(self._ask_passphrase)
        outer.addWidget(self.enter_pass)
        self.pick_game = QPushButton("Find game folder…")
        self.pick_game.clicked.connect(self._ask_game_folder)
        outer.addWidget(self.pick_game)
        self.turn_on = QPushButton("Turn on telemetry…")
        self.turn_on.clicked.connect(self._turn_on_telemetry)
        outer.addWidget(self.turn_on)

        scroll, body = QScrollArea(), QWidget(objectName="body")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        cards = QVBoxLayout(body)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(8)

        self.where = Card("Where you are")
        self.w_name, self.w_chain = self.where.label("big"), self.where.label("dim")
        self.w_law, self.w_zone = self.where.label(), self.where.label()
        self.w_time = self.where.label("dim")

        self.travel = Card("Quantum travel")
        self.t_icon = Icon("warp", 44)
        row, words = QHBoxLayout(), QVBoxLayout()
        self.t_dest, self.t_info = QLabel(objectName="mid"), QLabel(objectName="dim")
        for label in (self.t_dest, self.t_info):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            words.addWidget(label)
        row.addWidget(self.t_icon)
        row.addLayout(words, 1)
        self.travel.box.addLayout(row)

        self.combat = Card("Combat")
        row, side = QHBoxLayout(), QWidget()    # a widget, so a hidden alert can't upset the widths
        side.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        words = QVBoxLayout(side)
        words.setContentsMargins(0, 0, 0, 0)
        self.f_shields, self.f_icon = Shields(), Icon("warning", 30)
        self.f_alert, self.f_stores, self.f_guns = (
            QLabel(objectName="mid"), QLabel(), QLabel(objectName="dim"))
        alert = QHBoxLayout()
        alert.addWidget(self.f_icon)
        alert.addWidget(self.f_alert, 1)
        words.addLayout(alert)
        for label in (self.f_stores, self.f_guns):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            words.addWidget(label)
        row.addWidget(self.f_shields, 0, Qt.AlignmentFlag.AlignTop)
        row.addSpacing(6)
        row.addWidget(side, 1)
        self.combat.box.addLayout(row)

        self.ship = Card("Ship")
        self.s_name, self.s_info = self.ship.label("mid"), self.ship.label("dim")

        self.you = Card("You")
        self.y_doing, self.y_env = self.you.label("mid"), self.you.label("dim")
        self.y_crime, self.y_money = self.you.label(), self.you.label()
        tiles = QGridLayout()
        tiles.setContentsMargins(0, 2, 0, 2)
        self.tiles = {}
        for i, (key, kind, name) in enumerate((
                ("heart", "heart", "bpm"), ("drunk", "mug", "Drinks"),
                ("body", "thermometer", "Body"), ("outside", "thermometer", "Outside"),
                ("gravity", "gravity", "Gravity"), ("pressure", "pressure", "Pressure"),
                ("radiation", "radiation", "Radiation"))):
            self.tiles[key] = Tile(kind, name)
            tiles.addWidget(self.tiles[key], i // 4, i % 4)
        for col in range(4):
            tiles.setColumnStretch(col, 1)
        self.you.box.addLayout(tiles)

        self.contract = Card("Contract")
        self.c_title, self.c_goal = self.contract.label("mid"), self.contract.label()
        self.c_info = self.contract.label("dim")

        self.trail = Card("Recent places")
        self.trail_text = self.trail.label("dim")

        self.server = Card("Server")
        self.server_text = self.server.label("dim")

        self.records = Card("Records")
        grid = QGridLayout()
        grid.setVerticalSpacing(3)
        grid.setHorizontalSpacing(16)
        grid.setColumnStretch(0, 1)
        for col, text in ((1, "This session"), (2, "Best ever")):
            grid.addWidget(QLabel(text, objectName="dim"), 0, col, Qt.AlignmentFlag.AlignRight)
        self.record_rows = {}
        for i, (key, name, _) in enumerate(RECORDS):
            now_label, best, where = QLabel(), QLabel(), QLabel(objectName="small")
            where.setTextFormat(Qt.TextFormat.PlainText)
            grid.addWidget(QLabel(name), 2 * i + 1, 0)
            grid.addWidget(now_label, 2 * i + 1, 1, Qt.AlignmentFlag.AlignRight)
            grid.addWidget(best, 2 * i + 1, 2, Qt.AlignmentFlag.AlignRight)
            grid.addWidget(where, 2 * i + 2, 0, 1, 3)
            self.record_rows[key] = (now_label, best, where)
        self.records.box.addLayout(grid)
        self.mishaps = Card("Mishaps")
        self.mishap_text = self.mishaps.label()
        self.top_ships, self.top_places = Card("Favourite ships"), Card("Favourite places")
        self.ship_text, self.place_text = self.top_ships.label(), self.top_places.label()

        self.now_cards = [self.where, self.travel, self.combat, self.ship, self.you, self.contract,
                          self.trail, self.server]
        self.log_cards = [self.records, self.mishaps, self.top_ships, self.top_places]
        for card in self.now_cards + self.log_cards:
            cards.addWidget(card)
        cards.addStretch(1)
        self.moving_parts = [self.t_icon, self.f_icon, self.f_shields] + [
            tile.icon for tile in self.tiles.values()]

        times = Card("Playtime")        # outside the scroll area, so it is always visible
        grid = QGridLayout()
        grid.setVerticalSpacing(3)
        for col, text in ((1, "In the verse"), (2, "Game open")):
            grid.addWidget(QLabel(text, objectName="dim"), 0, col, Qt.AlignmentFlag.AlignRight)
        self.times = {}
        for row, name in ((1, "Session"), (2, "Total")):
            grid.addWidget(QLabel(name, objectName="dim"), row, 0)
            for col, kind in ((1, "verse"), (2, "client")):
                label = self.times[name, kind] = QLabel(objectName="mid")
                grid.addWidget(label, row, col, Qt.AlignmentFlag.AlignRight)
        times.box.addLayout(grid)
        row = QHBoxLayout()
        self.export_button = QPushButton("Export")
        self.export_button.clicked.connect(self._export)
        reset = QPushButton("Reset total…")
        reset.clicked.connect(self._reset)
        row.addWidget(self.export_button)
        row.addWidget(reset)
        row.addStretch(1)
        about = QPushButton("About")
        about.clicked.connect(self._about)
        row.addWidget(about)
        times.box.addLayout(row)
        outer.addWidget(times)

    # --- every quarter second ---
    def tick(self):
        now = time.monotonic()
        elapsed, self.last_tick = now - self.last_tick, now
        w = self.watcher
        view, contract, stale = w.current()
        running = w.game_running
        usable = view is not None and not stale and bool(view.state)
        in_verse = running and (view.in_verse if usable else w.log_in_verse)
        chain = " › ".join(view.places) if usable and in_verse else ""

        if w.live != self.logs_from:        # the game folder was picked or found since
            self.logs_from = w.live
            self._read_old_logs()
        if self.scanned is not None:
            sessions, self.scanned = self.scanned, None
            added = self.ledger.import_sessions(sessions)
            self.import_note = (f"Added {added} past sessions from the game's logs "
                                f"({hm(sum(s['client'] for s in sessions))})." if added else "")
        if chain and chain != self.place:
            self.place, self.place_since = chain, now
        if running and not w.old_widget_running:
            self.game_gone_since = None
            self.ledger.add(elapsed, in_verse, chain, view.ship if usable else "")
            deaths, downs = w.deaths, w.downs
            self.ledger.note(deaths - self.deaths_seen, view.uec if usable else 0, downs - self.downs_seen)
            self.deaths_seen, self.downs_seen = deaths, downs
            peak_g = w.take_peak_g()
            if usable and in_verse:
                self._keep_records(view, peak_g, chain or self.place)
            else:
                self.jump_from = None
            if now - self.last_save >= 30:
                self.ledger.save()
                self.last_save = now
        elif not running and self.ledger.session:
            # wait out a quick relaunch or a missed process scan before closing the session
            self.game_gone_since = self.game_gone_since or now
            if now - self.game_gone_since > 10:
                self.ledger.finish()
                self.game_gone_since = None
                self.place = ""

        self._show_status(running, usable, stale, view, in_verse)
        if self.logbook.isChecked():
            for card in self.now_cards:
                card.hide()
            if now - self.logbook_at >= 1 or self.records.isHidden():
                self.logbook_at = now
                self._show_logbook()
        else:
            for card in self.log_cards:
                card.hide()
            self._show_game(view if running else None, contract, now)
        self._show_times()
        self._auto_close(running or w.launcher_running, now)

    def animate(self):
        now = time.monotonic()
        elapsed, self.animated_at = now - self.animated_at, now
        for part in self.moving_parts:
            if part.isVisible():
                part.advance(min(elapsed, 0.2))

    def _keep_records(self, v, peak_g, place):
        record = self.ledger.record
        jumping = v.qt_state == "Traveling"
        if v.speed is not None and not jumping:     # quantum speed would drown out real flying
            record("speed", v.speed, v.ship)
        if peak_g:
            record("g", peak_g, v.ship)
        if v.heart:
            record("heart", v.heart, place)
        if v.drunk:
            record("drunk", v.drunk, place)
        if v.temp is not None and place:
            record("hottest", v.temp, place)
            record("coldest", v.temp, place)
        if jumping and v.qt_distance is not None:
            self.jump_from = max(self.jump_from or 0, v.qt_distance)
            if self.jump_from > v.qt_distance:      # only distance really covered counts
                record("jump", self.jump_from - v.qt_distance, v.qt_dest and f"To {v.qt_dest}")
        elif not jumping:
            self.jump_from = None

    def _show_logbook(self):
        life, session = self.ledger.lifetime(), self.ledger.session or {}
        mine = session.get("records", {})
        for key, _, write in RECORDS:
            now_label, best, where = self.record_rows[key]
            entry, top = mine.get(key), life["records"].get(key)
            now_label.setText(write(entry[0]) if entry else "–")
            best.setText(write(top[0]) if top else "–")
            best.setStyleSheet(f"color: {TEAL};" if top and entry and entry[0] == top[0] else "")
            put(where, short_place(top[1]) if top and top[1] else "")
        put(self.mishap_text,
            f"This session: {session.get('deaths', 0)} deaths, {session.get('downs', 0)} times downed\n"
            f"All time: {life['deaths']} deaths, {life['downs']} times downed")
        for label, key in ((self.ship_text, "ships"), (self.place_text, "places")):
            top = sorted(life[key].items(), key=lambda kv: -kv[1])[:6]
            put(label, "\n".join(f"{hm(secs)}  {short_place(name)}" for name, secs in top)
                or "Nothing recorded yet")
        for card in self.log_cards:
            card.show()

    def _show_status(self, running, usable, stale, view, in_verse):
        w = self.watcher
        if not running:
            text, colour = ("Launcher open", AMBER) if w.launcher_running else ("Game not running", DIM)
        elif stale:
            text, colour = "No fresh data", AMBER
        elif usable and view.state == "loading":
            text, colour = "Loading", AMBER
        elif in_verse:
            text, colour = "In the verse", GREEN
        elif usable and view.state == "game":
            text, colour = "Arena Commander", TEAL
        else:
            text, colour = "Menu or queue", AMBER
        put(self.state, text, colour)
        put(self.player, view.player if view else "")

        hint = ""
        if w.old_widget_running:
            hint = "The old SC Tracker is running, so it is counting the time. Close it to count here."
        elif not self.demo and w.live == tel.NOT_FOUND:
            hint = "Couldn't find Star Citizen. Pick its LIVE folder" + (
                "." if WINDOWS else " or its Wine prefix.")
        elif not w.enabled_in_cfg:
            hint = "Telemetry is off in the game, so only playtime works."
        elif running and w.status == tel.NO_PASS:
            hint = "No telemetry passphrase yet. In the game: Options > Comms, FOIP, VR & Head Tracking."
        elif running and w.status == tel.REJECTED:
            hint = "The game refused the passphrase. Copy it again from Options > Comms, FOIP, VR & Head Tracking."
        elif running and w.status in (tel.UNREACHABLE, tel.CONNECTING):
            hint = "Waiting for the game's telemetry. Playtime is counting from the game log."
        put(self.hint, hint or self.import_note)
        self.pick_game.setVisible(not self.demo and w.live == tel.NOT_FOUND)
        self.turn_on.setVisible(w.live != tel.NOT_FOUND and not w.enabled_in_cfg)
        self.enter_pass.setVisible(running and w.status in (tel.NO_PASS, tel.REJECTED))

    def _show_game(self, v, contract, now):
        in_game = v is not None and v.state == "game"
        session = self.ledger.session

        self.where.setVisible(in_game)
        if in_game:
            last = self.place.split(" › ") if self.place else []
            places = v.places or last
            put(self.w_name, places[-1] if places else "Unknown location")
            put(self.w_chain, " › ".join(places[:-1]))
            put(self.w_law, f"Law: {v.law}" if v.law else "No jurisdiction")
            put(self.w_zone, "Armistice zone" if v.armistice else "No armistice", GREEN if v.armistice else AMBER)
            if v.places:
                put(self.w_time, f"Here for {clock(now - self.place_since)}")
            else:
                put(self.w_time, "Last known place; the game isn't reporting one now" if places else "")

        travelling = in_game and v.qt_state in ("Aligning", "Traveling", "Cooldown")
        self.travel.setVisible(travelling)
        if travelling:
            put(self.t_dest, f"To {v.qt_dest}" if v.qt_dest else v.qt_state)
            bits = []
            if v.qt_state == "Aligning":
                bits.append(f"Aligning {v.qt_progress * 100:.0f}%")
            if v.qt_eta is not None:
                bits.append(f"{clock(v.qt_eta)} to go")
            if v.qt_distance is not None:
                bits.append(distance(v.qt_distance))
            put(self.t_info, " · ".join(bits))
            self.t_icon.set(1.0 if v.qt_state == "Traveling" else
                            0.6 * v.qt_progress if v.qt_state == "Aligning" else 0.0)

        fighting = in_game and bool(v.weapons or v.shields or v.missile or v.hit)
        self.combat.setVisible(fighting)
        if fighting:
            alert = "Missile incoming" if v.missile else "Taking hits" if v.hit else ""
            put(self.f_alert, alert, RED)
            self.f_icon.set(1 if alert else 0)
            self.f_icon.setVisible(bool(alert))
            self.f_shields.set(v.shields)
            self.f_shields.setVisible(bool(v.shields))
            stores = [f"{n} {what}" for n, what in ((v.decoys, "decoys"), (v.noise, "noise")) if n is not None]
            put(self.f_stores, " · ".join(stores),
                RED if 0 in (v.decoys, v.noise) else None)
            guns = {}
            for name, ready, powered in v.weapons:
                count = guns.setdefault(name, [0, 0, 0])
                count[0] += 1
                count[1] += ready
                count[2] += powered
            lines = []
            for name, (total, ready, powered) in list(guns.items())[:6]:
                state = "ready" if ready == total else "no power" if not powered else (
                    f"{ready} of {total} ready" if ready else "not ready")
                lines.append(f"{name}{f' ×{total}' if total > 1 else ''}: {state}")
            put(self.f_guns, "\n".join(lines))

        self.ship.setVisible(in_game and bool(v.ship))
        if in_game and v.ship:
            put(self.s_name, v.ship)
            bits = list(v.ship_notes)
            if v.speed is not None and "Landed" not in bits:
                bits.append(velocity(v.speed))
            if v.altitude is not None:
                bits.append(f"{distance(v.altitude)} altitude")
            put(self.s_info, " · ".join(bits))
            self.ship.set_bars(v.fuel)

        self.you.setVisible(in_game)
        if in_game:
            put(self.y_doing, " · ".join(x for x in (v.moving, v.operator) if x and x != "Inactive"))
            put(self.y_env, "" if v.breathable is None else
                "Breathable air" if v.breathable else "No breathable air outside")
            for key, value, text in (
                    ("heart", v.heart, "{:.0f}"), ("body", v.body_temp, "{:.1f}°"),
                    ("outside", v.temp, "{:.0f}°"), ("gravity", v.gravity, "{:.2f} G"),
                    ("pressure", v.pressure, "{:.2f} atm"), ("radiation", v.radiation, "{:.1f}"),
                    ("drunk", v.drunk, DRUNK[max(0, min(3, v.drunk or 0))])):
                self.tiles[key].set(value, text)
            put(self.y_crime, f"CrimeStat {v.crime}" if v.crime else "", RED)
            money = f"{v.uec:,} aUEC" if v.uec else ""
            change = session["uec_end"] - session["uec_start"] if session else 0
            if money and change:
                money += f"  ({change:+,} this session)"
            put(self.y_money, money)
            self.you.set_bars(v.vitals)

        self.contract.setVisible(in_game and contract is not None)
        if in_game and contract is not None:
            put(self.c_title, contract.title)
            put(self.c_goal, contract.current_objective.text)
            bits = [contract.giver_name] if contract.giver_name else []
            if contract.objectives_total:
                bits.append(f"{contract.objectives_completed} of {contract.objectives_total} done")
            if contract.HasField("ends_at_unix_ms"):
                bits.append(f"{clock(contract.ends_at_unix_ms / 1000 - time.time())} left")
            put(self.c_info, " · ".join(bits))

        trail = session["trail"] if session else []
        self.trail.setVisible(len(trail) > 1)
        if len(trail) > 1:
            put(self.trail_text, "\n".join(
                f"{time.strftime('%H:%M', time.localtime(at))}  {short_place(place)}"
                for at, place in reversed(trail[-6:-1])))

        bits = []
        if in_game:
            if v.shard:
                bits.append(v.shard)
            if v.server_fps is not None:
                bits.append(f"server {v.server_fps:.0f} fps")
            if v.ping is not None:
                bits.append(f"{v.ping:.0f} ms")
            if v.fps is not None:
                bits.append(f"you {v.fps:.0f} fps")
        self.server.setVisible(bool(bits))
        put(self.server_text, " · ".join(bits))

    def _show_times(self):
        s = self.ledger.session or {"client": 0, "verse": 0}
        self.times["Session", "client"].setText(hms(s["client"]))
        self.times["Session", "verse"].setText(hms(s["verse"]))
        self.times["Total", "client"].setText(hm(self.ledger.client))
        self.times["Total", "verse"].setText(hm(self.ledger.verse))

    def _auto_close(self, present, now):
        if present:
            self.seen, self.gone_since = True, None
        elif self.seen:
            self.gone_since = self.gone_since or now
            if now - self.gone_since > 15:
                self.close()

    # --- buttons ---
    def _motion(self, on):
        self.settings.setValue("motion", on)
        if on:
            self.animating.start(50)    # 20 a second: smooth enough, and cheap beside the game
        else:
            self.animating.stop()

    def _pin(self, on):
        self.settings.setValue("pinned", on)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
        self.show()     # changing a window flag hides the window

    def _read_old_logs(self):
        """First run only: rebuild past sessions from the game's logs, off the UI thread."""
        w = self.watcher
        if self.demo or w.live == tel.NOT_FOUND or not self.ledger.needs_import:
            return
        self.import_note = "Reading past sessions from the game's logs…"

        def work():
            self.scanned = history.scan(w.live, w.game_running)
        threading.Thread(target=work, daemon=True).start()

    def _ask_game_folder(self):
        picked = QFileDialog.getExistingDirectory(
            self, "Star Citizen's LIVE folder" + ("" if WINDOWS else " or Wine prefix"))
        if not picked:
            return
        live = tel.live_folder(picked)
        if live is None:
            QMessageBox.warning(self, "Find game folder", "Star Citizen isn't in that folder.")
            return
        tel.save_live(live, self.watcher.config_dir)
        self.watcher.live = live

    def _turn_on_telemetry(self):
        live = self.watcher.live
        answer = QMessageBox.question(
            self, "Turn on telemetry", f"Add this line to {live / 'user.cfg'}?\n\n{tel.ENABLE_LINE}\n\n"
            "It lets programs on this computer that know your passphrase read live game data. "
            "The old file is kept beside it. Restart the game afterwards.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            tel.enable_telemetry(live)
        except OSError as error:
            QMessageBox.warning(self, "Turn on telemetry",
                                f"Couldn't change the file: {error}\n\nAdd the line by hand instead.")

    def _about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About SC Companion")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(ABOUT.format(version=VERSION, share=self.ledger.dir, config=self.watcher.config_dir,
                                 url=URL + "/issues" if URL else "whoever gave you this copy"))
        licences = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "LICENCES.txt"
        if licences.exists():
            box.setDetailedText(licences.read_text(encoding="utf-8"))
        box.exec()

    def _ask_passphrase(self):
        text, ok = QInputDialog.getText(
            self, "Telemetry passphrase", "Paste it from Options > Comms, FOIP, VR & Head Tracking:",
            QLineEdit.EchoMode.Password)
        if ok and not tel.save_passphrase(text, self.watcher.config_dir):
            QMessageBox.warning(self, "Telemetry passphrase",
                                "That isn't a usable passphrase: plain characters only, 128 at most.")

    def _export(self):
        folder = self.ledger.dir if self.demo else Path.home()
        path = folder / time.strftime("sc_playtime_%Y-%m-%d_%H-%M-%S.txt")
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(report(self.ledger))
            self.export_button.setText("Exported")
            self.export_button.setToolTip(str(path))
        except OSError as error:
            self.export_button.setText("Export failed")
            self.export_button.setToolTip(str(error))
        QTimer.singleShot(2500, lambda: self.export_button.setText("Export"))

    def _reset(self):
        answer = QMessageBox.question(
            self, "Reset total", f"Set the total playtime ({hm(self.ledger.client)}) back to zero?\n"
            "A copy of the old total and your session history are kept.")
        if answer == QMessageBox.StandardButton.Yes:
            self.ledger.reset()

    def closeEvent(self, event):
        self.timer.stop()
        self.animating.stop()
        self.settings.setValue("geometry", self.saveGeometry())
        if not self.watcher.old_widget_running:
            # still playing: leave the session open so a restart continues it
            if self.watcher.game_running:
                self.ledger.save()
            else:
                self.ledger.finish()
        self.watcher.stop()
        event.accept()


def make_window(demo=False):
    if demo:
        import mock_game
        share = Path(tempfile.mkdtemp(prefix="sc-companion-demo-"))
        server, addr = mock_game.serve()
        watcher = tel.Watcher(addr=addr, config_dir=share, assume_running=True,
                              passphrase=mock_game.PASSPHRASE)
        watcher.server = server     # keep it alive
        settings = QSettings(str(share / "window.ini"), QSettings.Format.IniFormat)
    else:
        share, watcher = SHARE, tel.Watcher()
        settings = QSettings(str(tel.CONFIG_DIR / "window.ini"), QSettings.Format.IniFormat)
    watcher.start()
    return Window(watcher, Ledger(share), settings, demo)


def main():
    parser = argparse.ArgumentParser(description="Star Citizen side window")
    parser.add_argument("--demo", action="store_true", help="show made-up data; touches no real files")
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName("sc-companion")
    app.setWindowIcon(QIcon(QPixmap.fromImage(app_image())))
    demo = args.demo or args.self_test
    lock = QLockFile(str(LOCK_DIR / "sc-companion.lock"))
    lock.setStaleLockTime(0)
    if not demo and not lock.tryLock(100):
        QMessageBox.information(None, "SC Companion", "SC Companion is already running.")
        sys.exit(1)
    window = make_window(demo)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: window.close())   # so a logout still saves
    window.show()
    if args.self_test:
        sys.exit(self_test(app, window))
    sys.exit(app.exec())


def self_test(app, window):
    """For checking a finished build: 0 once demo data has come through the real connection code."""
    end = time.monotonic() + 30
    while time.monotonic() < end and window.w_name.text() != "Seraphim Station":
        app.processEvents()
        time.sleep(0.02)
    passed = window.w_name.text() == "Seraphim Station"
    window.close()
    return 0 if passed else 1


if __name__ == "__main__":
    main()
