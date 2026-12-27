"""プロジェクトの管理ファイルと、選択画面。"""

import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from event_scene_master import start
from event_scene_master.__main__ import _parse, _run
from event_scene_master.editor import EditorWindow, run_editor
from event_scene_master.original import CommandRow, SceneOriginal
from event_scene_master.preferences import preferences
from event_scene_master.project_file import check, project_file, read_project, saved_at
from event_scene_master.storage import ProjectError, ProjectStore
from event_scene_master.system_folder import VARIABLE
from event_scene_master.text_conversion import load_text_conversion


class StartGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()
        self.replace(patch.dict(os.environ, {VARIABLE: str(self.root / ".system")}))

    def replace(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def make(self, folder, name="", memo=""):
        root = self.root / folder
        root.mkdir()
        ProjectStore(root).initialize(384, 216, name=name, memo=memo)
        start.remember(root)
        return root

    def dialog(self, **options):
        dialog = start.Start(start.existing(), **options)
        self.addCleanup(dialog.close)
        return dialog

    def cli(self, root, *args):
        return _run(_parse(["--project", str(root), *args]))

    # ---- 管理ファイル

    def test_name_of_the_file(self):
        root = self.make("Game", "森", "説明")
        self.assertEqual(project_file(root), root / "Game.esm.json")
        self.assertEqual({k: v for k, v in read_project(root).items() if k != "savedAt"}, {"name": "森", "memo": "説明"})
        moved = root.rename(self.root / "Renamed")
        self.assertEqual(project_file(moved).name, "Game.esm.json")
        shutil.copy(moved / "Game.esm.json", moved / "Other.esm.json")
        with self.assertRaisesRegex(ValueError, "複数"):
            project_file(moved)
        (moved / "Other.esm.json").rename(moved / "Renamed.esm.json")
        self.assertEqual(project_file(moved).name, "Renamed.esm.json")

    def test_every_save_leaves_the_time(self):
        root = self.make("Game")
        file, store = root / "Game.esm.json", ProjectStore(root)
        file.unlink()  # 以前の版で作ったプロジェクトには、管理ファイルがない
        self.assertFalse(start.examine(root).problem)

        def commit(name):
            token = store.start(os.getpid())["session"]
            store.put_scene(token, SceneOriginal(name, [CommandRow("WaitAll")]), name)
            try:
                store.commit(token)
            finally:
                store.end(token)
        before = datetime.now(timezone.utc).replace(microsecond=0)
        commit("one")
        self.assertGreaterEqual(saved_at(root, file), before)
        self.assertNotIn("name", read_project(root))
        editor = store.register_editor()
        snapshot = store.inspect()
        file.write_text(json.dumps({"type": "EventSceneProject", "formatVersion": 1, "name": "名前",
                                    "savedAt": "2026-01-02T03:04:05Z"}), encoding="utf-8")
        store.save_editor(editor, snapshot["revision"], snapshot["scenes"])
        self.assertGreaterEqual(saved_at(root, file), before)
        self.assertEqual(read_project(root)["name"], "名前")
        store.close_editor(editor)
        # 壊れた管理ファイルは上書きせず、保存全体を取り消す
        file.write_text("{", encoding="utf-8")
        with self.assertRaises(ProjectError):
            commit("two")
        self.assertEqual([scene["scriptId"] for scene in store.inspect()["scenes"]], ["one"])
        self.assertEqual(file.read_text(encoding="utf-8"), "{")

    def test_project_root_accepts_the_file(self):
        root = self.make("Game", "森")
        self.assertEqual(self.cli(root / "Game.esm.json", "inspect"), self.cli(root, "inspect"))
        for name in ("Other.esm.json", "Missing/Missing.esm.json"):
            with self.subTest(name), self.assertRaises(ProjectError):
                self.cli(root / name, "status")

    def test_text_conversion_belongs_to_the_project(self):
        root = self.root / "Game"
        root.mkdir()
        self.cli(root, "init", "--width", "384", "--height", "216", "--text-conversion", "ja")
        table = root / "TextConversion/ja.json"
        table.write_text(json.dumps({"commands": {"Wait": "待つ"}, "arguments": {}}), encoding="utf-8")
        reference = ProjectStore(root).inspect()["textConversion"]
        self.assertEqual(load_text_conversion(root, reference), ({"Wait": "待つ"}, {}))
        ProjectStore(root).describe(name="川")
        self.assertEqual(read_project(root)["textConversion"], "TextConversion/ja.json")
        self.assertIn("待つ", table.read_text(encoding="utf-8").encode().decode("unicode_escape"))
        for wrong in ("../ja.json", "C:/ja.json"):
            with self.subTest(wrong), self.assertRaises(ValueError):
                check({"type": "EventSceneProject", "formatVersion": 1, "textConversion": wrong})

    def test_former_text_conversion_is_moved_when_saved(self):
        """以前の版は、選択をデータベースに保存し、表をツールのフォルダに置いていた。"""
        root = self.make("Game")
        store = ProjectStore(root)
        with contextlib.closing(sqlite3.connect(store.database)) as db, db:
            db.execute("ALTER TABLE project ADD COLUMN text_conversion TEXT NOT NULL DEFAULT 'none'")
            db.execute("UPDATE project SET text_conversion = 'ja'")
        self.assertEqual(store.inspect()["textConversion"], "ja")
        self.assertEqual(load_text_conversion(root, "ja")[0]["Wait"], "時間待機")
        self.assertFalse((root / "TextConversion").exists())
        store.describe(name="森")
        self.assertEqual(store.inspect()["textConversion"], "TextConversion/ja.json")
        self.assertTrue((root / "TextConversion/ja.json").is_file())
        self.assertEqual(read_project(root)["name"], "森")

    def test_viewing_does_not_change_the_saved_data(self):
        """画面で開いて閉じるだけ、作業を始めて終えるだけでは、作品のデータのファイルを書き換えない。"""
        root = self.root / "EventScene"
        shutil.copytree(Path(__file__).resolve().parents[2] / "Samples/EventScene", root,
                        ignore=shutil.ignore_patterns("Session.sqlite3*", "Backup.*"))
        store = ProjectStore(root)
        before = store.database.read_bytes()
        window = EditorWindow(store)
        window.show()
        QApplication.processEvents()
        with self.assertRaises(ValueError):
            store.register_editor()
        window.close()
        self.assertIsNone(self.live(store, "editor"))
        token = store.start(os.getpid())["session"]
        self.assertTrue(store.status()["active"])
        store.end(token)
        self.assertIsNone(self.live(store, "session"))
        self.assertEqual(store.database.read_bytes(), before)

    @staticmethod
    def live(store, table):
        with contextlib.closing(sqlite3.connect(store.live)) as db:
            return db.execute(f"SELECT * FROM {table}").fetchone()

    def test_sample(self):
        """元の見本を変えないよう、複製で確かめる。"""
        root = self.root / "EventScene"
        shutil.copytree(Path(__file__).resolve().parents[2] / "Samples/EventScene", root)
        found = self.cli(root / "EventScene.esm.json", "inspect")
        self.assertEqual(found["textConversion"], "TextConversion/ja.json")
        self.assertEqual(load_text_conversion(root, found["textConversion"]), load_text_conversion(root, "ja"))
        self.assertTrue(self.cli(root, "validate"))

    def test_commands(self):
        root = self.root / "Game"
        root.mkdir()
        self.cli(root, "init", "--width", "384", "--height", "216", "--name", "森", "--memo", "説明")
        self.assertEqual(self.cli(root, "project-set", "--name", "川")["memo"], "説明")
        self.assertEqual(read_project(root)["name"], "川")
        self.cli(root, "project-set", "--memo", "")
        self.assertNotIn("memo", read_project(root))
        for wrong in (["project-set"], ["project-set", "--memo", "あ" * 1001]):
            with self.assertRaises(ProjectError):
                self.cli(root, *wrong)
        for wrong in (["status"], ["editor", "--initialize"]):
            with self.assertRaises(ProjectError):
                _parse(wrong)
        self.assertIsNone(_parse(["editor"]).project)

    # ---- 一覧

    def test_list_keeps_only_usable_projects(self):
        good, gone, empty, broken = (self.make(name) for name in ("good", "gone", "empty", "broken"))
        shutil.rmtree(gone)
        shutil.rmtree(empty / ".EventSceneMaster")
        (broken / "broken.esm.json").write_text("{", encoding="utf-8")
        away = next(f"{letter}:\\Game" for letter in "QRSTUVWXYZ" if not Path(f"{letter}:\\").exists())
        start.keep([away, *start.recent()])
        self.assertEqual(start.existing(), [away, str(good)])
        self.assertEqual(start.recent(), [away, str(good)])
        preferences().setValue(start.RECENT, "{")
        self.assertEqual(start.recent(), [])

    def test_rows_and_rename(self):
        one = self.make("one", "一", "最初の行\n<b>次</b>")
        two = self.make("two", "二", "\n".join(map(str, range(20))))
        dialog = self.dialog()
        self.assertFalse(any(action.icon().isNull() for action in dialog.menu(dialog.rows.item(0)).actions()))
        rows = [dialog.rows.item(i) for i in range(2)]
        self.assertEqual([row.data(start.PARTS)[0] for row in rows], ["二", "一"])
        self.assertEqual(dialog.path, str(two))
        self.assertIn("&lt;b&gt;次", rows[1].toolTip())
        self.assertEqual(rows[0].toolTip().count("<br>"), start.MEMO_LINES)

        def fill(opened):
            opened.name.setText(" ")
            self.assertFalse(opened.accept_button.isEnabled())
            opened.name.setText("新しい名前")
            opened.memo.setPlainText("新しい説明")
            return QDialog.DialogCode.Accepted
        self.replace(patch.object(start.Describe, "exec", fill))
        dialog.rename(str(one))
        self.assertEqual((read_project(one)["name"], read_project(one)["memo"]), ("新しい名前", "新しい説明"))
        self.assertEqual(dialog.path, str(one))
        dialog.remove(str(one))
        self.assertEqual(start.recent(), [str(two)])
        self.assertTrue(one.is_dir())

    def test_create_and_browse(self):
        self.make("one")
        dialog = self.dialog()

        def fill(opened):
            opened.name.setText("新作")
            for folder in ("日本語", "con", "one", ""):
                opened.folder.setText(folder)
                self.assertFalse(opened.accept_button.isEnabled())
            opened.folder.setText("New_1")
            opened.width_box.setValue(640)
            opened.conversion.setCurrentIndex(1)
            opened.finish()
            return opened.result()
        self.replace(patch.object(start.NewProject, "exec", fill))
        self.replace(patch.object(start.FileDialog, "getExistingDirectory", return_value=str(self.root)))
        dialog.create()
        made = self.root / "New_1"
        self.assertEqual(dialog.path, str(made))
        found = ProjectStore(made).inspect()
        self.assertEqual((found["resolution"], found["textConversion"]), ({"width": 640, "height": 216}, "TextConversion/ja.json"))
        self.assertEqual(read_project(made)["textConversion"], "TextConversion/ja.json")
        picked = self.replace(patch.object(start.FileDialog, "getOpenFileName"))
        for file in ("New_1.esm.json", ".EventSceneMaster/Project.sqlite3"):
            dialog.path = None
            picked.return_value = str(made / file), ""
            dialog.browse()
            self.assertEqual(dialog.path, str(made))
        shutil.rmtree(made / ".EventSceneMaster")
        dialog.path = None
        dialog.browse()
        self.assertIsNone(dialog.path)
        self.assertIn("開けません", dialog.notice.text())

    # ---- 起動と切り替え

    def test_start_and_switch(self):
        one, two = self.make("one", "一"), self.make("two", "二")
        asked, answers, opened = [], [], []

        def choose(parent=None, notice="", opened=None):
            asked.append(notice)
            return answers.pop(0)
        self.replace(patch("event_scene_master.editor.choose", choose))
        self.replace(patch("event_scene_master.editor.show_in_work_area", opened.append))
        action = [lambda window: window.close()]
        self.replace(patch.object(QApplication, "exec", lambda *_: action.pop(0)(opened[-1]) and 0))
        answers[:] = [None]
        self.assertEqual((run_editor(), asked, opened), (0, [""], []))
        # 画面から別のプロジェクトを選ぶと、閉じて開き直す
        answers[:] = [str(one), str(two)]
        action[:] = [lambda window: window.open_project(), lambda window: window.close()]
        run_editor()
        self.assertEqual([window.windowTitle() for window in opened], ["一 — EventSceneMaster", "二 — EventSceneMaster"])
        self.assertEqual(start.recent()[0], str(two))
        # 自動で開く。開けなければ、理由を添えて選び直す
        preferences().setValue(start.AUTO, True)
        action[:] = [lambda window: window.close()]
        run_editor()
        self.assertEqual(opened[-1].store.root, two)
        busy = ProjectStore(two)
        token = busy.register_editor()
        answers[:] = [None]
        run_editor()
        self.assertIn("既に編集画面があります", asked[-1])
        busy.close_editor(token)
        with self.assertRaises(ProjectError):
            run_editor(ProjectStore(self.root / "none"))

    def test_open_project_keeps_unsaved_changes(self):
        one, two = self.make("one", "一"), self.make("two", "二")
        editor = EditorWindow(ProjectStore(one), poll_interval=10000)
        editor.dirty = True

        def rename(dialog):
            self.assertIn("開いています", dialog.rows.item(1).data(start.PARTS)[0])
            with patch.object(start.Describe, "exec", lambda self: self.name.setText("改名") or True):
                dialog.rename(str(one))
            dialog.path = str(two)
            return True
        self.replace(patch.object(start.Start, "exec", rename))
        with patch.object(editor, "_ask_close", return_value="cancel"):
            editor.open_project()
        self.assertIsNone(editor.next_root)
        self.assertEqual(editor.windowTitle(), "改名 — EventSceneMaster")
        editor.dirty = False
        editor.open_project()
        self.assertEqual(editor.next_root, str(two))


if __name__ == "__main__":
    unittest.main()
