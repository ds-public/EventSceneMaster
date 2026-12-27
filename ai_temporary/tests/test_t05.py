"""T05 仮想時刻、並行処理、待機、実行上限と終了処理。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from event_scene_master.original import CommandRow, SceneOriginal
from event_scene_master.runtime import EventRuntime
from event_scene_master.storage import ProjectStore
from runtime_support import command, literal, runner, script, target


def show(name, **pose):
    return command("ShowSprite", assetId="actor", instanceName=name, **pose)


def tween(name, duration, **options):
    return command("Tween", instanceName=name, duration=duration,
                   **{"from": {"alpha": 0}, "to": {"alpha": 1}}, **options)


class T05(unittest.TestCase):
    def test_tweens_parallel_wait_scope_and_non_blocking_media(self):
        engine, events = runner(script("main", show("left"), show("right"), show("extra"),
            tween("left", 1), tween("right", 2), tween("extra", 100, waitable=False),
            command("PlayAudio", kind="bgm", assetId="music", loop=True),
            command("PlayAudio", kind="se", assetId="music"),
            command("PlayAudio", kind="jingle", assetId="music"),
            command("PlaySpriteAnimation", instanceName="left", animationId="blink", mode="loop"),
            command("PlaySpriteAnimation", instanceName="left", animationId="speech", mode="random"),
            command("Call", targetScriptId="dialog")),
            script("dialog", command("ShowMessage", text="両方完了")), media_duration=lambda *_: 99)
        engine.advance(0)
        engine.advance(0.5)
        self.assertEqual((engine.timeline.sprites["left"]["alpha"], engine.timeline.sprites["right"]["alpha"]), (0.5, 0.25))
        engine.advance(1)
        self.assertIsNone(engine.message)
        engine.advance(2)
        self.assertEqual(engine.message, "両方完了")
        self.assertEqual(engine.timeline.sprites["extra"]["alpha"], 0.02)
        self.assertEqual([(event["time"], event["text"]) for event in events if event["type"] == "message_shown"], [(2, "両方完了")])
        self.assertTrue(engine.acknowledge())
        self.assertEqual(engine.advance(2).status, "completed")
        self.assertFalse(engine.timeline.operations)

    def test_wait_skip_serializes_messages_and_waits_for_last_input(self):
        engine, events = runner(script("main", command("Fade", mode="out", duration=100, color="#000000"),
            command("ShowMessage", text="first", waitForRunning=False),
            command("ShowMessage", text="second", waitForRunning=False)))
        engine.advance(0)
        engine.advance(3)
        self.assertEqual(engine.message, "first")
        self.assertIsNone(engine.result)
        self.assertTrue(engine.acknowledge())
        engine.advance(3)
        self.assertEqual(engine.message, "second")
        self.assertIsNone(engine.result)
        self.assertEqual([event["text"] for event in events if event["type"] == "message_shown"], ["first", "second"])
        engine.acknowledge()
        self.assertEqual(engine.advance(3).status, "completed")
        self.assertIsNone(engine.timeline.fade)

    def test_wait_timer_and_one_shot_stops_across_return(self):
        engine, events = runner(script("main", show("obj"), command("Call", targetScriptId="sub"),
            command("Stop", kind="operation", targetId="cut"), command("WaitAll"), command("ShowMessage", text="ready")),
            script("sub", command("PlaySpriteAnimation", instanceName="obj", animationId="single", mode="oneShot"),
                   command("Wait", duration=50, operationId="cut"), command("Wait", duration=1)))
        engine.advance(0)
        self.assertFalse(engine.stack)
        operation = next(item for item in engine.timeline.operations.values() if item.kind == "animation")
        engine.advance(1)
        self.assertIsNone(engine.message)
        engine.media_finished(operation.id)
        engine.advance(1.25)
        self.assertEqual(engine.message, "ready")
        self.assertTrue(any(event.get("operationId") == "cut" and event.get("reason") == "stopped" for event in events))

    def test_pivot_scope_and_runaway_limits(self):
        engine, events = runner(
            script("main", show("base", position_x="0", position_y="50px"),
                   command("Call", targetScriptId="sub"), show("after", relative_position_x="-10px"),
                   command("KeepDisplays")),
            script("sub", command("If", condition={"instanceExists": literal("base")},
                                  then=[show("child", position_x="0", position_y="0")]),
                   viewportPivot={"x": 0.25, "y": 0.5}),
        )
        result = engine.advance(0)
        poses = result.displays["sprites"]
        self.assertEqual((poses["base"]["x"], poses["base"]["y"]), (192, 50))
        self.assertEqual((poses["child"]["x"], poses["child"]["y"]), (96, 108))
        self.assertEqual(poses["after"]["x"], 182)
        self.assertFalse(engine.timeline.sprites)
        self.assertEqual(events[-1]["type"], "displays_transferred")

        engine, _ = runner(script("A", command("Loop", commands=[command("WaitAll")])),
                           limits={"maxCommandsPerFrame": 2, "maxCommandsWithoutWait": 5})
        self.assertIsNone(engine.advance(0))
        self.assertIsNone(engine.advance(1))
        self.assertEqual(engine.advance(2).error.code, "execution_limit")
        engine, _ = runner(script("A", command("Loop", commands=[])),
                           limits={"maxCommandsPerFrame": 2, "maxCommandsWithoutWait": 3})
        self.assertIsNone(engine.advance(0))
        self.assertEqual(engine.advance(1).error.code, "execution_limit")

        engine, _ = runner(script("A", command("Call", targetScriptId="A")), limits={"maxCallDepth": 2})
        self.assertEqual(engine.advance(0).error.code, "call_depth")

    def test_default_execution_limits_and_actual_wait_reset(self):
        program = script("main", *[command("WaitAll") for _ in range(257)],
                         command("ShowMessage", text="frame two"))
        engine, _ = runner(program)
        self.assertIsNone(engine.advance(0))
        self.assertIsNone(engine.message)
        engine.advance(1)
        self.assertEqual(engine.message, "frame two")
        engine, _ = runner(script("main", command("Loop", commands=[])))
        for tick in range(400):
            if engine.advance(tick) is not None:
                break
        self.assertEqual(tick, 390)
        self.assertEqual(engine.result.error.code, "execution_limit")
        engine, _ = runner(script("main", command("Call", targetScriptId="main")))
        self.assertEqual(len(engine.advance(0).error.call_path), 65)

        engine, _ = runner(script("main", command("Wait", duration=1), command("WaitAll"),
                                  command("Wait", duration=1), command("WaitAll"), command("WaitAll")),
                           limits={"maxCommandsWithoutWait": 2})
        self.assertIsNone(engine.advance(0))
        self.assertIsNone(engine.advance(1))
        self.assertEqual(engine.advance(2).status, "completed")

    def test_game_input_choices_and_cancel_cleanup(self):
        engine, events = runner(script("main", command("ShowBackground", assetId="actor"), show("obj"),
            command("PlayAudio", kind="bgm", assetId="music", loop=True),
            command("Fade", mode="out", duration=100, color="#000000"),
            command("ShowMessage", text="%Player% %%", waitForRunning=False),
            command("ShowChoices", choices=[{"id": "yes", "text": "はい"}], target=target("scene", "answer")),
            command("SetGameOutput", name="answer", value={"kind": "variable", **target("scene", "answer")}),
            command("KeepDisplays"),
            gameInputs={"Player": {"type": "string"}}, gameOutputs={"answer": {"type": "string"}},
            sceneVariables={"answer": {"type": "string", "initialValue": ""}}), inputs={"Player": "%literal%"})
        engine.advance(0)
        self.assertEqual(engine.message, "%literal% %")
        self.assertTrue(engine.acknowledge())
        engine.advance(1)
        self.assertFalse(engine.choose("bad"))
        self.assertTrue(engine.choose("yes"))
        finished = engine.advance(2)
        self.assertEqual(finished.outputs, {"answer": "yes"})
        self.assertEqual(finished.displays["background"], "actor")
        self.assertFalse(engine.timeline.operations)

        engine, _ = runner(script("main", show("actor"), command("KeepDisplays"),
            command("ShowMessage", text="wait")))
        engine.advance(0)
        self.assertEqual(engine.cancel().status, "cancelled")
        self.assertIsNone(engine.result.displays)
        self.assertIsNone(engine.message)
        self.assertFalse(engine.timeline.sprites)

        engine, events = runner(script("main", gameInputs={"Player": {"type": "string"}}))
        self.assertEqual(engine.result.error.code, "missing_argument")
        self.assertFalse(events)

    def test_conflicting_tweens_stop_owned_operations(self):
        engine, events = runner(script("main", show("obj"),
            command("PlayAudio", kind="bgm", assetId="music", loop=True), tween("obj", 2), tween("obj", 2)))
        result = engine.advance(0)
        self.assertEqual(result.error.code, "tween_conflict")
        self.assertFalse(engine.timeline.operations)
        self.assertFalse(engine.timeline.sprites)
        self.assertTrue(any(event["type"] == "operation_ended" and event["kind"] == "audio" for event in events))

    def test_project_snapshot_connects_saved_original_and_local_assets(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = ProjectStore(root / "game")
            store.initialize(384, 216)
            token = store.start(os.getpid())["session"]
            source = root / "Actor.json"
            source.write_text('{"type":"CompositeSprite","formatVersion":2,"elements":[]}', encoding="utf-8")
            store.import_asset(token, "actor", "SpriteMaster", source)
            store.put_scene(token, SceneOriginal("main", [CommandRow.from_data(show("obj")), CommandRow("KeepDisplays")]))
            store.commit(token)
            store.end(token)
            source.unlink()
            events = []
            engine = EventRuntime.from_project(store, emit=events.append)
            engine.start("main", 384, 216)
            self.assertEqual(engine.advance(0).status, "completed")
            asset = next(event["asset"] for event in events if event["type"] == "sprite_shown")
            self.assertTrue(Path(asset["path"]).is_relative_to(store.assets_root))
            self.assertTrue(Path(asset["path"]).is_file())
