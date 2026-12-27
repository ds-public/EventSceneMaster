"""AI の応答の終了時に、フックから作業セッションを終える処理を確かめる。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from event_scene_master import system_folder, working
from event_scene_master.original import SceneOriginal
from event_scene_master.storage import ProjectStore


def hooks(name):
    """設定にある {イベント: (コマンド, 制限時間)} を返す。"""
    found = {}
    for event, groups in json.loads((ROOT / name).read_text(encoding="utf-8"))["hooks"].items():
        (hook,) = [hook for group in groups for hook in group["hooks"]]
        found[event] = hook["command"], hook["timeout"]
    return found


CLAUDE = hooks(".claude/settings.json")


def bash():
    for folder in Path(shutil.which("git")).resolve().parents:
        if (folder / "bin" / "bash.exe").is_file():
            return str(folder / "bin" / "bash.exe")
    raise unittest.SkipTest("Git Bash がない")


@unittest.skipUnless(sys.platform == "win32", "バッチファイルを使う")
class EndWork(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.area = Path(area.name)
        self.system = self.area / "system"
        place = patch.dict(os.environ, {system_folder.VARIABLE: str(self.system),
                                        "CLAUDE_PROJECT_DIR": str(ROOT)})
        place.start()
        self.addCleanup(place.stop)
        self.store = ProjectStore(self.area / "ゲーム #1")
        self.store.initialize(384, 216)

    def start(self):
        # 所有者は動き続けているため、セッションは自動では失効しない
        return self.store.start(os.getpid())["session"]

    def log(self):
        return (self.system / "end_work.log").read_text(encoding="utf-8").splitlines()

    def run_hook(self, command, timeout, folder):
        result = subprocess.run(command, cwd=folder, input=b"{}", capture_output=True, timeout=timeout)
        # AI のアプリが、結果として読むことがある
        self.assertEqual(result.stdout, b"")
        return result

    def test_claude(self):
        for event, (command, timeout) in CLAUDE.items():
            with self.subTest(event=event):
                self.start()
                result = self.run_hook([bash(), "-c", command], timeout, self.area)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.store.status()["active"])
                self.assertIn(f" claude {event} ", self.log()[-1])

    def test_unsaved_edits_are_kept(self):
        """確定していない編集があれば、失わないようセッションを残して知らせる。確定すると終えられる。"""
        token = self.start()
        original = {"formatVersion": 1, "scriptId": "導入", "commands": [{"command": "ShowMessage", "text": "始まり"}]}
        self.store.put_scene(token, SceneOriginal.from_json(json.dumps(original).encode("utf-8")))
        command = [str(ROOT / "tools" / "end_work.bat"), "claude", "Stop"]
        # 2 は、AI の応答を続けさせる意味になるため返さない
        self.assertEqual(self.run_hook(command, 20, ROOT).returncode, 1)
        self.assertIn("確定していない編集", self.log()[-1])
        self.assertEqual(len(self.store.inspect(token)["scenes"]), 1)
        self.store.commit(token)
        self.assertEqual(self.run_hook(command, 20, ROOT).returncode, 0)
        self.assertFalse(self.store.status()["active"])
        self.assertEqual(len(self.store.inspect()["scenes"]), 1)

    def test_ended_session_is_forgotten(self):
        token = self.start()
        self.assertEqual(working.roots(), [self.store.root.resolve()])
        self.store.end(token)
        self.assertEqual(working.roots(), [])

    def test_events(self):
        """応答の終了、API のエラーによる中断、セッションの終了を扱う。"""
        self.assertEqual(set(CLAUDE), {"Stop", "StopFailure", "SessionEnd"})


if __name__ == "__main__":
    unittest.main()
