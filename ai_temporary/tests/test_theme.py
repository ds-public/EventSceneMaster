"""窓が前面にない間の、チェックや選択した行の強調色。"""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPalette

from event_scene_master import theme

GROUPS, ROLES = QPalette.ColorGroup, QPalette.ColorRole


class ThemeTests(unittest.TestCase):
    def shown(self, scheme):
        """前面にない窓の強調色が背景と同じ色になる Windows を真似て、設定された配色を返す。"""
        palette, shown = QPalette(), []
        for role in (ROLES.Accent, ROLES.Highlight):
            palette.setColor(GROUPS.Active, role, QColor("#4cc2ff"))
            palette.setColor(GROUPS.Inactive, role, QColor("#1e1e1e"))
        fake = SimpleNamespace(palette=lambda: palette, setPalette=shown.append,
                               styleHints=lambda: SimpleNamespace(colorScheme=lambda: scheme))
        with patch.object(theme, "QApplication", fake):
            theme.keep_accent()
        return shown

    def test_accent_is_kept_in_the_background(self):
        shown = self.shown(Qt.ColorScheme.Dark)
        for role in (ROLES.Accent, ROLES.Highlight):
            self.assertEqual(shown[-1].color(GROUPS.Inactive, role), QColor("#4cc2ff"))

    def test_light_uses_the_standard_palette(self):
        self.assertEqual(self.shown(Qt.ColorScheme.Light), [QPalette()])

    def test_restore(self):
        """選んだことがなければ、Windows の設定に従う。"""
        for saved, expected in (("dark", ["dark"]), ("light", ["light"]), (None, []), ("壊れた値", [])):
            with self.subTest(saved), patch.object(theme, "set_theme") as change:
                theme.restore_theme(SimpleNamespace(value=lambda key: saved))
                self.assertEqual([call.args[0] for call in change.call_args_list], expected)

    def test_restore_finishes_before_windows_are_made(self):
        """変更の通知が残ったまま窓を作ると、前面にない窓のチェックの下地が消える。"""
        with patch.object(theme, "QApplication") as application:
            theme.restore_theme(SimpleNamespace(value=lambda key: "dark"))
        self.assertEqual([name for name, *_ in application.mock_calls if "." not in name],
                         ["styleHints", "styleHints().setColorScheme", "processEvents"][::2])

    def test_icon(self):
        """画像がなくても QIcon は例外を出さないため、読めることを確かめる。"""
        self.assertEqual(theme.application().windowIcon().availableSizes(), [QSize(32, 32)])

    def test_every_entrance_uses_the_same_application(self):
        self.assertIs(theme.application(), theme.application())


if __name__ == "__main__":
    unittest.main()
