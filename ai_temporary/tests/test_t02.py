"""T02 プロセスを分けた排他・公開・クラッシュ復旧の受け入れテスト。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class T02(unittest.TestCase):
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
        commands = ([{"command": "Call", "targetScriptId": destination}]
                    if destination else [{"command": "ShowMessage", "text": name}])
        data = {"formatVersion": 1, "scriptId": name, "commands": commands}
        self.cli("scene-put", "-", token=token, source=json.dumps(data).encode("utf-8"))

    def prepare_revision(self):
        token = self.start()
        self.scene(token, "呼び出し元")
        published = self.cli("commit", token=token)["revision"]
        self.cli("session-end", token=token)
        return published

    def assert_published(self, scene_ids, revision):
        snapshot = self.cli("inspect")
        self.assertEqual(snapshot["revision"], revision)
        self.assertEqual([scene["scriptId"] for scene in snapshot["scenes"]], scene_ids)
        for scene in snapshot["scenes"]:
            path = self.root / ".EventSceneMaster" / "Originals" / revision / (scene["fileId"] + ".json")
            self.assertEqual(json.loads(path.read_bytes()), scene["original"])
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
        self.cli("scene-deploy", "未確定", "off", token=token, error="session_expired")
        self.cli("session-end", token=token, error="session_expired")
        self.assertEqual(self.cli("inspect", token=new)["scenes"], [])

    def test_owner_death_after_commit_preserves_only_last_published_revision(self):
        owner = self.owner()
        token = self.start(owner)
        self.scene(token, "確定済み")
        self.cli("scene-deploy", "確定済み", "off", token=token)
        revision = self.cli("commit", token=token)["revision"]
        self.cli("scene-deploy", "確定済み", "on", token=token)
        self.scene(token, "一時追加")
        self.kill(owner)
        snapshot = self.assert_published(["確定済み"], revision)
        self.assertFalse(snapshot["scenes"][0]["deploy"])

    def test_publish_crashes_do_not_expose_mixed_metadata_or_originals(self):
        revision = self.prepare_revision()
        for phase in ("before_pointer", "before_commit", "after_commit"):
            with self.subTest(phase=phase):
                owner = self.owner()
                token = self.start(owner)
                self.scene(token, "共通処理")
                self.scene(token, "呼び出し元", "共通処理")
                self.cli("scene-deploy", "共通処理", "off", token=token)
                self.cli("scene-move", "共通処理", "0", token=token)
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
                    self.assertFalse(snapshot["scenes"][0]["deploy"])
                    self.assertEqual(snapshot["scenes"][1]["references"], [{
                        "command": "Call", "targetScriptId": "共通処理", "path": "/commands/0",
                    }])
                else:
                    snapshot = self.assert_published(["呼び出し元"], revision)
                    self.assertEqual(snapshot["scenes"][0]["references"], [])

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
    def _write_revision(self, revision, scenes):
        result = super()._write_revision(revision, scenes)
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

    def test_validation_and_multiple_commits_keep_project_metadata_in_sync(self):
        token = self.start()
        self.scene(token, "A", "B")
        self.cli("validate", token=token, error="unknown_script")
        self.cli("commit", token=token, error="unknown_script")
        self.assertIsNone(self.cli("status")["revision"])
        self.scene(token, "B")
        first = self.cli("commit", token=token)["revision"]
        self.cli("scene-deploy", "B", "off", token=token)
        result = self.cli("commit", token=token)
        self.assertNotEqual(result["revision"], first)
        self.assertEqual(result["warnings"][0]["code"], "excluded_reference")
        self.cli("session-end", token=token)
        snapshot = self.assert_published(["A", "B"], result["revision"])
        self.assertEqual(snapshot["resolution"], {"width": 384, "height": 216})
        self.assertEqual(snapshot["assets"]["assets"], {})
        self.assertEqual(snapshot["settings"]["viewportPivot"], {"x": 0.5, "y": 0})
        self.assertFalse(snapshot["scenes"][1]["deploy"])


if __name__ == "__main__":
    unittest.main()
