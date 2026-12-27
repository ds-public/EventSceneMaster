"""T08 配布物の依存、復旧、再読込と実行結果の一致。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from event_scene_master.deploy import SharedCandidate, deploy, read_deployment
from event_scene_master.original import CommandRow, SceneOriginal
from event_scene_master.runtime import EventRuntime
from event_scene_master.storage import ProjectError, ProjectStore
from runtime_support import command, literal, reference, target
from test_t03 import sprite, wav


class T08(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.store = ProjectStore(self.root / "作業プロジェクト")
        self.store.initialize(384, 216)
        self.token = self.store.start(os.getpid())["session"]
        self.output = self.root / "出力ゲーム"

    def put(self, scene_id, *commands, name=None, **declarations):
        model = SceneOriginal(scene_id, [CommandRow.from_data(row) for row in commands], declarations)
        self.store.put_scene(self.token, model, name)

    def test_dependencies_share_match_warnings_and_runtime_comparison(self):
        actor = sprite(self.root / "actor", atlas=True)
        self.store.import_asset(self.token, "人物", "SpriteMaster", actor)
        for asset, value in (("分岐音", 10), ("選択音", 20), ("未使用音", 30), ("共通音", 40), ("既定音", 50)):
            source = self.root / "source" / f"{asset}.wav"
            wav(source, value)
            self.store.import_asset(self.token, asset, "RetroSoundMaster", source)

        self.put("A", command("AddSprite", assetId="人物", instanceName="actor", priority=-0.1, label="編集用ラベル"),
                 command("If", condition={"left": literal(False), "operator": "==", "right": literal(True)},
                         then=[command("PlayAudio", kind="se", assetId="分岐音", label="除去する子ラベル"),
                               command("Jump", targetScriptId="除外")]),
                 command("ShowChoices", choices=[{"id": "go", "text": "進む", "commands": [
                     command("PlayAudio", kind="se", assetId="選択音"),
                 ]}, {"id": "skip", "text": "省略"}], target=target("local", "選択")),
                 command("Call", targetScriptId="共通"),
                 command("SetGameOutput", name="結果", value=reference("scene", "共有件数")),
                 command("ShowMessage", text="おわり"),
                 name="最初の場面", localVariables={"選択": {"type": "string", "initialValue": ""}},
                 gameOutputs={"結果": {"type": "int"}})
        self.put("B", command("Switch", value=literal("hit"), cases=[{"match": "hit", "commands": [
            command("Call", targetScriptId="共通"), command("Call", targetScriptId="除外"),
        ]}], default=[command("Loop", commands=[command("PlayAudio", kind="se", assetId="既定音"),
                                                 command("Break")])]))
        self.put("共通", command("PlayAudio", kind="se", assetId="共通音"), command("Return"))
        self.put("除外", command("PlayAudio", kind="se", assetId="未使用音"),
                 sceneVariables={"共有件数": {"type": "int", "initialValue": 8}})
        self.store.set_deploy(self.token, "除外", False)
        self.store.commit(self.token)

        external = self.output / "Sprites" / "SharedActor"
        shutil.copytree(actor.parent, external)
        shared_main = external / actor.name
        mismatched = self.output / "Sounds" / "different.wav"
        wav(mismatched, 90)
        snapshot = self.store.inspect(self.token)

        cli = subprocess.run([
            sys.executable, "-m", "event_scene_master", "--project", str(self.store.root), "--session", self.token,
            "deploy", "--output", str(self.output), "--shared", "人物", str(shared_main),
            "--shared", "共通音", str(mismatched),
        ], capture_output=True, timeout=20, check=True)
        result = json.loads(cli.stdout)["result"]
        self.assertEqual(result["scenes"], ["A", "B", "共通"])
        self.assertEqual(result["sharedAssets"], ["人物"])
        self.assertEqual({item["command"] for item in result["warnings"] if item["code"] == "excluded_reference"}, {"Call", "Jump"})
        self.assertTrue(any(item["code"] == "shared_asset_fallback" and item["reason"] == "different"
                            for item in result["warnings"]))

        package = read_deployment(self.output)
        self.assertEqual(set(package.assets["assets"]), {"人物", "分岐音", "選択音", "共通音", "既定音"})
        self.assertEqual([script["scriptId"] for script in package.scripts], ["A", "B", "共通"])
        self.assertEqual(len(package.warnings), 2)
        self.assertEqual(Path(package.resolve_asset("人物")["path"]), shared_main)
        self.assertEqual(len(package.resolve_asset("人物")["dependencies"]), 3)
        self.assertEqual(package.assets["assets"]["人物"]["path"], "../../Sprites/SharedActor/Hero.json")
        self.assertFalse((self.output / ".EventSceneMaster").exists())
        self.assertFalse((self.output / "EventScenes/EventSceneAssets/Sprites").exists())
        root = self.output / "EventScenes/EventSceneScripts"
        self.assertTrue((root / "000_最初の場面/最初の場面.json").is_file())
        self.assertEqual(sum(len(list(path.glob("*.json"))) for path in root.iterdir()), 3)
        self.assertNotIn("label", json.dumps(package.scripts))
        self.assertEqual(package.translator["commands"]["AddSprite"], "AddSprite")
        self.assertEqual(package.scripts[0]["formatVersion"], 2)
        self.assertEqual(package.scripts[0]["commands"][0],
                         command("AddSprite", assetId="人物", instanceName="actor", priority=-0.1))
        self.assertEqual(self.store.inspect(self.token), snapshot)

        def playback(factory):
            events = []
            engine = factory(emit=events.append)
            engine.start("A", 384, 216)
            engine.advance(0)
            self.assertTrue(engine.choose("go"))
            engine.advance(0.5)
            self.assertTrue(engine.acknowledge())
            completed = engine.advance(1)
            normalized = []
            for event in events:
                if "asset" in event:
                    event["asset"] = event["asset"]["assetId"]
                if "asset" in event.get("data", {}):
                    event["data"]["asset"] = event["data"]["asset"]["assetId"]
                normalized.append(event)
            return completed, normalized

        source_result, source_events = playback(lambda **ports: EventRuntime.from_project(self.store, self.token, **ports))
        delivered_result, delivered_events = playback(package.runtime)
        self.assertEqual(source_result, delivered_result)
        self.assertEqual(source_events, delivered_events)
        self.assertEqual(delivered_result.outputs, {"結果": 8})
        validate = subprocess.run([
            sys.executable, "-m", "event_scene_master", "--project", str(self.store.root),
            "deploy-validate", "--output", str(self.output),
        ], capture_output=True, timeout=20, check=True)
        self.assertEqual(json.loads(validate.stdout)["result"]["scenes"], result["scenes"])

    def test_interruption_before_and_after_promotion_recovers(self):
        self.put("旧版", command("ShowMessage", text="old"))
        self.store.commit(self.token)
        deploy(self.store, self.output, token=self.token)
        self.store.remove_scene(self.token, "旧版")
        self.put("新版", command("ShowMessage", text="new"))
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
                self.assertEqual([item["scriptId"] for item in read_deployment(self.output).scripts], [expected])
        deploy(self.store, self.output, token=self.token)
        self.assertEqual([item["scriptId"] for item in read_deployment(self.output).scripts], ["新版"])
        self.assertEqual(self.store.inspect(self.token)["scenes"][0]["scriptId"], "新版")

    def test_unmanaged_and_edited_outputs_are_preserved(self):
        self.put("Scene", command("WaitAll"))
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
        self.put("A", command("WaitAll"))
        self.put("B", command("WaitAll"))
        sibling = self.output / "keep.txt"
        self.output.mkdir()
        sibling.write_text("keep", encoding="utf-8")
        deploy(self.store, self.output, token=self.token)
        self.store.set_deploy(self.token, "A", False)
        deploy(self.store, self.output, token=self.token)
        file_names = {path.name for path in (self.output / "EventScenes/EventSceneScripts").iterdir()}
        self.assertEqual(file_names, {"000_B"})
        self.assertEqual(sibling.read_text(encoding="utf-8"), "keep")
