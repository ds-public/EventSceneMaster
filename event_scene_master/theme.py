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
