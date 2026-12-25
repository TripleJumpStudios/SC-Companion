# SC Companion

[![CodeQL](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/codeql.yml/badge.svg)](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/codeql.yml)
[![Ruff](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/ruff.yml/badge.svg)](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/ruff.yml)
[![Coverage](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/coverage.yml/badge.svg)](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/coverage.yml)
[![Quality Gate](https://sonarcloud.io/api/project_badges/measure?project=TripleJumpStudios_SC-Companion&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=TripleJumpStudios_SC-Companion)

A small side window for Star Citizen. It shows where you are, quantum travel, your ship, boost, shields
and weapons, vitals, your tracked contract and your playtime, with little animated icons. Arena Commander
time is counted separately from time in the verse. A logbook keeps your records and your favourite ships
and places, and a performance page shows your frame rate, the server's, your connection and video memory.

**Unofficial and independent.** Not endorsed or supported by Roberts Space Industries or Cloud
Imperium Games. Free, and always will be.

![The window on foot, in quantum travel, in a fight, and showing the performance page and the logbook, with demo data](images/screenshot.png)

## Install

Download the file for your system from the [Releases page](https://github.com/TripleJumpStudios/SC-Companion/releases). There is nothing to install.

- **Windows:** run `SC-Companion-Windows.exe`. Windows may say the publisher is unknown, because the
  file isn't signed.
- **Linux:** make the file executable (`chmod +x SC-Companion-Linux`) and run it. The game can be in
  any Wine prefix.

Then:

1. If it can't find the game, press **Find game folder** and pick the `LIVE` folder.
2. Press **Turn on telemetry**. This adds `server.game.telemetry.enabled = 1`, and
   `server.game.telemetry.debug.displayinfo = 1` for the performance page, to the game's `user.cfg` and
   keeps a copy of the old file. You can add the lines yourself instead. If telemetry was already on,
   the button for the second line is on the **Performance** page.
3. Restart the game. The window connects when the main menu appears.

If it asks for a passphrase, copy it from the game: Options > Comms, FOIP, VR & Head Tracking. **Game
Telemetry Actions** can stay off; SC Companion never uses it.

On first run it rebuilds your past playtime from the game's own logs. Those only go back to your
current installation.

**On top** keeps the window above a full-screen game. While you are in the game it floats there,
see-through and without buttons; switch away from the game (Alt+Tab) and it is a normal window again, to
click, move or resize. It floats wherever you leave it. **Options** sets how see-through it is. To switch
On top on or off while playing, click the tray icon, or give a keyboard shortcut the command
`SC-Companion-Linux --overlay` (`SC-Companion-Windows.exe --overlay`). On Windows the game has to run
borderless, not in exclusive full screen.

To keep it a normal window that stays on top, such as on a second screen, turn off **Overlay** in
**Options**.

The window's height follows what there is to show. **Options** has a text size setting.

The main page changes with what you are doing: combat comes first under attack, the trip during quantum
travel, and your surroundings on foot.

To look around without the game, start it with `--demo`.

## What it reads, and what it keeps

- It reads the game's telemetry on your own computer (`127.0.0.1:2942`), the game's logs and `user.cfg`, and
  the telemetry passphrase in your game profile.
- It checks the running programs to see whether the game is open. On Linux it does that by reading their command
  lines, on Windows their names and, for the game itself, its command line and folder. It stores none of this,
  except the game's folder if you pick it yourself.
- It checks which window is in front, so that it floats only over the game. On Linux it reads that
  window's program name and title, on Windows only the program name. It never reads what is in a window,
  and it doesn't store any of this.
- It never sends game actions. Nothing leaves your computer: no account, server or analytics.
- For each session it keeps your playtime, the places you were and when, your ships, records and deaths, and your
  aUEC balance at the start and end. These are plain text files in `~/.local/share/sc-companion` and
  `~/.local/share/sc_playtime.json` (Windows: the same names in `%LOCALAPPDATA%`). Settings, and the
  passphrase if you typed it in, are in `~/.config/sc-companion` (Windows: `%APPDATA%\sc-companion`).
- It keeps these until you delete them. Two things are kept elsewhere: playtime reports you make with **Export**
  are in your home folder (`sc_playtime_<date>.txt`), and the copy of your old `user.cfg` is beside the
  original.

## Security and quality

SC Companion reads a passphrase and your game's logs, so security and privacy are taken seriously.

- **Local only:** the only connection it makes is to the game on your own computer. There is no update
  check, account or analytics.
- **Your passphrase:** it is used only to connect to the game. It is saved only if you type it in, as a plain
  text file, which on Linux only your user account can read.
- **Your game files:** the only one it changes is `user.cfg`, and only after you agree. It keeps a copy of the
  old file.
- **Security scanning (CodeQL):** the Python code and the GitHub workflows are scanned on every push to `main`
  and every pull request.
- **Code quality (SonarCloud, Ruff) and tests:** these run on every push to `main` and every pull request too.
  The results are in the badges at the top. The protocol code generated from CIG's files is left out of the
  scans.
- **Builds:** GitHub builds the downloads from the code in this repository, with every Python package locked
  to a known version and checksum. Each file has to start and show demo data before it can be released.

To report a vulnerability privately, see [SECURITY.md](SECURITY.md).

## AI assistance

This project is developed with the help of AI. To keep it correct and safe:

- The maintainer decides what goes in, tries it with the real game, and is accountable for all the code in
  this repository.
- All of the project's own code goes through the checks above, whoever or whatever wrote it.

## Limits

- It shows only what the game sends. There are no map coordinates, other players, kills or cargo,
  and nothing about your missiles beyond missile mode being selected.
- Records and favourites start from the day you first use it.
- The game gives no unit for radiation, so it is shown as a plain number.
- The Windows version is new and has had little testing.

For help, bugs or privacy questions, open an issue here. Never post your passphrase.

## Run or build from source

    pip install -r requirements.txt
    python companion.py            # or: python companion.py --demo
    python -m unittest             # tests; no game needed
    pip install pyinstaller
    python build.py                # makes dist/SC-Companion-...

If Python complains about the generated protocol code, run `pip install grpcio-tools`, then
`python -m grpc_tools.protoc -Iproto --python_out=. proto/sc/game/telemetry/v1/api.proto proto/sc/game/telemetry/v1/types.proto`.

Pushing a tag such as `v1.0` builds the Windows and Linux files on GitHub and puts them in a draft release.

## Licences

SC Companion's own code is under the MIT licence in `LICENSE`. That doesn't cover CIG's files: the files in `proto/`, and the code in `sc/` generated from them, come from
[StarDeck](https://github.com/cig-oss/sc-stardeck-plugin) and are under the Star Citizen Developer
Terms and Licence in `proto/LICENSE`: free, non-commercial Star Citizen projects only. The window uses
Qt through PySide6 under the LGPL 3.0. Every licence is in the program under About > Show Details.
