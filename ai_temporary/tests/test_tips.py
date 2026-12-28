"""部品の説明（TIPS）の表示と切り替え。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QEnterEvent, QHelpEvent, QHoverEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from event_scene_master import start, tips
from event_scene_master.commands import COMMANDS
from event_scene_master.editor import EditorWindow
from event_scene_master.editor_dialogs import AssetPicker, AssetSettings, EffectEditor, NameEditor, ResolutionSettings, RootSettings, ScriptSettings
from event_scene_master.help import AboutDialog, LicenseDialog
from event_scene_master.hud_editor import HudEditor
from event_scene_master.preview import PreviewWindow
from event_scene_master.script_table import CommandPicker
from event_scene_master.software import load_software
from event_scene_master.system_folder import VARIABLE
from event_scene_master.theme import application
from runtime_support import project, row, script


def enter(widget, x=2, y=2):
    point = QPointF(x, y)
    QApplication.sendEvent(widget, QEnterEvent(point, point, point))


def rest(widget, point):
    """一覧の上で、マウスを止める。"""
    QApplication.sendEvent(widget.viewport(), QHelpEvent(QEvent.Type.ToolTip, point, widget.viewport().mapToGlobal(point)))


def shown(window):
    label = window.findChild(QLabel, "tips", Qt.FindChildOption.FindDirectChildrenOnly)
    return label.text() if label is not None and label.isVisible() else None


class TipsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        # 画面を出さない試験の環境では、アプリが使用中にならない
        for patcher in (patch.dict(os.environ, {VARIABLE: str(self.root / ".system")}), patch.object(tips, "active", lambda: True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(tips.Tips.set_enabled, True)
        self.store = project(self.root, script("A", row("RemoveSprite", instance="a"), row("Wait")))
        self.editor = EditorWindow(self.store, poll_interval=100000)
        self.editor.show()
        self.addCleanup(self.close)

    def close(self):
        self.editor.document.mark_saved()
        self.editor.close()

    def test_everything_is_described(self):
        """操作できるすべての部品とメニューの項目に、説明がある。"""
        editor, document, root = self.editor, self.editor.document, self.store.root
        windows = [editor, ScriptSettings(editor, document), RootSettings(editor, document, root),
                   AssetPicker(editor, document, root, "sounds", "se"), AssetSettings(editor, document, root, "音"),
                   EffectEditor(editor, document), HudEditor(editor, document), ResolutionSettings(editor, document), NameEditor(editor, editor.names, None),
                   CommandPicker(editor.names, editor), PreviewWindow(self.store), start.Start([str(root)], editor),
                   start.Describe(editor), start.NewProject(editor, self.root),
                   AboutDialog(editor, load_software()), LicenseDialog(editor, load_software())]
        for window in windows:
            with self.subTest(type(window).__name__):
                self.assertEqual([(type(item).__name__, getattr(item, "text", str)()) for item in window.findChildren(QWidget)
                                  if tips.needs(item)], [])
                if window is not editor:
                    window.close()
        for name, command in COMMANDS.items():
            extra = {"choices": [{"text": ""}]} if command.parameter("choices") else {}
            document.insert_rows("A", 0, [row(name, **extra)])
            editor.refresh([0])
            with self.subTest(name):
                self.assertEqual([item for item in editor._form.findChildren(QWidget) if tips.needs(item)], [])
        for menu in (action.menu() for action in editor.menu_bar.actions()):
            self.assertEqual([action.text() for action in menu.actions() if not action.isSeparator() and not tips.action_message(action)], [])

    def test_shows_at_once_and_hides(self):
        editor = self.editor
        for kind in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress):
            enter(editor.play_button)
            self.assertIn("先頭から再生します", shown(editor))
            tips.Tips.shared().eventFilter(editor.play_button, QEvent(kind))
            self.assertIsNone(shown(editor))
        enter(editor.save_button)
        self.assertIn("今は使えません: 保存していない変更がありません", shown(editor))
        center = editor.tabs.tabRect(2).center()
        enter(editor.tabs, center.x(), center.y())
        self.assertEqual(shown(editor), "登録した BGM")
        editor.refresh([1])
        enter(editor._form.controls["duration"])
        self.assertEqual(shown(editor), "止まる時間\n入力できる範囲: 0～600")

    def test_lists_wait_for_the_mouse_to_stop(self):
        items = self.editor.asset_list
        enter(items.viewport())
        self.assertIsNone(shown(self.editor))
        point = items.visualItemRect(items.item(0)).center()
        rest(items, point)
        self.assertEqual(shown(self.editor), "Actor/Actor.json")
        place = QPointF(point)
        QApplication.sendEvent(items.viewport(), QHoverEvent(QEvent.Type.HoverMove, place, place, place))
        self.assertIsNone(shown(self.editor))
        table = self.editor.table
        rest(table, table.visualRect(table.script.index(0, 1)).center())
        self.assertIn("a", shown(self.editor))
        rest(table, table.visualRect(table.script.index(1, 1)).center())
        self.assertIsNone(shown(self.editor))

    def test_timing_icon_explains_itself_at_once(self):
        editor, table = self.editor, self.editor.table
        editor.document.insert_rows("A", 0, [row("PlaySe", asset="音")])
        editor.refresh([0])
        view, rect = table.viewport(), table.visualRect(table.script.index(0, 1))

        def move(point):
            place = QPointF(point)
            QApplication.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, place, view.mapToGlobal(place), Qt.MouseButton.NoButton,
                                                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        icon = table.itemDelegate().icon_rect(rect).center()
        move(icon)
        self.assertIn("待ちません", shown(editor))
        # 止めても、行の説明に置き換わらない
        rest(table, icon)
        self.assertIn("待ちません", shown(editor))
        move(rect.center())
        self.assertIsNone(shown(editor))
        box = editor._form.controls["awaited"]
        box.click()
        self.assertIn("待つ", editor._form.timing_text.text())
        move(icon)
        self.assertIn("終わるまで待ちます", shown(editor))
        editor.document.insert_rows("A", 0, [row("PlayAnimation")])
        editor.refresh([0])
        box = editor._form.controls["awaited"]
        self.assertTrue(box.isEnabled())
        editor._form.controls["loop"].click()
        self.assertFalse(box.isEnabled())
        enter(box)
        self.assertIn("今は使えません: 終わらずに", shown(editor))

    def test_menus(self):
        bar = self.editor.menu_bar
        bar.hovered.emit(next(action for action in bar.actions() if action.text() == "表示"))
        self.assertEqual(shown(self.editor), "画面の配色と、説明の表示")
        menu = bar.actions()[0].menu()
        self.assertIn("プロジェクトを保存", [action.text() for action in menu.actions()])
        menu.popup(self.editor.mapToGlobal(self.editor.rect().center()))
        menu.hovered.emit(menu.actions()[0])
        self.assertIn("最近開いたプロジェクト", shown(menu))
        menu.hide()
        self.assertIsNone(shown(menu))

    def test_switches_work_together(self):
        editor, kept = self.editor, []
        editor.keep_tips = kept.append
        enter(editor.play_button)
        editor.tips_box.click()
        self.assertIsNone(shown(editor))
        self.assertFalse(editor.tips_action.isChecked())
        enter(editor.play_button)
        self.assertIsNone(shown(editor))
        editor.tips_action.trigger()
        self.assertTrue(editor.tips_box.isChecked() and tips.Tips.enabled)
        self.assertEqual(kept, [False, True])

    def test_choice_is_kept(self):
        settings = QSettings(str(self.root / "Settings.ini"), QSettings.Format.IniFormat)
        tips.restore_tips(settings)
        self.assertTrue(tips.Tips.enabled)
        settings.setValue(tips.SETTING, False)
        settings.sync()
        tips.restore_tips(QSettings(str(self.root / "Settings.ini"), QSettings.Format.IniFormat))
        self.assertFalse(tips.Tips.enabled)

    def test_nothing_is_left_while_ai_works(self):
        enter(self.editor.play_button)
        self.editor._mask(True)
        self.assertIsNone(shown(self.editor))
        self.editor._mask(False)

    def test_long_text_is_wrapped(self):
        box = QWidget()
        self.addCleanup(box.close)
        button = tips.put(QPushButton(box), "長い説明" * 60)
        box.show()
        enter(button)
        label = box.findChild(QLabel, "tips")
        self.assertEqual(label.width(), tips.WIDTH)
        self.assertGreater(label.height(), label.fontMetrics().height() * 4)
        button.setToolTip("短い")
        self.assertLess(label.width(), 100)


if __name__ == "__main__":
    unittest.main()
