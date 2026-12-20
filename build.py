#!/usr/bin/env python3
"""Make the one-file program for the system this runs on: dist/SC-Companion-Linux or -Windows.exe

Needs PyInstaller and requirements.txt. SC_VERSION and SC_URL end up in the About box.
"""
import os
import sys
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "build"
NAME = "SC-Companion-" + ("Windows" if os.name == "nt" else "Linux")
PACKAGES = ("PySide6-Essentials", "PySide6", "shiboken6", "grpcio", "protobuf", "psutil",
            "typing-extensions", "pyinstaller")


def licences():
    """Every licence the finished file has to carry, as one text."""
    parts = [("SC Companion", (HERE / "LICENSE").read_text(encoding="utf-8")),
             ("SC Companion uses Star Citizen's telemetry protocol files under these terms",
              (HERE / "proto/LICENSE").read_text(encoding="utf-8"))]
    for path in sorted((HERE / "licences").glob("*.txt")):
        parts.append((path.stem, path.read_text(encoding="utf-8")))
    for package in PACKAGES:
        try:
            dist = metadata.distribution(package)
        except metadata.PackageNotFoundError:
            continue
        texts = [f for f in dist.files or [] if any(
            word in f.name.lower() for word in ("licen", "copying", "notice")) and f.suffix != ".py"]
        body = "\n\n".join(f.locate().read_text(encoding="utf-8", errors="replace")
                           for f in texts if f.locate().is_file())
        parts.append((f"{package} {dist.version}",
                      body or str(dist.metadata.get("License-Expression") or dist.metadata.get("License"))))
    parts.append((f"Python {sys.version.split()[0]}", "Python Software Foundation License, "
                  "https://docs.python.org/3/license.html"))
    return "\n\n".join(f"{'=' * 78}\n{title}\n{'=' * 78}\n\n{text.strip()}" for title, text in parts) + "\n"


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import PyInstaller.__main__
    sys.path.insert(0, str(HERE))
    from icons import app_image
    OUT.mkdir(exist_ok=True)
    (OUT / "LICENCES.txt").write_text(licences(), encoding="utf-8")
    (OUT / "build_info.py").write_text(
        f"VERSION = {os.environ.get('SC_VERSION', 'test build')!r}\nURL = {os.environ.get('SC_URL', '')!r}\n",
        encoding="utf-8")
    icon = OUT / "icon.ico"
    if not app_image(256).save(str(icon)):
        sys.exit("Couldn't write the icon")
    PyInstaller.__main__.run([
        str(HERE / "companion.py"), "--onefile", "--windowed", "--noconfirm", "--clean",
        "--name", NAME, "--icon", str(icon), "--paths", str(OUT), "--hidden-import", "build_info",
        "--add-data", f"{OUT / 'LICENCES.txt'}{os.pathsep}.",
        "--exclude-module", "PyQt6", "--exclude-module", "tkinter",
        "--distpath", str(HERE / "dist"), "--workpath", str(OUT / "work"), "--specpath", str(OUT)])


if __name__ == "__main__":
    main()
