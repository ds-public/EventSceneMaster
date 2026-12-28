"""命令の動き方を示すアイコンと説明。形でも見分けられるようにし、選んだ行の上でも見えるよう白く縁取る。"""

from functools import cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen

from .commands import TIMINGS
from .menu_icons import menu_icon, points

PURPLE = "#7B3FC4"
RED, BLUE, WHITE, DARK, GOLD = "#D93636", "#2673D9", "#FFFFFF", "#3A3D44", "#F2A200"


def _outlined(p, draw, color):
    """白い縁を付けて塗る。"""
    p.setBrush(QColor(color))
    p.setPen(QPen(QColor(WHITE), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    draw()
    p.setPen(Qt.PenStyle.NoPen)
    draw()


def parallel(p, _):
    """流れた先に、受け止める壁がある。"""
    def draw():
        p.drawPolygon(points((2, 9), (9, 9), (9, 4), (17, 12), (9, 20), (9, 15), (2, 15)))
        p.drawRect(QRectF(19, 3, 3, 18))
    _outlined(p, draw, RED)


def background(p, _):
    """途切れながら、そのまま流れ去る。"""
    def draw():
        p.drawRect(QRectF(1.5, 9, 2, 6))
        p.drawRect(QRectF(5.5, 9, 3, 6))
        p.drawPolygon(points((10.5, 9), (13, 9), (13, 4), (22, 12), (13, 20), (13, 15), (10.5, 15)))
    _outlined(p, draw, BLUE)


def instant(p, _):
    """白い四角と、一瞬の稲妻。"""
    p.setBrush(QColor(WHITE))
    p.setPen(QPen(QColor(DARK), 1.6))
    p.drawRoundedRect(QRectF(2.5, 2.5, 19, 19), 2, 2)
    p.setBrush(QColor(DARK))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPolygon(points((13.5, 5), (7, 13), (11.3, 13), (10, 19), (17, 10.6), (12.6, 10.6)))


def blocking(p, _):
    """丸いストップウォッチ。"""
    def body():
        p.drawRect(QRectF(10, 1.5, 4, 3))
        p.drawEllipse(QPointF(12, 13.5), 9, 9)
    _outlined(p, body, DARK)
    p.setBrush(QColor(WHITE))
    p.drawEllipse(QPointF(12, 13.5), 6.8, 6.8)
    p.setBrush(QColor(GOLD))
    p.drawPie(QRectF(6.7, 8.2, 10.6, 10.6), 0, 90 * 16)
    p.setPen(QPen(QColor(DARK), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(12, 13.5), QPointF(12, 8.8))
    p.drawLine(QPointF(12, 13.5), QPointF(15.2, 13.5))


def control(p, _):
    """1 本の道が、2 本に分かれる。"""
    p.setBrush(Qt.BrushStyle.NoBrush)
    for color, width in ((WHITE, 6), (PURPLE, 3)):
        p.setPen(QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(points((3, 12), (8, 12), (14, 6), (16, 6)))
        p.drawPolyline(points((8, 12), (14, 18), (16, 18)))

    def heads():
        p.drawPolygon(points((15, 2), (22, 6), (15, 10)))
        p.drawPolygon(points((15, 14), (22, 18), (15, 22)))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(PURPLE))
    heads()


_DRAWS = {"parallel": parallel, "background": background, "instant": instant, "blocking": blocking, "control": control}


@cache
def timing_icon(kind):
    return menu_icon(_DRAWS[kind], DARK)


def timing_tip(kind):
    return "\n".join(TIMINGS[kind])


assert set(_DRAWS) == set(TIMINGS), "絵のない動き方があります"
