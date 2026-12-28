"""プロセスを分けた排他、公開、異常終了からの復旧と、CLI の操作。"""

import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from runtime_support import row, script, sprite, wav


class Storage(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name) / "ゲーム #1"
        self.cli("init", "--width", "384", "--height", "216")

    def subprocess_args(self, *args, token=None):
        command = [sys.executable, "-m", "event_scene_master", "--project", str(self.root)]
        if token is not None:
            command.extend(("--session", token))
        return [*command, *args]

    def cli(self, *args, token=None, source=None, error=None):
        completed = subprocess.run(self.subprocess_args(*args, token=token),
                                   input=source, capture_output=True, timeout=15)
        payload = json.loads(completed.stdout)
        if error is not None:
            self.assertEqual(completed.returncode, 2, payload)
            self.assertFalse(payload["ok"])
            self.assertIn(error, [item["code"] for item in payload["errors"]])
        else:
            self.assertEqual(completed.returncode, 0, (payload, completed.stderr))
            self.assertTrue(payload["ok"])
        return payload.get("result")

    def owner(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(self.kill, process)
        return process

    @staticmethod
    def kill(process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    def start(self, owner=None):
        return self.cli("session-start", "--owner-pid", str(owner.pid if owner else os.getpid()))["session"]

    def scene(self, token, name, destination=None):
        data = script(name, row("Call", script=destination) if destination else row("ShowMessage", text=name))
        self.cli("script-put", "-", token=token, source=json.dumps(data).encode("utf-8"))

    def prepare_revision(self):
        token = self.start()
        self.scene(token, "呼び出し元")
        published = self.cli("commit", token=token)["revision"]
        self.cli("session-end", token=token)
        return published

    def assert_published(self, scene_ids, revision):
        snapshot = self.cli("inspect")
        self.assertEqual(snapshot["revision"], revision)
        self.assertEqual([scene["scriptId"] for scene in snapshot["scripts"]], scene_ids)
        for scene in snapshot["scripts"]:
            path = self.root / ".EventSceneMaster" / "Originals" / revision / (scene["fileId"] + ".json")
            self.assertEqual(json.loads(path.read_bytes()), scene["script"])
        return snapshot

    def test_concurrent_start_and_exclusion_between_cli_invocations(self):
        args = self.subprocess_args("session-start", "--owner-pid", str(os.getpid()))
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first:
            with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as second:
                outcomes = [json.loads(process.communicate(timeout=15)[0]) for process in (first, second)]
        winners = [item for item in outcomes if item["ok"]]
        self.assertEqual(len(winners), 1, outcomes)
        self.assertEqual([item["errors"][0]["code"] for item in outcomes if not item["ok"]], ["session_busy"])
        token = winners[0]["result"]["session"]
        self.cli("inspect", error="session_busy")
        self.scene(token, "一件目")
        self.cli("session-start", "--owner-pid", str(os.getpid()), error="session_busy")
        self.assertTrue(self.cli("status")["active"])
        self.cli("session-end", token=token)
        self.assertFalse(self.cli("status")["active"])
        self.assert_published([], None)

    def test_owner_death_before_first_commit_revokes_draft_and_token(self):
        owner = self.owner()
        token = self.start(owner)
        self.scene(token, "未確定")
        self.kill(owner)
        self.assertFalse(self.cli("status")["active"])
        self.assert_published([], None)
        new = self.start()
        self.cli("commit", token=token, error="session_expired")
        self.cli("script-deploy", "未確定", "off", token=token, error="session_expired")
        self.cli("session-end", token=token, error="session_expired")
        self.assertEqual(self.cli("inspect", token=new)["scripts"], [])

    def test_owner_death_after_commit_preserves_only_last_published_revision(self):
        owner = self.owner()
        token = self.start(owner)
        self.scene(token, "確定済み")
        self.cli("script-deploy", "確定済み", "off", token=token)
        revision = self.cli("commit", token=token)["revision"]
        self.cli("script-deploy", "確定済み", "on", token=token)
        self.scene(token, "一時追加")
        self.kill(owner)
        snapshot = self.assert_published(["確定済み"], revision)
        self.assertFalse(snapshot["scripts"][0]["deploy"])

    def test_publish_crashes_do_not_expose_mixed_metadata_or_originals(self):
        revision = self.prepare_revision()
        for phase in ("before_pointer", "before_commit", "after_commit"):
            with self.subTest(phase=phase):
                owner = self.owner()
                token = self.start(owner)
                self.scene(token, "共通処理")
                self.scene(token, "呼び出し元", "共通処理")
                self.cli("script-deploy", "共通処理", "off", token=token)
                self.cli("script-move", "共通処理", "0", token=token)
                worker = subprocess.run([sys.executable, "-c", """
import os
from pathlib import Path
import sys
from event_scene_master.storage import ProjectStore

phase, root, token = sys.argv[1:]
class InterruptedStore(ProjectStore):
    def _publish(self, db, revision, manifest):
        if phase == 'before_pointer':
            os._exit(73)
        super()._publish(db, revision, manifest)
        if phase == 'before_commit':
            os._exit(73)

InterruptedStore(Path(root)).commit(token)
os._exit(73)
""", phase, str(self.root), token], capture_output=True, timeout=15)
                self.assertEqual(worker.returncode, 73, worker.stderr)
                # CLI の中断だけでは長寿命の所有者は変わらない。
                self.assertTrue(self.cli("status")["active"])
                self.kill(owner)
                status = self.cli("status")
                self.assertFalse(status["active"])
                if phase == "after_commit":
                    self.assertNotEqual(status["revision"], revision)
                    snapshot = self.assert_published(["共通処理", "呼び出し元"], status["revision"])
                    self.assertFalse(snapshot["scripts"][0]["deploy"])
                    self.assertEqual(snapshot["scripts"][1]["script"]["rows"][0]["parameters"], {"script": "共通処理"})
                else:
                    snapshot = self.assert_published(["呼び出し元"], revision)
                    self.assertEqual(snapshot["scripts"][0]["script"]["rows"][0]["command"], "ShowMessage")

    def test_owner_expires_during_publish_preparation(self):
        revision = self.prepare_revision()
        owner = self.owner()
        token = self.start(owner)
        self.scene(token, "準備中")
        worker = subprocess.Popen([sys.executable, "-c", """
from pathlib import Path
import sys
from event_scene_master.storage import ProjectError, ProjectStore

root, token = sys.argv[1:]
class PausedStore(ProjectStore):
    def _write_revision(self, *arguments):
        result = super()._write_revision(*arguments)
        print('prepared', flush=True)
        sys.stdin.readline()
        return result

try:
    PausedStore(Path(root)).commit(token)
except ProjectError as error:
    print(error.code, flush=True)
    sys.exit(2)
""", str(self.root), token], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with worker:
            try:
                self.assertEqual(worker.stdout.readline().strip(), b"prepared")
                self.kill(owner)
                output, errors = worker.communicate(b"resume\n", timeout=15)
                self.assertEqual(worker.returncode, 2, errors)
                self.assertEqual(output.strip(), b"session_expired")
            finally:
                self.kill(worker)
        self.assert_published(["呼び出し元"], revision)

    def test_problems_are_kept_and_reported(self):
        """作りかけでも確定できる。問題は、確定と検証の結果に示す。"""
        token = self.start()
        self.scene(token, "A", "B")
        self.cli("validate", token=token, error="unknown_script")
        first = self.cli("commit", token=token)
        self.assertEqual([(item["code"], item["script"], item["row"]) for item in first["problems"]], [("unknown_script", "A", 0)])
        self.scene(token, "B")
        self.cli("script-deploy", "B", "off", token=token)
        result = self.cli("commit", token=token)
        self.assertNotEqual(result["revision"], first["revision"])
        self.assertEqual((result["problems"], result["warnings"][0]["code"]), ([], "excluded_reference"))
        self.cli("session-end", token=token)
        snapshot = self.assert_published(["A", "B"], result["revision"])
        self.assertEqual(snapshot["resolution"], {"width": 384, "height": 216})
        self.assertFalse(snapshot["scripts"][1]["deploy"])

    def test_shared_data(self):
        """素材、画面演出、起点、外部の値を CLI で決める。確定するまで、公開中の内容は変わらない。"""
        sprite(self.root.parent / "Sprites/Actor")
        wav(self.root.parent / "Sounds/音.wav")
        (self.root.parent / "Sprites/.SpriteMaster").mkdir()
        token = self.start()
        self.assertEqual(self.cli("asset-find", token=token), {})
        roots = self.cli("roots-set", "--sprites", str(self.root.parent / "Sprites"), "--sounds", str(self.root.parent / "Sounds"), token=token)
        self.assertEqual(roots["roots"], {"sprites": "../Sprites", "sounds": "../Sounds"})
        self.assertEqual(self.cli("asset-find", token=token), {
            "sprites": [{"path": "Actor/Actor.json", "kind": "sprite", "name": "", "memo": "", "assetIds": []}],
            "sounds": [{"path": "音.wav", "assetIds": []}]})
        self.cli("asset-set", "役者", "sprite", "Actor/Actor.json", token=token)
        self.cli("asset-set", "無い", "se", "none.wav", token=token, error="missing_asset_file")
        self.cli("asset-set", "外", "se", "../x.wav", token=token, error="invalid_asset")
        self.cli("effect-set", "dark", "--name", "暗転", "--color", "#80000000", "--motion", "center", "--shape", "ellipse",
                 "--gradient", "24", "--duration", "1.5", token=token)
        self.cli("effect-set", "x", "--name", "x", "--color", "black", "--motion", "left", "--duration", "1", token=token, error="invalid_effect")
        self.cli("variable-set", "名前", "アキラ", "--read-only", "on", token=token)
        self.cli("variable-set", "名前", "ユウ", "--memo", "主人公", token=token)
        self.cli("variable-set", "a:b", "", token=token, error="invalid_variable")
        source = json.dumps(script("A", row("AddSprite", asset="役者", instance="a"), row("PlayAnimation", instance="a", animation="無い"),
                                   row("ScreenEffect", effect="dark"), row("ShowMessage", text="{名前}"),
                                   row("SetVariable", variable="回数"))).encode()
        problems = self.cli("script-put", "-", token=token, source=source)["problems"]
        self.assertEqual([item["code"] for item in problems], ["unknown_animation"])
        self.cli("event-set", "A", "on", token=token)
        self.cli("asset-remove", "役者", token=token, error="asset_in_use")
        self.cli("effect-remove", "dark", token=token, error="effect_in_use")
        self.cli("variable-remove", "名前", token=token, error="variable_in_use")
        self.assertEqual(self.cli("inspect", token=token)["workingVariables"], ["回数"])
        self.assertNotIn("events", (self.root / "ゲーム #1.esm.json").read_text(encoding="utf-8"))
        self.cli("commit", token=token)
        self.cli("session-end", token=token)
        shared = self.cli("inspect")["shared"]
        self.assertEqual((shared["effects"]["dark"]["shape"], shared["effects"]["dark"]["gradient"]), ("ellipse", 24))
        self.assertEqual((list(shared["assets"]), shared["events"], shared["variables"]),
                         (["役者"], ["A"], {"名前": {"value": "ユウ", "readOnly": True, "memo": "主人公"}}))
        self.assertEqual(json.loads((self.root / "ゲーム #1.esm.json").read_bytes())["events"], ["A"])
        token = self.start()
        self.cli("script-remove", "A", token=token)
        self.cli("effect-remove", "dark", token=token)
        self.assertEqual(self.cli("inspect", token=token)["shared"]["events"], [])

    def test_resolution(self):
        """確定するまで、公開中の解像度は変わらない。"""
        token = self.start()
        self.cli("resolution-set", "--width", "0", "--height", "360", token=token, error="invalid_resolution")
        self.cli("resolution-set", "--width", "640", "--height", "360", token=token)
        self.assertEqual(self.cli("inspect", token=token)["resolution"], {"width": 640, "height": 360})
        self.cli("session-end", token=token)
        self.assertEqual(self.cli("inspect")["resolution"], {"width": 384, "height": 216})
        token = self.start()
        self.cli("resolution-set", "--width", "640", "--height", "360", token=token)
        self.cli("commit", token=token)
        self.cli("session-end", token=token)
        self.assertEqual(self.cli("inspect")["resolution"], {"width": 640, "height": 360})

    def test_commands_need_no_project(self):
        result = subprocess.run([sys.executable, "-m", "event_scene_master", "commands"], capture_output=True, timeout=15)
        found = json.loads(result.stdout)["result"]["commands"]
        self.assertEqual(len(found), 34)
        self.assertIn("minimum", found[0]["parameters"][0])

    def test_former_projects_are_refused_without_changes(self):
        """以前の形式は開かない。場面も素材もなければ、そのまま使える。"""
        database = self.root / ".EventSceneMaster/Project.sqlite3"
        with contextlib.closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE asset_state (id INTEGER PRIMARY KEY, payload TEXT)")
            db.execute("INSERT INTO asset_state VALUES (1, ?)", (json.dumps({"manifest": {"assets": {}}, "records": {}}),))
        self.assertEqual(self.cli("inspect")["scripts"], [])
        for change in ("UPDATE asset_state SET payload = '{\"manifest\": {\"assets\": {\"a\": {}}}}'",
                       "UPDATE project SET revision = 'old', manifest = '[{\"scriptId\": \"a\", \"fileId\": \"b\"}]'"):
            with contextlib.closing(sqlite3.connect(database)) as db, db:
                db.execute(change)
            before = database.read_bytes()
            self.cli("inspect", error="legacy_project")
            self.cli("session-start", "--owner-pid", str(os.getpid()), error="legacy_project")
            self.assertEqual(database.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
