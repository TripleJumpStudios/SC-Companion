# SC Companion

[![CodeQL](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/codeql.yml/badge.svg)](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/codeql.yml)
[![Ruff](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/ruff.yml/badge.svg)](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/ruff.yml)
[![Coverage](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/coverage.yml/badge.svg)](https://github.com/TripleJumpStudios/SC-Companion/actions/workflows/coverage.yml)
[![Quality Gate](https://sonarcloud.io/api/project_badges/measure?project=TripleJumpStudios_SC-Companion&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=TripleJumpStudios_SC-Companion)

A small side window for Star Citizen. It shows where you are, quantum travel, your ship, shields and
weapons, vitals, your tracked contract and your playtime, with little animated icons. A logbook keeps
your records and your favourite ships and places.

**Unofficial and independent.** Not endorsed or supported by Roberts Space Industries or Cloud
Imperium Games. Free, and always will be.

![The window on foot, in quantum travel, in a fight, and showing the logbook, with demo data](images/screenshot.png)

## Install

Download the file for your system from the [Releases page](https://github.com/TripleJumpStudios/SC-Companion/releases). There is nothing to install.

- **Windows:** run `SC-Companion-Windows.exe`. Windows may say the publisher is unknown, because the
  file isn't signed.
- **Linux:** make the file executable (`chmod +x SC-Companion-Linux`) and run it. The game can be in
  any Wine prefix.

Then:

1. If it can't find the game, press **Find game folder** and pick the `LIVE` folder.
2. Press **Turn on telemetry**. This adds `server.game.telemetry.enabled = 1` to the game's `user.cfg`
   and keeps a copy of the old file. You can add the line yourself instead.
3. Restart the game. The window connects when the main menu appears.

If it asks for a passphrase, copy it from the game: Options > Comms, FOIP, VR & Head Tracking.

On first run it rebuilds your past playtime from the game's own logs. Those only go back to your
current installation.

To look around without the game, start it with `--demo`.

## What it reads, and what it keeps

- It reads the game's telemetry on your own computer (`127.0.0.1:2942`), the game's logs, the
  telemetry passphrase in your game profile, and the list of running programs, to see whether the game
  is open.
- It never sends game actions. Nothing leaves your computer: no account, server or analytics.
- It keeps playtime, places, ships, records and aUEC changes in `~/.local/share/sc-companion` and
  `~/.local/share/sc_playtime.json` (Windows: the same names in `%LOCALAPPDATA%`). Settings, and the
  passphrase if you typed it in, are in `~/.config/sc-companion` (Windows: `%APPDATA%\sc-companion`).
- It keeps these until you delete them. Deleting them removes everything it stored.

## Limits

- It shows only what the game sends. There are no map coordinates, other players, kills or cargo.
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
