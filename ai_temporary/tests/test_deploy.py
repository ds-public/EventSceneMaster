"""デプロイの内容、読み直し、中断からの復旧。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from event_scene_master.deploy import deploy, read_deployment
from event_scene_master.script import ContractError
from event_scene_master.storage import ProjectError
from runtime_support import project, row, runner, script


class Deploy(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.store = project(self.root)
        self.token = self.store.start(os.getpid())["session"]
        self.output = self.root / "出力ゲーム"

    def put(self, name, *rows):
        self.store.put_script(self.token, script(name, *rows))

    def ids(self):
        return [item["scriptId"] for item in read_deployment(self.output)["scripts"]]

    def test_contents(self):
        self.put("最初: A", {**row("AddSprite", asset="actor", instance="a"), "memo": "メモ", "breaks": ["before"]},
                 row("Tween", instance="a", position={"to": [1, 2]}), row("Call", script="B"))
        self.put("B", row("Return"))
        self.put("途中", row("ShowMessage"))
        self.store.set_deploy(self.token, "途中", False)
        self.store.set_event(self.token, "最初: A", True)
        self.store.set_variable(self.token, "名", "アキラ", readOnly=True, memo="覚え書き")
        result = deploy(self.store, self.output, token=self.token)
        self.assertEqual(result["warnings"], [])
        root = self.output / "EventScenes"
        self.assertEqual(sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()),
                         ["EventSceneAssets.json", "EventSceneEffects.json", "EventSceneScripts/000_最初_ A/最初_ A.json",
                          "EventSceneScripts/001_B/B.json", "EventSceneSettings.json", "EventSceneVariables.json"])
        self.assertEqual(json.loads((root / "EventSceneVariables.json").read_bytes())["variables"], {"名": {"value": "アキラ", "readOnly": True}})
        rows = json.loads((root / "EventSceneScripts/000_最初_ A/最初_ A.json").read_bytes())["rows"]
        self.assertFalse(any("breaks" in item for item in rows))
        # 省略した値には既定値を補い、メモと、動かさない項目は書かない
        self.assertEqual(rows[1], {"command": "Tween", "parameters": {
            "instance": "a", "position": {"to": [1, 2]}, "duration": .5, "ease": "Linear", "awaited": True}})
        self.assertEqual((rows[0]["parameters"]["scale"], "memo" in rows[0]), (1, False))
        settings = json.loads((root / "EventSceneSettings.json").read_bytes())
        self.assertEqual((settings["events"], settings["resolution"]), (["最初: A"], {"width": 384, "height": 216}))
        self.assertEqual(json.loads((root / "EventSceneAssets.json").read_bytes())["assets"]["曲"], {"kind": "bgm", "path": "曲.wav"})
        self.assertEqual(json.loads((root / "EventSceneEffects.json").read_bytes())["effects"]["dark"]["gradient"], 0, "既定値を補う")
        self.assertNotIn("memo", json.loads((root / "EventSceneEffects.json").read_bytes())["effects"]["dark"])
        # 出力だけで実行できる
        found = read_deployment(self.output)
        engine, _ = runner(*found["scripts"], data=found["shared"])
        engine.advance(0)
        self.assertEqual(engine.advance(1).status, "completed")

    def test_problems_and_excluded_references(self):
        self.put("A", row("Jump", script="B"), row("RemoveSprite", instance="a"))
        self.put("B", row("AddSprite", asset="actor", instance="a"))
        self.store.set_deploy(self.token, "B", False)
        self.assertEqual([item["code"] for item in deploy(self.store, self.output, token=self.token)["warnings"]], ["excluded_reference"])
        self.assertEqual([item["code"] for item in read_deployment(self.output)["warnings"]], ["excluded_reference"])
        self.put("A", row("Wait", duration=-1))
        with self.assertRaises(ContractError):
            deploy(self.store, self.output, token=self.token)
        with self.assertRaises(ProjectError):
            deploy(self.store, self.store.root / "out", token=self.token)
        self.assertEqual(self.ids(), ["A"], "失敗しても、前の出力は残る")

    def test_interruption_before_and_after_promotion_recovers(self):
        self.put("旧版", row("ShowMessage", text="old"))
        self.store.commit(self.token)
        deploy(self.store, self.output, token=self.token)
        self.store.remove_script(self.token, "旧版")
        self.put("新版", row("ShowMessage", text="new"))
        for boundary, expected in (("before", "旧版"), ("after", "新版")):
            with self.subTest(boundary=boundary):
                process = subprocess.run([sys.executable, "-c", """
import os
from pathlib import Path
import sys
from event_scene_master.deploy import deploy
from event_scene_master.storage import ProjectStore

boundary, source, output, token = sys.argv[1:]
rename = Path.rename
def interrupt(self, target):
    if self.name == 'stage' and boundary == 'before':
        os._exit(75)
    result = rename(self, target)
    if self.name == 'stage' and boundary == 'after':
        os._exit(75)
    return result

Path.rename = interrupt
deploy(ProjectStore(Path(source)), Path(output), token=token)
""", boundary, str(self.store.root), str(self.output), self.token], capture_output=True, timeout=20)
                self.assertEqual(process.returncode, 75, process.stderr)
                self.assertEqual(self.ids(), [expected])
        deploy(self.store, self.output, token=self.token)
        self.assertEqual(self.ids(), ["新版"])
        self.assertEqual(self.store.inspect(self.token)["scripts"][0]["scriptId"], "新版")

    def test_unmanaged_and_edited_outputs_are_preserved(self):
        self.put("Scene", row("WaitAll"))
        folder = self.output / "EventScenes"
        folder.mkdir(parents=True)
        external = folder / "user.txt"
        external.write_text("user", encoding="utf-8")
        with self.assertRaises(ProjectError) as caught:
            deploy(self.store, self.output, token=self.token)
        self.assertEqual(caught.exception.code, "output_conflict")
        self.assertEqual(external.read_text(encoding="utf-8"), "user")
        external.unlink()
        folder.rmdir()
        deploy(self.store, self.output, token=self.token)
        external.write_text("added after deploy", encoding="utf-8")
        with self.assertRaises(ProjectError) as caught:
            deploy(self.store, self.output, token=self.token)
        self.assertEqual(caught.exception.code, "output_conflict")
        self.assertTrue(external.is_file())

    def test_redeployment_drops_removed_files_but_keeps_siblings(self):
        self.put("A", row("WaitAll"))
        self.put("B", row("WaitAll"))
        sibling = self.output / "keep.txt"
        self.output.mkdir()
        sibling.write_text("keep", encoding="utf-8")
        deploy(self.store, self.output, token=self.token)
        self.store.set_deploy(self.token, "A", False)
        deploy(self.store, self.output, token=self.token)
        file_names = {path.name for path in (self.output / "EventScenes/EventSceneScripts").iterdir()}
        self.assertEqual(file_names, {"000_B"})
        self.assertEqual(sibling.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
