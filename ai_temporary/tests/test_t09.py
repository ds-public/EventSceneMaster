"""T09 Qt 編集操作と別プロセスの CLI 作業引き継ぎ。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QInputDialog, QLineEdit, QMessageBox, QSpinBox

from event_scene_master.__main__ import _parse, _run
from event_scene_master.editor import EditorWindow, _chosen_interval
from event_scene_master.original import CommandRow, SceneOriginal
from event_scene_master.preview import show_in_work_area
from event_scene_master.qt_dialogs import FileDialog
from event_scene_master.storage import ProjectStore
from event_scene_master.system_folder import VARIABLE
from event_scene_master.validation import DocumentKind
from test_t03 import wav


class T09(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        # 利用者の設定を読み書きしない
        place = patch.dict(os.environ, {VARIABLE: str(self.root / ".system")})
        place.start()
        self.addCleanup(place.stop)
        self.store = ProjectStore(self.root / "ゲーム")
        self.store.initialize(384, 216)
        token = self.store.start(os.getpid())["session"]
        self.store.put_scene(token, SceneOriginal("opening", [CommandRow("ShowMessage", "台詞", {"text": "初期版"})]), "開始場面")
        self.store.put_scene(token, SceneOriginal("other", [CommandRow("WaitAll")]), "別場面")
        audio = self.root / "tone.wav"
        wav(audio)
        self.store.import_asset(token, "音", "RetroSoundMaster", audio)
        self.store.commit(token)
        self.store.end(token)
        self.editor = EditorWindow(self.store, poll_interval=25)
        self.editor.show()
        self.addCleanup(self.close_editor)

    def close_editor(self):
        self.editor.timer.stop()
        self.editor.dirty = self.editor.field_dirty = False
        self.editor._mask(False)
        self.editor.close()

    def args(self, *args, token=None):
        prefix = [sys.executable, "-m", "event_scene_master", "--project", str(self.store.root)]
        if token is not None:
            prefix += ["--session", token]
        return [*prefix, *args]

    def cli(self, *args, token=None, source=None):
        result = subprocess.run(self.args(*args, token=token), input=source, capture_output=True,
                                timeout=15, check=True)
        return json.loads(result.stdout)["result"]

    def wait_until(self, predicate, seconds=10):
        end = time.monotonic() + seconds
        while not predicate() and time.monotonic() < end:
            QTest.qWait(15)
        self.assertTrue(predicate())

    def edit(self, value):
        self.editor._fields.inputs["text"].control.setText(value)
        self.assertTrue(self.editor.field_dirty)

    def begin(self, decision, owner=None, modal=False):
        with subprocess.Popen(self.args("session-start", "--owner-pid", str(owner.pid if owner else os.getpid())),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                if modal:
                    clicks = QTimer(interval=20)

                    def choose():
                        dialog = QApplication.activeModalWidget()
                        if isinstance(dialog, QMessageBox):
                            button = next(button for button in dialog.buttons() if button.text() == decision)
                            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                            clicks.stop()

                    clicks.timeout.connect(choose)
                    clicks.start()
                    try:
                        self.wait_until(lambda: child.poll() is not None)
                    finally:
                        clicks.stop()
                else:
                    with patch.object(self.editor, "_ask_handoff", return_value=decision) as prompt:
                        self.wait_until(lambda: child.poll() is not None)
                        self.assertEqual(prompt.call_count, 1)
                output, errors = child.communicate(timeout=5)
                self.assertTrue(output, errors)
                return json.loads(output)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_save_choice_locks_gui_and_reloads_cli_commit(self):
        self.edit("GUI から保存")
        response = self.begin("保存する", modal=True)
        self.assertTrue(response["ok"], response)
        token = response["result"]["session"]
        self.wait_until(lambda: self.editor.locked)
        self.assertTrue(self.editor.mask.isVisible())
        self.assertFalse(self.editor.table.isEnabled())
        draft = self.cli("inspect", token=token)
        self.assertEqual(draft["scenes"][0]["original"]["commands"][0]["text"], "GUI から保存")
        original = draft["scenes"][0]["original"]
        original["commands"][0]["text"] = "CLI の確定版"
        self.cli("scene-put", "-", token=token, source=json.dumps(original).encode())
        self.cli("commit", token=token)
        self.assertTrue(self.editor.locked)
        self.cli("session-end", token=token)
        self.wait_until(lambda: not self.editor.locked)
        self.assertTrue(self.editor.table.isEnabled())
        self.assertFalse(self.editor.mask.isVisible())
        self.assertEqual(self.editor._fields.inputs["text"].control.text(), "CLI の確定版")

    def test_discard_and_abnormal_exit_reload_last_committed_original(self):
        owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            self.edit("保存しない")
            response = self.begin("discard", owner=owner)
            token = response["result"]["session"]
            draft = self.cli("inspect", token=token)
            original = draft["scenes"][0]["original"]
            self.assertEqual(original["commands"][0]["text"], "初期版")
            original["commands"][0]["text"] = "異常終了前の確定版"
            self.cli("scene-put", "-", token=token, source=json.dumps(original).encode())
            self.cli("commit", token=token)
            original["commands"][0]["text"] = "確定していない下書き"
            self.cli("scene-put", "-", token=token, source=json.dumps(original).encode())
            self.assertTrue(self.editor.locked)
        finally:
            owner.kill()
            owner.wait(timeout=5)
        self.wait_until(lambda: not self.editor.locked)
        self.assertEqual(self.editor._fields.inputs["text"].control.text(), "異常終了前の確定版")
        self.assertFalse(self.editor.dirty or self.editor.field_dirty)

    def test_cancel_leaves_pending_field_and_does_not_start_cli(self):
        self.edit("そのまま保持")
        response = self.begin("cancel")
        self.assertFalse(response["ok"])
        self.assertEqual(response["errors"][0]["code"], "session_cancelled")
        self.assertFalse(self.store.status()["active"])
        self.assertFalse(self.editor.locked)
        self.assertEqual(self.editor._fields.inputs["text"].control.text(), "そのまま保持")
        self.assertTrue(self.editor.field_dirty)

    def test_save_failure_keeps_old_revision_and_editor_operable(self):
        self.editor._command.setCurrentIndex(self.editor._command.findData("AddSprite"))
        before = self.store.status()["revision"]
        response = self.begin("save")
        self.assertFalse(response["ok"])
        self.assertEqual(response["errors"][0]["code"], "editor_save_failed")
        self.assertEqual(self.store.status(), {"active": False, "revision": before})
        self.assertFalse(self.editor.locked)
        self.assertTrue(self.editor.field_dirty)
        self.assertIn("保存できません", self.editor.status_line.text())

    def test_row_edit_preview_deploy_checkbox_and_output_without_json_edit(self):
        self.assertEqual(self.editor.asset_list.count(), 1)
        self.edit("プレビュー用未確定")
        self.editor.preview()
        preview = self.editor._preview
        self.assertIsNone(preview.play(automatic=False))
        self.assertEqual(preview.canvas.message, "プレビュー用未確定")
        self.assertEqual(self.store.inspect()["scenes"][0]["original"]["commands"][0]["text"], "初期版")
        preview.close()
        self.editor.add_row()
        self.editor._command.setCurrentIndex(self.editor._command.findData("PlayAudio"))
        selector = self.editor._fields.inputs["assetId"].control
        self.assertGreaterEqual(selector.findText("音"), 0)
        selector.setCurrentText("音")
        self.editor.scene_list.topLevelItem(1).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertTrue(self.editor.save(), self.editor.status_line.text())
        output = self.root / "output"
        output.mkdir()
        with patch("event_scene_master.editor.FileDialog.getExistingDirectory", return_value=str(output)):
            self.editor.export()
        result = self.cli("deploy-validate", "--output", str(output))
        self.assertEqual(result["scenes"], ["opening"])
        self.assertEqual(result["assets"], ["音"])
        scene = self.store.inspect()["scenes"][0]["original"]
        self.assertEqual(scene["commands"][0]["label"], "台詞")
        self.assertEqual(scene["commands"][1]["assetId"], "音")

    def test_play_selected_scene_with_call_and_jump_in_both_modes(self):
        self.edit("未保存の台詞")
        self.editor.scene_list.setCurrentItem(self.editor.scene_list.topLevelItem(1))
        self.assertEqual(self.editor.active_id, "other")
        commands = self.editor._scene()["original"]["commands"]
        commands[:] = [
            {"command": "Call", "targetScriptId": "opening"},
            {"command": "ShowMessage", "text": "呼び出しから復帰"},
            {"command": "Jump", "targetScriptId": "opening"},
        ]
        self.editor.model.rebuild()
        self.assertEqual(self.editor.model.rowCount(), 3)
        self.editor.scene_list.topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)

        for compiled in (False, True):
            with self.subTest(compiled=compiled):
                self.editor.compile_preview.setChecked(compiled)
                self.editor.play_button.click()
                preview = self.editor._preview
                preview.timer.stop()
                engine = preview.engine
                self.assertEqual(engine._document_kind, DocumentKind.SCENE if compiled else DocumentKind.ORIGINAL)
                self.assertEqual("label" in engine._script("opening")["commands"][0], not compiled)
                self.assertEqual(preview.scenes.currentData(), "other")
                for text in ("未保存の台詞", "呼び出しから復帰", "未保存の台詞"):
                    self.assertEqual(preview.canvas.message, text)
                    QTest.keyClick(preview.canvas, Qt.Key.Key_Return)
                    QTest.keyClick(preview.canvas, Qt.Key.Key_Return)
                self.assertEqual(engine.result.status, "completed")

    def press(self, text, shown):
        """次に出る確認に答え、表示した文を shown に残す。"""
        clicks = QTimer(self.editor, interval=20)

        def choose():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                shown.append([button.text() for button in dialog.buttons()])
                clicks.stop()
                next(button for button in dialog.buttons() if button.text() == text).click()

        clicks.timeout.connect(choose)
        clicks.start()
        return clicks

    def test_close_asks_to_save_discard_or_cancel(self):
        self.edit("閉じる前")
        self.editor.backup()
        backup = self.store.editor / "Backup.json"
        shown = []
        self.press("キャンセル", shown)
        self.assertFalse(self.editor.close())
        self.assertEqual(sorted(shown[0]), sorted(["保存する", "破棄する", "キャンセル"]))
        self.assertTrue(self.editor.isVisible() and self.editor.field_dirty and backup.is_file())
        self.press("破棄する", shown)
        self.assertTrue(self.editor.close())
        self.assertFalse(backup.exists())
        self.assertEqual(self.store.inspect()["scenes"][0]["original"]["commands"][0]["text"], "初期版")
        self.editor = EditorWindow(self.store, poll_interval=25)
        self.editor.show()
        self.edit("保存して閉じる")
        self.press("保存する", shown)
        self.assertTrue(self.editor.close())
        self.assertEqual(self.store.inspect()["scenes"][0]["original"]["commands"][0]["text"], "保存して閉じる")
        self.editor = EditorWindow(self.store, poll_interval=25)

    def crash(self):
        """異常終了と同じく、保存も確認もせずに画面を失う。"""
        self.editor.timer.stop()
        self.editor.keeper.stop()
        self.store.close_editor(self.editor.editor_id)
        self.editor.hide()
        self.editor = EditorWindow(self.store, poll_interval=25)

    def test_backup_is_offered_until_the_project_is_saved(self):
        backup = self.store.editor / "Backup.json"
        self.editor.backup()
        self.assertFalse(backup.exists())
        self.edit("途中の台詞")
        self.editor.backup()
        self.assertTrue(self.editor.field_dirty)
        self.assertEqual(self.editor._scene()["original"]["commands"][0]["text"], "初期版")
        for answer in ("読み込まない", "読み込む"):
            self.crash()
            shown = []
            self.press(answer, shown)
            self.editor.show()
            self.wait_until(lambda: shown)
            self.assertEqual(self.editor.dirty, answer == "読み込む")
            self.assertTrue(backup.is_file())
        self.assertEqual(self.editor._scene()["original"]["commands"][0]["text"], "途中の台詞")
        self.assertEqual(self.store.inspect()["scenes"][0]["original"]["commands"][0]["text"], "初期版")
        self.assertTrue(self.editor.save())
        self.assertFalse(backup.exists())
        self.assertEqual(self.store.inspect()["scenes"][0]["original"]["commands"][0]["text"], "途中の台詞")

    def test_backup_interval_menu(self):
        menu = next(a.menu() for a in self.editor.menu_bar.actions()[0].menu().actions() if a.text() == "バックアップ間隔")
        actions, keeper, kept = menu.actions(), self.editor.keeper, []
        self.editor.keep_backup_interval = kept.append
        self.assertEqual([a.text() for a in actions], ["無し", "5 分", "10 分", "30 分", "60 分"])
        self.assertEqual([a.text() for a in actions if a.isChecked()], ["10 分"])
        self.assertTrue(keeper.isActive() and keeper.interval() == 600000)
        for action, minutes in zip(actions[1:], (5, 10, 30, 60)):
            action.trigger()
            self.assertTrue(keeper.isActive() and keeper.interval() == minutes * 60000)
        actions[0].trigger()
        self.assertFalse(keeper.isActive())
        self.assertEqual([a.text() for a in actions if a.isChecked()], ["無し"])
        self.assertEqual(kept, [5, 10, 30, 60, 0])
        # 作業中は、メニューも止める。
        self.editor._mask(True)
        self.assertFalse(self.editor.menu_bar.isEnabled())
        self.editor._mask(False)
        self.assertTrue(self.editor.menu_bar.isEnabled())

    def test_no_backup_and_no_question_without_interval(self):
        self.editor.set_backup_interval(0)
        self.editor._mark_dirty()
        self.editor.backup()
        self.close_editor()
        for minutes, count in ((0, 0), (7, 1)):
            with patch.object(EditorWindow, "_ask_backup", return_value=False) as prompt:
                self.editor = EditorWindow(self.store, poll_interval=25, backup_interval=minutes)
                self.editor.show()
                QTest.qWait(80)
                self.assertEqual(prompt.call_count, count)
                self.close_editor()
        self.assertEqual(self.editor.backup_interval, 10)

    def test_backup_interval_is_remembered(self):
        path = str(self.root / "settings.ini")
        self.assertIsNone(_chosen_interval(QSettings(path, QSettings.Format.IniFormat)))
        for value, expected in ((0, 0), (30, 30), ("abc", None)):
            settings = QSettings(path, QSettings.Format.IniFormat)
            settings.setValue("backup", value)
            settings.sync()
            self.assertEqual(_chosen_interval(QSettings(path, QSettings.Format.IniFormat)), expected)

    def test_old_or_broken_backup_is_not_offered(self):
        self.edit("古い控え")
        self.editor.backup()
        backup = self.store.editor / "Backup.json"
        kept = backup.read_bytes()
        self.assertTrue(self.editor.save())
        for data in (kept, b"{broken", b'{"formatVersion": 1}'):
            backup.write_bytes(data)
            self.crash()
            with patch.object(self.editor, "_ask_backup") as prompt:
                self.editor.show()
                QTest.qWait(100)
                self.assertEqual(prompt.call_count, 0)
        self.assertFalse(self.editor.dirty)

    def test_editor_fits_work_area_on_a_monitor_left_of_primary(self):
        work_area = QRect(-1280, 40, 1280, 720)
        with patch.object(QApplication, "screenAt") as screen_at:
            screen_at.return_value.availableGeometry.return_value = work_area
            self.editor.resize(1600, 900)
            show_in_work_area(self.editor)
        self.assertTrue(work_area.contains(self.editor.frameGeometry()), self.editor.frameGeometry())

    def test_launcher_initializes_new_folder_and_preserves_existing_resolution(self):
        folder = self.root / "新規 プロジェクト"
        folder.mkdir()
        args = _parse(["--project", str(folder), "editor", "--initialize"])
        defaults = []

        def enter_resolution():
            dialog = QApplication.activeModalWidget()
            controls = dialog.findChildren(QSpinBox)
            defaults.extend(control.value() for control in controls)
            for control, value in zip(controls, (640, 360)):
                control.setValue(value)
            dialog.findChild(QComboBox, "textConversion").setCurrentIndex(1)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

        QTimer.singleShot(0, enter_resolution)
        with patch.object(QApplication, "exec", return_value=0), \
                patch("event_scene_master.editor.show_in_work_area") as show:
            self.assertEqual(_run(args), {"exitCode": 0})
            self.assertEqual(show.call_args.args[0].model.labels["AddSprite"], "スプライト追加")
            show.call_args.args[0].close()
            with patch("event_scene_master.editor._new_project_resolution",
                       side_effect=AssertionError("既存プロジェクトでは確認不要")):
                self.assertEqual(_run(args), {"exitCode": 0})
                show.call_args.args[0].close()

        self.assertEqual(defaults, [384, 216])
        store = ProjectStore(folder)
        self.assertEqual(store.inspect()["resolution"], {"width": 640, "height": 360})
        self.assertEqual(store.inspect()["textConversion"], "TextConversion/ja.json")
        self.assertTrue((store.events / "EventSceneSettings.json").is_file())
        self.assertTrue((store.assets_root / "EventSceneAssets.json").is_file())

    def test_display_conversion_uses_common_keys_for_input_and_saved_original(self):
        self.assertEqual(self.editor._command.currentText(), "ShowMessage")
        from event_scene_master.text_conversion import load_text_conversion
        self.editor.model.labels, self.editor.model.argument_labels = load_text_conversion(self.store.root, "ja")
        self.editor._refresh(self.editor._scene()["original"]["commands"])
        combo = self.editor._command
        combo.setCurrentIndex(combo.findData("AddSprite"))
        self.assertEqual(combo.currentText(), "スプライト追加")
        rotation = self.editor._fields.inputs["rotation"]
        label = self.editor._fields.layout().labelForField(rotation)
        self.assertEqual(label.text(), "回転角度")
        self.assertEqual(rotation.control.objectName(), "rotation")
        rotation.enabled_field.setChecked(True)
        rotation.control.setText("90")
        self.editor._fields.inputs["assetId"].control.setCurrentText("actor")
        self.editor._fields.inputs["instanceName"].control.setCurrentText("actor")
        self.editor._flush()
        row = self.editor._scene()["original"]["commands"][0]
        self.assertEqual((row["command"], row["rotation"]), ("AddSprite", 90.0))
        self.assertIn("回転角度", self.editor.model.data(self.editor.model.index(0, 3)))

    def test_script_tree_settings_and_delete_confirmation(self):
        def set_folder():
            dialog = QApplication.activeModalWidget()
            next(item for item in dialog.findChildren(QLineEdit)
                 if item.placeholderText() == "未設定の場合はルートに表示").setText("第1章/街")
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

        QTimer.singleShot(0, set_folder)
        self.editor.scene_settings()
        self.assertTrue(self.editor.save())
        self.editor._load()
        group = self.editor.scene_list.topLevelItem(0)
        self.assertEqual(group.text(0), "第1章")
        child = group.child(0).child(0)
        self.assertEqual(child.text(0), "開始場面")
        self.editor.scene_list.setCurrentItem(group)
        self.assertFalse(self.editor.script_settings.isEnabled())
        self.assertFalse(self.editor.script_remove.isEnabled())
        self.editor.scene_list.setCurrentItem(child)
        self.assertTrue(self.editor.script_remove.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.editor.remove_scene()
        self.assertEqual(len(self.editor.scenes), 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.editor.remove_scene()
        self.assertEqual(len(self.editor.scenes), 1)

    def test_asset_buttons_update_registry_without_saving_script_draft(self):
        source = self.root / "extra.wav"
        wav(source)
        self.edit("未保存の台詞")
        with patch.object(QInputDialog, "getItem", return_value=("RetroSoundMaster", True)), \
                patch.object(FileDialog, "getOpenFileName", return_value=(str(source), "")), \
                patch.object(QInputDialog, "getText", return_value=("追加音", True)):
            self.editor.add_asset()
        self.assertEqual(self.editor.asset_list.count(), 2)
        self.assertIn("追加音", self.store.inspect()["assets"]["assets"])
        self.assertEqual(self.store.inspect()["scenes"][0]["original"]["commands"][0]["text"], "初期版")
        self.assertEqual(self.editor._scene()["original"]["commands"][0]["text"], "未保存の台詞")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.editor.remove_asset()
        self.assertEqual(self.editor.asset_list.count(), 1)
        self.assertNotIn("追加音", self.store.inspect()["assets"]["assets"])
        self.editor._scene()["original"]["commands"].append(
            {"command": "PlayAudio", "kind": "se", "assetId": "音"}
        )
        self.editor.asset_list.setCurrentRow(0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.editor.remove_asset()
        self.assertIn("使用中の素材", self.editor.status_line.text())
        self.assertIn("音", self.store.inspect()["assets"]["assets"])

    def test_launcher_cancel_leaves_new_folder_unmodified(self):
        folder = self.root / "キャンセル"
        folder.mkdir()
        args = _parse(["--project", str(folder), "editor", "--initialize"])
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
        with patch.object(QApplication, "exec", side_effect=AssertionError("エディタを開きません")):
            self.assertEqual(_run(args), {"exitCode": 0})
        self.assertEqual(list(folder.iterdir()), [])
