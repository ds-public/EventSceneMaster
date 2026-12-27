"""工程 8 の代表シーンを CLI、GUI、配布再生で通し確認する。"""

from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from event_scene_master.deploy import read_deployment
from event_scene_master.editor import EditorWindow
from event_scene_master.storage import ProjectStore
from runtime_support import command, declaration, literal, reference, runner, script, target
from test_t03 import sprite, wav


class Acceptance(unittest.TestCase):
    def _verify_coordinate_notation(self):
        engine, _ = runner(script("Coordinates",
            command("ShowSprite", assetId="actor", instanceName="plain", position_x="120px"),
            command("ShowSprite", assetId="actor", instanceName="signed", position_x="+120px"),
            command("Tween", instanceName="plain", duration=1,
                    **{"from": {"relative_position_x": "0px"}, "to": {"relative_position_x": "120px"}}),
            command("Tween", instanceName="signed", duration=1,
                    **{"from": {"relative_position_x": "+0px"}, "to": {"relative_position_x": "+120px"}}),
            command("WaitAll"), command("KeepDisplays")))
        engine.advance(0)
        self.assertEqual([item["x"] for item in engine.timeline.sprites.values()], [312, 312])
        engine.advance(.5)
        self.assertEqual([item["x"] for item in engine.timeline.sprites.values()], [372, 372])
        self.assertEqual([item["x"] for item in engine.advance(1).displays["sprites"].values()], [432, 432])

    def test_shared_subroutine_uses_each_caller_pivot_and_preserves_live_state(self):
        self._verify_coordinate_notation()
        main = script("Start",
            command("ShowSprite", assetId="actor", instanceName="Existing"),
            command("PlayAudio", kind="bgm", assetId="music", loop=True, operationId="theme"),
            command("Tween", instanceName="Existing", duration=2,
                    **{"from": {"relative_position_x": "0px"}, "to": {"relative_position_x": "40px"}}),
            command("Call", targetScriptId="A"), command("Call", targetScriptId="B"),
            command("WaitAll"), command("KeepDisplays"),
            sceneVariables={"global": declaration("int", 7)})
        callers = []
        for name, pivot, value in (("A", .25, 10), ("B", .75, 20)):
            callers.append(script(name,
                command("Call", targetScriptId="C", arguments={"offset": literal(value)},
                        results={"value": target("scene", name)}),
                command("ShowSprite", assetId="actor", instanceName=name + "Rejoined"),
                viewportPivot={"x": pivot, "y": 0}, sceneVariables={name: declaration("int", 0)}))
        common = script("C", command("If", condition={"left": reference("local", "offset"), "operator": "==", "right": literal(10)},
                                      then=[command("ShowSprite", assetId="actor", instanceName="First")],
                                      **{"else": [command("ShowSprite", assetId="actor", instanceName="Second")]}),
                        command("SetOutput", name="value", value=reference("local", "offset")),
                        command("Jump", targetScriptId="ReturnTail"),
                        parameters={"offset": {"type": "int"}}, returns={"value": {"type": "int"}})
        tail = script("ReturnTail", command("If", condition={"left": reference("local", "offset"), "operator": "==", "right": literal(10)},
                                             then=[command("ShowSprite", assetId="actor", instanceName="TailA")],
                                             **{"else": [command("ShowSprite", assetId="actor", instanceName="TailB")]}),
                      localVariables={"offset": declaration("int", 0)}, viewportPivot={"x": 0, "y": 0})
        engine, _ = runner(main, *callers, common, tail)
        engine.advance(0)
        self.assertEqual(engine.scene_variables, {"global": 7, "A": 10, "B": 20})
        self.assertEqual({name: item["x"] for name, item in engine.timeline.sprites.items()},
                         {"Existing": 192, "First": 96, "TailA": 0, "ARejoined": 96,
                          "Second": 288, "TailB": 0, "BRejoined": 288})
        self.assertIn("theme", engine.timeline.operations)
        engine.advance(1)
        self.assertEqual(engine.timeline.sprites["Existing"]["x"], 212)
        final = engine.advance(2)
        self.assertEqual(final.displays["sprites"]["Existing"]["x"], 232)
        self.assertFalse(engine.timeline.operations)

    def test_cli_gui_preview_deployment_round_trip(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "作業プロジェクト"
            output = root / "配布先"
            exports = os.environ.get("EVENT_SCENE_MASTER_T03_EXPORTS")
            if exports:
                base = Path(exports)
                actor = base / "elements/Character/Character.json"
                sound = base / "pickup.wav"
                music = base / "requiem.ogg"
            else:
                actor = sprite(root / "sprite")
                sound, music = root / "pickup.wav", root / "music.wav"
                wav(sound, 100)
                wav(music, 200)

            def cli(*args, token=None, payload=None):
                base = [sys.executable, "-m", "event_scene_master", "--project", str(project)]
                if token:
                    base.extend(["--session", token])
                process = subprocess.run([*base, *map(str, args)], capture_output=True, timeout=20,
                                         input=json.dumps(payload).encode() if payload is not None else None)
                self.assertEqual(process.returncode, 0, process.stdout.decode() + process.stderr.decode())
                answer = json.loads(process.stdout)
                self.assertTrue(answer["ok"], answer)
                return answer["result"]

            cli("init", "--width", 384, "--height", 216)
            token = cli("session-start", "--owner-pid", os.getpid())["session"]
            cli("asset-import", "Character", "SpriteMaster", actor, token=token)
            cli("asset-import", "Pickup", "RetroSoundMaster", sound, token=token)
            cli("asset-import", "Theme", "RetroMusicMaster", music, token=token)
            start = script(
                "Acceptance", command("ShowSprite", assetId="Character", instanceName="Host", position_y="100px"),
                command("PlayAudio", assetId="Theme", kind="bgm", loop=True),
                command("Tween", instanceName="Host", duration=.25, **{"from": {"alpha": 0}, "to": {"alpha": 1}}),
                command("Call", targetScriptId="Common"),
                command("ShowMessage", label="編集する行", text="Original %Player%"),
                command("ShowChoices", target=target("local", "Selection"), choices=[
                    {"id": "advance", "text": "進む", "commands": [command("PlayAudio", assetId="Pickup", kind="se")]},
                    {"id": "exit", "text": "戻る"},
                ]),
                command("SetGameOutput", name="Selection", value=reference("local", "Selection")),
                command("Fade", mode="out", duration=.25, color="#000000"), command("WaitAll"),
                command("KeepDisplays"),
                gameInputs={"Player": {"type": "string"}}, gameOutputs={"Selection": {"type": "string"}},
                localVariables={"Selection": {"type": "string", "initialValue": ""}},
            )
            cli("scene-put", "-", payload=start, token=token)
            cli("scene-put", "-", payload=script("Common", command("Wait", duration=.125), command("Return")), token=token)
            cli("commit", token=token)
            cli("session-end", token=token)
            window = EditorWindow(ProjectStore(project))
            window.show()
            try:
                self.assertEqual(window.asset_list.count(), 3)
                for index, row in enumerate(window.model.rows):
                    if row.node.get("label") == "編集する行":
                        window.table.setCurrentIndex(window.model.index(index, 0))
                        break
                window._fields.inputs["text"].control.setText("GUI edited %Player%")
                self.assertTrue(window.save(), window.status_line.text())
                window.preview()
                preview = window._preview
                self.assertIsNone(preview.play(inputs={"Player": "Codex"}, automatic=False))
                preview.frame(.25)
                self.assertEqual(preview.canvas.message, "GUI edited Codex")
                self.assertEqual(preview.canvas.render_frame().pixelColor(0, 0).name(), "#ffffff")
                if destination := os.environ.get("EVENT_SCENE_MASTER_ACCEPTANCE_OUTPUT"):
                    images = Path(destination)
                    images.mkdir(parents=True, exist_ok=True)
                    self.assertTrue(preview.canvas.render_frame().save(str(images / "preview.png")))
                QTest.keyClick(preview.canvas, Qt.Key.Key_Space)
                self.assertTrue(preview.canvas.message_waiting)
                QTest.keyClick(preview.canvas, Qt.Key.Key_Space)
                self.assertEqual([item["id"] for item in preview.canvas.choices], ["advance", "exit"])
                QTest.keyClick(preview.canvas, Qt.Key.Key_1)
                preview.frame(.375)
                self.assertAlmostEqual(preview.canvas.fade["opacity"], .5)
                finish = preview.frame(.5)
                self.assertEqual(finish.outputs, {"Selection": "advance"})
                self.assertIn("Host", finish.displays["sprites"])
                self.assertIsNone(preview.canvas.fade)
                self.assertFalse(preview.audio.voices)
                self.assertIsNone(preview.canvas.message)
                self.assertFalse(preview.canvas.choices)
                preview.close()
            finally:
                window.close()
                app.processEvents()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

            cli("deploy", "--output", output)
            summary = cli("deploy-validate", "--output", output)
            self.assertEqual(summary["scenes"], ["Acceptance", "Common"])
            self.assertEqual(summary["assets"], ["Character", "Pickup", "Theme"])
            package = read_deployment(output)
            runner = package.runtime()
            missing = runner.start("Acceptance", 384, 216)
            self.assertEqual(missing.error.code, "missing_argument")
            runner = package.runtime()
            runner.start("Acceptance", 384, 216, {"Player": "Codex"})
            runner.advance(0)
            runner.advance(.25)
            self.assertEqual(runner.message, "GUI edited Codex")
            runner.acknowledge()
            runner.advance(.25)
            runner.choose("advance")
            runner.advance(.25)
            runner.advance(.375)
            self.assertAlmostEqual(runner.timeline.fade["opacity"], .5)
            delivered = runner.advance(.5)
            self.assertEqual(delivered, finish)
            if destination:
                shutil.copytree(output / "EventScenes", Path(destination) / "EventScenes", dirs_exist_ok=True)
                (Path(destination) / "result.json").write_text(json.dumps({
                    "deployment": summary, "preview": asdict(finish), "distributed": asdict(delivered),
                    "missingInput": asdict(missing),
                }, ensure_ascii=False, indent=2), encoding="utf-8")
