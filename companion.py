#!/usr/bin/python3
"""Star Citizen side window: where you are, ship, vitals, contract and playtime.

  companion.py          normal use; closes itself after the game and launcher are gone
  companion.py --demo   made-up data, nothing read from or written to the real files

Unofficial fan tool; not endorsed or supported by RSI or Cloud Imperium Games.
"""
import argparse
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

# Native Wayland gives a window no way to stay on top or restore its position; XWayland does.
if os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QLockFile, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
                             QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider,
                             QSystemTrayIcon, QVBoxLayout, QWidget)

import focus
import history
import telemetry as tel
from icons import AMBER, DIM, GREEN, RED, TEAL, Boost, Graph, Guns, Icon, Shields, app_image, level_colour
from places import LOCK_DIR, SHARE, WINDOWS
from playtime import Ledger, hm, hms, report

try:
    from build_info import URL, VERSION     # written by build.py
except ImportError:
    URL, VERSION = "", "from source"

ABOUT = """SC Companion {version}

An unofficial, independent fan tool. Not endorsed or supported by Roberts Space Industries or \
Cloud Imperium Games.

It reads Star Citizen's local telemetry, the game's logs and user.cfg, the telemetry passphrase in your \
game profile, which programs are running, and which window is in front. It changes user.cfg only if you \
agree. It never sends game actions, and nothing leaves this computer.

It keeps your playtime, places, ships, records and aUEC balance in:
{share}
{totals}
and its settings in:
{config}
Delete those to remove them. Exported reports and the copy of your old user.cfg stay where they were made.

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
QPushButton { background: #232c35; border: none; border-radius: 5px; padding: 5px 8px; }
QPushButton:hover { background: #2e3a45; }
QPushButton:checked { color: #5cc8d6; }
QScrollBar:vertical { background: transparent; width: 6px; }
QScrollBar::handle:vertical { background: #2e3a45; border-radius: 3px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""
# added to STYLE when see-through; the grey text is lighter to stay readable
CLEAR_STYLE = """
QWidget#root, QWidget#body, QScrollArea { background: transparent; }
QFrame#card { background: rgba(26, 33, 40, SOLID%); }
QLabel#title, QLabel#dim, QLabel#small { color: #b9c5d0; }
"""
# and over the game, where only the cards have a background
FLOAT_STYLE = "QFrame#card, QFrame#head { background: rgba(17, 22, 27, SOLID%); border-radius: 8px; }"
WIDTH, NARROWEST = 350, 340     # at 100% text size
SIZES = (80, 90, 100, 110, 125, 140, 160)       # text sizes to choose from, in percent
SHRINK_AFTER = 3    # seconds before the window gets shorter, so it doesn't jump about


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


def scale_px(style, z):
    """Multiply every pixel size in a style sheet by z ("10px" at 1.5 becomes "15px")."""
    pieces = style.split("px")
    for i, piece in enumerate(pieces[:-1]):
        before = piece.rstrip("0123456789")
        if before != piece:
            pieces[i] = before + str(int(int(piece[len(before):]) * z))
    return "px".join(pieces)


def velocity(v):
    return f"{v:,.0f} m/s" if v < 1e5 else f"{distance(v)}/s"


REQUEST = LOCK_DIR / "sc-companion.request"     # how a second start talks to the running one

# which cards the live page shows first, by what is going on
ORDER = {"danger": "combat ship you travel where contract trail",
         "hurt": "you where combat ship travel contract trail",
         "travel": "travel ship where contract you combat trail",
         "flying": "where combat ship contract you travel trail",
         "parked": "where ship contract you travel combat trail",
         "foot": "where you contract ship travel combat trail"}
DANGER_HOLD = 15    # seconds the combat card stays first after the last hit or missile warning

PERF_SPAN = 300     # seconds of frame rates the performance page looks back over
RECENT = 5          # seconds the colours at the top go by, so one hitch doesn't make them flicker
FPS_LIMITS, SERVER_LIMITS = (45, 30), (10, 5)       # below these, frame rates turn yellow, then red


def rate_colour(fps, limits):
    if fps is None or fps >= limits[0]:
        return None
    return AMBER if fps >= limits[1] else RED


def held_back_by(v):
    """What most likely sets the frame rate: whatever is busy for nearly the whole frame."""
    if not v.frame_ms:
        return ""
    # the graphics card goes first: the game doesn't say whether render thread time includes waiting for it
    for name, ms in (("graphics card", v.gpu_ms), ("processor (main thread)", v.main_ms),
                     ("processor (render thread)", v.render_ms)):
        if ms and ms >= 0.85 * v.frame_ms:
            return f"Likely held back by: {name}"
    if v.gpu_ms is None:
        return "Not held back by the processor"
    return "Nothing is flat out, so probably a frame limit or V-Sync"


def mean_and_lowest(values):
    return f"Last 5 minutes: average {sum(values) / len(values):.0f}, lowest {min(values):.0f}" if values else ""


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
    """Name, thin bar, percentage. Amber at 50% or less, red at 20% or less.

    With full_is_bad, amber from 85% and red from 95% instead.
    """

    def __init__(self, name, full_is_bad=False):
        super().__init__()
        self.value, self.full_is_bad = 0.0, full_is_bad
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.name, self.number = QLabel(name, objectName="dim"), QLabel()
        self.number.setAlignment(Qt.AlignmentFlag.AlignRight)
        row.addWidget(self.name)
        row.addStretch(1)
        row.addWidget(self.number)
        self.zoom(1)

    def zoom(self, z):
        self.z = z
        self.name.setFixedWidth(int(68 * z))
        self.number.setFixedWidth(int(40 * z))

    def set(self, value):
        self.value = max(0.0, min(1.0, value))
        self.number.setText(f"{self.value * 100:.0f}%")
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.scale(self.z, self.z)
        x, w, y = 74, int(self.width() / self.z) - 74 - 46, int(self.height() / self.z) // 2 - 2
        p.setBrush(QColor("#2a343e"))
        p.drawRoundedRect(x, y, w, 5, 2.5, 2.5)
        colour = level_colour(self.value)
        if self.full_is_bad:
            colour = AMBER if self.value >= 0.85 else TEAL
            if self.value >= 0.95:
                colour = RED
        p.setBrush(QColor(colour))
        if self.value > 0:
            p.drawRoundedRect(x, y, max(5, int(w * self.value)), 5, 2.5, 2.5)


class Card(QFrame):
    def __init__(self, title, picture=None):
        """With a picture, that goes at the top right and the title and labels left of it."""
        super().__init__(objectName="card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(12, 9, 12, 11)
        self.box.setSpacing(4)
        self.words = self.box           # where the title and the labels go
        if picture:
            row, self.words = QHBoxLayout(), QVBoxLayout()
            self.words.setSpacing(4)
            row.addLayout(self.words, 1)
            row.addWidget(picture, 0, Qt.AlignmentFlag.AlignTop)
            self.box.addLayout(row)
        self.words.addWidget(QLabel(title, objectName="title"))
        if picture:
            self.words.addStretch(1)    # stays last: labels go in above it
        self.bars = {}

    def label(self, name=None):
        widget = QLabel(objectName=name)
        widget.setWordWrap(True)
        widget.setMinimumWidth(1)       # a long unbroken name must not push the cards out of the window
        widget.setTextFormat(Qt.TextFormat.PlainText)   # game text is never treated as markup
        if self.words is self.box:
            self.box.addWidget(widget)
        else:
            self.words.insertWidget(self.words.count() - 1, widget)
        return widget

    def set_bars(self, values):
        for name, value in values.items():
            if name not in self.bars:
                self.bars[name] = Bar(name)
                self.bars[name].zoom(self.window().z)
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
    temp_dir = None     # the --demo window's own folder, removed when it closes

    def __init__(self, watcher, ledger, settings, demo=False):
        super().__init__(objectName="root")
        self.watcher, self.ledger, self.settings, self.demo = watcher, ledger, settings, demo
        self.last_tick = self.last_save = time.monotonic()
        self.seen = demo            # only auto-close after the game or launcher was there
        self.gone_since = self.game_gone_since = None
        self.deaths_seen, self.downs_seen = watcher.deaths, watcher.downs
        self.jump_from = None       # distance left when the current quantum jump was first seen
        self.danger_until = 0.0
        self.boost_ship = ""        # the last ship seen with boost in reserve
        self.order = None           # the live page's current card order
        self.floating = False       # over the game: no frame, no buttons, see-through
        self.normal_geometry = self.anchor = None
        self.z, self.fitted_at = 1.0, 0.0
        self.front = None           # tells whether the game has focus
        self.logbook_at = 0.0
        self.samples = deque()      # (when, your fps, server fps or None), one a second while in game
        self.place,self.place_since = "", time.monotonic()
        self.scanned = None         # past sessions, once the background read is done
        self.import_note = ""

        self.setWindowTitle("SC Companion" + (" (demo)" if demo else ""))
        self.setStyleSheet(STYLE)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)  # can't be changed later; see paintEvent
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)  # it must never take focus from the game
        self.setMinimumWidth(NARROWEST)
        self.text_size = settings.value("text-size", 100, type=int)
        if self.text_size not in SIZES:
            self.text_size = 100
        self._build()
        self.resize(WIDTH, 600)
        if settings.value("geometry") is not None:
            self.restoreGeometry(settings.value("geometry"))
        pinned = settings.value("pinned", True, type=bool)
        self.pin.setChecked(pinned)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, pinned)
        self.solid.setValue(settings.value("solid", 75, type=int))
        self.pin.toggled.connect(self._pin)
        self.overlay.setChecked(settings.value("overlay", True, type=bool))
        self.overlay.toggled.connect(self._overlay)
        self.solid.valueChanged.connect(self._solid)
        if WINDOWS or QGuiApplication.platformName() == "xcb":
            self.front = focus.watcher()
        self._restyle()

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
        self._build_tray()
        self.tick()

    def _build_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QIcon(QPixmap.fromImage(app_image())), self)
        self.tray.setToolTip("SC Companion: click for on top or not")
        self.tray_menu = QMenu()
        self.tray_menu.addAction("On top or not", self.pin.toggle)
        self.tray_menu.addAction("Overlay or not", self.overlay.toggle)
        self.tray_menu.addAction("Close", self.close)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(
            lambda why: self.pin.toggle() if why == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()

    def _take_request(self):
        """What a second start of the program asked for; see ask_running()."""
        if self.demo:
            return
        try:
            wanted = REQUEST.read_text(encoding="utf-8")
            REQUEST.unlink()
        except (OSError, UnicodeDecodeError):
            return
        if wanted == "toggle":
            self.pin.toggle()
        elif wanted == "show":
            self.raise_()
            self.activateWindow()

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QVBoxLayout.SizeConstraint.SetNoConstraint)     # _fit() sets the size
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)
        self.head = QFrame(objectName="head")
        self.head_box = QVBoxLayout(self.head)
        self.head_box.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        self.state, self.player = QLabel(objectName="mid"), QLabel(objectName="dim")
        self.player.setTextFormat(Qt.TextFormat.PlainText)
        self.fps = QLabel(objectName="dim")
        self.fps.setToolTip("Your frame rate; the Performance page has the rest")
        head.addWidget(self.state)
        head.addStretch(1)
        head.addWidget(self.fps)
        self.trouble = QLabel()     # server and connection, only when bad
        head.addWidget(self.trouble)
        head.addStretch(1)
        head.addWidget(self.player)
        self.head_box.addLayout(head)
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.logbook = QPushButton("Logbook", checkable=True)
        self.performance = QPushButton("Performance", checkable=True)
        self.options = QPushButton("Options", checkable=True)
        self.page_buttons = (self.logbook, self.performance, self.options)
        for button in self.page_buttons:
            button.toggled.connect(lambda on, button=button: self._turn_page(button, on))
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.pin = QPushButton("On top", checkable=True)
        self.pin.setToolTip("See-through and above other windows. While you are in the game it floats over it; "
                            "switch away from the game to click, move or resize it. "
                            "To keep it a normal window, turn off Overlay in Options.")
        buttons.addWidget(self.pin)
        self.head_box.addLayout(buttons)
        outer.addWidget(self.head)
        self.hint = QLabel(objectName="dim")
        self.hint.setWordWrap(True)
        self.head_box.addWidget(self.hint)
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
        scroll.setMinimumHeight(1)
        outer.addWidget(scroll, 1)
        cards = QVBoxLayout(body)
        self.scroll, self.card_box = scroll, cards
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(8)

        self.where = Card("Where")
        self.w_name, self.w_chain = self.where.label("big"), self.where.label("dim")
        self.w_zone, self.w_time = self.where.label(), self.where.label("dim")

        self.travel = Card("Quantum travel")
        self.t_icon = Icon("warp", 44)
        row, words = QHBoxLayout(), QVBoxLayout()
        self.t_dest, self.t_info = QLabel(objectName="mid"), QLabel(objectName="dim")
        for label in (self.t_dest, self.t_info):
            label.setWordWrap(True)
            label.setMinimumWidth(1)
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
        self.f_alert = QLabel(objectName="mid")
        alert = QHBoxLayout()
        alert.addWidget(self.f_icon)
        alert.addWidget(self.f_alert, 1)
        words.addLayout(alert)
        self.f_missiles, missiles = QWidget(), QHBoxLayout()
        self.f_missiles.setLayout(missiles)
        missiles.setContentsMargins(0, 0, 0, 0)
        missiles.addWidget(Icon("missile", 18))
        missiles.addWidget(QLabel("Missile mode", objectName="mid"), 1)
        self.f_missiles.setToolTip("The game doesn't send which missiles you carry, how many, or their lock.")
        words.addWidget(self.f_missiles)
        stores = QHBoxLayout()
        self.f_stores = {}
        for kind, name in (("decoy", "decoys"), ("noise", "noise")):
            icon, label = Icon(kind, 18), QLabel()
            stores.addWidget(icon)
            stores.addWidget(label)
            stores.addSpacing(8)
            self.f_stores[kind] = (icon, label, name)
        stores.addStretch(1)
        words.addLayout(stores)
        self.f_guns = Guns()
        self.f_guns.setToolTip("Filled: ready. Yellow ring: not ready. Grey ring: no power, or other weapons selected.")
        words.addWidget(self.f_guns)
        words.addStretch(1)
        row.addWidget(self.f_shields, 0, Qt.AlignmentFlag.AlignTop)
        row.addSpacing(6)
        row.addWidget(side, 1)
        self.combat.box.addLayout(row)

        self.s_boost = Boost()
        self.s_boost.setToolTip("Boost left. Pulses red while boost is locked out.")
        self.ship = Card("Ship", self.s_boost)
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
        self.tile_grid, self.tiles_shown = tiles, None
        for col in range(4):
            tiles.setColumnStretch(col, 1)
        self.you.box.addLayout(tiles)

        self.contract = Card("Contract")
        self.c_title, self.c_goal = self.contract.label("mid"), self.contract.label()
        self.c_info = self.contract.label("dim")

        self.trail = Card("Recent places")
        self.trail_text = self.trail.label("dim")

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
                          self.trail]
        self.log_cards = [self.records, self.mishaps, self.top_ships, self.top_places]
        self._build_performance()
        self._build_options()
        for card in self.now_cards + self.log_cards + self.perf_cards + self.option_cards:
            cards.addWidget(card)
        cards.addStretch(1)
        self.moving_parts = [self.t_icon, self.f_icon, self.f_shields, self.s_boost] + [
            tile.icon for tile in self.tiles.values()]

        times = Card("Playtime")        # outside the scroll area, so it is always visible
        grid = QGridLayout()
        grid.setVerticalSpacing(3)
        for col, text in ((1, "In the verse"), (2, "Arena"), (3, "Game open")):
            grid.addWidget(QLabel(text, objectName="dim"), 0, col, Qt.AlignmentFlag.AlignRight)
        self.times = {}
        for row, name in ((1, "Session"), (2, "Total")):
            grid.addWidget(QLabel(name, objectName="dim"), row, 0)
            for col, kind in ((1, "verse"), (2, "arena"), (3, "client")):
                label = self.times[name, kind] = QLabel(objectName="mid")
                grid.addWidget(label, row, col, Qt.AlignmentFlag.AlignRight)
        times.box.addLayout(grid)
        self.playtime = times
        outer.addWidget(times)

    def _build_options(self):
        window, files = Card("Window"), Card("Playtime and app")
        self.solid = QSlider(Qt.Orientation.Horizontal)
        self.solid.setRange(10, 100)
        self.solid.setToolTip("How solid the background is while On top is on")
        row = QHBoxLayout()
        for part in (QLabel("See-through", objectName="dim"), self.solid, QLabel("Solid", objectName="dim")):
            row.addWidget(part)
        window.box.addLayout(row)
        self.size_text, row = QLabel(f"Text size {self.text_size}%", objectName="dim"), QHBoxLayout()
        self.smaller, self.bigger = QPushButton("Smaller"), QPushButton("Bigger")
        self.smaller.clicked.connect(lambda: self._resize_text(-1))
        self.bigger.clicked.connect(lambda: self._resize_text(1))
        row.addWidget(self.size_text)
        row.addStretch(1)
        row.addWidget(self.smaller)
        row.addWidget(self.bigger)
        window.box.addLayout(row)
        self.motion = QPushButton("Motion", checkable=True)
        self.motion.setToolTip("Animate the icons")
        self.overlay = QPushButton("Overlay", checkable=True)
        self.overlay.setToolTip("While On top is on and you are in the game, float over it without buttons. "
                                "Turn this off to keep a normal window on top, such as on a second screen.")
        self.export_button, self.reset_button = QPushButton("Export"), QPushButton("Reset total…")
        self.about_button = QPushButton("About")
        self.export_button.clicked.connect(self._export)
        self.reset_button.clicked.connect(self._reset)
        self.about_button.clicked.connect(self._about)
        for card, buttons in ((window, (self.overlay, self.motion)),
                              (files, (self.export_button, self.reset_button, self.about_button))):
            row = QHBoxLayout()
            for button in buttons:
                row.addWidget(button)
            row.addStretch(1)
            card.box.addLayout(row)
        self.option_cards = [window, files]

    def _build_performance(self):
        self.p_none = Card("Performance")
        self.p_why = self.p_none.label()
        self.p_turn_on = QPushButton("Turn on performance data…")
        self.p_turn_on.clicked.connect(self._turn_on_telemetry)
        self.p_none.box.addWidget(self.p_turn_on)

        self.p_game, self.p_server = Card("Your game"), Card("Server")
        self.p_fps, self.p_frame = self.p_game.label("big"), self.p_game.label("dim")
        self.p_graph, self.p_server_graph = Graph(PERF_SPAN), Graph(PERF_SPAN)
        self.p_game.box.addWidget(self.p_graph)
        self.p_recent, self.p_limit = self.p_game.label("dim"), self.p_game.label()
        self.p_server_fps, self.p_server_info = self.p_server.label("big"), self.p_server.label("dim")
        self.p_server.box.addWidget(self.p_server_graph)
        self.p_server_recent, self.p_shard = self.p_server.label("dim"), self.p_server.label("dim")

        self.p_net = Card("Connection")
        self.p_ping, self.p_traffic = self.p_net.label("mid"), self.p_net.label("dim")
        self.p_memory = Card("Video memory")
        self.p_vram, self.p_vram_text = Bar("In use", full_is_bad=True), self.p_memory.label("dim")
        self.p_memory.box.addWidget(self.p_vram)
        self.perf_cards = [self.p_none, self.p_game, self.p_server, self.p_net, self.p_memory]

    # --- every quarter second ---
    def tick(self):
        self._take_request()
        now = time.monotonic()
        elapsed, self.last_tick = now - self.last_tick, now
        w = self.watcher
        view, contract, stale = w.current()
        running = w.game_running
        usable = view is not None and not stale and bool(view.state)
        in_verse = running and (view.in_verse if usable else w.log_in_verse)
        in_arena = running and (view.in_arena if usable else w.log_in_arena)
        chain = " › ".join(view.places) if usable and in_verse else ""

        self._check_old_logs()
        self._note_place(chain, now)
        live = view if running and usable else None
        if running:
            self._count(live, elapsed, now, in_verse, in_arena, chain)
        else:
            self._close_session(now)
        if live:
            self._sample(live, now)

        self._show_status(running, stale, view, live, in_verse, in_arena)
        self._show_page(view if running else None, live, contract, now)
        self._show_times()
        self._float_if_over_game()
        QTimer.singleShot(0, self._fit)     # once the cards shown or hidden above have settled
        self._auto_close(running or w.launcher_running, now)

    def _note_place(self, chain, now):
        if chain and chain != self.place:
            self.place, self.place_since = chain, now

    def _float_if_over_game(self):
        over_game = (self.pin.isChecked() and self.overlay.isChecked()
                     and self.front is not None and self.front.in_front())
        if over_game != self.floating:
            self._float(over_game)

    def _check_old_logs(self):
        if self.watcher.live != self.logs_from:     # the game folder was picked or found since
            self.logs_from = self.watcher.live
            self._read_old_logs()
        if self.scanned is None:
            return
        sessions, self.scanned = self.scanned, None
        self.ledger.import_arena(sessions)
        added = self.ledger.import_sessions(sessions)
        self.import_note = (f"Added {added} past sessions from the game's logs "
                            f"({hm(sum(s['client'] for s in sessions))})." if added else "")

    def _count(self, v, elapsed, now, in_verse, in_arena, chain):
        """Add the time since the last tick, and what happened in it. `v` is None without telemetry."""
        w = self.watcher
        if w.old_widget_running:
            return
        self.game_gone_since = None
        self.ledger.add(elapsed, in_verse, chain, v.ship if v else "", in_arena)
        deaths, downs = w.deaths, w.downs
        self.ledger.note(deaths - self.deaths_seen, v.uec if v else 0, downs - self.downs_seen)
        self.deaths_seen, self.downs_seen = deaths, downs
        peak_g = w.take_peak_g()
        if v and in_verse:
            self._keep_records(v, peak_g, chain or self.place)
        else:
            self.jump_from = None
        if now - self.last_save >= 30:
            self.ledger.save()
            self.last_save = now

    def _close_session(self, now):
        """Wait out a quick relaunch or a missed process scan before closing the session."""
        if not self.ledger.session:
            return
        self.game_gone_since = self.game_gone_since or now
        if now - self.game_gone_since > 10:
            self.ledger.finish()
            self.game_gone_since = None
            self.place = ""
            self.samples.clear()

    def _show_page(self, v, live, contract, now):
        """Fill the open page and hide the others. `v` may be out of date; `live` is None then."""
        page = self.now_cards
        for button, cards in zip(self.page_buttons, (self.log_cards, self.perf_cards, self.option_cards),
                                 strict=True):
            if button.isChecked():
                page = cards
        for card in self.now_cards + self.log_cards + self.perf_cards + self.option_cards:
            if card not in page:
                card.hide()
        if page is self.log_cards:
            if now - self.logbook_at >= 1 or self.records.isHidden():
                self.logbook_at = now
                self._show_logbook()
        elif page is self.perf_cards:
            self._show_performance(live, now)
        elif page is self.option_cards:
            for card in page:
                card.show()
        else:
            self._show_game(v, contract, now)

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

    def _sample(self, v, now):
        """Keep the last few minutes of frame rates, leaving out menus and loading screens."""
        while self.samples and now - self.samples[0][0] > PERF_SPAN:
            self.samples.popleft()
        due = not self.samples or now - self.samples[-1][0] >= 1
        if due and v.state == "game" and v.fps:
            self.samples.append((now, v.fps, v.server_fps))

    def _why_no_performance(self):
        w = self.watcher
        if w.live == tel.NOT_FOUND:
            return "Find the game folder first."
        if w.cfg_missing:
            return "The game only sends these figures with an extra setting in user.cfg."
        if not w.game_running:
            return "Start the game to see frame rates, server speed and connection."
        return "No figures from the game yet. If you only just turned them on, restart the game."

    def _show_performance(self, v, now):
        have = v is not None and v.fps is not None
        self.p_none.setVisible(not have)
        self.p_game.setVisible(have)
        self.p_server.setVisible(have and v.server_fps is not None)
        self.p_net.setVisible(have and v.ping is not None)
        self.p_memory.setVisible(have and v.vram is not None)
        if not have:
            put(self.p_why, self._why_no_performance())
            self.p_turn_on.setVisible(self.watcher.live != tel.NOT_FOUND and bool(self.watcher.cfg_missing)
                                      and not self.floating)
            return
        put(self.p_fps, f"{v.fps:.0f} fps")
        parts = [f"{name} {ms:.1f}" for name, ms in (
            ("main", v.main_ms), ("render", v.render_ms), ("graphics", v.gpu_ms)) if ms]
        put(self.p_frame, f"{v.frame_ms:.1f} ms a frame" + (f" ({', '.join(parts)})" if parts else ""))
        mine = [(now - at, fps) for at, fps, _ in self.samples]
        self.p_graph.set(mine)
        put(self.p_recent, mean_and_lowest([fps for _, fps in mine]))
        put(self.p_limit, held_back_by(v))
        if v.server_fps is not None:
            put(self.p_server_fps, f"{v.server_fps:.0f} fps")
            put(self.p_server_info, f"Frames took {v.server_ms[0]:.0f} to {v.server_ms[1]:.0f} ms · "
                f"{v.server_hitches} slow")
            theirs = [(now - at, fps) for at, _, fps in self.samples if fps is not None]
            self.p_server_graph.set(theirs)
            put(self.p_server_recent, mean_and_lowest([fps for _, fps in theirs]))
            put(self.p_shard, v.shard)
        if v.ping is not None:
            put(self.p_ping, f"{v.ping:.0f} ms ping · {v.loss:.1f}% lost", AMBER if v.loss >= 1 else None)
            put(self.p_traffic, f"{v.net[0] / 1e6:.2f} Mbit/s in · {v.net[1] / 1e6:.2f} Mbit/s out")
        if v.vram is not None:
            used, budget = v.vram
            self.p_vram.set(used / budget)
            put(self.p_vram_text, f"{used / 1024:.1f} of {budget / 1024:.1f} GB")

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

    def _hint(self, running, is_on):
        """What is missing, if anything, and how to fix it."""
        w = self.watcher
        if w.old_widget_running:
            return "The old SC Tracker is running, so it is counting the time. Close it to count here."
        if not self.demo and w.live == tel.NOT_FOUND:
            return "Couldn't find Star Citizen. Pick its LIVE folder" + (
                "." if WINDOWS else " or its Wine prefix.")
        if not is_on:
            return "Telemetry is off in the game, so only playtime works."
        waiting = "Waiting for the game's telemetry. Playtime is counting from the game log."
        return {
            tel.NO_PASS: "No telemetry passphrase yet. In the game: Options > Comms, FOIP, VR & Head Tracking.",
            tel.REJECTED: "The game refused the passphrase. Copy it again from "
                          "Options > Comms, FOIP, VR & Head Tracking.",
            tel.UNREACHABLE: waiting, tel.CONNECTING: waiting}.get(w.status, "") if running else ""

    def _state_words(self, running, stale, live, in_verse, in_arena):
        """The words at the top left, and their colour."""
        if not running:
            return ("Launcher open", AMBER) if self.watcher.launcher_running else ("Game not running", DIM)
        if stale:
            return "No fresh data", AMBER
        if live and live.state == "loading":
            return "Loading", AMBER
        if in_verse:
            return "In the verse", GREEN
        return ("Arena Commander", TEAL) if in_arena else ("Menu or queue", AMBER)

    def _show_status(self, running, stale, view, live, in_verse, in_arena):
        w = self.watcher
        put(self.state, *self._state_words(running, stale, live, in_verse, in_arena))
        self._show_rates(None if self.performance.isChecked() else live)
        # the name makes room for trouble
        put(self.player, view.player if view and not self.floating and self.trouble.isHidden() else "")

        # it can also be turned on in the game's own options, so a live connection settles it
        is_on = w.enabled_in_cfg or (running and w.status in (tel.CONNECTED, tel.REJECTED))
        hint = self._hint(running, is_on)
        needed = ((self.pick_game, not self.demo and w.live == tel.NOT_FOUND),
                  (self.turn_on, w.live != tel.NOT_FOUND and not is_on),
                  (self.enter_pass, running and w.status in (tel.NO_PASS, tel.REJECTED)))
        if self.floating and any(need for _, need in needed):
            hint += " Switch away from the game to fix this here."
        for button, need in needed:
            button.setVisible(need and not self.floating)
        put(self.hint, hint or self.import_note)

    def _recent(self, column):
        """The mean of the last few samples of your (1) or the server's (2) frame rate, or None."""
        values = [sample[column] for sample in self.samples
                  if self.last_tick - sample[0] <= RECENT and sample[column] is not None]
        return sum(values) / len(values) if values else None

    def _show_rates(self, v):
        """At the top: your frame rate, and the server and connection when they are bad."""
        in_game = v is not None and v.state == "game"       # menus and loading screens don't count as poor
        put(self.fps, f"{v.fps:.0f} fps" if v is not None and v.fps else "",
            rate_colour(self._recent(1), FPS_LIMITS) if in_game else None)
        trouble, colour = [], AMBER
        if in_game:
            server = self._recent(2)
            if rate_colour(server, SERVER_LIMITS):
                trouble.append(f"Server {server:.0f} fps")
                colour = rate_colour(server, SERVER_LIMITS)
            if v.ping is not None and v.ping >= 200:
                trouble.append(f"Ping {v.ping:.0f} ms")
            if v.loss is not None and v.loss >= 3:
                trouble.append(f"Loss {v.loss:.0f}%")
        put(self.trouble, "\n".join(trouble), colour)

    def _moment(self, v, now):
        """What is going on, as a key of ORDER."""
        if v.missile or v.hit:
            self.danger_until = now + DANGER_HOLD
        if v.ship and now < self.danger_until:
            return "danger"
        if any(v.vitals.get(name, 1) <= 0.5 for name in ("Health", "Oxygen")):
            return "hurt"
        if v.qt_state in ("Aligning", "Traveling"):
            return "travel"
        if v.ship:
            return "parked" if v.landed or v.powered is False else "flying"
        return "foot"

    def _arrange(self, moment):
        if self.order == moment:
            return
        self.order = moment
        for i, name in enumerate(ORDER[moment].split()):
            card = getattr(self, name)
            self.card_box.removeWidget(card)
            self.card_box.insertWidget(i, card)

    def _show_tiles(self, v, on_foot):
        """On foot: the surroundings. In a seat: only what is out of the ordinary."""
        show = {
            "heart": on_foot or (v.heart or 0) >= 120,
            "drunk": bool(v.drunk),
            "body": v.body_temp is not None and not 35 <= v.body_temp <= 38.5,
            "outside": on_foot, "gravity": on_foot, "pressure": on_foot,
            "radiation": bool(v.radiation)}
        for key, value, text in (
                ("heart", v.heart, "{:.0f}"), ("body", v.body_temp, "{:.1f}°"),
                ("outside", v.temp, "{:.0f}°"), ("gravity", v.gravity, "{:.2f} G"),
                ("pressure", v.pressure, "{:.2f} atm"), ("radiation", v.radiation, "{:.1f}"),
                ("drunk", v.drunk, DRUNK[max(0, min(3, v.drunk or 0))])):
            show[key] = show[key] and value is not None
            self.tiles[key].set(value if show[key] else None, text)
        shown = [key for key in self.tiles if show[key]]
        if shown != self.tiles_shown:       # close the gaps
            self.tiles_shown = shown
            for i, key in enumerate(shown):
                self.tile_grid.removeWidget(self.tiles[key])
                self.tile_grid.addWidget(self.tiles[key], i // 4, i % 4)

    def _show_weapons(self, v):
        for kind, left in (("decoy", v.decoys), ("noise", v.noise)):
            icon, label, name = self.f_stores[kind]
            icon.set(left or 0)
            icon.setVisible(left is not None)
            put(label, f"{left} {name}" if left is not None else "", RED if left == 0 else None)
        missiles = v.operator == "Missile"
        self.f_missiles.setVisible(missiles)
        self.f_guns.set(v.weapons, idle=missiles)
        self.f_guns.setVisible(bool(v.weapons))

    def _show_game(self, v, contract, now):
        """The live page. `v` is None below when you aren't in the game."""
        if v is not None and v.state != "game":
            v = None
        moment = self._moment(v, now) if v else "foot"
        self._arrange(moment)
        self._show_where(v, moment, now)
        self._show_travel(v)
        self._show_combat(v, moment)
        self._show_ship(v)
        self._show_you(v, moment)
        self._show_contract(contract if v else None)
        self._show_trail(moment)

    def _show_where(self, v, moment, now):
        somewhere = v is not None and (v.in_verse or bool(v.places))    # not your last place in the verse
        self.where.setVisible(somewhere)
        if not somewhere:
            return
        places = v.places or (self.place.split(" › ") if self.place else [])
        put(self.w_name, places[-1] if places else "Unknown location")
        put(self.w_zone, "Armistice zone" if v.armistice else "No armistice", GREEN if v.armistice else AMBER)
        about = f"Law: {v.law}" if v.law else "No jurisdiction"
        if v.places:
            about += f" · here for {clock(now - self.place_since)}"
        elif places:
            about = "Last known place; the game isn't reporting one now"
        brief = moment == "danger"
        put(self.w_chain, "" if brief else " › ".join(places[:-1]))
        put(self.w_time, "" if brief else about)

    def _show_travel(self, v):
        travelling = v is not None and v.qt_state in ("Aligning", "Traveling", "Cooldown")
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
            self.t_icon.set({"Traveling": 1.0, "Aligning": 0.6 * v.qt_progress}.get(v.qt_state, 0.0))

    def _show_combat(self, v, moment):
        # guns can only matter when flying ready for a fight, or under attack
        fighting = moment == "danger" or v is not None and (v.operator == "Turret" or (
            moment == "flying" and not v.armistice and "SCM" in v.ship_notes
            and v.operator in ("Combat", "Missile")))
        self.combat.setVisible(fighting)
        if fighting:
            alert = "Taking hits" if v.hit else ""
            if v.missile:
                alert = "Missile incoming"
            put(self.f_alert, alert, RED)
            self.f_icon.set(1 if alert else 0)
            self.f_icon.setVisible(bool(alert))
            self.f_shields.set(v.shields)
            self.f_shields.setVisible(bool(v.shields))
            self._show_weapons(v)

    def _show_ship(self, v):
        aboard = v is not None and bool(v.ship)
        self.ship.setVisible(aboard)
        if aboard:
            put(self.s_name, v.ship)
            bits = list(v.ship_notes)
            if v.speed is not None and not v.landed:
                bits.append(velocity(v.speed))
            if v.altitude is not None and not v.landed:
                bits.append(f"{distance(v.altitude)} altitude")
            put(self.s_info, " · ".join(bits))
            self.ship.set_bars(v.fuel)
        self._show_boost(v)

    def _show_boost(self, v):
        if v is not None and v.boost:
            self.boost_ship = v.ship
        # a vehicle that never had any probably has no boost at all
        useful = (v is not None and v.boost is not None and bool(v.ship) and v.ship == self.boost_ship
                  and not v.landed and v.qt_state != "Traveling")
        if useful:
            glide = self.motion.isChecked() and self.s_boost.isVisible()
            self.s_boost.set(v.boost, v.boosting, v.boost_locked, glide)
        self.s_boost.setVisible(useful)

    def _show_you(self, v, moment):
        self.you.setVisible(v is not None)
        if v is None:
            return
        put(self.y_doing, " · ".join(x for x in (v.moving, v.operator) if x and x != "Inactive"))
        on_foot, air = not v.ship, ""
        if v.breathable is not None and (on_foot or moment == "parked"):    # parked: about to step outside
            air = "Breathable air" if v.breathable else "No breathable air outside"
        put(self.y_env, air)
        self._show_tiles(v, on_foot)
        put(self.y_crime, f"CrimeStat {v.crime}" if v.crime else "", RED)
        put(self.y_money, "" if moment == "danger" else self._money(v.uec))
        self.you.set_bars({name: level for name, level in v.vitals.items()
                           if level <= 0.5 or on_foot and name in ("Health", "Oxygen")})

    def _money(self, uec):
        if not uec:
            return ""
        session = self.ledger.session
        change = session["uec_end"] - session["uec_start"] if session else 0
        return f"{uec:,} aUEC" + (f"  ({change:+,} this session)" if change else "")

    def _show_contract(self, contract):
        self.contract.setVisible(contract is not None)
        if contract is not None:
            put(self.c_title, contract.title)
            put(self.c_goal, contract.current_objective.text)
            bits = [contract.giver_name] if contract.giver_name else []
            if contract.objectives_total:
                bits.append(f"{contract.objectives_completed} of {contract.objectives_total} done")
            if contract.HasField("ends_at_unix_ms"):
                bits.append(f"{clock(contract.ends_at_unix_ms / 1000 - time.time())} left")
            put(self.c_info, " · ".join(bits))

    def _show_trail(self, moment):
        session = self.ledger.session
        trail = session["trail"] if session else []
        self.trail.setVisible(len(trail) > 1 and moment in ("foot", "parked") and not self.floating)
        if len(trail) > 1:
            put(self.trail_text, "\n".join(
                f"{time.strftime('%H:%M', time.localtime(at))}  {short_place(place)}"
                for at, place in reversed(trail[-6:-1])))

    def _show_times(self):
        s = self.ledger.session or {}
        for kind in ("verse", "arena", "client"):
            self.times["Session", kind].setText(hms(s.get(kind, 0)))
            self.times["Total", kind].setText(hm(getattr(self.ledger, kind)))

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

    def _turn_page(self, button, on):
        """One page at a time; none means the live page."""
        if on:
            for other in self.page_buttons:
                if other is not button:
                    other.setChecked(False)
        self.fitted_at = 0.0        # take the new page's height at once
        self.tick()

    def _pin(self, on):
        self.settings.setValue("pinned", on)
        self._restyle()
        self._set_flags()
        self.tick()

    def _overlay(self, on):
        self.settings.setValue("overlay", on)
        self.tick()

    def _set_flags(self):
        over, kind = self.floating, Qt.WindowType
        flags = self.windowFlags()
        wanted = [(kind.WindowStaysOnTopHint, self.pin.isChecked()),
                  (kind.FramelessWindowHint, over), (kind.WindowDoesNotAcceptFocus, over)]
        if not WINDOWS:
            # Linux desktops put a focused full-screen game above "stay on top" windows. Only a window
            # the desktop doesn't manage goes higher.
            wanted.append((kind.X11BypassWindowManagerHint, over))
        for flag, on in wanted:
            flags = flags | flag if on else flags & ~flag
        self.setWindowFlags(flags)
        self.show()     # changing the flags hides the window

    def _float(self, on):
        """Over the game: just the cards, where the window was. Away from it: the normal window again.

        A game that has captured the mouse gets every click, so there is nothing to press while floating.
        """
        self.floating = on
        if on:
            self.normal_geometry, self.anchor = self.saveGeometry(), self.geometry().topLeft()
            self.options.setChecked(False)
        for part in (*self.page_buttons, self.pin, self.playtime):
            part.setVisible(not on)
        self.head_box.setContentsMargins(*((10, 6, 10, 6) if on else (0, 0, 0, 0)))
        self._restyle()
        self._set_flags()
        if on:
            self.move(self.anchor)
        else:
            self.restoreGeometry(self.normal_geometry)
        self.fitted_at = 0.0

    def _clear(self):
        """Whether the background is see-through. Windows can't do that for a window with a frame."""
        return self.floating or self.pin.isChecked() and not WINDOWS

    def _restyle(self):
        style = STYLE + (CLEAR_STYLE if self._clear() else "") + (FLOAT_STYLE if self.floating else "")
        style = style.replace("SOLID", str(self.solid.value()))
        self.setStyleSheet(scale_px(style, self.z))

    def _solid(self, value):
        self.settings.setValue("solid", value)
        self._restyle()
        self.update()

    def _resize_text(self, step):
        i = max(0, min(len(SIZES) - 1, SIZES.index(self.text_size) + step))
        self.text_size = SIZES[i]
        self.settings.setValue("text-size", self.text_size)
        self.size_text.setText(f"Text size {self.text_size}%")
        self.fitted_at = 0.0
        self._fit()

    def _zoom(self, z):
        self.z = z
        self.setMinimumWidth(int(NARROWEST * z))
        self._restyle()
        for kind in (Icon, Shields, Boost, Guns, Graph, Bar):
            for part in self.findChildren(kind):
                part.zoom(z)

    def _height_needed(self):
        outer = self.layout()
        edges = outer.contentsMargins()
        width = self.width() - edges.left() - edges.right()
        heights = []
        for i in range(outer.count()):
            item = outer.itemAt(i)
            if item.widget().isHidden():
                continue
            box = self.card_box if item.widget() is self.scroll else item
            heights.append(box.heightForWidth(width) if box.hasHeightForWidth() else box.sizeHint().height())
        return edges.top() + sum(heights) + outer.spacing() * (len(heights) - 1) + edges.bottom()

    def _fit(self):
        """Draw everything at the chosen text size, and make the window as tall as its cards.

        If that is taller than the screen, draw it smaller; only below 75% does it scroll instead.
        """
        screen = self.screen().availableGeometry()
        room = screen.height() - (self.frameGeometry().height() - self.height())
        needed = self._height_needed()
        chosen = self.text_size / 100
        z = max(0.75, min(chosen, int(20 * self.z * room / needed) / 20))
        # going up again waits for a clear gain, or it could flip between two sizes
        if z < self.z or z > self.z and (z == chosen or z >= self.z + 0.1):
            self._zoom(z)
            QTimer.singleShot(0, self._fit)
            return
        # a scroll bar narrows the cards, which wraps more text, which would keep the bar there
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if needed > room else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        height, now = min(needed, room), time.monotonic()
        if height >= self.height():
            self.fitted_at = now
        elif not self.floating and now - self.fitted_at < SHRINK_AFTER:
            return
        if height != self.height():
            self.setFixedHeight(height)
            top = self.anchor.y() if self.floating else self.y()
            frame = self.frameGeometry().height() - self.height()
            top = max(screen.top(), min(top, screen.bottom() + 1 - height - frame))
            if top != self.y():
                self.move(self.x(), top)

    def paintEvent(self, _event):
        if not self.floating:
            colour = QColor("#11161b")
            if self._clear():
                colour.setAlphaF(self.solid.value() / 100)
            QPainter(self).fillRect(self.rect(), colour)

    def _read_old_logs(self):
        """First run only: rebuild past sessions from the game's logs, off the UI thread.

        Once more where that ran before Arena Commander time was counted.
        """
        w = self.watcher
        if self.demo or w.live == tel.NOT_FOUND or not (self.ledger.needs_import or self.ledger.needs_arena):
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
        lines = "\n".join(tel.missing_lines(live))
        answer = QMessageBox.question(
            self, "Turn on telemetry", f"Set this in {live / 'user.cfg'}?\n\n{lines}\n\n"
            "It lets programs on this computer that know your passphrase read live game data, "
            "including frame rates and connection figures. "
            "The old file is kept beside it. Restart the game afterwards.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            tel.enable_telemetry(live)
        except OSError as error:
            QMessageBox.warning(self, "Turn on telemetry",
                                f"Couldn't change the file: {error}\n\nAdd this by hand instead:\n{lines}")

    def _about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About SC Companion")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(ABOUT.format(version=VERSION, share=self.ledger.dir, totals=self.ledger.totals_path,
                                 config=self.watcher.config_dir,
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
        self.settings.setValue("geometry", self.normal_geometry if self.floating else self.saveGeometry())
        if not self.watcher.old_widget_running:
            # still playing: leave the session open so a restart continues it
            if self.watcher.game_running:
                self.ledger.save()
            else:
                self.ledger.finish()
        self.watcher.stop()
        if self.tray:
            self.tray.hide()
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
    window = Window(watcher, Ledger(share), settings, demo)
    window.temp_dir = share if demo else None
    return window


def remove_demo_folder(window):
    """Delete the temporary folder a --demo window used, once it has closed. Never a real one."""
    folder = window.temp_dir
    if folder is None or not folder.name.startswith("sc-companion-demo-"):
        return
    window.settings.sync()      # nothing left to write after this
    shutil.rmtree(folder, ignore_errors=True)


def ask_running(wanted):
    """Pass "show" or "toggle" to the running window. It looks four times a second."""
    new = REQUEST.with_suffix(f".{os.getpid()}")
    new.write_text(wanted, encoding="utf-8")
    os.replace(new, REQUEST)


def main():
    parser = argparse.ArgumentParser(description="Star Citizen side window")
    parser.add_argument("--overlay", action="store_true",
                        help="switch On top on or off in the running window (for a keyboard shortcut)")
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
        ask_running("toggle" if args.overlay else "show")
        sys.exit(0)
    if not demo:
        REQUEST.unlink(missing_ok=True)     # left over from a window that closed first
    window = make_window(demo)
    if args.overlay:
        window.pin.setChecked(True)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: window.close())   # so a logout still saves
    window.show()
    code = self_test(app, window) if args.self_test else app.exec()
    remove_demo_folder(window)
    sys.exit(code)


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
