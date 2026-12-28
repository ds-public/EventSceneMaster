"""編集画面の操作、保存とバックアップ、別プロセスの CLI への作業の引き継ぎ。"""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSettings, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QLineEdit, QMessageBox, QPushButton, QSpinBox

from event_scene_master.__main__ import _parse, _run
from event_scene_master.backup import read_backup
from event_scene_master.editor import EditorWindow, _chosen_interval
from event_scene_master.editor_dialogs import AssetPicker, AssetSettings, EffectEditor, NameEditor, ResolutionSettings, RootSettings, ScriptSettings, VariableEditor
from event_scene_master.preview import show_in_work_area
from event_scene_master.script_table import MEMO, PARTS, STOP, CommandPicker
from event_scene_master.storage import ProjectError, ProjectStore
from event_scene_master.system_folder import VARIABLE
from event_scene_master.theme import colors
from runtime_support import fixed, project, row, script, var, variable, wav, when


class Editor(unittest.TestCase):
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
        self.store = project(self.root, script("opening", row("ShowMessage", text="初期版")), script("other", row("WaitAll")))
        self.editor = EditorWindow(self.store, poll_interval=25)
        self.editor.show()
        self.addCleanup(self.close_editor)

    def close_editor(self):
        self.editor.timer.stop()
        self.editor.document.mark_saved()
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
        self.text.setPlainText(value)
        self.assertTrue(self.editor.dirty)

    @property
    def text(self):
        return self.editor._form.controls["text"]

    @property
    def rows(self):
        return self.editor.rows

    def saved_text(self, snapshot=None):
        return (snapshot or self.store.inspect())["scripts"][0]["script"]["rows"][0]["parameters"]["text"]

    def add(self, command, **parameters):
        """一覧から命令を選んで追加し、入力値を決める。"""
        with patch.object(CommandPicker, "exec", lambda picker: picker.choose(command) or True):
            self.editor.add_row()
        if parameters:
            self.editor._field_changed(parameters, True)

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
        self.assertEqual(self.saved_text(draft), "GUI から保存")
        original = draft["scripts"][0]["script"]
        original["rows"][0]["parameters"]["text"] = "CLI の確定版"
        self.cli("script-put", "-", token=token, source=json.dumps(original).encode())
        self.cli("commit", token=token)
        self.assertTrue(self.editor.locked)
        self.cli("session-end", token=token)
        self.wait_until(lambda: not self.editor.locked)
        self.assertTrue(self.editor.table.isEnabled())
        self.assertFalse(self.editor.mask.isVisible())
        self.assertEqual(self.text.toPlainText(), "CLI の確定版")

    def test_unreadable_result_can_be_closed(self):
        """作業の後に読み込めなければ、理由を示し、閉じられる。読めるようになれば、覆いを外す。"""
        editor = self.editor
        self.edit("未保存")
        editor._mask(True)
        with patch.object(editor.store, "inspect", side_effect=ValueError("形式が違います")):
            editor.poll()
            self.assertIn("形式が違います", editor.mask.detail.text())
            self.assertTrue(editor.mask.ask.isHidden())
            self.assertTrue(editor.locked and editor._unreadable)
        editor.poll()
        self.assertFalse(editor.locked)
        editor._mask(True)
        self.assertEqual(editor.mask.title.text(), "AI が作業中です")
        self.assertFalse(editor.close())
        editor._mask(True, "形式が違います")
        self.assertTrue(editor.close())

    def test_release_returns_control_and_stops_the_ai(self):
        """強制解除は、確認してから行う。確定していない編集は捨て、AI の以後の変更は拒否する。"""
        editor, mask = self.editor, self.editor.mask
        self.edit("保存しない")
        token = self.begin("discard")["result"]["session"]
        original = self.cli("inspect", token=token)["scripts"][0]["script"]
        for text, commit in (("確定版", True), ("確定していない下書き", False)):
            original["rows"][0]["parameters"]["text"] = text
            self.cli("script-put", "-", token=token, source=json.dumps(original).encode())
            if commit:
                self.cli("commit", token=token)
        self.wait_until(lambda: editor.locked and editor._working == token)
        self.assertIn("経過 0 分", mask.detail.text())
        self.assertTrue(mask.accept.isHidden())
        mask.ask.click()
        editor.poll()  # 見に行っても、確認の途中のままになる
        self.assertIn("確定していない編集は失われ", mask.detail.text())
        self.assertTrue(mask.ask.isHidden())
        mask.cancel.click()
        self.assertTrue(editor.locked and mask.accept.isHidden())

        mask.ask.click()
        with patch.object(editor.store, "release_editor", side_effect=sqlite3.OperationalError("使用中")):
            mask.accept.click()
        self.assertIn("解除できません", mask.detail.text())
        self.assertTrue(editor.locked)
        # 確認の間に別の作業へ変わっていたら、解除しない
        self.assertFalse(editor.store.release_editor(editor.editor_id, "前の作業"))

        mask.ask.click()
        mask.accept.click()
        self.assertFalse(editor.locked or mask.isVisible())
        self.assertIn("強制解除", editor.status_line.text())
        self.assertEqual(self.text.toPlainText(), "確定版")
        with self.assertRaises(ProjectError) as raised:
            editor.store.put_script(token, original)
        self.assertEqual(raised.exception.code, "session_expired")
        self.edit("人間の編集")
        self.assertTrue(editor.save())

    def test_discard_and_abnormal_exit_reload_last_committed_original(self):
        owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            self.edit("保存しない")
            response = self.begin("discard", owner=owner)
            token = response["result"]["session"]
            draft = self.cli("inspect", token=token)
            original = draft["scripts"][0]["script"]
            self.assertEqual(original["rows"][0]["parameters"]["text"], "初期版")
            original["rows"][0]["parameters"]["text"] = "異常終了前の確定版"
            self.cli("script-put", "-", token=token, source=json.dumps(original).encode())
            self.cli("commit", token=token)
            original["rows"][0]["parameters"]["text"] = "確定していない下書き"
            self.cli("script-put", "-", token=token, source=json.dumps(original).encode())
            self.assertTrue(self.editor.locked)
        finally:
            owner.kill()
            owner.wait(timeout=5)
        self.wait_until(lambda: not self.editor.locked)
        self.assertEqual(self.text.toPlainText(), "異常終了前の確定版")
        self.assertFalse(self.editor.dirty)

    def test_cancel_leaves_pending_field_and_does_not_start_cli(self):
        self.edit("そのまま保持")
        response = self.begin("cancel")
        self.assertFalse(response["ok"])
        self.assertEqual(response["errors"][0]["code"], "session_cancelled")
        self.assertFalse(self.store.status()["active"])
        self.assertFalse(self.editor.locked)
        self.assertEqual(self.text.toPlainText(), "そのまま保持")
        self.assertTrue(self.editor.dirty)

    def test_save_failure_keeps_old_revision_and_editor_operable(self):
        self.edit("保存できない")
        before = self.store.status()["revision"]
        with patch.object(ProjectStore, "_write_revision", side_effect=OSError("書き込めない")):
            response = self.begin("save")
        self.assertFalse(response["ok"])
        self.assertEqual(response["errors"][0]["code"], "editor_save_failed")
        self.assertEqual(self.store.status(), {"active": False, "revision": before})
        self.assertFalse(self.editor.locked)
        self.assertTrue(self.editor.dirty)
        self.assertIn("保存できません", self.editor.status_line.text())

    # --- 行の編集

    def test_typed_fields_limit_the_values(self):
        self.add("AddSprite", asset="actor", instance="a")
        self.assertEqual(self.editor.table.chosen(), [1])
        x = self.editor._form.controls["x"]
        x.setValue(-20000)
        self.assertEqual(self.rows[1]["parameters"]["x"], -9999)
        self.editor._form.controls["flip"].setChecked(True)
        self.assertIs(self.rows[1]["parameters"]["flip"], True)
        self.add("Tween")
        choices = self.editor._form.controls["instance"]
        self.assertEqual([choices.itemData(index) for index in range(choices.count())], ["", "a"])
        choices.setCurrentIndex(1)
        choices.activated.emit(1)
        self.wait_until(lambda: self.rows[2]["parameters"].get("instance") == "a")
        self.assertEqual([item.message for item in self.editor._problems], ["変える項目を、1 つ以上選んでください"])
        # 4 項目とも一度に示し、選んだ項目だけを保存する
        fields = {name: self.editor._form.controls[name] for name in ("position", "rotation", "scale", "alpha")}
        self.assertTrue(all(field.isVisible() and field.body.isHidden() for field in fields.values()))
        fields["alpha"].use.click()
        self.assertEqual(self.rows[2]["parameters"]["alpha"], {"to": 1})
        self.assertFalse(fields["alpha"].body.isHidden())
        self.assertTrue(fields["alpha"].start.isHidden())
        fields["alpha"].now.click()
        self.assertFalse(fields["alpha"].start.isHidden())
        fields["alpha"].start.setValue(.25)
        fields["alpha"].end.setValue(5)
        fields["position"].use.click()
        fields["position"]._ends[1].setValue(-30)
        self.assertEqual(self.rows[2]["parameters"], {"instance": "a", "alpha": {"from": .25, "to": 1}, "position": {"to": [0, -30]}})
        self.assertEqual(self.editor._problems, [])
        # 折りたたんでも値が分かり、表には動かす項目だけを示す。開き方は、行を選び直しても残る
        fields["alpha"].arrow.click()
        self.assertEqual((fields["alpha"].text.text(), fields["alpha"].body.isHidden()), ("0.25 → 1", True))
        table = self.editor.table
        self.assertEqual([name for name, *_ in table.script.data(table.script.index(2, 2), PARTS)], ["instance", "position", "alpha", "duration"])
        table.choose([1])
        table.choose([2])
        fields = self.editor._form.controls
        self.assertEqual([fields[name].body.isHidden() for name in ("position", "rotation", "alpha")], [False, True, True])
        fields["position"].use.click()
        self.assertNotIn("position", self.rows[2]["parameters"])
        fields["position"].use.click()
        self.assertEqual(self.rows[2]["parameters"]["position"], {"to": [0, -30]}, "外した後も、入力した値を覚えている")
        self.editor._form.focus("alpha")
        self.assertFalse(fields["alpha"].body.isHidden())

    def test_state_fields(self):
        """グループやパラメータを選び直すと、合わなくなる値を決め直す。"""
        layer = {"layer": 0, "initial": "Stand", "transitions": [],
                 "states": [{"id": "Stand", "name": "立つ", "animation": "Blink", "x": 0, "y": 0}]}
        (self.root / "Sprites/Actor/Animation.json").write_text(json.dumps({"type": "AnimationStates", "formatVersion": 1, "groups": [
            {"id": "G", "name": "ゲーム用", "layers": [layer], "parameters": [
                {"id": "On", "name": "動く", "type": "Bool"}, {"id": "Speed", "name": "速さ", "type": "Number"}]},
            {"id": "H", "layers": [], "parameters": []}]}), encoding="utf-8")

        def options(name):
            box = self.editor._form.controls[name]
            return [(box.itemText(index), box.itemData(index)) for index in range(box.count())]

        def choose(name, item):
            box = self.editor._form.controls[name]
            box.setCurrentIndex(box.findData(item))
            box.activated.emit(box.currentIndex())
            self.app.processEvents()

        self.add("AddSprite", asset="actor", instance="a")
        self.add("PlayState", instance="a", group="G", state="Stand")
        self.assertEqual(self.editor._problems, [])
        self.assertEqual(options("group"), [("H", "H"), ("ゲーム用", "G")])
        self.assertEqual(options("state"), [("最初のステート", ""), ("立つ", "Stand")])
        choose("group", "H")
        self.assertEqual([self.rows[2]["parameters"].get(name, "") for name in ("group", "state")], ["H", ""])
        self.add("SetParameter", instance="a", parameter="On")
        self.assertEqual(options("value"), [("オン", True), ("オフ", False)])
        choose("value", False)
        self.assertIs(self.rows[3]["parameters"]["value"], False)
        choose("parameter", "Speed")
        self.assertEqual(self.rows[3]["parameters"]["value"], 0)
        self.editor._form.controls["value"].setValue(2.5)
        self.assertEqual(self.rows[3]["parameters"]["value"], 2.5)
        choose("parameter", "On")
        self.assertIs(self.rows[3]["parameters"]["value"], True)
        self.assertEqual(self.editor._problems, [])

    def test_problems(self):
        self.add("If", variable="答", value=fixed("1"))
        model = self.editor.table.script
        self.assertEqual([item["command"] for item in self.rows], ["ShowMessage", "If", "EndIf"], "終わりの行も加える")
        self.assertEqual(model.depths, [0, 0, 0])
        self.assertIn("答", self.editor.status_line.text() + self.editor._form.problem.text())
        model.setData(model.index(1, MEMO), "覚え書き")
        self.assertEqual(self.rows[1]["memo"], "覚え書き")
        self.assertTrue(self.editor.save(), "作りかけでも保存できる")
        self.editor.open_script("other")
        self.wait_until(lambda: self.editor.active_id == "other" and self.editor.table.script.rows == self.rows)
        self.editor.next_problem()
        self.assertEqual((self.editor.active_id, self.editor.table.chosen()), ("opening", [1]))

    def test_blocks(self):
        """範囲の中への追加、範囲を選ぶ、別の範囲の命令への変更。"""
        editor, commands = self.editor, lambda: [item["command"] for item in self.rows]
        editor.document.set_rows("opening", [row("SetVariable", variable="x"), when("If", "x"), row("WaitAll"), row("EndIf"), row("Wait")])
        editor.refresh([2])
        self.assertEqual(editor.table.script.depths, [0, 0, 1, 0, 0])
        editor.select_block()
        self.assertEqual(editor.table.chosen(), [1, 2, 3])
        places = []
        with patch.object(editor, "_pick_command", side_effect=lambda title, inside=False: places.append(inside)):
            for index in range(5):
                editor.table.choose([index])
                editor.add_row()
            editor.table.choose([1])
            editor.replace_command()
        self.assertEqual(places, [False, True, True, False, False, False])
        with patch.object(editor, "_pick_command", return_value="While"):
            editor.table.choose([1])
            editor.replace_command()
        self.assertEqual(commands(), ["SetVariable", "While", "WaitAll", "EndWhile", "Wait"])
        self.assertEqual(self.rows[1]["parameters"]["variable"], "x")
        self.assertEqual(editor._problems, [])
        picker = CommandPicker(editor.names, editor, inside=True)
        self.assertEqual([name for name, button in picker.buttons.items() if not button.isEnabled()], ["If", "For", "While"])

    def test_old_labels_can_be_dropped(self):
        editor = self.editor
        ask = {**row("ShowChoices", choices=[{"text": "はい", "label": "先"}]), "label": "問"}
        editor.document.set_rows("opening", [ask, row("Goto", label="先")])
        editor.refresh([0])
        self.assertIn("「問」", editor._form.problem.text())
        next(button for button in editor._form.findChildren(QPushButton) if "「問」" in button.text()).click()
        self.wait_until(lambda: "label" not in self.rows[0])
        editor.refresh([0])
        next(box for box in editor._form.controls["choices"].findChildren(QLineEdit)).textEdited.emit("うん")
        self.assertEqual(self.rows[0]["parameters"], {"choices": [{"text": "うん", "label": "先"}]}, "変数を決めるまで残す")
        editor._form.controls["result"].setEditText("答え")
        self.assertEqual(self.rows[0]["parameters"], {"choices": [{"text": "うん"}], "result": "答え"})

    def test_variables(self):
        """外部変数の定義の画面。"""
        editor = self.editor
        editor.document.set_rows("opening", [row("ShowMessage", text="{名}"), row("SetVariable", variable="作"), row("SetVariable", variable="名", value=var("名"))])
        window = VariableEditor(editor, editor.document)
        window.add()
        self.assertEqual(editor.document.shared["variables"], {"変数1": variable()})
        with patch("event_scene_master.editor_dialogs.confirm", return_value=True) as asked:
            window.table.item(0, window.NAME).setText("名")
        self.assertIn("opening", asked.call_args.args[2])
        self.app.processEvents()
        window.table.item(0, window.VALUE).setText("アキラ")
        self.app.processEvents()
        self.assertEqual(window.table.item(0, window.USES).text(), "3 か所")
        window.table.setCurrentCell(0, 0)
        window.remove()
        self.assertTrue(window.notice.text())
        window.table.item(0, window.NAME).setText("名前")
        self.app.processEvents()
        self.assertEqual((self.rows[0]["parameters"]["text"], self.rows[2]["parameters"]), ("{名前}", {"variable": "名前", "value": var("名前")}))
        window.table.item(0, window.READ_ONLY).setCheckState(Qt.CheckState.Checked)
        self.app.processEvents()
        self.assertEqual(editor.document.shared["variables"], {"名前": variable("アキラ", True)})
        self.assertEqual([window.working.item(0, column).text() for column in range(3)], ["作", "1 か所", "0 か所"])
        window.table.item(0, window.NAME).setText("a:b")
        self.app.processEvents()
        self.assertEqual((window.table.item(0, window.NAME).text(), bool(window.notice.text())), ("名前", True))
        editor.refresh([2])
        self.assertEqual([item.code for item in editor._problems], ["read_only_variable"])
        window.close()

    def test_condition_fields(self):
        editor = self.editor
        editor.document.set_variable("名", variable())
        editor.document.set_rows("opening", [row("For", variable="i"), row("Break"), row("EndFor")])
        editor.refresh([1])

        def control(name):
            return editor._form.controls[name]

        def pick(box, place):
            box.setCurrentIndex(place)
            box.activated.emit(place)
        self.assertFalse(control("comparison").isEnabled() or control("value").isEnabled())
        self.assertEqual([control("variable").itemData(index) for index in range(control("variable").count())], ["", "名", "i"])
        pick(control("variable"), 1)
        self.assertTrue(control("comparison").isEnabled() and control("value").isEnabled())
        pick(control("value").kind, 1)
        self.wait_until(lambda: self.rows[1]["parameters"].get("value") == {"variable": ""} and control("value").kind.currentData())
        pick(control("value").field, control("value").field.findData("i"))
        self.assertEqual(self.rows[1]["parameters"], {"variable": "名", "value": var("i")})
        shown = editor.table.script.data(editor.table.script.index(1, 2), PARTS)
        self.assertEqual([(name, text) for name, _, text in shown], [("variable", "名"), ("comparison", "="), ("value", "i")])

    def test_copy_move_undo_redo(self):
        editor, start = self.editor, self.editor.document.state
        self.add("WaitAll")
        self.add("Wait")
        editor.table.choose([0, 1])
        editor.copy_rows()
        editor.paste_rows()
        self.assertEqual([item["command"] for item in self.rows], ["ShowMessage", "WaitAll", "ShowMessage", "WaitAll", "Wait"])
        self.assertEqual(editor.table.chosen(), [2, 3])
        editor.move_rows(1)
        self.assertEqual(editor.table.chosen(), [3, 4])
        QApplication.clipboard().setText("関係のない文")
        editor.paste_rows()
        self.assertEqual(len(self.rows), 5)
        editor.activateWindow()
        editor.table.setFocus()
        QTest.qWait(30)
        for _ in range(4):
            QTest.keyClick(editor.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertIs(editor.document.state, start)
        self.assertFalse(editor.row_buttons[editor.undo].isEnabled())
        QTest.keyClick(editor.table, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(self.rows), 2)
        QTest.keyClick(editor.table, Qt.Key.Key_Delete)
        self.assertEqual(len(self.rows), 1)

    def mouse(self, kind, row, part=.5, button=Qt.MouseButton.NoButton, held=Qt.MouseButton.NoButton):
        """row 行目の、上から part の割合の位置で、マウスを操作する。"""
        table = self.editor.table
        place = QPointF(300, table.rowViewportPosition(row) + table.rowHeight(row) * part)
        view = table.viewport()
        QApplication.sendEvent(view, QMouseEvent(kind, place, QPointF(view.mapToGlobal(place)), button, held, Qt.KeyboardModifier.NoModifier))

    def drag(self, button, start, end, part=.5):
        kind = QEvent.Type
        self.mouse(kind.MouseButtonPress, start, .5, button, button)
        for row in (start, end, end):
            self.mouse(kind.MouseMove, row, part, held=button)
        self.mouse(kind.MouseButtonRelease, end, part, button)

    def commands(self):
        return [item["command"] for item in self.rows]

    def fill_rows(self):
        self.editor.document.set_rows("opening", [row(name) for name in ("Wait", "WaitAll", "Return", "StopBgm", "ShowMessage")])
        self.editor.refresh([0])

    def test_left_drag_moves_rows(self):
        self.fill_rows()
        table, left = self.editor.table, Qt.MouseButton.LeftButton
        self.drag(left, 0, 2, .9)
        self.assertEqual((self.commands(), table.chosen()), (["WaitAll", "Return", "Wait", "StopBgm", "ShowMessage"], [2]))
        # 選んでいる行を引くと、まとめて移る
        table.choose([1, 2])
        self.drag(left, 2, 0, .1)
        self.assertEqual((self.commands(), table.chosen()), (["Return", "Wait", "WaitAll", "StopBgm", "ShowMessage"], [0, 1]))
        state = self.editor.document.state
        self.drag(left, 3, 3, .9)
        self.assertIs(self.editor.document.state, state, "場所が変わらなければ、何もしない")
        self.mouse(QEvent.Type.MouseButtonPress, 0, .5, left, left)
        for target in (0, 3, 3):
            self.mouse(QEvent.Type.MouseMove, target, held=left)
        self.assertTrue(table._moving and table._boundary >= 0)
        QTest.keyClick(table, Qt.Key.Key_Escape)
        self.mouse(QEvent.Type.MouseButtonRelease, 3, .5, left)
        self.assertIs(self.editor.document.state, state, "Esc でやめる")

    def test_right_button_asks_a_menu_or_selects_a_range(self):
        self.fill_rows()
        table, right, asked = self.editor.table, Qt.MouseButton.RightButton, []
        table.menu_requested.disconnect()
        table.menu_requested.connect(lambda row, boundary, _: asked.append((row, boundary)))
        for target, part in ((3, .5), (3, .1), (3, .95)):
            self.mouse(QEvent.Type.MouseButtonPress, target, part, right, right)
            self.mouse(QEvent.Type.MouseButtonRelease, target, part, right)
        self.assertEqual((asked, table.chosen()), ([(3, -1), (3, 3), (3, 4)], [0]), "選択は変わらない")
        self.drag(right, 3, 1)
        self.assertEqual((len(asked), table.chosen()), (3, [1, 2, 3]))

    def test_row_menu(self):
        self.fill_rows()
        editor, table = self.editor, self.editor.table

        def choose(row, boundary, text):
            """メニューを開き、text で始まる項目を選ぶ。使えない項目では None を返す。"""
            def pick(menu, _):
                action = next(item for item in menu.actions() if item.text().startswith(text))
                return action if action.isEnabled() else None
            with patch.object(editor, "_pick_action", pick):
                editor.open_row_menu(row, boundary, QPoint())
        QApplication.clipboard().setText("関係のない文")
        state = editor.document.state
        choose(3, 3, "貼り付け")
        choose(3, 3, "挿入")
        choose(-1, 5, "削除")
        self.assertIs(editor.document.state, state, "コピーする前と、行のない場所では使えない")
        # 選んでいない行の上なら、その行だけが対象
        choose(3, -1, "コピー")
        self.assertEqual(table.chosen(), [0])
        choose(1, -1, "挿入")
        self.assertIs(editor.document.state, state, "境目の近くだけで使える")
        choose(1, 1, "挿入")
        self.assertEqual((self.commands(), table.chosen()), (["Wait", "StopBgm", "WaitAll", "Return", "StopBgm", "ShowMessage"], [1]))
        choose(3, -1, "貼り付け")
        self.assertEqual((self.commands()[4], table.chosen()), ("StopBgm", [4]))
        choose(0, -1, "削除")
        self.assertEqual((self.commands()[0], table.chosen()), ("StopBgm", [3]), "選んでいた行は、選んだままにする")
        # 選んでいる行の上なら、選んでいるすべてが対象
        table.choose([0, 1])
        choose(1, -1, "切り取り")
        self.assertEqual(self.commands(), ["Return", "StopBgm", "StopBgm", "ShowMessage"])
        choose(-1, 4, "貼り付け")
        self.assertEqual((self.commands()[4:], table.chosen()), (["StopBgm", "WaitAll"], [4, 5]))
        with patch.object(CommandPicker, "exec", lambda picker: picker.choose("Wait") or True):
            choose(0, -1, "別の命令")
        self.assertEqual((self.commands()[0], table.chosen()), ("Wait", [4, 5]))

    def test_breakpoint_menu(self):
        self.fill_rows()
        editor = self.editor

        def items(index):
            return {action.text(): (action.isEnabled(), run) for action, run in editor.row_menu(index, -1)[1].items() if "ブレークポイント" in action.text()}
        self.assertEqual(list(items(2)), ["直前にブレークポイントを追加", "直後にブレークポイントを追加"])
        items(2)["直後にブレークポイントを追加"][1]()
        self.assertEqual((self.rows[2]["breaks"], editor.table.chosen()), (["after"], [0]))
        self.assertEqual(list(items(2)), ["直前にブレークポイントを追加", "直後のブレークポイントを削除"])
        model = editor.table.script
        self.assertIn("直後", model.data(model.index(2, STOP), Qt.ItemDataRole.ToolTipRole))
        editor.copy_rows([2])
        editor.paste_rows(0)
        self.assertNotIn("breaks", self.rows[0], "写しには付けない")
        with patch("event_scene_master.editor.MAX_BREAKS", 1):
            found = items(3)
            self.assertEqual([usable for usable, _ in found.values()], [False, True], "上限では、削除だけができる")
        found["直後のブレークポイントを削除"][1]()
        self.assertNotIn("breaks", self.rows[3])
        self.assertFalse(any(usable for usable, _ in items(-1).values()))

    def test_preview_stops_at_breakpoints_changed_while_playing(self):
        editor = self.editor
        editor.document.set_rows("opening", [row("ShowMessage", text=text) for text in "一二三"])
        editor.set_break(0, "before", True)
        editor.preview()
        preview, table = editor._preview, editor.table.script
        preview.play("opening", automatic=False)
        self.app.processEvents()
        self.assertTrue(preview.paused)
        self.assertIn("1 行目（メッセージ表示）の直前" if editor.names.command("ShowMessage") == "メッセージ表示" else "1 行目（ShowMessage）の直前", preview.result_text.text())
        self.assertEqual((table.running, preview.canvas.message), (0, None))
        # 再生を始めた後に、行と印を変える
        editor.document.insert_rows("opening", 0, [row("WaitAll")])
        editor.set_break(1, "before", False)
        editor.set_break(2, "after", True)
        self.assertEqual(table.running, 1)
        preview.pause(False)
        self.app.processEvents()
        self.assertEqual((preview.paused, preview.canvas.message, table.running), (False, "一", None))
        for _ in range(2):
            preview.canvas.reveal_message()
            preview.acknowledge()
        self.app.processEvents()
        self.assertEqual((preview.paused, preview.engine.broken, table.running), (True, ("opening", 1, "after"), 2))
        preview.stop()
        self.assertFalse(preview.paused)
        # 始めからの再生でも、今の印を使う
        preview.play("opening", automatic=False)
        self.assertFalse(preview.paused)

    def test_edit_menu_and_duplicate(self):
        self.fill_rows()
        editor, table = self.editor, self.editor.table
        menu = next(action.menu() for action in editor.menu_bar.actions() if action.text() == "編集")

        def usable():
            menu.aboutToShow.emit()
            return {action.text().split("\t")[0] for action in menu.actions() if action.isEnabled() and not action.isSeparator()}
        QApplication.clipboard().setText("関係のない文")
        self.assertEqual(usable(), {"コピー", "切り取り", "複製", "削除"})
        editor.set_break(1, "before", True)
        table.choose([0, 1])
        editor.edit_actions["複製"].trigger()
        self.assertEqual((self.commands()[:5], table.chosen()), (["Wait", "WaitAll", "Wait", "WaitAll", "Return"], [2, 3]))
        self.assertNotIn("breaks", self.rows[3])
        self.assertEqual(QApplication.clipboard().text(), "関係のない文")
        editor.activateWindow()
        table.setFocus()
        QTest.qWait(30)
        table.choose([4])
        QTest.keyClick(table, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual((self.commands()[4:6], table.chosen()), (["Return", "Return"], [5]))
        for name, count in (("切り取り", 7), ("貼り付け", 8), ("コピー", 8), ("削除", 7)):
            usable()
            editor.edit_actions[name].trigger()
            self.assertEqual(len(self.rows), count, name)
        # ほかのスクリプトのものも、まとめて外し、1 回で戻せる
        editor.document.set_break("other", 0, "after", True)
        self.assertIn("すべてのブレークポイントを削除", usable())
        editor.clear_action.trigger()
        self.assertEqual(editor.document.count_breaks(), 0)
        self.assertNotIn("すべてのブレークポイントを削除", usable())
        editor.undo()
        self.assertEqual(editor.document.count_breaks(), 2)

    def test_rows_copied_before_the_form_changed(self):
        QApplication.clipboard().setText(json.dumps({"type": "EventScriptRows", "rows": [row("Tween", instance="a", property="alpha", to=1)]}))
        self.editor.paste_rows()
        self.assertEqual(self.rows[1]["parameters"], {"instance": "a", "alpha": {"to": 1}})

    def test_change_command_keeps_common_values(self):
        self.add("PlayAnimation", instance="a", loop=True)
        with patch.object(CommandPicker, "exec", lambda picker: picker.choose("RemoveSprite") or True):
            self.editor.replace_command()
        self.assertEqual(self.rows[1], {"command": "RemoveSprite", "parameters": {"instance": "a"}})

    def test_click_on_a_value_moves_to_its_field(self):
        self.add("Wait", duration=2)
        table = self.editor.table
        rect = table.visualRect(table.script.index(1, 2))
        self.editor.activateWindow()
        point = rect.topLeft()
        point.setX(point.x() + 20)
        point.setY(rect.center().y())
        clicked = []
        table.parameter_clicked.connect(lambda *place: clicked.append(place))
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(clicked, [(1, "duration")])

    def test_picker_search(self):
        picker = CommandPicker(self.editor.names, self.editor)
        picker.search.setText("bgm")
        self.assertEqual([name for name, button in picker.buttons.items() if not button.isHidden()], ["PlayBgm", "StopBgm"])
        picker._first()
        self.assertEqual(picker.command, "PlayBgm")

    # --- 再生とデプロイ

    def test_preview_uses_unsaved_changes_and_shows_the_wrong_row(self):
        self.edit("{名}の未保存")
        self.add("Return")
        self.editor.play_button.click()
        preview = self.editor._preview
        preview.timer.stop()
        # 編集画面に属する独立した窓なら、編集画面の裏に回らない
        self.assertTrue(preview.isWindow() and preview.parent() is self.editor)
        self.assertIn("名", preview.result_text.text())
        self.wait_until(lambda: self.editor.table.chosen() == [0])
        self.editor.document.set_variable("名", variable("値"))
        self.editor.preview()
        self.editor._preview.play("opening", automatic=False)
        self.assertEqual(self.editor._preview.canvas.message, "値の未保存")
        self.assertEqual(self.saved_text(), "初期版")

    def test_running_row_is_marked_until_resumed(self):
        """一時停止した行を赤く示す。行が動いても追い、続きを再生したら消す。"""
        editor, opened = self.editor, lambda: self.app.processEvents()
        editor.document.insert_rows("opening", 1, [row("ShowMessage", text="次")])
        editor.refresh()
        editor.preview()
        preview, table = editor._preview, editor.table.script
        preview.play("opening", automatic=False)
        self.assertFalse(preview.debug.locate.isEnabled())
        for _ in range(2):
            preview.acknowledge()
        preview.pause()
        editor.open_script("other")
        opened()
        self.assertIsNone(table.running)
        preview.debug.locate.click()
        opened()
        self.assertEqual((editor.active_id, table.running, editor.table.chosen()), ("opening", 1, [1]))
        self.assertEqual(table.headerData(1, Qt.Orientation.Vertical), "▶ 2")
        editor.document.set_parameters("opening", 1, {"text": "直した"})
        editor.refresh()
        self.assertEqual(table.running, 1)
        editor.document.insert_rows("opening", 0, [row("WaitAll")])
        editor.refresh()
        self.assertEqual(table.running, 2)
        preview.pause(False)
        opened()
        self.assertIsNone(table.running)
        preview.pause()
        editor.document.remove_rows("opening", [2])
        preview.debug.locate.click()
        opened()
        self.assertIsNone(table.running)
        self.assertIn("変わったため", editor.status_line.text())

    def test_preview_keeps_its_place_and_zoom(self):
        kept = []
        self.editor.keep_preview_zoom = kept.append
        self.editor.preview()
        self.editor._preview.resize(790, 600)
        self.editor._preview.zooms.setCurrentIndex(1)
        self.editor._preview.zooms.activated.emit(1)
        self.editor.preview()
        self.assertEqual(self.editor._preview.size().toTuple(), (790, 600))
        self.assertEqual((self.editor._preview.canvas.zoom, kept), (1, [1]))

    def test_resolution(self):
        document = self.editor.document
        dialog = ResolutionSettings(self.editor, document)
        self.assertEqual((dialog.size_(), dialog.aspect.text()), ((384, 216), "16:9"))
        dialog.preset.setCurrentIndex(1)
        dialog.pick()
        self.assertEqual((dialog.size_(), dialog.aspect.text()), ((320, 240), "4:3"))
        dialog.boxes[0].setValue(300)
        self.assertEqual(dialog.preset.currentIndex(), 0)
        dialog.finish()
        self.assertEqual(document.shared["resolution"], {"width": 300, "height": 240})
        self.editor.preview()
        self.assertEqual(self.editor._preview.canvas.virtual_size, (300, 240))
        document.undo()
        self.assertEqual(document.shared["resolution"]["width"], 384)
        document.redo()
        self.assertTrue(self.editor.save())
        self.assertEqual(self.store.inspect()["resolution"], {"width": 300, "height": 240})
        folder = self.store.originals / self.store.inspect()["revision"]
        self.assertNotIn("resolution", json.loads((folder / "Shared.json").read_bytes()))

    def test_deploy_checkbox_and_output(self):
        tree = self.editor.script_list
        items = {item.text(0): item for item in (tree.topLevelItem(0).child(index) for index in range(2))}
        items["other"].setCheckState(0, Qt.CheckState.Unchecked)
        output = self.root / "output"
        output.mkdir()
        with patch("event_scene_master.editor.FileDialog.getExistingDirectory", return_value=str(output)):
            self.editor.export()
        self.assertEqual(self.cli("deploy-validate", "--output", str(output))["scripts"], ["opening"])
        self.add("Wait", duration=-1)
        with patch("event_scene_master.editor.FileDialog.getExistingDirectory", return_value=str(output)):
            self.editor.export()
        self.assertIn("デプロイできません", self.editor.status_line.text())

    # --- 設定の画面

    def test_script_settings(self):
        def fill(dialog):
            dialog.name.setText("opening")
            dialog.event.setChecked(True)
            dialog.finish()
            self.assertIn("同じ ID", dialog.notice.text())
            dialog.name.setText("新しい場面")
            dialog.finish()
            return dialog.result()
        with patch.object(ScriptSettings, "exec", fill):
            self.editor.new_script()
        self.assertEqual((self.editor.active_id, self.editor.document.shared["events"]), ("新しい場面", ["新しい場面"]))
        self.add("Call", script="opening")
        self.editor.active_id = "opening"
        self.editor.refresh()

        def rename(dialog):
            dialog.name.setText("改名")
            dialog.finish()
            return dialog.result()
        with patch.object(ScriptSettings, "exec", rename):
            self.editor.script_settings()
        self.assertEqual(self.editor.document.rows("新しい場面")[0]["parameters"], {"script": "改名"})
        groups = [self.editor.script_list.topLevelItem(index).text(0) for index in range(3)]
        self.assertEqual([text[:4] for text in groups], ["イベント", "サブルー", "どこから"])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.editor.remove_script()
        self.assertIsNone(self.editor.document.entry("改名"))

    def test_sprite_candidates(self):
        """SpriteMaster で付けた名前は、識別名の初めの値にだけ使う。"""
        for folder, kind, about in (("Same1", "CompositeSprite", {"name": "同じ名前", "memo": "1 行目\n2 行目"}),
                                    ("Same2", "Particle", {"name": "同じ名前"}), ("Old", "CompositeSprite", {}),
                                    ("Palette", "Palette", {"name": "色"})):
            path = self.root / f"Sprites/{folder}/{folder}.json"
            path.parent.mkdir()
            path.write_text(json.dumps({"type": kind, "formatVersion": 2, **about, "elements": []}), encoding="utf-8")
        editor = self.editor
        document = editor.document
        document.set_shared("assets", {**document.shared["assets"], "別名": {"kind": "sprite", "path": "Actor/Actor.json"}})
        dialog = AssetPicker(editor, document, editor.store.root, "sprites", "sprite")
        self.addCleanup(dialog.close)
        rows = dialog.rows()
        self.assertEqual([[row.text(column) for column in range(5)] for row in rows], [
            ["Actor/Actor.json", "", "複合スプライト", "登録済み", "actor、別名"], ["Old/Old.json", "", "複合スプライト", "未登録", ""],
            ["Same1/Same1.json", "同じ名前", "複合スプライト", "未登録", ""], ["Same2/Same2.json", "同じ名前", "パーティクル", "未登録", ""]])
        self.assertEqual({rows[2].toolTip(column) for column in range(5)}, {"1 行目\n2 行目"})
        for word, count in (("同じ", 2), ("別名", 1), ("old", 1), ("未登録", 0), ("", 4)):
            dialog.search.setText(word)
            self.assertEqual(sum(not row.isHidden() for row in rows), count, word)
        rows[2].setSelected(True)
        # 名前が空いていれば、選んだときに識別名の欄へ入れる
        self.assertEqual((dialog.name.text(), dialog.reason.text(), dialog.accept_button.isEnabled()), ("同じ名前", "", True))
        for name, reason in ((" ", "入力してください"), ("別名", "「別名」は"), ("新しい名前", "")):
            dialog.name.setText(name)
            self.assertIn(reason, dialog.reason.text())
            self.assertEqual((bool(dialog.reason.text()), dialog.accept_button.isEnabled()), (bool(reason), not reason), name)
        rows[2].setSelected(False)
        self.assertFalse(dialog.accept_button.isEnabled())
        rows[1].setSelected(True)
        self.assertEqual(dialog.name.text(), "Old")
        rows[1].setSelected(False)
        for row in rows[2:]:
            row.setSelected(True)
        self.assertTrue(dialog.accept_button.isEnabled())
        self.assertFalse(dialog.name.isEnabled())
        dialog.finish()
        self.assertEqual({name: document.shared["assets"][name] for name in ("同じ名前", "Same2")}, {
            "同じ名前": {"kind": "sprite", "path": "Same1/Same1.json"}, "Same2": {"kind": "particle", "path": "Same2/Same2.json"}})
        # 名前が使われていれば、ファイルの名前にする
        document.set_shared("assets", {key: item for key, item in document.shared["assets"].items() if key != "Same2"})
        again = AssetPicker(editor, document, editor.store.root, "sprites", "sprite")
        self.addCleanup(again.close)
        again.rows()[3].setSelected(True)
        self.assertEqual(again.name.text(), "Same2")

    def test_assets(self):
        editor = self.editor
        wav(self.root / "Sounds/追加.wav")
        editor.tabs.setCurrentIndex(3)

        def pick(dialog):
            free = [item for item in dialog.rows() if item.flags()]
            self.assertEqual(len(free), 1)
            free[0].setSelected(True)
            self.assertEqual(dialog.name.text(), "追加")
            dialog.finish()
            return dialog.result()
        with patch.object(AssetPicker, "exec", pick):
            editor.add_asset()
        self.assertEqual(editor.document.shared["assets"]["追加"], {"kind": "jingle", "path": "追加.wav"})

        def change(dialog):
            dialog.name.setText("合図")
            dialog.kind.setCurrentIndex(dialog.kind.findData("se"))
            dialog.finish()
            return dialog.result()
        with patch.object(AssetSettings, "exec", change):
            editor.asset_settings()
        self.assertEqual((editor.tabs.currentIndex(), editor._asset()), (1, "合図"))
        self.add("PlaySe", asset="合図")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            editor.remove_asset()
        self.assertIn("使用中", editor.status_line.text())
        editor.tabs.setCurrentIndex(0)
        editor.asset_list.setCurrentRow(0)
        self.assertIsNotNone(editor.player.motion)
        image = editor.player.view.grab().toImage()
        self.assertEqual({image.pixelColor(4, 4).name(), image.pixelColor(12, 4).name()},
                         {colors()["checker"], colors()["checker_back"]})

    def test_roots_are_saved_as_relative_paths(self):
        (self.root / "別の素材").mkdir()

        def fill(dialog):
            with patch("event_scene_master.editor_dialogs.FileDialog.getExistingDirectory", return_value=str(self.root / "別の素材")):
                dialog.pick("sprites")
            dialog.finish()
            return dialog.result()
        with patch.object(RootSettings, "exec", fill):
            self.editor.edit_roots()
        self.assertEqual(self.editor.document.shared["roots"], {"sprites": "../別の素材", "sounds": "../Sounds"})
        self.editor.undo()
        self.assertFalse(self.editor.dirty)

    def test_effects(self):
        self.add("ScreenEffect", effect="dark")
        dialog = EffectEditor(self.editor, self.editor.document)
        dialog.add()
        dialog.name.setText("赤い光")
        dialog.name.textEdited.emit("赤い光")
        dialog.color.boxes[0].setValue(128)
        dialog.color.boxes[1].setValue(255)
        dialog.motion.setCurrentIndex(dialog.motion.findData("edges"))
        dialog.motion.activated.emit(2)
        dialog.shape.setCurrentIndex(dialog.shape.findData("circle"))
        dialog.shape.activated.emit(1)
        dialog.gradient.setValue(40)
        dialog.duration.setValue(2)
        self.assertEqual(self.editor.document.shared["effects"]["effect1"],
                         {"name": "赤い光", "memo": "", "color": "#80FF0000", "motion": "edges", "shape": "circle", "gradient": 40, "duration": 2})
        for motion, usable in (("uniform", (False, False)), ("left", (False, True)), ("center", (True, True))):
            dialog.motion.setCurrentIndex(dialog.motion.findData(motion))
            dialog.motion.activated.emit(0)
            self.assertEqual((dialog.shape.isEnabled(), dialog.gradient.isEnabled()), usable)
        dialog.play("hide")
        self.assertIsNotNone(dialog.canvas.screen)
        dialog.list.setCurrentRow(0)
        dialog.id.setText("effect1")
        dialog.rename()
        self.assertIn("同じ ID", dialog.notice.text())
        dialog.id.setText("black")
        dialog.rename()
        self.assertEqual(self.rows[1]["parameters"]["effect"], "black")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog.remove()
        self.assertIn("使用中", dialog.notice.text())
        dialog.close()

    def test_names_change_the_view_but_not_the_data(self):
        def fill(dialog):
            table = dialog.tables["commands"]
            keys = [table.item(index, 0).text() for index in range(table.rowCount())]
            table.item(keys.index("Wait"), 1).setText("Tween")
            dialog.finish()
            self.assertIn("重複", dialog.notice.text())
            table.item(keys.index("Wait"), 1).setText("")
            table.item(keys.index("ShowMessage"), 1).setText("台詞を出す")
            dialog.finish()
            return dialog.result()
        with patch.object(NameEditor, "exec", fill):
            self.editor.edit_names()
        model = self.editor.table.script
        self.assertEqual(model.data(model.index(0, 1)), "台詞を出す")
        self.assertEqual(self.rows[0]["command"], "ShowMessage")
        self.assertFalse(self.editor.dirty)
        self.assertEqual(self.store.inspect()["textConversion"], "TextConversion/ja.json")
        self.editor._load()
        self.assertEqual(model.data(model.index(0, 1)), "台詞を出す")

    # --- 保存とバックアップ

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
        self.assertTrue(self.editor.isVisible() and self.editor.dirty and backup.is_file())
        self.press("破棄する", shown)
        self.assertTrue(self.editor.close())
        self.assertFalse(backup.exists())
        self.assertEqual(self.saved_text(), "初期版")
        self.editor = EditorWindow(self.store, poll_interval=25)
        self.editor.show()
        self.edit("保存して閉じる")
        self.press("保存する", shown)
        self.assertTrue(self.editor.close())
        self.assertEqual(self.saved_text(), "保存して閉じる")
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
        self.assertTrue(self.editor.dirty)
        for answer in ("読み込まない", "読み込む"):
            self.crash()
            shown = []
            self.press(answer, shown)
            self.editor.show()
            self.wait_until(lambda: shown)
            self.assertEqual(self.editor.dirty, answer == "読み込む")
            self.assertTrue(backup.is_file())
        self.assertEqual(self.rows[0]["parameters"]["text"], "途中の台詞")
        self.assertEqual(self.saved_text(), "初期版")
        self.assertTrue(self.editor.save())
        self.assertFalse(backup.exists())
        self.assertEqual(self.saved_text(), "途中の台詞")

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

    def test_theme_menu(self):
        menu = next(action.menu() for action in self.editor.menu_bar.actions() if action.text() == "表示")
        self.assertEqual([action.text() for action in menu.actions()], ["ライトモード", "ダークモード", "", "TIPS を表示"])
        kept = []
        self.editor.keep_theme = kept.append
        with patch("event_scene_master.editor.set_theme") as change:
            for action in menu.actions()[:2]:
                action.trigger()
        self.assertEqual(kept, ["light", "dark"])
        self.assertEqual([call.args[0] for call in change.call_args_list], kept)

    def test_no_backup_and_no_question_without_interval(self):
        self.editor.set_backup_interval(0)
        self.edit("控えない")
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

    def test_backup_without_resolution_is_readable(self):
        """解像度を変えられるようになる前の控えも、今の解像度で読む。"""
        self.edit("古い控え")
        self.editor.backup()
        backup = self.store.editor / "Backup.json"
        value = json.loads(backup.read_bytes())
        del value["shared"]["resolution"]
        backup.write_text(json.dumps(value), encoding="utf-8")
        self.assertEqual(read_backup(self.store, self.editor.revision)[2]["resolution"], {"width": 384, "height": 216})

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
            self.assertEqual(show.call_args.args[0].names.command("AddSprite"), "スプライト追加")
            show.call_args.args[0].close()
            with patch("event_scene_master.editor._new_project_resolution",
                       side_effect=AssertionError("既存プロジェクトでは確認不要")):
                self.assertEqual(_run(args), {"exitCode": 0})
                show.call_args.args[0].close()

        self.assertEqual(defaults, [640, 360])
        store = ProjectStore(folder)
        self.assertEqual(store.inspect()["resolution"], {"width": 640, "height": 360})
        self.assertEqual(store.inspect()["textConversion"], "TextConversion/ja.json")

    def test_launcher_cancel_leaves_new_folder_unmodified(self):
        folder = self.root / "キャンセル"
        folder.mkdir()
        args = _parse(["--project", str(folder), "editor", "--initialize"])
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
        with patch.object(QApplication, "exec", side_effect=AssertionError("エディタを開きません")):
            self.assertEqual(_run(args), {"exitCode": 0})
        self.assertEqual(list(folder.iterdir()), [])
