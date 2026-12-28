"""「ヘルプ」のメニュー、ソフトウェアの情報、付属のページ。"""

from datetime import datetime
from html.parser import HTMLParser
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLabel

from event_scene_master import help as help_module, software
from event_scene_master.commands import COMMANDS
from event_scene_master.editor import EditorWindow
from event_scene_master.help import AboutDialog, LicenseDialog
from event_scene_master.software import load_software, version
from event_scene_master.theme import application
from runtime_support import project, row, script

ROOT = Path(__file__).resolve().parents[2]


class Page(HTMLParser):
    """リンク先と、見出しなどの id を集める。"""

    def __init__(self, path):
        super().__init__()
        self.links, self.ids = [], []
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.links += [values[key] for key in ("href", "src") if key in values]
        self.ids += [values["id"]] if "id" in values else []


class HelpMenu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.editor = EditorWindow(project(self.root, script("A", row("Wait"))), poll_interval=100000)
        self.addCleanup(self.editor.close)
        menu = self.editor.menu_bar.actions()[-1].menu()
        self.assertEqual(menu.title(), "ヘルプ")
        self.actions = [action for action in menu.actions() if not action.isSeparator()]

    def test_opens_each_page(self):
        self.assertEqual([action.text() for action in self.actions], ["このソフトウェアについて", "マニュアル", "リリースノート"])
        shown, opened = [], []
        with (patch.object(AboutDialog, "exec", lambda dialog: shown.append(dialog)),
              patch.object(help_module.QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True)):
            for action in self.actions:
                action.trigger()
        self.assertEqual(len(shown), 1)
        self.assertEqual(opened, [ROOT / "Manual" / "index.html", ROOT / "ReleaseNote" / "index.html"])

    def test_reports_a_page_that_cannot_be_opened(self):
        with patch.object(help_module.QDesktopServices, "openUrl", lambda url: False):
            self.actions[1].trigger()
        self.assertIn("マニュアルを開けません", self.editor.status_line.text())

    def test_reports_broken_information(self):
        path = self.root / "SoftwareInfo.json"
        with patch.object(software, "INFORMATION", path):
            for content in (None, "{", "[]", "{}", '{"name": 1}'):
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                for action in self.actions:
                    with self.subTest(content=content, action=action.text()):
                        self.editor.status_line.setText("")
                        action.trigger()
                        self.assertIn("SoftwareInfo.json", self.editor.status_line.text())
                self.assertEqual(version(), "不明")

    def test_shows_information_and_licenses(self):
        about = AboutDialog(self.editor, load_software())
        texts = [label.text() for label in about.findChildren(QLabel)]
        for text in ("Event Scene Master", f"Version {version()}", "DS-Works", "MIT", "Copyright (c) 2026 DS-Works"):
            self.assertIn(text, texts)
        tabs = LicenseDialog(about, load_software()).tabs
        self.assertEqual([tabs.tabText(index) for index in range(tabs.count())], ["日本語", "English"])
        self.assertIn("無償で許可", tabs.widget(0).toPlainText())
        self.assertIn("Permission is hereby granted", tabs.widget(1).toPlainText())


class Pages(unittest.TestCase):
    def test_links_reach_their_targets(self):
        for path in (*(ROOT / "Manual").glob("*.html"), ROOT / "ReleaseNote" / "index.html"):
            page = Page(path)
            self.assertEqual(len(page.ids), len(set(page.ids)), path)
            for link in page.links:
                if link.startswith("https://"):
                    continue
                file, _, anchor = unquote(link).partition("#")
                target = path.parent / file if file else path
                with self.subTest(page=path.name, link=link):
                    self.assertTrue(target.is_file())
                    self.assertTrue(not anchor or anchor in Page(target).ids)

    def test_manual_lists_every_command(self):
        text = (ROOT / "Manual" / "commands.html").read_text(encoding="utf-8")
        self.assertEqual([name for name in COMMANDS if f"<code>{name}</code>" not in text], [])

    def test_release_note_starts_with_this_version_and_is_newest_first(self):
        text = load_software().release_note.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"<h2>Version ([^<]+)</h2>", text)[0], version())
        dates = re.findall(r'<time datetime="([^"]+)">([^<]+)</time>', text)
        self.assertTrue(all(value == shown.replace("/", "-") for value, shown in dates))
        moments = [datetime.strptime(shown, "%Y/%m/%d") for _, shown in dates]
        self.assertEqual(moments, sorted(set(moments), reverse=True))


if __name__ == "__main__":
    unittest.main()
