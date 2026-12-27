"""画面の配色。明暗は Windows の設定に従う。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication


def application():
    """アプリケーションを用意して返す。すでにあれば、それを使う。"""
    app = QApplication.instance() or QApplication([])
    if not app.property("accentKept"):
        app.setProperty("accentKept", True)
        keep_accent()
        # 部品の色が変わり終えてから行う。
        app.styleHints().colorSchemeChanged.connect(keep_accent, Qt.ConnectionType.QueuedConnection)
    return app


def keep_accent():
    """窓が前面にない間も、チェックや選択した行の強調色を見せる。

    暗い配色の Windows では、前面にない窓の強調色が背景と同じ色になる。起動した直後に
    前面へ出なかった場合など、チェックの下地が消えて、印が見えなくなる。
    """
    # 前の配色で決めた色を残さないよう、標準の配色に戻してから調べる。
    QApplication.setPalette(QPalette())
    if QApplication.styleHints().colorScheme() != Qt.ColorScheme.Dark:
        return
    palette, groups, roles = QApplication.palette(), QPalette.ColorGroup, QPalette.ColorRole
    for role in (roles.Accent, roles.Highlight, roles.HighlightedText):
        palette.setColor(groups.Inactive, role, palette.color(groups.Active, role))
    QApplication.setPalette(palette)


def colors():
    """今の配色に合わせた、分類と問題の色。"""
    dark = QApplication.palette().color(QPalette.ColorRole.Base).lightness() < 128
    names = ("flow", "sprite", "sound", "screen", "talk", "error", "error_back", "line", "strong")
    values = (("#a4a6b0", "#5fc48a", "#e5a746", "#c08ff0", "#6db1f7", "#ff8f86", "#4a2826", "#424349", "#a2a2ab") if dark else
              ("#6d6f78", "#23804b", "#9a5b00", "#7a3fb0", "#0b63c4", "#b3261e", "#fdeceb", "#d0d0d4", "#67676f"))
    return dict(zip(names, values))
