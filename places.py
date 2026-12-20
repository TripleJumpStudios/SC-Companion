"""Where files live on each system."""
import os
import tempfile
from pathlib import Path

WINDOWS = os.name == "nt"

if WINDOWS:
    _roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    _local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    CONFIG_DIR, SHARE = _roaming / "sc-companion", _local
else:
    CONFIG_DIR, SHARE = Path.home() / ".config/sc-companion", Path.home() / ".local/share"

LOCK_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
