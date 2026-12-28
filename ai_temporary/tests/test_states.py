"""ステートの再生。SpriteMaster の「アニメーションステート群仕様書」の検算と、イベント命令の働きを確かめる。"""

import json
from pathlib import Path
import unittest

from event_scene_master.runtime import EventRuntime
from event_scene_master.script import Checker
from event_scene_master.state_machine import Machine, Motion, StateData, StateError, read_groups
from runtime_support import row, script, shared

CHARACTER = Path(__file__).parents[2] / "Samples/SpriteAssets/Character"


def character():
    """見本の複合スプライトの切り替え方。"""
    animations = {path.stem: json.loads(path.read_bytes()) for path in (CHARACTER / "Animations").glob("*.json")}
    return StateData(read_groups(CHARACTER), {name: item["durationFrames"] for name, item in animations.items()},
                     {name: item.get("events", []) for name, item in animations.items()})


def go(start, end, when="Immediate", **others):
    return {"from": start, "to": end, "when": when, **others}


def simple(states, transitions, parameters=()):
    """1 つのレイヤーのグループ「G」。states は {ID: (アニメーション, 繰り返すか)}。"""
    rows = [{"id": name, "animation": animation, "loop": loop, "x": 0, "y": 0} for name, (animation, loop) in states.items()]
    layer = {"layer": 0, "initial": rows[0]["id"], "states": rows, "transitions": transitions}
    return StateData([{"id": "G", "parameters": list(parameters), "layers": [layer]}], {"A": 30, "B": 60},
                     {"A": [{"frame": 0, "name": "始", "value": ""}, {"frame": 10, "name": "中", "value": "1"},
                            {"frame": 10, "name": "同時", "value": ""}]})


class Machines(unittest.TestCase):
    def test_jump_attack(self):
        for step in (0.5, 1, 7, 60):
            machine, now, settled = Machine(character(), "Event", "JumpAttack"), 0, None
            while now < 60:
                now += step
                machine.update(now)
                settled = now if machine.settled and settled is None else settled
            found = [(item.frame, item.layer, item.animation if isinstance(item, Motion) else item.name) for item in machine.log]
            with self.subTest(step=step):
                self.assertEqual(found, [(0, 0, "Jump"), (0, 1, None), (12, 0, "腕上げ"), (12, 1, "Attack"), (27, 1, "命中"),
                                         (33, 1, "振り切り"), (33, 0, "Idle"), (33, 1, None)])
                if step <= 1:
                    self.assertEqual(settled, 53)

    def test_triggers_expire_and_are_used_once(self):
        """移れないステートでオンにしたトリガーは、期限まで残る。"""
        data = simple({"X": ("A", False), "Y": ("B", False)}, [go("X", "Y", "End", conditions=[{"parameter": "T"}])],
                      [{"id": "T", "type": "Trigger", "holdFrames": 10}])
        for wait, expected in ((9, "Y"), (10, "X")):
            machine = Machine(data, "G")
            machine.update(30 - wait)
            machine.set("T")
            machine.update(40)
            self.assertEqual((machine.layers[0].state["id"], machine.values["T"]), (expected, False))

    def test_not_settled_before_a_coming_transition(self):
        data = simple({"X": ("A", True), "Y": ("B", True)}, [go("X", "Y", "Marker", marker="中")])
        machine = Machine(data, "G")
        self.assertFalse(machine.settled)
        machine.update(10)
        self.assertEqual((machine.layers[0].state["id"], machine.settled), ("Y", True))
        data.groups[0]["layers"][0]["transitions"][0]["marker"] = "ない"
        self.assertTrue(Machine(data, "G").settled)

    def test_errors(self):
        endless = simple({"X": (None, False), "Y": (None, False)}, [go("X", "Y"), go("Y", "X")])
        for code, action in (("unknown_state_group", lambda: Machine(character(), "None")),
                             ("unknown_state", lambda: Machine(character(), "Game", "None")),
                             ("unknown_state_parameter", lambda: Machine(character(), "Game").set("None")),
                             ("invalid_state_value", lambda: Machine(character(), "Game").set("Walking", 1)),
                             ("endless_transition", lambda: Machine(endless, "G").update(1))):
            with self.subTest(code), self.assertRaises(StateError) as caught:
                action()
            self.assertEqual(caught.exception.code, code)


class Commands(unittest.TestCase):
    def run_rows(self, *rows, step=1, frames=240, data=None):
        """{行の番号: 達したフレーム}、動きの通知、結果。最初の行でインスタンス a を加える。"""
        found, events = {}, []
        states = data or character()
        engine = EventRuntime([script("A", row("AddSprite", asset="actor", instance="a"), *rows)], shared(), emit=events.append,
                              duration=lambda asset, name: states.lengths[name] / 60, states=lambda asset: states)
        now, step_row = 0, engine._step

        def note():
            found.setdefault(engine.index - 1, now)
            step_row()
        engine._step = note
        engine.start("A", 384, 216)
        engine.advance(0)
        while engine.result is None and now < frames:
            now += step
            engine.advance(now / 60)
        motions = [(round(event["at"] * 60), event["layer"], event["animation"]) for event in events if event["type"] == "motion"]
        return found, motions, engine.result

    def test_script_follows_the_motion(self):
        """待機時間を書かずに、攻撃が当たる時刻と、待機に戻る時刻が決まる。"""
        rows = [row("PlayState", instance="a", group="Event", state="JumpAttack"), row("WaitEvent", instance="a", event="命中"),
                row("PlaySe", asset="音"), row("WaitAll"), row("StopBgm")]
        found, motions, result = self.run_rows(*rows)
        self.assertEqual((found[2], found[4], result.status), (27, 53, "completed"))
        self.assertEqual(motions, [(0, 0, "Jump"), (0, 1, None), (12, 1, "Attack"), (33, 0, "Idle"), (33, 1, None)])
        # 更新の間隔が粗くても、動きの時刻は変わらない
        self.assertEqual(self.run_rows(*rows, step=20)[1], motions)

    def test_wait_event_misses_nothing(self):
        """1 回の更新で続けて通過しても漏らさず、同じ通知を 2 度は使わない。"""
        rows = [row("PlayState", instance="a", group="Event", state="JumpAttack"),
                *(row("WaitEvent", instance="a", event=name) for name in ("腕上げ", "命中", "振り切り")), row("StopBgm")]
        for step, expected in ((1, 33), (40, 40)):
            self.assertEqual(self.run_rows(*rows, step=step)[0][4], expected)
        loop = simple({"X": ("A", True)}, [])
        rows = [row("PlayState", instance="a", group="G"), *(row("WaitEvent", instance="a", event=name) for name in ("中", "同時", "中")),
                row("StopBgm")]
        found, _, result = self.run_rows(*rows, data=loop)
        self.assertEqual((found[2], found[3], found[4], result.status), (10, 10, 40, "completed"))

    def test_wait_event_that_never_comes(self):
        play = row("PlayState", instance="a", group="Event", state="JumpAttack")
        for rows, code in (([play, row("WaitAll"), row("WaitEvent", instance="a", event="命中")], "event_not_coming"),
                           ([row("WaitEvent", instance="a", event="命中")], "not_playing_states"),
                           ([row("SetParameter", instance="a", parameter="Walking")], "not_playing_states"),
                           ([play, row("StopAnimation", instance="a"), row("SetParameter", instance="a", parameter="Swung")], "not_playing_states"),
                           ([play, row("SetParameter", instance="a", parameter="Walking")], "unknown_state_parameter"),
                           ([row("PlayState", instance="a", group="Game", state="JumpAttack")], "unknown_state")):
            with self.subTest(code, rows=len(rows)):
                result = self.run_rows(*rows)[2]
                self.assertEqual((result.status, result.error.code), ("error", code))

    def test_parameters_are_used_together(self):
        rows = [row("PlayState", instance="a", group="Game", state="Walk"), row("Wait", duration=1),
                row("SetParameter", instance="a", parameter="Walking", value=False), row("SetParameter", instance="a", parameter="Attack"),
                row("WaitAll"), row("StopBgm")]
        found, motions, result = self.run_rows(row("PlayAnimation", instance="a", animation="Jump", layer=2), *rows)
        self.assertEqual(result.status, "completed")
        # 個別に再生していたレイヤー 2 は、元の姿に戻す。「歩き中」は始めからオフのため、待機に戻っている
        self.assertEqual(motions[:3], [(0, 0, "Walk"), (0, 2, None), (0, 0, "Idle")])
        self.assertEqual(motions[3:], [(60, 0, "Attack"), (60 + character().lengths["Attack"], 0, "Idle")])
        self.assertEqual(found[6], 60 + character().lengths["Attack"] + 10)

    def test_values_set_with_the_start(self):
        """再生に続けて設定した値も、最初の遷移から使う。"""
        rows = [row("PlayState", instance="a", group="Game", state="Walk"), row("SetParameter", instance="a", parameter="Walking"),
                row("Wait", duration=1)]
        self.assertEqual(self.run_rows(*rows)[1], [(0, 0, "Walk")])
        # 続けて個別の再生に変えても、始めた動きは伝える
        rows[1] = row("PlayAnimation", instance="a", animation="Attack", layer=1)
        self.assertEqual(self.run_rows(*rows)[1], [(0, 0, "Walk"), (0, 0, "Idle")])

    def test_same_group_continues(self):
        """再生中のグループでステートを指定すると、パラメータの値を残して、そのステートへ移る。"""
        rows = [row("PlayState", instance="a", group="Game"), row("SetParameter", instance="a", parameter="Walking"), row("Wait", duration=1),
                row("PlayState", instance="a", group="Game", state="Attack", blend=4), row("WaitAll")]
        self.assertEqual([item[2] for item in self.run_rows(*rows)[1]], ["Idle", "Walk", "Attack", "Idle", "Walk"])

    def test_waiting_is_optional(self):
        rows = [row("PlayState", instance="a", group="Event", state="JumpAttack", awaited=False), row("WaitAll"), row("StopBgm")]
        self.assertEqual(self.run_rows(*rows)[0][2], 0)

    def test_checker(self):
        about = lambda asset: {"groups": character().groups, "events": ["命中"]}
        rows = (row("AddSprite", asset="actor", instance="a"), row("PlayState", instance="a", group="Event", state="JumpAttack"),
                row("PlayState", instance="a", group="Game", state="JumpAttack"), row("PlayState", instance="a", group="Game", state=""),
                row("PlayState", instance="a", group="X"), row("SetParameter", instance="a", parameter="Walking", value=1),
                row("SetParameter", instance="a", parameter="Speed"), row("WaitEvent", instance="a", event="命中"),
                row("WaitEvent", instance="a", event="着地"), row("WaitEvent", instance="b", event="命中"), row("PlayState", instance=[], group=[]))
        target = script("A", *rows)
        found = [(item.code, item.row) for item in Checker([target], shared(), states=about).script(target)]
        self.assertEqual([item for item in found if item[1] < 10], [
            ("unknown_state", 2), ("unknown_state_group", 4), ("invalid_value", 5), ("unknown_state_parameter", 6),
            ("unknown_animation_event", 8), ("unknown_instance", 9)])
        # 素材を読めない間は、素材で決まる値を調べない
        self.assertEqual([item.row for item in Checker([target], shared()).script(target)], [9, 10, 10])


if __name__ == "__main__":
    unittest.main()
