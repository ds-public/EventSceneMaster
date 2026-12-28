"""アプリケーションの用意と、画面の配色。明暗は、選ぶまでは Windows の設定に従う。"""

import ctypes
from pathlib import Path
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPalette
from PySide6.QtWidgets import QApplication


ICON = Path(__file__).with_name("event_scene_master.png")
THEME = "theme"
# 「表示」メニューの順。個人用の設定には名前を保存する
THEMES = {"light": ("ライトモード", Qt.ColorScheme.Light), "dark": ("ダークモード", Qt.ColorScheme.Dark)}


def restore_theme(settings):
    """前に選んだ配色にする。選んでいなければ、Windows の設定に従う。"""
    name = settings.value(THEME)
    if name in THEMES:
        set_theme(name)
        # 配色の変更は、後から届く通知で終わる。窓を作る前に済ませないと、keep_accent の色が窓に届かない
        QApplication.processEvents()


def set_theme(name):
    QApplication.styleHints().setColorScheme(THEMES[name][1])


def current_theme():
    return "dark" if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else "light"


def _separate_taskbar_button():
    """タスクバーで Python と別のアプリとして扱わせ、窓のアイコンを表示させる。窓を作る前に行う。"""
    if sys.platform == "win32":
        # 失敗しても Python のアイコンになるだけなので、結果は確かめない
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p("EventSceneMaster.Gui"))


def application():
    """アプリケーションを用意して返す。すでにあれば、それを使う。"""
    if QApplication.instance() is None:
        _separate_taskbar_button()
    app = QApplication.instance() or QApplication([])
    if not app.property("accentKept"):
        app.setProperty("accentKept", True)
        # ダイアログにも同じアイコンが付くよう、アプリ全体に設定する
        app.setWindowIcon(QIcon(str(ICON)))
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
    names = ("flow", "sprite", "sound", "screen", "talk", "error", "error_back", "line", "strong", "checker", "checker_back", "running", "control", "variable", "changed")
    values = (("#a4a6b0", "#5fc48a", "#e5a746", "#c08ff0", "#6db1f7", "#ff8f86", "#4a2826", "#424349", "#a2a2ab", "#565a63", "#3c3f46", "#c62828", "#a89bff", "#f08db5", "#5c4a10") if dark else
              ("#6d6f78", "#23804b", "#9a5b00", "#7a3fb0", "#0b63c4", "#b3261e", "#fdeceb", "#d0d0d4", "#67676f", "#b8c4d1", "#ffffff", "#c62828", "#5b3fc4", "#a8326a", "#ffe9a8"))
    return dict(zip(names, values))
