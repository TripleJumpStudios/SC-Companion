"""Run: python3 -m unittest -v   (no game, no display, no real files)"""
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import history
import mock_game
import telemetry as tel
from playtime import Ledger, report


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
        self.assertTrue(tel.telemetry_enabled(self.dir))
        for old in (b"r_x = 1", b"a\r\nserver.game.telemetry.enabled = 0\r\nb = 2\r\n"):
            cfg.write_bytes(old)
            (self.dir / "user.cfg.before-sc-companion").unlink(missing_ok=True)
            tel.enable_telemetry(self.dir)
            self.assertTrue(tel.telemetry_enabled(self.dir))
            self.assertEqual((self.dir / "user.cfg.before-sc-companion").read_bytes(), old)
            for line in old.splitlines():
                if b"telemetry" not in line:
                    self.assertIn(line, cfg.read_bytes().splitlines())
            self.assertEqual(cfg.read_bytes().count(b"telemetry"), 1)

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
            with mock.patch("psutil.process_iter", lambda _attrs: processes):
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


class WindowTests(unittest.TestCase):
    """Draws every demo scene. SC_SHOTS=<folder> also saves the pictures."""

    def test_scenes(self):
        import companion
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        window = companion.make_window(demo=True)
        self.addCleanup(window.watcher.server.stop, None)
        window.timer.stop()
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
        show("quantum", mock_game.scene(1))
        self.assertIn("1:13 to go", window.t_info.text())
        show("moon", mock_game.scene(2))
        self.assertFalse(window.ship.isHidden())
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
        self.assertIn("24 decoys", window.f_stores.text())
        self.assertIn("Panther Repeater ×2: ready", window.f_guns.text())
        for kind in ("heart", "mug", "thermometer", "radiation", "gravity", "pressure", "warning", "warp"):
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
        show("menu", mock_game.scene(3))
        self.assertTrue(window.where.isHidden())
        show("no-passphrase", None, tel.NO_PASS)
        self.assertFalse(window.enter_pass.isHidden())
        window.close()


if __name__ == "__main__":
    unittest.main()
