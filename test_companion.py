"""Run: python3 -m unittest -v   (no game, no display, no real files)"""
import json
import math
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
if os.name == "nt":     # offscreen finds no fonts there by itself, and then every letter is a wide box
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts"))

import history
import mock_game
import telemetry as tel
from playtime import Ledger, hm, report


def wait_for(check, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


class Temp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)


class LedgerTests(Temp):
    def totals(self):
        return json.loads((self.dir / "sc_playtime.json").read_text())

    def test_old_hours_carry_over(self):
        (self.dir / "sc_playtime.json").write_text('{"client_seconds": 48780, "verse_seconds": 38855}')
        ledger = Ledger(self.dir)
        ledger.add(100, True, "Stanton › Hurston", "Aurora")
        ledger.add(20, False)
        ledger.save()
        self.assertEqual(self.totals(), {"client_seconds": 48900, "verse_seconds": 38955})
        kept = json.loads((self.dir / "sc-companion/sc_playtime.before-companion.json").read_text())
        self.assertEqual(kept["client_seconds"], 48780)

    def test_unreadable_totals_are_kept_aside(self):
        (self.dir / "sc_playtime.json").write_text("{half")
        Ledger(self.dir).save()
        kept = list((self.dir / "sc-companion").glob("sc_playtime.unreadable-*"))
        self.assertEqual(kept[0].read_text(), "{half")

    def test_fractions_are_not_lost(self):
        ledger = Ledger(self.dir)
        for _ in range(400):
            ledger.add(0.25, True)
        self.assertAlmostEqual(ledger.client, 100)

    def test_restart_resumes_and_later_start_closes(self):
        clock = [1000.0]
        ledger = Ledger(self.dir, now=lambda: clock[0])
        ledger.add(60, True, "A")
        ledger.save()
        clock[0] += 30
        again = Ledger(self.dir, now=lambda: clock[0])
        self.assertEqual(again.session["client"], 60)
        clock[0] += 5000
        later = Ledger(self.dir, now=lambda: clock[0])
        self.assertIsNone(later.session)
        self.assertEqual(len(later.history()), 1)
        self.assertEqual(later.client, 60)

    def test_trail_balance_and_report(self):
        ledger = Ledger(self.dir)
        for place in ("A", "A", "B", "A"):
            ledger.add(10, True, place, "Cutlass")
        ledger.note(uec=0)
        ledger.note(uec=500)
        ledger.note(deaths=1, uec=700)
        self.assertEqual([p for _, p in ledger.session["trail"]], ["A", "B", "A"])
        self.assertEqual(ledger.session["places"], {"A": 30.0, "B": 10.0})
        self.assertEqual(ledger.session["uec_end"] - ledger.session["uec_start"], 200)
        self.assertIn("00:00:40  Cutlass", report(ledger))

    def test_records_and_lifetime(self):
        ledger = Ledger(self.dir)
        ledger.add(10, True, "A", "Cutlass")
        for value in (5, 9, 7):
            ledger.record("speed", value, "Cutlass")
            ledger.record("coldest", -value, "A")
        ledger.note(deaths=1, downs=2)
        ledger.finish()
        ledger.add(20, True, "A", "Aurora")
        ledger.record("speed", 8, "Aurora")
        for _ in range(2):      # asking twice must not count anything twice
            life = ledger.lifetime()
        self.assertEqual(life["records"], {"speed": [9, "Cutlass"], "coldest": [-9, "A"]})
        self.assertEqual((life["places"], life["deaths"], life["downs"]), ({"A": 30}, 1, 2))
        self.assertEqual(ledger.session["records"]["speed"], [8, "Aurora"])

    def test_reset_keeps_a_copy(self):
        ledger = Ledger(self.dir)
        ledger.add(90, False)
        ledger.reset()
        self.assertEqual(self.totals()["client_seconds"], 0)
        copy = next((self.dir / "sc-companion").glob("sc_playtime.before-reset-*"))
        self.assertEqual(json.loads(copy.read_text())["client_seconds"], 90)


class ImportTests(Temp):
    LOG = (b"<2026-01-01T10:00:00.000Z> start\n<2026-01-01T10:10:00.000Z> <Join PU>\n"
           b"<2026-01-01T11:10:00.000Z> <Channel Disconnected> gamerules=\"SC_Default\"\n"
           b"<2026-01-01T11:20:00.000Z> <Join PU>\n<2026-01-01T11:50:00.000Z> crash\n")

    def scan(self):
        (self.dir / "logbackups").mkdir()
        (self.dir / "logbackups/a.log").write_bytes(self.LOG)
        (self.dir / "logbackups/copy.log").write_bytes(self.LOG)
        (self.dir / "logbackups/empty.log").write_bytes(b"")
        (self.dir / "logbackups/pso.log").write_bytes(b"<2026-01-02T10:00:00.000Z> x -PSOCacheGen\n")
        (self.dir / "Game.log").write_bytes(self.LOG.replace(b"2026-01-01", b"2026-01-03"))
        return history.scan(self.dir)

    def test_logs_become_sessions(self):
        found = self.scan()     # Game.log was just written, so it may be live and is skipped
        self.assertEqual([(s["client"], s["verse"]) for s in found], [(6600, 5400)])
        os.utime(self.dir / "Game.log", (1, 1))
        self.assertEqual(len(history.scan(self.dir)), 2)
        self.assertEqual(len(history.scan(self.dir, game_running=True)), 1)

    def test_larger_total_wins_and_import_runs_once(self):
        (self.dir / "sc_playtime.json").write_text('{"client_seconds": 100, "verse_seconds": 9000}')
        found, ledger = self.scan(), Ledger(self.dir)
        self.assertEqual(ledger.import_sessions(found), 1)
        self.assertEqual((ledger.client, ledger.verse), (6600, 9000))
        again = Ledger(self.dir)
        self.assertEqual(again.import_sessions(found), 0)
        self.assertEqual((again.client, len(again.history())), (6600, 1))

    ARENA = (b"<2026-02-01T10:00:00.000Z> start\n"
             b"<2026-02-01T10:01:00.000Z> <Channel Created> gamerules=\"SC_Frontend\"\n"
             b"<2026-02-01T10:05:00.000Z> Mode[EA_PirateSwarm] picked in the lobby\n"
             b"<2026-02-01T10:10:00.000Z> <Channel Disconnected> gamerules=\"EA_PirateSwarm\"\n"
             b"<2026-02-01T10:10:00.000Z> <Channel Created> gamerules=\"EA_PirateSwarm\"\n"
             b"<2026-02-01T10:20:00.000Z> <Channel Disconnected> gamerules=\"EA_PirateSwarm\"\n"
             b"<2026-02-01T10:20:00.000Z> <Channel Created> gamerules=\"SC_Frontend\"\n"
             b"<2026-02-01T10:30:00.000Z> <Join PU>\n"
             b"<2026-02-01T10:40:00.000Z> <Channel Disconnected> gamerules=\"SC_Default\"\n"
             b"<2026-02-01T10:50:00.000Z> <Channel Created> gamerules=\"EA_FreeFlight\"\n"
             b"<2026-02-01T10:55:00.000Z> crash\n")

    def test_arena_time_in_logs(self):
        path = self.dir / "Game.log"
        path.write_bytes(self.ARENA)
        session = history.read_log(path)
        self.assertEqual((session["arena"], session["verse"], session["client"]), (900, 600, 3300))
        log, lines, seen = tel.LogTail(path), self.ARENA.splitlines(keepends=True), []
        path.write_bytes(b"")
        for line in lines:
            with open(path, "ab") as f:
                f.write(line)
            log.poll()
            seen.append(log.in_arena)
        self.assertEqual(seen, [False] * 4 + [True] + [False] * 4 + [True, True])

    def test_old_arena_time_is_added_once(self):
        path = self.dir / "Game.log"
        path.write_bytes(self.ARENA)
        session = history.read_log(path)
        ledger = Ledger(self.dir)
        before = {k: v for k, v in session.items() if k != "arena"}     # as versions before this one kept it
        ledger.import_sessions([before])
        self.assertTrue(ledger.needs_arena)
        ledger.import_arena([session])
        ledger.add(60, False, in_arena=True)
        ledger.save()
        again = Ledger(self.dir)
        self.assertFalse(again.needs_arena)
        again.import_arena([session])
        self.assertEqual((again.arena, again.session["arena"], again.client), (960, 60, 3360))
        self.assertIn("Arena Commander   : 00:16:00", report(again))
        again.reset()
        self.assertEqual((again.arena, Ledger(self.dir).arena, Ledger(self.dir).needs_arena), (0, 0, False))

    def test_arena_time_counted_live_is_not_added_from_the_log(self):
        path = self.dir / "Game.log"
        path.write_bytes(self.ARENA)
        session = history.read_log(path)
        clock = [session["start"] + 60]
        ledger = Ledger(self.dir, now=lambda: clock[0])
        ledger.add(0, False)
        clock[0] += 600
        ledger.add(600, False, in_arena=True)
        ledger.import_arena([session])
        self.assertEqual(ledger.arena, 600)

    def test_recorded_sessions_are_not_imported_again(self):
        found = self.scan()
        clock = [found[0]["start"] + 60]
        ledger = Ledger(self.dir, now=lambda: clock[0])
        ledger.add(0, True)
        clock[0] += 50
        ledger.add(50, True)
        self.assertEqual(ledger.import_sessions(found), 0)
        self.assertEqual(ledger.client, 50)

    def test_reset_blocks_a_later_import(self):
        ledger = Ledger(self.dir)
        ledger.reset()
        self.assertEqual(ledger.import_sessions(self.scan()), 0)


class LocalFileTests(Temp):
    def test_finding_the_game(self):
        config = self.dir / "config"
        os.environ.pop("WINEPREFIX", None)
        self.assertEqual(tel.find_live(config, self.dir), tel.NOT_FOUND)
        usual = self.dir / "Games/star-citizen" / tel.IN_PREFIX
        (usual / "Bin64").mkdir(parents=True)
        self.assertEqual(tel.find_live(config, self.dir), usual)
        other = self.dir / "elsewhere/LIVE"
        (other / "Bin64").mkdir(parents=True)
        self.assertEqual(tel.live_folder(other.parent), other)
        tel.save_live(other, config)
        self.assertEqual(tel.find_live(config, self.dir), other)

    def test_shader_build_is_not_play(self):
        (self.dir / "4").mkdir()
        (self.dir / "4/cmdline").write_bytes(b"Z:\\x\\StarCitizen.exe\0-PSOCacheGen  \0")
        self.assertNotIn("starcitizen.exe", tel.running_programs(self.dir))

    def test_log_markers_partial_lines_and_new_log(self):
        path = self.dir / "Game.log"
        path.write_bytes(b"start\n<Join")
        log = tel.LogTail(path)
        self.assertFalse(log.poll())
        with open(path, "ab") as f:
            f.write(b" PU> x\n")
        self.assertTrue(log.poll())
        with open(path, "ab") as f:
            f.write(b"Channel Disconnected SC_Frontend\n")
        self.assertTrue(log.poll())
        path.write_bytes(b"new\n")
        self.assertFalse(log.poll())

    def test_passphrase_from_profile(self):
        folder = self.dir / "user/client/0/Profiles/default"
        folder.mkdir(parents=True)
        (folder / "attributes.xml").write_text('<Attributes><Attr name="Other" value="x"/></Attributes>')
        self.assertIsNone(tel.profile_passphrase(self.dir))
        (folder / "attributes.xml").write_text(
            '<Attributes><Attr name="GameTelemetryPassphrase" value="a&amp;b"/></Attributes>')
        self.assertEqual(tel.profile_passphrase(self.dir), "a&b")
        gone = folder / "deleted.xml"   # listed, then removed before it could be read
        self.assertEqual(tel.changed_at(gone), 0.0)
        with mock.patch.object(tel.Path, "glob", return_value=[gone, folder / "attributes.xml"]):
            self.assertEqual(tel.profile_passphrase(self.dir), "a&b")

    def test_saved_passphrase_is_private(self):
        self.assertFalse(tel.save_passphrase("é", self.dir))
        self.assertTrue(tel.save_passphrase(" abc ", self.dir))
        self.assertEqual(tel.saved_passphrase(self.dir), "abc")
        if os.name != "nt":     # Windows keeps %APPDATA% private to the user instead
            self.assertEqual(stat.S_IMODE((self.dir / "passphrase").stat().st_mode), 0o600)

    def test_user_cfg(self):
        cfg = self.dir / "user.cfg"
        self.assertFalse(tel.telemetry_enabled(self.dir))
        cfg.write_text("#server.game.telemetry.enabled = 1\n")
        self.assertFalse(tel.telemetry_enabled(self.dir))
        cfg.write_text("x = 1\nserver.game.telemetry.enabled = 1\n")
        self.assertTrue(tel.telemetry_enabled(self.dir))

    def test_turning_telemetry_on(self):
        cfg = self.dir / "user.cfg"
        tel.enable_telemetry(self.dir)      # no file yet
        self.assertEqual(tel.missing_lines(self.dir), [])
        for old in (b"r_x = 1", b"a\r\nserver.game.telemetry.enabled = 0\r\nb = 2\r\n",
                    b"server.game.telemetry.enabled = 1\n",     # turned on before performance data existed
                    b"server.game.telemetry.debug.displayinfo = 0\nserver.game.telemetry.enabled = 1"):
            cfg.write_bytes(old)
            (self.dir / "user.cfg.before-sc-companion").unlink(missing_ok=True)
            tel.enable_telemetry(self.dir)
            self.assertEqual(tel.missing_lines(self.dir), [])
            self.assertEqual((self.dir / "user.cfg.before-sc-companion").read_bytes(), old)
            for line in old.splitlines():
                if b"telemetry" not in line:
                    self.assertIn(line, cfg.read_bytes().splitlines())
            self.assertEqual(cfg.read_bytes().count(b"telemetry"), 2)
        cfg.write_bytes(b"new = 1\n")       # an earlier copy is never overwritten
        tel.enable_telemetry(self.dir)
        self.assertEqual((self.dir / "user.cfg.before-sc-companion").read_bytes(), old)
        self.assertEqual((self.dir / "user.cfg.before-sc-companion-2").read_bytes(), b"new = 1\n")

    def test_windows_process_scan(self):
        import psutil
        live = self.dir / "LIVE"
        (live / "Bin64").mkdir(parents=True)

        class Fake:
            def __init__(self, name, args=None):
                self.info, self.args = {"name": name}, args

            def cmdline(self):
                if self.args is None:
                    raise psutil.AccessDenied()
                return self.args

            def exe(self):
                return str(live / "Bin64/StarCitizen.exe")

        def scan(*processes):
            with mock.patch("psutil.process_iter", return_value=processes):
                return tel.windows_programs()
        self.assertEqual(scan(Fake("StarCitizen.exe", ["x", "-PSOCacheGen "]), Fake(None)), ({""}, None))
        self.assertEqual(scan(Fake("StarCitizen.exe"), Fake("RSI Launcher.exe")),
                         ({"starcitizen.exe", "rsi launcher.exe"}, live))
        self.assertTrue(tel.windows_programs()[0])      # and the real process list reads fine

    def test_process_names(self):
        for pid, line in (("1", rb"Z:\games\Bin64\StarCitizen.exe"), ("2", b"python3\0/x/sc_widget.py"),
                          ("3", b"grep\0-r\0x\0StarCitizen_Launcher.exe")):
            (self.dir / pid).mkdir()
            (self.dir / pid / "cmdline").write_bytes(line + b"\0")
        names = tel.running_programs(self.dir)
        self.assertIn("starcitizen.exe", names)
        self.assertIn("sc_widget.py", names)
        self.assertNotIn("starcitizen_launcher.exe", names)


class StreamTests(Temp):
    def watcher(self, frames=None, passphrase=mock_game.PASSPHRASE):
        server, addr = mock_game.serve(frames, interval=0.01)
        self.addCleanup(server.stop, None)
        w = tel.Watcher(addr=addr, config_dir=self.dir, assume_running=True, passphrase=passphrase)
        w.start()
        self.addCleanup(w.stop)
        return w

    def test_contract_details_are_kept_between_frames(self):
        def frames():
            yield mock_game.scene(1)
            bare = mock_game.scene(1)
            bare.actor.state.tracked_contract.ClearField("details")
            while True:
                yield bare
        w = self.watcher(frames)
        self.assertTrue(wait_for(lambda: w.status == tel.CONNECTED))
        time.sleep(0.1)
        view, contract, stale = w.current()
        self.assertEqual(view.places, ["Stanton"])
        self.assertEqual((view.qt_state, view.qt_dest), ("Traveling", "Daymar"))
        self.assertEqual(contract.title, "Small Cargo Haul to Daymar")
        self.assertFalse(stale)

    def test_wrong_passphrase_is_sent_once(self):
        w = self.watcher(passphrase="wrong")
        calls, real = [], w._stream
        w._stream = lambda p: (calls.append(p), real(p))[1]
        self.assertTrue(wait_for(lambda: w.status == tel.REJECTED))
        time.sleep(2.5)
        self.assertLessEqual(len(calls), 1)

    def test_reconnects_after_the_stream_ends(self):
        opened = []

        def frames():
            opened.append(1)
            for _ in range(5):
                yield mock_game.scene(0)
        self.watcher(frames)
        self.assertTrue(wait_for(lambda: len(opened) >= 2))

    def test_arena_commander_menu_and_odd_values(self):
        frame = mock_game.scene(2)
        self.assertTrue(tel.view_of(frame).in_verse)
        frame.game.game_mode = "EA_Duel"
        frame.actor.state.operator_mode = 99
        frame.vehicle.state.flight.instruments.altitude = 3.4e38
        view = tel.view_of(frame)
        self.assertFalse(view.in_verse)
        self.assertEqual((view.operator, view.altitude), ("", None))
        self.assertFalse(tel.view_of(mock_game.scene(3)).in_verse)
        self.assertEqual(tel.view_of(mock_game.api_pb2.TelemetryStreamResponse()).state, "")

    def test_boost(self):
        frame = mock_game.scene(4)
        boost = frame.vehicle.state.flight.instruments.boost
        boost.engaged, boost.reserves, boost.critical = True, 0.5, False
        v = tel.view_of(frame)
        self.assertEqual((v.boost, v.boosting, v.boost_locked), (0.5, True, False))
        frame.vehicle.state.power.powerplants = False       # reads zero then, which isn't "used up"
        self.assertIsNone(tel.view_of(frame).boost)
        frame.vehicle.state.power.powerplants = True
        frame.vehicle.state.flight.instruments.ClearField("boost")
        self.assertIsNone(tel.view_of(frame).boost)


class PerformanceTests(unittest.TestCase):
    def test_figures_reach_the_view(self):
        frame = mock_game.api_pb2.TelemetryStreamResponse()
        self.assertIsNone(tel.view_of(frame).fps)
        d = frame.game.debug
        d.fps, d.frame_time_ms = 50, 20
        v = tel.view_of(frame)
        self.assertEqual((v.fps, v.gpu_ms, v.vram, v.ping, v.server_fps), (50, None, None, None, None))
        d.gpu_ms, d.vram.used_mb, d.vram.budget_mb = 19, 4096, 8192
        d.network.ping_ms, d.network.packet_loss_percent, d.network.bits_per_second_in = 40, 2, 1000
        d.server.fps, d.server.min_frame_time_ms, d.server.max_frame_time_ms, d.server.hitch_count = 25, 30, 90, 3
        v = tel.view_of(frame)
        self.assertEqual((v.gpu_ms, v.vram, v.ping, v.loss, v.net), (19, (4096, 8192), 40, 2, (1000, 0)))
        self.assertEqual((v.server_fps, v.server_ms, v.server_hitches), (25, (30, 90), 3))

    def test_which_window_is_the_game(self):
        from focus import is_game
        for kind, title, expected in (("StarCitizen.exe", "", True), ("steam_app_12", "Star Citizen ", True),
                                      ("steam_app_12", "Other", False), ("firefox", "Star Citizen news", False),
                                      ("rsi launcher.exe", "RSI Launcher", False)):
            self.assertEqual(is_game(kind, title), expected)

    def test_gun_names(self):
        for raw, clean in (("GATS_BallisticGatling_S3_100742336", "Ballistic Gatling S3"),
                           ("CF-337 Panther Repeater", "CF-337 Panther Repeater"), ("12_34", "12"), ("", "")):
            self.assertEqual(tel.weapon_name(raw), clean)

    def test_what_holds_the_frame_rate_back(self):
        from companion import held_back_by
        for gpu, main, render, words in ((19, 12, 18, "graphics card"), (9, 19, 8, "main thread"),
                                         (9, 8, 18, "render thread"), (9, 8, 7, "frame limit"),
                                         (None, 8, 7, "Not held back")):
            self.assertIn(words, held_back_by(tel.View(frame_ms=20, gpu_ms=gpu, main_ms=main, render_ms=render)))
        self.assertEqual(held_back_by(tel.View()), "")


class WindowTests(unittest.TestCase):
    """Draws every demo scene. SC_SHOTS=<folder> also saves the pictures."""

    def test_scenes(self):
        import companion
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        window = companion.make_window(demo=True)
        self.addCleanup(window.watcher.server.stop, None)
        window.timer.stop()

        def order():
            cards = [window.card_box.itemAt(i).widget() for i in range(window.card_box.count())]
            return [card for card in cards if card in window.now_cards and not card.isHidden()]
        w, shots = window.watcher, os.environ.get("SC_SHOTS")
        w.stop()
        window.show()

        def show(name, frame, status=tel.CONNECTED):
            w.status = status
            contract = frame.actor.state.tracked_contract.details if frame else None
            w.current = lambda: (tel.view_of(frame) if frame else None, contract, False)
            for _ in range(3):
                window.tick()
                app.processEvents()
            if shots:
                window.grab().save(f"{shots}/{name}.png")

        show("station", mock_game.scene(0))
        self.assertEqual(window.w_name.text(), "Seraphim Station")
        self.assertEqual(window.w_zone.text(), "Armistice zone")
        self.assertTrue(window.ship.isHidden())
        self.assertEqual(window.tiles_shown, ["heart", "drunk", "outside", "gravity", "pressure"])
        show("quantum", mock_game.scene(1))
        self.assertIn("1:13 to go", window.t_info.text())
        self.assertEqual(order()[:2], [window.travel, window.ship])
        self.assertTrue(window.combat.isHidden())
        show("moon", mock_game.scene(2))
        self.assertTrue(window.combat.isHidden())       # landed: the guns don't matter
        self.assertFalse(window.ship.isHidden())
        parked = mock_game.scene(2)                     # as the real game sends a cold ship
        parked.vehicle.state.power.powerplants = False
        parked.vehicle.state.flight.instruments.hydrogen_fuel = 0
        parked.actor.state.operator_mode = mock_game.t.ACTOR_OPERATOR_MODE_COMBAT
        for gun in parked.weapons.weapons:
            gun.name, gun.is_powered, gun.ready_to_fire = "GATS_BallisticGatling_S3_" + "100742336" * 9, False, False
        show("parked", parked)
        self.assertIn("Powered off", window.s_info.text())
        self.assertEqual([name for name, bar in window.ship.bars.items() if not bar.isHidden()], ["Hull"])
        self.assertTrue(window.combat.isHidden())
        parked.vehicle.state.annunciators.misl = 5      # attacked while parked
        show("ambush", parked)
        self.assertEqual(order()[0], window.combat)
        self.assertEqual(window.f_guns.rows, [("Ballistic Gatling S3", ["off"] * 3)])
        self.assertLessEqual(window.scroll.widget().width(), window.scroll.viewport().width())
        window.danger_until = 0
        show("moon", mock_game.scene(2))
        self.assertTrue(window.travel.isHidden())
        self.assertEqual(window.w_chain.text(), "Stanton › Crusader › Daymar")
        lost = mock_game.scene(2)
        del lost.actor.state.location.hierarchy[:]
        show("lost", lost)
        self.assertIn("Last known", window.w_time.text())
        window.f_shields.set([1, 1, 1, 1])
        w._peak_g = 6.4
        show("fight", mock_game.scene(4))
        self.assertEqual(window.f_alert.text(), "Missile incoming")
        self.assertEqual([label.text() for _, label, _ in window.f_stores.values()], ["24 decoys", "6 noise"])
        self.assertEqual(window.f_guns.rows, [("CF-337 Panther Repeater", ["ready"] * 2),
                                              ("Tarantula GT-870", ["waiting"])])
        self.assertTrue(window.f_missiles.isHidden())
        self.assertEqual(order()[:2], [window.combat, window.ship])

        def dot(row, back):
            """The colour in the middle of a gun's dot, counted from the right."""
            z, guns = window.z, window.f_guns
            place = guns.mapTo(window, guns.rect().topRight())
            return window.grab().toImage().pixelColor(int(place.x() + 1 - (4 + 11 * back) * z),
                                                      int(place.y() + (18 * row + 9) * z))
        self.assertGreater(dot(0, 0).blue(), 150)       # ready is filled
        self.assertGreater(dot(0, 1).blue(), 150)
        self.assertLess(dot(1, 0).red(), 100)           # not ready is a ring
        show("missiles", mock_game.missile_mode(mock_game.scene(4)))
        self.assertTrue(window.f_missiles.isVisible() and window.f_guns.idle)
        self.assertLess(dot(0, 0).blue(), 100)
        many = mock_game.scene(4)
        many.weapons.countermeasures[0].amount = 0
        del many.weapons.weapons[:]
        for i, count in enumerate((8, 2, 1, 1, 1, 3)):
            for n in range(count):
                many.weapons.weapons.add(name=f"Gun {i} with quite a long name to fit", is_powered=i != 1,
                                         ready_to_fire=i != 1 and n != 3)
        show("many-guns", many)
        self.assertEqual((len(window.f_guns.rows), window.f_guns.more), (4, 4))
        self.assertEqual(window.f_guns.height(), int(5 * 18 * window.z))
        self.assertIn(companion.RED, window.f_stores["decoy"][1].styleSheet())
        self.assertLessEqual(window.scroll.widget().width(), window.scroll.viewport().width())
        calm = mock_game.scene(4)
        calm.vehicle.state.annunciators.Clear()
        show("calm", calm)
        self.assertEqual(order()[0], window.combat)     # stays first for a moment
        window.danger_until = 0
        show("calm", calm)
        self.assertEqual(order()[0], window.where)
        self.assertFalse(window.combat.isHidden())      # still flying ready for a fight
        calm.actor.state.location.armistice_zone = True
        show("calm", calm)
        self.assertTrue(window.combat.isHidden())
        for kind in ("heart", "mug", "thermometer", "radiation", "gravity", "pressure", "warning", "warp",
                     "decoy", "noise", "missile"):
            for value in (0, 1, 3, 150, -80):       # every icon draws at any value
                icon = companion.Icon(kind)
                icon.set(value)
                icon.advance(0.1)
                icon.grab()
        for faces in ([], [0.5], [1, 0], [1, 0.5, 0.1, 0], [1, 1, 1]):
            window.f_shields.set(faces)
            window.f_shields.grab()
        window.logbook.setChecked(True)
        show("logbook", mock_game.scene(4))
        records = window.ledger.lifetime()["records"]
        self.assertEqual(records["speed"][0], 412)      # quantum speed is left out
        self.assertAlmostEqual(records["g"][0], 6.4, 3)
        self.assertEqual((records["hottest"][0], records["coldest"][0]), (21, -38))
        self.assertTrue(window.where.isHidden())
        window.logbook.setChecked(False)
        self.assertTrue(window.records.isHidden())

        window.logbook.setChecked(True)
        window.performance.setChecked(True)     # one page at a time
        self.assertFalse(window.logbook.isChecked())
        now = time.monotonic()
        window.samples.clear()
        window.samples.extend((now - ago, 60 + ago % 20, 20 + ago % 7) for ago in range(290, 1, -1))
        window.samples.appendleft((now - 400, 1, 1))       # too old to count
        busy = mock_game.scene(4)
        busy.game.debug.server.fps = 25
        show("performance", busy)
        self.assertTrue(window.records.isHidden() and window.where.isHidden() and window.p_none.isHidden())
        self.assertEqual(window.p_fps.text(), f"{busy.game.debug.fps:.0f} fps")
        self.assertTrue(window.fps.isHidden())          # this page has it big
        self.assertIn("graphics card", window.p_limit.text())
        self.assertIn("lowest 20", window.p_server_recent.text())
        show("performance-menu", mock_game.scene(3))
        self.assertTrue(window.p_server.isHidden() and window.p_net.isHidden())
        bare = mock_game.scene(0)
        bare.game.ClearField("debug")
        w.cfg_missing = [tel.DETAILS_LINE]
        show("performance-off", bare)
        self.assertFalse(window.p_none.isHidden())
        self.assertTrue(window.p_game.isHidden())
        self.assertEqual(window.p_turn_on.isHidden(), w.live == tel.NOT_FOUND)
        w.cfg_missing = [tel.ENABLE_LINE]       # turned on in the game's options instead
        show("options", bare)
        self.assertNotIn("Telemetry is off", window.hint.text())
        w.cfg_missing = []
        window.options.setChecked(True)
        self.assertFalse(window.performance.isChecked())
        show("options-page", mock_game.scene(0))
        self.assertTrue(window.pin.isVisible() and window.about_button.isVisible())
        window.options.setChecked(False)
        busy.game.debug.fps = 87
        show("fps", busy)
        self.assertEqual((window.fps.text(), window.fps.isVisible()), ("87 fps", True))
        show("no-fps", bare)
        self.assertTrue(window.fps.isHidden())

        def rates(name, mine, server, frame=busy):
            """Show a frame after a few seconds at these frame rates."""
            window.samples.clear()
            window.samples.extend((time.monotonic() - ago, mine, server) for ago in (4, 3, 2, 1, 0))
            show(name, frame)
        rates("rates-good", 60, 25)
        self.assertEqual(window.fps.styleSheet(), "")
        self.assertTrue(window.trouble.isHidden() and window.player.isVisible())
        busy.game.debug.fps = busy.game.debug.server.fps = 2        # one bad frame changes no colour
        show("rates-hitch", busy)
        self.assertTrue(window.fps.styleSheet() == "" and window.trouble.isHidden())
        rates("rates-poor", 40, 8)
        self.assertIn(companion.AMBER, window.fps.styleSheet())
        self.assertIn(companion.AMBER, window.trouble.styleSheet())
        self.assertEqual(window.trouble.text(), "Server 8 fps")
        self.assertTrue(window.player.isHidden())       # makes room
        busy.game.debug.network.ping_ms, busy.game.debug.network.packet_loss_percent = 240, 5
        window.resize(companion.NARROWEST, window.height())
        rates("rates-bad", 20, 3)
        self.assertIn(companion.RED, window.fps.styleSheet())
        self.assertIn(companion.RED, window.trouble.styleSheet())
        self.assertEqual(window.trouble.text(), "Server 3 fps\nPing 240 ms\nLoss 5%")
        self.assertLessEqual(window.head.minimumSizeHint().width(), window.head.width())
        rates("rates-menu", 20, 3, mock_game.scene(3))
        self.assertTrue(window.fps.styleSheet() == "" and window.trouble.isHidden())
        window.resize(companion.WIDTH, window.height())
        window.samples.clear()
        for name, faces in (("down-bubble", [0]), ("down-back", [0.8, 0]), ("down-left", [0.9, 0.6, 0, 0.15])):
            down = mock_game.scene(4)
            del down.vehicle.state.shields.faces[:]
            down.vehicle.state.shields.faces.extend(faces)
            show(name, down)
            window.f_shields.flash = [0.0] * len(faces)     # past the white flash of the hit
            window.f_shields.phase = 0.75                   # the dimmest moment of the pulse
            ring = window.f_shields.grab().toImage()
            x, y = {1: (38, 70), 2: (38, 70), 4: (6, 38)}[len(faces)]       # on the side that is down
            colour = ring.pixelColor(x * ring.width() // 76, y * ring.height() // 76)
            self.assertGreater(colour.red(), 1.5 * colour.blue(), name)     # the empty track is bluish
            if shots:
                ring.save(f"{shots}/ring-{name}.png")
        def colour_at(degrees, radius):
            """Of the boost gauge, at an angle anticlockwise from the right."""
            picture = window.s_boost.grab().toImage()
            x, y = (38 + radius * math.cos(math.radians(degrees)), 38 - radius * math.sin(math.radians(degrees)))
            return picture.pixelColor(int(x * picture.width() / 76), int(y * picture.height() / 76))

        def fly(name, reserves, engaged=False, critical=False):
            flown = mock_game.scene(4)
            b = flown.vehicle.state.flight.instruments.boost
            b.reserves, b.engaged, b.critical = reserves, engaged, critical
            window.motion.setChecked(False)     # straight to the figure
            show(name, flown)
            return flown
        fly("boost-full", 1)
        self.assertTrue(window.s_boost.isVisible())
        self.assertGreater(colour_at(-30, 32).blue(), 150)      # full reaches the far end
        fly("boost-using", 0.6, engaged=True)
        self.assertLess(colour_at(-30, 32).blue(), 100)
        fly("boost-low", 0.35, engaged=True)
        window.s_boost.phase = 0.75     # the dimmest moment of the pulse
        fly("boost-locked", 0.12, critical=True)
        self.assertGreater(colour_at(-30, 32).red(), 1.5 * colour_at(-30, 32).blue())   # all of it turns red
        window.s_boost.set(0.5, glide=True)
        window.s_boost.advance(0.05)
        self.assertTrue(0.12 < window.s_boost.shown < 0.5)
        for _ in range(60):
            window.s_boost.advance(0.05)
        self.assertEqual(window.s_boost.shown, 0.5)
        long_name = fly("boost-empty", 0)
        self.assertTrue(window.s_boost.isVisible())             # used up, by a ship that had some
        long_name.vehicle.state.name = "Greycat Industrial " + "Longnamed" * 5
        show("boost-none", long_name)
        self.assertTrue(window.s_boost.isHidden())              # never had any
        long_name.vehicle.state.flight.instruments.boost.reserves = 1
        show("boost-long-name", long_name)
        self.assertTrue(window.s_boost.isVisible())
        self.assertLessEqual(window.scroll.widget().width(), window.scroll.viewport().width())
        self.assertGreaterEqual(window.s_name.height(), window.s_name.heightForWidth(window.s_name.width()))
        for step in (0, 1, 2, 3):                               # on foot, quantum travel, landed, menu
            show("boost-hidden", mock_game.scene(step))
            self.assertTrue(window.s_boost.isHidden(), step)
        window.motion.setChecked(True)
        arena = mock_game.scene(4)              # as the real game sends Pirate Swarm
        arena.game.game_mode = "EA_PirateSwarm"
        del arena.actor.state.location.hierarchy[:]
        arena.actor.vitals.body_temperature.current = 0
        show("arena", arena)
        self.assertEqual(window.state.text(), "Arena Commander")
        counted = window.ledger.session["arena"], window.ledger.session["verse"]
        self.assertGreater(counted[0], 0)
        show("arena", arena)
        self.assertGreater(window.ledger.session["arena"], counted[0])
        self.assertEqual(window.ledger.session["verse"], counted[1])
        for kind in ("verse", "arena", "client"):       # the widest they get
            window.times["Session", kind].setText("88:88:88")
            window.times["Total", kind].setText(hm(8888 * 3600))
        app.processEvents()     # until then the card still reports its old width
        self.assertLessEqual(window.playtime.minimumSizeHint().width(), companion.NARROWEST - 20)
        self.assertTrue(window.where.isHidden())        # not the last place in the verse
        self.assertNotIn("body", window.tiles_shown)
        self.assertFalse(window.combat.isHidden())

        from PySide6.QtCore import Qt

        def alpha():
            return window.grab().toImage().pixelColor(2, 2).alpha()
        window.front = mock.Mock()      # whether the game has focus
        window.front.in_front.return_value = True
        width = window.width()
        show("float", mock_game.scene(4))
        self.assertTrue(window.floating and window.isVisible())
        self.assertTrue(window.playtime.isHidden() and window.pin.isHidden())
        self.assertTrue(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertEqual(alpha(), 0)
        show("float-foot", mock_game.scene(0))
        self.assertEqual(window.height(), window._height_needed())      # no empty part over the game
        show("float-no-passphrase", None, tel.NO_PASS)
        self.assertTrue(window.enter_pass.isHidden())
        self.assertIn("Switch away", window.hint.text())
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                companion, "REQUEST", Path(folder) / "sc.request"), mock.patch.object(window, "demo", False):
            for wanted, pinned in (("toggle", False), ("show", False), ("toggle", True)):
                companion.ask_running(wanted)       # as a second start of the program does
                window._take_request()
                self.assertEqual((window.pin.isChecked(), window.floating), (pinned, pinned))
                self.assertEqual(os.listdir(folder), [])
        window.overlay.setChecked(False)        # on top as a normal window, such as on a second screen
        show("pinned-no-overlay", mock_game.scene(4))
        self.assertFalse(window.floating or window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(window.pin.isVisible() and window.playtime.isVisible())
        self.assertFalse(window.settings.value("overlay", True, type=bool))
        window.overlay.setChecked(True)
        self.assertTrue(window.floating)
        window.front.in_front.return_value = False
        show("menu", mock_game.scene(3))
        self.assertFalse(window.floating or window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertEqual(window.width(), width)
        self.assertTrue(0 < alpha() < 255 or os.name == "nt")
        window.pin.setChecked(False)
        self.assertEqual(alpha(), 255)

        # nothing is cut off at any width or text size, and only the text size changes the text
        with mock.patch.object(companion, "SHRINK_AFTER", 0):
            for new_width, size in ((companion.NARROWEST, 100), (520, 100), (350, 80), (350, 160)):
                window.text_size = size
                window._resize_text(0)
                window.resize(new_width, window.height())
                for name, scene in (("foot", 0), ("fight", 4)):
                    show(f"{name}-{new_width}-{size}", mock_game.scene(scene))
                    for _ in range(5):
                        app.processEvents()
                    bar = window.scroll.verticalScrollBar()
                    self.assertTrue(bar.maximum() == 0 or window.z == 0.75, (new_width, name, window.z))
                    self.assertLessEqual(window.height(), window.screen().availableGeometry().height())
                    self.assertLessEqual(window.z, size / 100)
                    self.assertGreaterEqual(window.width(), window.head.minimumSizeHint().width())
            window.text_size = 100
            window._resize_text(0)
        show("menu", mock_game.scene(3))
        self.assertTrue(window.where.isHidden())
        show("no-passphrase", None, tel.NO_PASS)
        self.assertFalse(window.enter_pass.isHidden())
        window.close()
        folder = window.temp_dir
        self.assertTrue(folder.is_dir())
        companion.remove_demo_folder(window)
        self.assertFalse(folder.exists())

    def test_only_a_demo_folder_is_removed(self):
        import companion
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "sc-companion"
            real.mkdir()
            window = mock.Mock(temp_dir=real)
            companion.remove_demo_folder(window)
            self.assertTrue(real.is_dir())
            companion.remove_demo_folder(mock.Mock(temp_dir=None))

    def test_pixel_sizes_scale(self):
        import re

        import companion
        sheets = [companion.STYLE, companion.CLEAR_STYLE, companion.FLOAT_STYLE,
                  "px 7px 1.5px end 12", "", "3px", "a px b 40pxpx"]
        for sheet in sheets:
            for z in (0.75, 1, 1.25, 1.5, 2):
                old = re.sub(r"(\d+)px", lambda m, z=z: f"{int(int(m[1]) * z)}px", sheet)
                self.assertEqual(companion.scale_px(sheet, z), old)


if __name__ == "__main__":
    unittest.main()
