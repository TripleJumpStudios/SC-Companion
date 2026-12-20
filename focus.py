"""Whether the game is the window in front. Only reads which window is active, never its contents."""
import ctypes as C

from places import WINDOWS

GAME = "starcitizen.exe"


def is_game(kind, title):
    """Wine names the window after the program; Steam calls it steam_app_<number>."""
    kind = kind.lower()
    return kind == GAME or kind.startswith("steam_app_") and title.lower().startswith("star citizen")


class _X11:
    def __init__(self):
        x = self.x = C.CDLL("libX11.so.6")
        window = C.c_ulong
        x.XOpenDisplay.restype = C.c_void_p
        x.XOpenDisplay.argtypes = [C.c_char_p]
        x.XDefaultRootWindow.restype = window
        x.XDefaultRootWindow.argtypes = [C.c_void_p]
        x.XInternAtom.restype = C.c_ulong
        x.XInternAtom.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
        x.XGetWindowProperty.argtypes = [
            C.c_void_p, window, C.c_ulong, C.c_long, C.c_long, C.c_int, C.c_ulong, C.POINTER(C.c_ulong),
            C.POINTER(C.c_int), C.POINTER(C.c_ulong), C.POINTER(C.c_ulong), C.POINTER(C.c_void_p)]
        x.XFree.argtypes = [C.c_void_p]
        self.display = x.XOpenDisplay(None)
        if not self.display:
            raise OSError("no X display")
        # a window can close between two questions; the default handler would end the program
        self.ignore = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p)(lambda _display, _error: 0)
        x.XSetErrorHandler(self.ignore)
        self.root = x.XDefaultRootWindow(self.display)
        self.atoms = {name: x.XInternAtom(self.display, name, 0)
                      for name in (b"_NET_ACTIVE_WINDOW", b"WM_CLASS", b"_NET_WM_NAME")}

    def _read(self, window, name):
        """A property as bytes, or as a list of numbers when it holds those."""
        kind, size, count, left, data = C.c_ulong(), C.c_int(), C.c_ulong(), C.c_ulong(), C.c_void_p()
        self.x.XGetWindowProperty(self.display, window, self.atoms[name], 0, 256, 0, 0, C.byref(kind),
                                  C.byref(size), C.byref(count), C.byref(left), C.byref(data))
        if not data.value:
            return b""
        try:
            if size.value == 32:
                return list(C.cast(data, C.POINTER(C.c_ulong))[:count.value])
            return C.string_at(data, count.value)
        finally:
            self.x.XFree(data)

    def in_front(self):
        active = self._read(self.root, b"_NET_ACTIVE_WINDOW")
        if not active or not active[0]:
            return False
        kinds = (self._read(active[0], b"WM_CLASS") or b"").split(b"\0")
        title = self._read(active[0], b"_NET_WM_NAME") or b""
        return any(is_game(kind.decode(errors="replace"), title.decode(errors="replace")) for kind in kinds)


class _Windows:
    def __init__(self):
        self.user = C.windll.user32
        self.user.GetForegroundWindow.restype = C.c_void_p
        self.user.GetWindowThreadProcessId.argtypes = [C.c_void_p, C.POINTER(C.c_ulong)]

    def in_front(self):
        import psutil
        pid = C.c_ulong()
        self.user.GetWindowThreadProcessId(self.user.GetForegroundWindow(), C.byref(pid))
        try:
            return psutil.Process(pid.value).name().lower() == GAME
        except psutil.Error:
            return False


def watcher():
    """An object whose in_front() says whether the game has focus, or None where that can't be known."""
    try:
        return _Windows() if WINDOWS else _X11()
    except (OSError, AttributeError):
        return None
