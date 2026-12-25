"""Read-only client for Star Citizen's local telemetry service, plus game/log watching.

Nothing here sends a game action. The passphrase is never logged or shown.
"""
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import grpc

from history import arena_marker, verse_marker
from places import CONFIG_DIR, WINDOWS
from sc.game.telemetry.v1 import api_pb2, types_pb2

ADDR = "127.0.0.1:2942"
METHOD = "/sc.game.telemetry.v1.GameTelemetryService/TelemetryStream"
INSTALL = "Program Files/Roberts Space Industries/StarCitizen/LIVE"
IN_PREFIX = "drive_c/" + INSTALL
NOT_FOUND = Path("/nonexistent/StarCitizen/LIVE")
GAME_EXE, SHADER_BUILD = "starcitizen.exe", "-psocachegen"
ENABLE_LINE = "server.game.telemetry.enabled = 1"
DETAILS_LINE = "server.game.telemetry.debug.displayinfo = 1"    # frame rates, server and network figures
STALE_AFTER = 5.0

# Connection states
OFF, CONNECTING, CONNECTED, NO_PASS, REJECTED, UNREACHABLE = (
    "off", "connecting", "connected", "no-passphrase", "rejected", "unreachable")


# --- finding the game ------------------------------------------------------

def live_folder(path):
    """The LIVE folder for a folder someone picked: LIVE, a folder above it, or a Wine prefix."""
    path = Path(path)
    for inside in ("", "LIVE", "StarCitizen/LIVE", "Roberts Space Industries/StarCitizen/LIVE",
                   INSTALL, IN_PREFIX):
        try:
            if (path / inside / "Bin64").is_dir():
                return path / inside
        except OSError:     # an empty card reader or a locked drive
            continue
    return None


def find_live(config_dir=CONFIG_DIR, home=None):
    """The saved choice, then WINEPREFIX, then the usual prefix places. NOT_FOUND if none."""
    home = Path(home or Path.home())
    places = []
    try:
        places.append((Path(config_dir) / "game-folder").read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError):
        pass
    if WINDOWS:
        places += [f"{drive}:/" for drive in "CDEFGH"]
    places.append(os.environ.get("WINEPREFIX", ""))
    places += [home / p for p in ("Games/star-citizen", "Games/starcitizen", ".wine")]
    for place in places:
        found = live_folder(place) if place else None
        if found:
            return found
    return NOT_FOUND


def save_live(path, config_dir=CONFIG_DIR):
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    (Path(config_dir) / "game-folder").write_text(str(path), encoding="utf-8")


# --- passphrase and config -------------------------------------------------

def clean_passphrase(text):
    """The game's own rule: printable ASCII, at most 128 bytes. None if unusable."""
    text = (text or "").strip()
    if not text or len(text) > 128 or not all(" " <= c <= "~" for c in text):
        return None
    return text


def changed_at(path):
    """When a file last changed, or 0 if it has gone since it was listed."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def profile_passphrase(live):
    files = list(Path(live).glob("[uU][sS][eE][rR]/[cC]lient/*/[pP]rofiles/[dD]efault/attributes.xml"))
    files.sort(key=changed_at, reverse=True)
    for path in files:
        try:
            for attr in ET.parse(path).iter("Attr"):
                if attr.get("name") == "GameTelemetryPassphrase":
                    found = clean_passphrase(attr.get("value"))
                    if found:
                        return found
        except (OSError, ET.ParseError):
            continue
    return None


def saved_passphrase(config_dir=CONFIG_DIR):
    try:
        return clean_passphrase((Path(config_dir) / "passphrase").read_text())
    except (OSError, UnicodeDecodeError):
        return None


def save_passphrase(text, config_dir=CONFIG_DIR):
    text = clean_passphrase(text)
    if not text:
        return False
    config_dir = Path(config_dir)
    config_dir.mkdir(parents=True, exist_ok=True)
    tmp = config_dir / "passphrase.new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, config_dir / "passphrase")
    return True


def _setting(line):
    """Finds a user.cfg line's setting, whatever its value."""
    name = re.escape(line.split(" = ")[0]).encode()
    return re.compile(rb"^[ \t]*" + name + rb"[ \t]*=[ \t]*(\S*)", re.M | re.I)


def missing_lines(live):
    """Which of our two lines user.cfg still needs."""
    try:
        text = (Path(live) / "user.cfg").read_bytes()
    except OSError:
        text = b""
    return [line for line in (ENABLE_LINE, DETAILS_LINE) if _setting(line).findall(text)[-1:] != [b"1"]]


def telemetry_enabled(live):
    """Whether user.cfg turns the service on."""
    return ENABLE_LINE not in missing_lines(live)


def enable_telemetry(live):
    """Add the missing lines to user.cfg, keeping a copy of the old file. Raises OSError if it can't."""
    path = Path(live) / "user.cfg"
    old = new = path.read_bytes() if path.exists() else b""
    missing = missing_lines(live)
    if not missing:
        return
    for line in missing:
        if _setting(line).search(new):
            new = _setting(line).sub(line.encode(), new)
        else:
            new += (b"\r\n" if new and not new.endswith(b"\n") else b"") + line.encode() + b"\r\n"
    if old:
        copy, count = path.with_name("user.cfg.before-sc-companion"), 1
        while copy.exists():
            count += 1
            copy = path.with_name(f"user.cfg.before-sc-companion-{count}")
        copy.write_bytes(old)
    path.write_bytes(new)


# --- processes and Game.log ------------------------------------------------

def windows_programs():
    """running_programs() for Windows. Also returns the running game's LIVE folder, if readable."""
    import psutil
    names, live = set(), None
    for process in psutil.process_iter(["name"]):
        name = (process.info["name"] or "").lower()
        if name == GAME_EXE:
            try:
                if SHADER_BUILD in (a.strip().lower() for a in process.cmdline()):
                    continue
            except (psutil.Error, OSError):
                pass        # the anti-cheat hides the real game's details, so it is the game
            try:
                live = live_folder(Path(process.exe()).parent.parent)
            except (psutil.Error, OSError):
                pass
        names.add(name)
    return names, live


def running_programs(proc="/proc"):
    """Lower-case basenames of the first arguments of every process.

    Skips the game's shader build (-PSOCacheGen), which an update runs without anyone playing.
    """
    names = set()
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        try:
            with open(f"{proc}/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if SHADER_BUILD.encode() in (a.strip().lower() for a in args):
            continue
        for arg in args[:3]:
            names.add(re.split(r"[\\/]", arg.decode(errors="ignore"))[-1].lower())
    return names


class LogTail:
    """Follows Game.log for the in-verse markers the old tracker used."""

    def __init__(self, path):
        self.path = Path(path)
        self.reset()

    def reset(self):
        self.in_verse = self.in_arena = False
        self._id, self._pos, self._rest = None, 0, b""

    def poll(self):
        try:
            st = os.stat(self.path)
            if st.st_ino != self._id or st.st_size < self._pos:
                self.reset()
                self._id = st.st_ino
            if st.st_size == self._pos:
                return self.in_verse
            with open(self.path, "rb") as f:
                f.seek(self._pos)
                data = f.read()
        except OSError:
            return self.in_verse
        self._pos += len(data)
        *lines, self._rest = (self._rest + data).split(b"\n")
        for line in lines:
            mark = verse_marker(line)
            if mark is not None:
                self.in_verse = mark
            mark = arena_marker(line)
            if mark is not None:
                self.in_arena = mark
        return self.in_verse


# --- one frame, flattened for display --------------------------------------

@dataclass
class View:
    state: str = ""             # menu | loading | game | ""
    mode: str = ""
    player: str = ""
    places: list = field(default_factory=list)      # outermost first
    law: str = ""
    armistice: bool = False
    moving: str = ""            # On foot | EVA | Pilot | ...
    operator: str = ""
    crime: int = 0
    uec: int = 0                # zero when not reported
    vitals: dict = field(default_factory=dict)      # name -> 0..1
    heart: float | None = None
    body_temp: float | None = None
    gravity: float | None = None
    pressure: float | None = None
    drunk: int | None = None            # 0 sober .. 3 overdosed
    radiation: float | None = None
    temp: float | None = None
    breathable: bool | None = None
    shields: list = field(default_factory=list)     # front, back, left, right (1, 2 or 4)
    missile: bool = False
    hit: bool = False
    weapons: list = field(default_factory=list)     # (name, ready, powered)
    decoys: int | None = None
    noise: int | None = None
    ship: str = ""
    landed: bool = False
    powered: bool | None = None         # None: the game didn't say
    speed: float | None = None
    altitude: float | None = None
    boost: float | None = None          # 0..1 left; None without the figure, or without power
    boosting: bool = False
    boost_locked: bool = False          # ran out; the game refuses boost until it has refilled
    fuel: dict = field(default_factory=dict)        # name -> 0..1
    ship_notes: list = field(default_factory=list)
    qt_state: str = ""
    qt_dest: str = ""
    qt_eta: float | None = None
    qt_distance: float | None = None
    qt_progress: float = 0
    # performance: all None unless DETAILS_LINE is on; times in milliseconds
    fps: float | None = None
    frame_ms: float | None = None
    main_ms: float | None = None
    render_ms: float | None = None
    gpu_ms: float | None = None
    vram: tuple | None = None           # (used, budget) in MiB
    ping: float | None = None
    loss: float | None = None           # percent
    net: tuple | None = None            # (in, out) in bits per second
    server_fps: float | None = None
    server_ms: tuple | None = None      # (shortest, longest) frame
    server_hitches: int | None = None
    shard: str = ""

    @property
    def in_verse(self):
        """In the persistent universe, as opposed to menus, loading or Arena Commander."""
        return self.state == "game" and not self.mode.upper().startswith("EA_")

    @property
    def in_arena(self):
        return self.state == "game" and not self.in_verse


def _enum(kind, value, prefix):
    """Readable enum name; '' for unspecified or values newer than our protocol copy."""
    try:
        name = kind.Name(value)
    except ValueError:
        return ""
    name = name.removeprefix(prefix)
    return "" if name == "UNSPECIFIED" else name.replace("_", " ").capitalize()


def _ratio(gauge):
    return max(0.0, min(1.0, gauge.current / gauge.max)) if gauge.max > 0 else None


def weapon_name(name):
    """Some guns arrive as 'GATS_BallisticGatling_S3_100742336': make that 'Ballistic Gatling S3'."""
    if " " in name or "_" not in name:
        return name
    parts = name.split("_")
    while len(parts) > 1 and parts[-1].isdigit():
        parts.pop()
    if len(parts) > 1 and re.fullmatch(r"[A-Z]{3,4}", parts[0]):    # the maker's code
        parts.pop(0)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", " ".join(parts))


def _add_performance(v, d):
    v.fps, v.frame_ms, v.main_ms, v.render_ms = d.fps, d.frame_time_ms, d.main_thread_ms, d.render_thread_ms
    v.shard = d.shard_name
    if d.HasField("gpu_ms"):
        v.gpu_ms = d.gpu_ms
    if d.HasField("vram") and d.vram.budget_mb:
        v.vram = (d.vram.used_mb, d.vram.budget_mb)
    if d.HasField("network"):
        n = d.network
        v.ping, v.loss, v.net = n.ping_ms, n.packet_loss_percent, (n.bits_per_second_in, n.bits_per_second_out)
    if d.HasField("server"):
        s = d.server
        v.server_fps, v.server_ms, v.server_hitches = (
            s.fps, (s.min_frame_time_ms, s.max_frame_time_ms), s.hitch_count)


def _add_actor(v, s):
    v.player, v.crime, v.uec = s.player_name, s.crime_stat, s.uec_balance
    if s.HasField("location"):
        v.places = [p.display_name.strip() for p in s.location.hierarchy if p.display_name.strip()]
        v.law = s.location.jurisdiction.display_name.strip()
        v.armistice = s.location.armistice_zone
    v.moving = {types_pb2.ACTOR_LOCOMOTION_STATE_ON_FOOT: "On foot",
                types_pb2.ACTOR_LOCOMOTION_STATE_EVA: "EVA"}.get(s.locomotion, "")
    if s.locomotion == types_pb2.ACTOR_LOCOMOTION_STATE_SEATED:
        v.moving = _enum(types_pb2.ActorCrewRole, s.crew_role, "ACTOR_CREW_ROLE_") or "Seated"
        v.operator = _enum(types_pb2.ActorOperatorMode, s.operator_mode, "ACTOR_OPERATOR_MODE_")


def _add_vitals(v, vitals):
    for name, gauge in (("Health", vitals.health), ("Oxygen", vitals.oxygen),
                        ("Food", vitals.hunger), ("Water", vitals.thirst)):
        ratio = _ratio(gauge)
        if ratio is not None:
            v.vitals[name] = ratio
    v.heart, v.gravity, v.pressure = vitals.heart_rate, vitals.gravity, vitals.pressure
    v.drunk = vitals.intoxication_level
    if vitals.body_temperature.current:     # Arena Commander sends 0: no reading
        v.body_temp = vitals.body_temperature.current


def _add_flight(v, flight):
    i = flight.instruments
    v.speed = i.speed
    if i.HasField("altitude") and abs(i.altitude) < 1e30:   # old builds send FLT_MAX in space
        v.altitude = i.altitude
    if i.HasField("boost"):
        # boost.output isn't the throttle: it stays put unless boosting (live test, 2026-12-24)
        v.boost, v.boosting, v.boost_locked = i.boost.reserves, i.boost.engaged, i.boost.critical
    v.fuel["Hydrogen"] = i.hydrogen_fuel
    if i.HasField("quantum_fuel"):
        v.fuel["Quantum"] = i.quantum_fuel
    v.landed = flight.state.is_landed
    if v.landed:
        v.ship_notes.append("Landed")
    if flight.state.gear == types_pb2.VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED:
        v.ship_notes.append("Gear down")


def _add_power(v, power):
    """Last of the ship's figures, as it drops the ones that mean nothing without power."""
    v.powered = power.powerplants
    if not v.powered:       # the gauges read zero then, which looks like empty tanks
        v.boost = None
        v.fuel = {name: level for name, level in v.fuel.items() if name == "Hull"}
        v.ship_notes = ["Powered off"] + [n for n in v.ship_notes if n in ("Landed", "Gear down")]
    elif not power.shield_generators and v.fuel.pop("Shields", None) is not None:
        v.ship_notes.append("Shields off")


def _add_quantum_travel(v, q):
    v.qt_state = _enum(types_pb2.QuantumTravelState, q.state, "QUANTUM_TRAVEL_STATE_")
    v.qt_dest = q.destination.display_name
    v.qt_progress = min(q.spool_ratio, q.calibration_ratio)
    if q.HasField("eta_seconds"):
        v.qt_eta = q.eta_seconds
    if q.HasField("remaining_distance_m"):
        v.qt_distance = q.remaining_distance_m


def _add_ship(v, s):
    v.ship = s.name or s.class_name
    if s.HasField("flight"):
        _add_flight(v, s.flight)
    if s.HasField("shields"):
        v.fuel["Shields"] = s.shields.level
        v.shields = list(s.shields.faces)
    if s.HasField("annunciators"):
        # 1 is nominal and 2 is off; everything above is a lit warning lamp
        v.missile, v.hit = s.annunciators.misl > 2, s.annunciators.hit > 2
    if s.HasField("health"):
        v.fuel["Hull"] = s.health
    if s.HasField("master_mode"):
        mode = {types_pb2.VEHICLE_MASTER_MODE_NAVIGATION: "NAV", types_pb2.VEHICLE_MASTER_MODE_SCM: "SCM",
                types_pb2.VEHICLE_MASTER_MODE_STEALTH: "Stealth"}.get(s.master_mode.mode)
        if mode:
            v.ship_notes.insert(0, mode)
    if s.HasField("power"):
        _add_power(v, s.power)
    if s.HasField("quantum_travel"):
        _add_quantum_travel(v, s.quantum_travel)


def _add_weapons(v, weapons):
    v.weapons = [(weapon_name(w.name), w.ready_to_fire, w.is_powered) for w in weapons.weapons]
    for c in weapons.countermeasures:
        if c.type == types_pb2.Countermeasures.COUNTERMEASURE_TYPE_DECOY:
            v.decoys = (v.decoys or 0) + c.amount
        elif c.type == types_pb2.Countermeasures.COUNTERMEASURE_TYPE_NOISE:
            v.noise = (v.noise or 0) + c.amount


def view_of(frame):
    v = View()
    v.state = {types_pb2.GAME_STATE_FRONT_END: "menu", types_pb2.GAME_STATE_LOADING: "loading",
               types_pb2.GAME_STATE_IN_GAME: "game"}.get(frame.game.state, "")
    v.mode = frame.game.game_mode
    if frame.game.HasField("debug"):
        _add_performance(v, frame.game.debug)
    if frame.HasField("actor"):
        _add_actor(v, frame.actor.state)
        if frame.actor.HasField("vitals"):
            _add_vitals(v, frame.actor.vitals)
        if frame.actor.HasField("environment"):
            around = frame.actor.environment
            v.temp, v.radiation = around.external_temperature, around.ambient_radiation_rate
            v.breathable = around.breathable_atmosphere
    if frame.HasField("vehicle"):
        _add_ship(v, frame.vehicle.state)
    if frame.HasField("weapons"):
        _add_weapons(v, frame.weapons)
    return v


# --- background watcher ----------------------------------------------------

class Watcher:
    """Two threads: one watches processes and Game.log, one holds the telemetry stream."""

    def __init__(self, addr=ADDR, live=None, config_dir=CONFIG_DIR, assume_running=False,
                 passphrase=None):
        self.addr, self.config_dir = addr, config_dir
        self.live = Path(live) if live else find_live(config_dir)
        self.assume_running, self.fixed_passphrase = assume_running, passphrase
        self.game_running = assume_running
        self.launcher_running = False
        self.old_widget_running = False
        self.log_in_verse = self.log_in_arena = False
        self.cfg_missing = [] if assume_running else missing_lines(self.live)
        self.status = OFF
        self.deaths = self.downs = 0    # running counts; the ledger takes differences
        self._peak_g = 0.0          # since the window last asked, so short spikes aren't missed
        self._lock = threading.Lock()
        self._frame, self._frame_at = None, 0.0
        self._contract = None       # (revision, details)
        self._call = None
        self._stop = threading.Event()

    @property
    def enabled_in_cfg(self):
        return ENABLE_LINE not in self.cfg_missing

    def start(self):
        if not self.assume_running:
            self._scan()
            threading.Thread(target=self._watch, daemon=True).start()
        threading.Thread(target=self._dial, daemon=True).start()

    def stop(self):
        self._stop.set()
        call = self._call
        if call:
            call.cancel()

    def current(self):
        """(View or None, contract details or None, whether the frame is stale)."""
        with self._lock:
            frame, at, contract = self._frame, self._frame_at, self._contract
        if frame is None:
            return None, None, False
        return view_of(frame), contract[1] if contract else None, time.monotonic() - at > STALE_AFTER

    def take_peak_g(self):
        with self._lock:
            peak, self._peak_g = self._peak_g, 0.0
        return peak

    # processes + log
    def _scan(self):
        if WINDOWS:
            names, live = windows_programs()
            if live and self.live == NOT_FOUND:
                self.live = live
        else:
            names = running_programs()
        self.launcher_running = "rsi launcher.exe" in names
        self.old_widget_running = "sc_widget.py" in names
        self.game_running = GAME_EXE in names

    def _watch(self):
        log = LogTail(self.live / "Game.log")
        while not self._stop.wait(1.0):
            self._scan()
            if log.path.parent != self.live:    # the folder was just picked
                log = LogTail(self.live / "Game.log")
            self.cfg_missing = missing_lines(self.live)
            if self.game_running:
                self.log_in_verse = log.poll()
                self.log_in_arena = log.in_arena
            else:
                log.reset()
                self.log_in_verse = self.log_in_arena = False

    # telemetry
    def _passphrases(self):
        if self.fixed_passphrase:
            return [self.fixed_passphrase]
        both = [profile_passphrase(self.live), saved_passphrase(self.config_dir)]
        return list(dict.fromkeys(p for p in both if p))

    def _dial(self):
        refused = set()     # never resend a refused passphrase: the game throttles wrong ones
        while not self._stop.is_set():
            if not self.game_running:
                self.status = OFF
                refused.clear()
                self._stop.wait(1.0)
                continue
            known = self._passphrases()
            fresh = [p for p in known if p not in refused]
            if not fresh:
                self.status = REJECTED if known else NO_PASS
                self._stop.wait(2.0)
                continue
            if self.status != UNREACHABLE:
                self.status = CONNECTING
            code = self._stream(fresh[0])
            with self._lock:
                self._frame = self._contract = None
            if code == grpc.StatusCode.UNAUTHENTICATED:
                refused.add(fresh[0])
            elif not self._stop.is_set():
                self.status = UNREACHABLE
            self._stop.wait(2.0)

    def _stream(self, passphrase):
        options = [("grpc.enable_http_proxy", 0)]
        with grpc.insecure_channel(self.addr, options=options) as channel:
            stream = channel.unary_stream(
                METHOD, request_serializer=api_pb2.TelemetryStreamRequest.SerializeToString,
                response_deserializer=api_pb2.TelemetryStreamResponse.FromString)
            call = self._call = stream(api_pb2.TelemetryStreamRequest(),
                                       metadata=(("authorization", f"Bearer {passphrase}"),))
            try:
                for frame in call:
                    self._take(frame)
                    if not self.game_running or self._stop.is_set():
                        call.cancel()
                return None
            except grpc.RpcError as error:
                return error.code()
            finally:
                self._call = None

    def _take(self, frame):
        with self._lock:
            self._frame, self._frame_at = frame, time.monotonic()
            state = frame.actor.state
            if not state.HasField("tracked_contract") or not state.tracked_contract.revision:
                self._contract = None
            elif state.tracked_contract.HasField("details"):
                # details come once per revision, so they are kept between frames
                self._contract = (state.tracked_contract.revision, state.tracked_contract.details)
            for event in frame.events.events:
                self.deaths += event.type == types_pb2.GameEvent.GAME_EVENT_TYPE_ACTOR_DEAD
                self.downs += event.type == types_pb2.GameEvent.GAME_EVENT_TYPE_ACTOR_DOWNED
            self._peak_g = max(self._peak_g,
                               abs(frame.vehicle.state.flight.instruments.g_meter.current))
        self.status = CONNECTED
