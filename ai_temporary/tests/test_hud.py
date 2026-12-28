"""HUD のスタイル: 形式、命令からの選択、プレビューの描画、編集画面、CLI、デプロイ。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from event_scene_master import hud
from event_scene_master.__main__ import _parse, _run
from event_scene_master.deploy import deploy
from event_scene_master.document import Document
from event_scene_master.hud_editor import HudEditor
from event_scene_master.preview import PreviewCanvas
from event_scene_master.runtime import EventRuntime
from event_scene_master.script import ContractError, check_shared, new_shared
from runtime_support import project, row, script, shared

STYLE = {"x": 8, "y": 16, "width": 160, "height": 80, "fontSize": 12, "color": "#FFFF0000", "textColor": "#FF00FF00"}


class Hud(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_format(self):
        old = new_shared()
        del old["hud"]
        self.assertEqual(check_shared(old)["hud"], hud.new_hud(), "以前のデータには、既定を加える")
        edited = hud.replaced(hud.new_hud(), "choices", 3, STYLE)
        found = hud.styles(check_shared({**new_shared(), "hud": edited}))
        self.assertEqual(found["choices"][3], STYLE)
        for wrong in ({}, {"message": [None] * 4}, {"message": [None] * 3, "choices": [None] * 4}, *(
                hud.replaced(hud.new_hud(), "message", 0, {**STYLE, **change})
                for change in ({"x": 1.5}, {"width": 0}, {"height": True}, {"fontSize": 0}, {"color": "red"}, {"other": 1}))):
            with self.subTest(wrong), self.assertRaises(ContractError):
                check_shared({**new_shared(), "hud": wrong})

    def test_defaults_fit_the_screen(self):
        for width, height in ((320, 240), (640, 360), (1920, 1080), (1080, 1920)):
            for kind, items in hud.default_styles({"width": width, "height": height}).items():
                for index, item in enumerate(items):
                    with self.subTest((width, height, kind, index)):
                        self.assertTrue(0 <= item["x"] and item["x"] + item["width"] <= width and 0 <= item["y"] and item["y"] + item["height"] <= height)
                        self.assertEqual({item[name] % hud.GRID for name in ("x", "y", "width", "height")}, {0})

    def test_commands_choose_the_style(self):
        engine = EventRuntime([script("A", row("ShowMessage", text="文", style=2), row("ShowMessage", text="文"),
                                      row("ShowChoices", text="問", choices=[{"text": "はい"}], result="答", style=3, messageStyle=1))], shared())
        engine.start("A", 640, 360)
        found = []
        for _ in range(3):
            engine.advance(len(found))
            found.append((engine.prompt["messageStyle"], engine.prompt["choiceStyle"]))
            if engine.prompt["choices"] is None:
                engine.acknowledge()
        self.assertEqual(found, [(2, 0), (0, 0), (1, 3)])

    def test_preview_follows_the_style(self):
        canvas = PreviewCanvas(320, 240)
        canvas.hud = hud.styles({"resolution": {"width": 320, "height": 240}, "hud": {
            "message": [None, STYLE, None, None], "choices": [None, None, {**STYLE, "x": 200, "width": 100, "color": "#FF0000FF"}, None]}})
        canvas.set_prompt({"speaker": "", "text": " ", "choices": [{"text": ""}, {"text": ""}], "messageStyle": 1, "choiceStyle": 2})
        image = canvas.render_frame()
        self.assertEqual([image.pixelColor(*place).name() for place in ((9, 17), (167, 95), (290, 20))], ["#ff0000", "#ff0000", "#0000ff"])
        self.assertNotIn(image.pixelColor(169, 97).name(), ("#ff0000", "#0000ff"))
        self.assertEqual([box.getRect() for box, _ in canvas._buttons], [(200, 16, 100, 20.5), (200, 38.5, 100, 20.5)])

    def test_editor(self):
        document = Document((), shared())
        dialog = HudEditor(None, document)
        self.addCleanup(dialog.close)
        dialog.show()
        canvas = dialog.canvas
        style = lambda: tuple(hud.styles(document.shared)[dialog.kind][dialog.numbers[dialog.kind]][name] for name in ("x", "y", "width", "height"))

        def drag(start, end):
            view, scale = canvas._viewport(), canvas._scale()
            points = [QPoint(round(view.x() + x * scale), round(view.y() + y * scale)) for x, y in (start, ((start[0] + end[0]) / 2, start[1]), end)]
            QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=points[0])
            for point in points[1:]:
                QTest.mouseMove(canvas, point)
            QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=points[-1])

        width, height = document.shared["resolution"].values()
        x, y, wide, high = style()
        self.assertFalse(dialog.reset.isEnabled())
        # 動かす。画面の外には出ず、1 回で戻せる
        drag((x + wide / 2, y + high / 2), (x + wide / 2 - 500, y + high / 2 - 43))
        moved = style()
        self.assertEqual((moved[0], moved[1] % 8, moved[2:]), (0, 0, (wide, high)))
        self.assertAlmostEqual(moved[1], y - 43, delta=5)
        self.assertTrue(document.undo())
        dialog.show_style()
        self.assertEqual((style(), document.dirty), ((x, y, wide, high), False))
        # 右下の角で大きさを変える
        drag((x + wide, y + high), (x + wide - 100, y + high - 20))
        self.assertEqual(style()[:2], (x, y))
        self.assertAlmostEqual(style()[2], wide - 100, delta=5)
        self.assertEqual((style()[2] % 8, style()[3] % 8), (0, 0))
        # 選択肢を選ぶ。スタイルごとに別の値を持つ
        found = hud.styles(document.shared)["choices"][0]
        drag((found["x"] + 20, found["y"] + 20), (found["x"] + 20, found["y"] + 20))
        self.assertEqual(dialog.kind, "choices")
        dialog.slots[2].click()
        dialog.boxes["fontSize"].setValue(13)
        dialog.colors["color"].boxes[0].setValue(17)
        edited = document.shared["hud"]["choices"]
        self.assertEqual((edited[0], edited[2]["fontSize"], edited[2]["color"][:3]), (None, 13, "#11"))
        # 揃えない間は、1 px ごとに動かす
        dialog.snapping.setChecked(False)
        before = style()
        QTest.keyClick(canvas, Qt.Key.Key_Down)
        self.assertEqual(style(), (before[0], before[1] + 1, *before[2:]))
        dialog.reset.click()
        self.assertIsNone(document.shared["hud"]["choices"][2])
        self.assertIsNotNone(document.shared["hud"]["message"][0])

    def test_cli_and_deploy(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = project(root / "Project", script("A", row("ShowMessage", text="文", style=1)))
            token = store.start(os.getpid())["session"]
            run = lambda *args: _run(_parse(["--project", str(store.root), "--session", token, *args]))
            found = run("hud-set", "message", "1", "--x", "24", "--text-color", "#FF102030")
            self.assertEqual((found["x"], found["textColor"], found["edited"]), (24, "#FF102030", True))
            self.assertEqual(run("inspect")["hudStyles"]["message"][1]["x"], 24)
            with self.assertRaises(ContractError):
                run("hud-set", "message", "1", "--width", "0")
            store.commit(token)
            deploy(store, root / "Out", token=token)
            texts = [path.read_text(encoding="utf-8") for path in (root / "Out").rglob("*.json")]
            self.assertFalse(any("fontSize" in text for text in texts), "形は、ゲームの側で決める")
            rows = next(json.loads(text)["rows"] for text in texts if "ShowMessage" in text)
            self.assertEqual(rows[0]["parameters"]["style"], 1)
            self.assertFalse(run("hud-set", "message", "1", "--default")["edited"])


if __name__ == "__main__":
    unittest.main()
