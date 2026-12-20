"""Small animated icons, all drawn here (the game's own art isn't licensed for reuse).

Each icon moves with the live value: the heart beats at your heart rate, the ball falls at
local gravity, the mug sways as you get drunker.
"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

TEAL, AMBER, RED, GREEN, DIM = "#5cc8d6", "#e0a84a", "#e5645a", "#6fc28b", "#8593a0"
BLUE, TRACK = "#6fa8ff", "#2a343e"
TURN = 2 * math.pi
SHIP = ((38, 20), (43, 38), (54, 50), (43, 48), (38, 54), (33, 48), (22, 50), (33, 38))

# animation cycles per second for an icon's value; the others stand still
SPEEDS = {"heart": lambda v: min(v, 240) / 60,
          "mug": lambda v: 0.3 + 0.15 * v if v else 0,
          "radiation": lambda v: min(1.0, 0.1 + v / 20) if v > 0 else 0,
          "gravity": lambda v: min(2.5, 0.9 * math.sqrt(v)) if v > 0.02 else 0.15,
          "warning": lambda v: 2.5 if v else 0,
          "warp": lambda _: 0.9,
          "thermometer": lambda v: 0.6 if v >= 45 or v <= -10 else 0}


def level_colour(level):
    """For something that should be full: red when nearly gone, yellow from half."""
    if level <= 0.2:
        return RED
    return AMBER if level <= 0.5 else TEAL


def app_image(size=256):
    """The program's own icon: the little ship inside its shield ring."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(0)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 76, size / 76)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#1a2128"))
    p.drawRoundedRect(QRectF(0, 0, 76, 76), 16, 16)
    p.setBrush(QColor("#dde5ec"))
    p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in SHIP]))
    for centre, colour in ((90, TEAL), (180, TEAL), (270, TEAL), (0, AMBER)):
        p.setPen(QPen(QColor(colour), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        p.drawArc(QRectF(9, 9, 58, 58), (centre - 36) * 16, 72 * 16)
    p.end()
    return image


class Icon(QWidget):
    """Drawn on a 36 x 36 grid and scaled to `size`."""

    def __init__(self, kind, size=36):
        super().__init__()
        self.kind, self.value, self.phase, self.size_at_1 = kind, 0.0, 0.0, size
        self.zoom(1)

    def zoom(self, z):
        self.setFixedSize(int(self.size_at_1 * z), int(self.size_at_1 * z))

    def set(self, value):
        if value != self.value:
            self.value = value
            self.update()

    def advance(self, dt):
        speed = SPEEDS[self.kind](self.value) if self.kind in SPEEDS else 0
        if speed:
            self.phase += dt * speed    # added up, so a changing heart rate never jumps
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 36, self.height() / 36)
        p.setPen(Qt.PenStyle.NoPen)
        getattr(self, "_" + self.kind)(p)

    @staticmethod
    def _line(p, colour, width=2.0):
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(colour), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))

    def _heart(self, p):
        bpm, t = self.value, self.phase % 1
        beat = math.exp(-7 * t) + 0.5 * math.exp(-9 * ((t - 0.25) % 1)) if bpm else 0
        p.translate(18, 19)
        p.scale(0.92 + 0.16 * beat, 0.92 + 0.16 * beat)
        path = QPainterPath(QPointF(0, 11))
        path.cubicTo(-20, -2, -11, -16, 0, -6)
        path.cubicTo(11, -16, 20, -2, 0, 11)
        p.setBrush(QColor(RED if bpm else DIM))
        p.drawPath(path)

    def _mug(self, p):
        level = max(0, min(3, int(self.value)))
        sway = math.sin(TURN * self.phase) * 5 * level
        p.translate(17, 32)
        p.rotate(sway)
        p.translate(-17, -32)
        glass = QPainterPath()
        glass.addRoundedRect(QRectF(8, 9, 17, 22), 3, 3)
        if level:
            p.save()
            p.setClipPath(glass)
            p.rotate(-sway * 0.8)       # the drink stays nearer level than the glass
            top = 27 - 5 * level
            p.setBrush(QColor(AMBER))
            p.drawRect(QRectF(-10, top, 60, 40))
            p.setBrush(QColor("#f4e3bd"))
            p.drawRect(QRectF(-10, top, 60, 2.5))
            for i in range(3):
                rise = (self.phase * 0.8 + i / 3) % 1
                p.drawEllipse(QPointF(12 + 4.5 * i, 31 - rise * (29 - top)), 1.1, 1.1)
            p.restore()
        self._line(p, "#dde5ec" if level else DIM)
        p.drawPath(glass)
        p.drawArc(QRectF(21, 14, 10, 11), -80 * 16, 160 * 16)

    def _thermometer(self, p):
        temp = self.value
        colour = BLUE if temp <= 0 else TEAL
        if temp >= 45:
            colour = RED
        self._line(p, DIM, 1.6)
        p.drawRoundedRect(QRectF(14, 4, 8, 22), 4, 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(colour))
        p.drawEllipse(QPointF(18, 28), 5.5, 5.5)
        height = 3 + 16 * max(0.0, min(1.0, (temp + 60) / 140))
        p.drawRoundedRect(QRectF(16, 26 - height, 4, height + 2), 2, 2)
        if temp >= 45:      # heat shimmer
            self._line(p, AMBER, 1.5)
            for x in (6, 30):
                wave = QPainterPath(QPointF(x, 24))
                for i in range(1, 9):
                    wave.lineTo(x + 1.8 * math.sin(i * 0.9 + TURN * self.phase), 24 - i * 2)
                p.drawPath(wave)
        elif temp <= -10:   # snow
            p.setBrush(QColor("#dde5ec"))
            for i, x in enumerate((5, 9, 28, 32)):
                p.drawEllipse(QPointF(x, 4 + 28 * ((self.phase * 0.5 + i * 0.29) % 1)), 1.2, 1.2)

    def _radiation(self, p):
        colour = RED if self.value >= 10 else AMBER
        if self.value <= 0:
            colour = DIM
        p.translate(18, 18)
        p.rotate(360 * self.phase / 3)
        p.setBrush(QColor(colour))
        p.drawEllipse(QPointF(0, 0), 3, 3)
        for i in range(3):
            blade = QPainterPath()
            blade.arcMoveTo(QRectF(-14, -14, 28, 28), 60 + 120 * i)
            blade.arcTo(QRectF(-14, -14, 28, 28), 60 + 120 * i, 60)
            blade.arcTo(QRectF(-5, -5, 10, 10), 120 + 120 * i, -60)
            blade.closeSubpath()
            p.drawPath(blade)

    def _gravity(self, p):
        t = self.phase % 1
        if self.value > 0.02:
            y = 26 - 19 * 4 * t * (1 - t)       # a real bounce: parabola, faster in stronger gravity
            x, squash = 18, 1.2 if min(t, 1 - t) < 0.05 else 1
        else:                                   # weightless: drifts in a slow loop
            x, y, squash = 18 + 6 * math.cos(TURN * t), 16 + 5 * math.sin(2 * TURN * t), 1
        self._line(p, DIM)
        p.drawLine(QPointF(7, 32), QPointF(29, 32))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(AMBER if self.value >= 1.5 else TEAL))
        p.drawEllipse(QPointF(x, y), 4.6 * squash, 4.6 / squash)

    def _pressure(self, p):
        self._line(p, TRACK, 3)
        p.drawArc(QRectF(5, 7, 26, 26), -30 * 16, 240 * 16)
        share = max(0.0, min(1.0, self.value / 2))
        colour = RED if self.value < 0.2 or self.value > 1.7 else TEAL
        self._line(p, colour, 3)
        p.drawArc(QRectF(5, 7, 26, 26), 210 * 16, int(-240 * share * 16))
        angle = math.radians(210 - 240 * share)
        self._line(p, "#dde5ec", 2)
        p.drawLine(QPointF(18, 20), QPointF(18 + 9 * math.cos(angle), 20 - 9 * math.sin(angle)))

    def _warning(self, p):
        lit = self.value and self.phase % 1 < 0.6
        colour = RED if self.value else DIM
        self._line(p, colour, 2.2)
        if lit:
            p.setBrush(QColor(RED))
        p.drawPolygon(QPolygonF([QPointF(18, 5), QPointF(32, 30), QPointF(4, 30)]))
        self._line(p, "#11161b" if lit else colour, 2.6)
        p.drawLine(QPointF(18, 14), QPointF(18, 21))
        p.drawPoint(QPointF(18, 26))

    def _warp(self, p):
        """Streaks flying outward; value 0..1 is how far the drive has spooled."""
        for i in range(14):
            angle = i * 2.4
            t = (self.phase + i * 0.37) % 1
            near = 2 + 15 * t * t
            far = near + (1 + 7 * self.value) * t
            c, s = math.cos(angle), math.sin(angle)
            colour = QColor(TEAL if i % 3 else "#dde5ec")
            colour.setAlphaF(min(1.0, 0.15 + t))
            self._line(p, colour, 1.0 + t)
            p.drawLine(QPointF(18 + near * c, 18 + near * s), QPointF(18 + far * c, 18 + far * s))


class Graph(QWidget):
    """A line of (seconds ago, value) points, newest at the right. The scale starts at zero."""

    def __init__(self, span):
        super().__init__()
        self.span, self.points, self.top = span, [], 30
        self.zoom(1)

    def zoom(self, z):
        self.z = z
        self.setFixedHeight(int(54 * z))

    def set(self, points):
        self.points = list(points)
        highest = max((value for _, value in self.points), default=0)
        self.top = max(30, 30 * math.ceil(highest / 30))
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.z, self.z)
        left, width, height = 26, self.width() / self.z - 28, self.height() / self.z - 12
        font = p.font()
        font.setPixelSize(10)
        p.setFont(font)
        for part in (0, 0.5, 1):
            y = 6 + height * (1 - part)
            p.setPen(QPen(QColor(TRACK), 1))
            p.drawLine(QPointF(left, y), QPointF(left + width, y))
            p.setPen(QColor(DIM))
            p.drawText(QRectF(0, y - 6, left - 5, 12), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{self.top * part:.0f}")
        p.setPen(QPen(QColor(TEAL), 1.6))
        dots = [(ago, QPointF(left + width * (1 - ago / self.span), 6 + height * (1 - value / self.top)))
                for ago, value in self.points if ago <= self.span]
        for (ago, dot), (next_ago, next_dot) in zip(dots, dots[1:], strict=False):
            if ago - next_ago < 5:      # a longer gap is a loading screen or lost data
                p.drawLine(dot, next_dot)


class Shields(QWidget):
    """A ship seen from above with its shield faces: 1 bubble, 2 front/back, or 4 quadrants."""

    def __init__(self):
        super().__init__()
        self.faces, self.flash, self.phase = [], [], 0.0
        self.zoom(1)

    def zoom(self, z):
        self.setFixedSize(int(76 * z), int(76 * z))

    def set(self, faces):
        faces = list(faces)
        if len(faces) != len(self.flash):
            self.flash = [0.0] * len(faces)
        elif self.faces:
            for i, (old, new) in enumerate(zip(self.faces, faces, strict=True)):
                if new < old - 0.005:
                    self.flash[i] = 1.0     # that side was just hit
        if faces != self.faces:
            self.faces = faces
            self.update()

    def advance(self, dt):
        if any(self.flash) or any(f <= 0.2 for f in self.faces):
            self.flash = [max(0.0, f - 2.5 * dt) for f in self.flash]
            self.phase += dt * 1.5
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 76, self.height() / 76)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#51606d"))
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in SHIP]))
        # degrees, anticlockwise from the right; the game sends front, back, left, right
        centres, span = {1: ((90,), 360), 2: ((90, 270), 160)}.get(
            len(self.faces), ((90, 270, 180, 0), 72))
        box = QRectF(6, 6, 64, 64)
        for level, flash, centre in zip(self.faces, self.flash, centres, strict=False):
            start = int((centre - span / 2) * 16)
            p.setPen(QPen(QColor(TRACK), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawArc(box, start, span * 16)
            colour = QColor(level_colour(level))
            if level <= 0.2:
                colour.setAlphaF(0.75 + 0.25 * math.sin(TURN * self.phase))     # never too dim to see
            if flash:
                colour = QColor("#ffffff") if flash > 0.5 else colour.lighter(150)
            p.setPen(QPen(colour, 5 + 3 * flash, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            # shrinks toward the middle of its side; once down, the whole side pulses red
            filled = span * level if level > 0.01 else span
            p.drawArc(box, int((centre - filled / 2) * 16), int(filled * 16))
