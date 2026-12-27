"""ツールのフォルダの外に、情報を残さないことを確認する。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog
from shiboken6 import delete

from event_scene_master import preferences, qt_dialogs, system_folder

ROOT = Path(__file__).resolve().parents[2]


class SystemFolder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()
        place = patch.dict(os.environ, {system_folder.VARIABLE: str(self.root / ".system")})
        place.start()
        self.addCleanup(place.stop)

    def test_default_place(self):
        with patch.dict(os.environ):
            del os.environ[system_folder.VARIABLE]
            self.assertEqual(system_folder.system_folder(), ROOT / ".system")
        self.assertIn("/.system/", (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines())

    def test_source_leaves_nothing_outside(self):
        """利用者のフォルダやレジストリに書く機能を、直接使わない。"""
        for path in (ROOT / "event_scene_master").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                if path.name != "qt_dialogs.py":
                    self.assertNotRegex(text, r"\bQ(File|Color|Font)Dialog\b")
                if path.name not in ("qt_dialogs.py", "preferences.py"):
                    self.assertNotRegex(text, r"\bQSettings\(")
                self.assertNotRegex(text, r"gettempdir|mkdtemp|QStandardPaths|expanduser|TemporaryDirectory\(\)")

    def test_former_settings_are_moved(self):
        old = QSettings(str(self.root / "App/App.ini"), QSettings.Format.IniFormat)
        old.setValue("backup", 30)
        old.sync()
        preferences.move(preferences.preferences(), old)
        self.assertEqual(preferences.preferences().value("backup", 0, int), 30)
        self.assertFalse((self.root / "App").exists())
        # 新しい側に既にある値は変えない
        old = QSettings(str(self.root / "App/App.ini"), QSettings.Format.IniFormat)
        old.setValue("backup", 60)
        preferences.move(preferences.preferences(), old)
        self.assertEqual(preferences.preferences().value("backup", 0, int), 30)

    @unittest.skipUnless(sys.platform == "win32", "Windows のレジストリを使う")
    def test_file_dialogs_leave_nothing(self):
        file = self.root / "a.json"
        file.write_text("{}")
        before = qt_dialogs.read_registry()
        self.addCleanup(qt_dialogs.restore_registry, before)
        # 何もしなければ Qt が書くことを確かめる
        plain = QFileDialog(None, "", str(self.root))
        plain.setOption(QFileDialog.Option.DontUseNativeDialog)
        delete(plain)
        self.assertNotEqual(qt_dialogs.read_registry(), before)
        qt_dialogs.restore_registry(before)

        def choose(dialog):
            dialog.show()
            dialog.selectFile(str(file))
            return 1

        with patch.object(QFileDialog, "exec", choose):
            name, _ = qt_dialogs.FileDialog.getOpenFileName(None, "", str(self.root), "JSON (*.json)")
        self.assertEqual(Path(name), file)
        seen = []
        with patch.object(QFileDialog, "exec", lambda dialog: seen.append(dialog.directory().path()) or 0):
            self.assertEqual(qt_dialogs.FileDialog.getExistingDirectory(None, "", ""), "")
        self.assertEqual(Path(seen[0]), self.root)
        self.assertEqual(qt_dialogs.read_registry(), before)


if __name__ == "__main__":
    unittest.main()
