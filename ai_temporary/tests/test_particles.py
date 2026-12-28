"""イベントシーンでのパーティクルの命令、検証、描画。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from event_scene_master.commands import TIMINGS
from event_scene_master.editor import EditorWindow
from event_scene_master.particles import Emissions, ParticleEffect
from event_scene_master.preview import PreviewWindow
from event_scene_master.runtime import EventRuntime
from event_scene_master.script import Checker
from runtime_support import project, row, script, shared
from test_asset_player import FIXED, behavior, emitter, particle
from test_preview import _Audio

ADD = row("AddParticle", asset="粒", instance="p", x=0, y=100)


def data():
    found = shared()
    found["assets"]["粒"] = {"kind": "particle", "path": "Spark/Spark.json"}
    return found


def still(name="E", life=1, **changes):
    """動かずに、life 秒だけ残る粒子。"""
    item = emitter(name, animation=None, colorOverLife=[], **changes)
    item["initial"] = {**item["initial"], "speed": FIXED, "lifetime": {"min": life, "max": life}}
    item["forces"] = {**item["forces"], "gravity": {"x": 0, "y": 0}}
    return item


def steady(rate=10, **changes):
    return still(emission={"startTime": 0, "endTime": None, "rate": rate, "bursts": []}, **changes)


class Rules(unittest.TestCase):
    def check(self, *rows):
        found = Checker([script("A", *rows)], data(), behaviors=lambda asset: {"Burst": {}} if asset == "粒" else {})
        return [(item.code, item.row) for item in found.problems()]

    def test_instances_are_limited_by_kind(self):
        actor = row("AddSprite", asset="actor", instance="a")
        self.assertEqual(self.check(ADD, actor, row("PlayParticle", instance="p", behavior="Burst"), row("StopParticle", instance="p"),
                                    *(row(command, instance=name, **values) for name in "ap"
                                      for command, values in (("Tween", {"position": {"to": [0, 0]}}), ("RemoveSprite", {})))), [])
        self.assertEqual(self.check(ADD, actor, row("PlayAnimation", instance="p", animation="x"), row("StopParticle", instance="a"),
                                    row("PlayParticle", instance="p", behavior="ない"), row("AddParticle", asset="actor", instance="b")),
                         [("instance_kind_mismatch", 2), ("instance_kind_mismatch", 3), ("unknown_behavior", 4), ("asset_kind_mismatch", 5)])

    def runner(self, *rows, loops=False):
        events = []
        engine = EventRuntime([script("A", ADD, *rows, row("ShowMessage", text="終"))], data(), emit=events.append, loops=lambda *_: loops)
        engine.start("A", 384, 216)
        engine.advance(0)
        return engine, [event for event in events if event["type"] == "started"], events

    def test_wait_all_waits_for_the_last_particle(self):
        for awaited in (True, False):
            engine, started, _ = self.runner(row("PlayParticle", instance="p", behavior="B", awaited=awaited), row("WaitAll"))
            self.assertEqual(engine.prompt is None, awaited)
            engine.media_finished(started[0]["id"])
            engine.advance(1)
            self.assertIsNotNone(engine.prompt)

    def test_loops_are_awaited_only_after_stopping(self):
        play = row("PlayParticle", instance="p", behavior="B")
        self.assertIsNotNone(self.runner(play, row("WaitAll"), loops=True)[0].prompt)
        engine, started, events = self.runner(play, row("StopParticle", instance="p", awaited=True), row("WaitAll"), loops=True)
        self.assertIsNone(engine.prompt)
        self.assertIn("particle_stopped", [event["type"] for event in events])
        engine.media_finished(started[0]["id"])
        engine.advance(1)
        self.assertIsNotNone(engine.prompt)

    def test_kind_is_checked_again_while_running(self):
        """同じ名前を、別のスクリプトで別の種別に使っていても、今の素材で確かめる。"""
        other = script("B", row("AddSprite", asset="actor", instance="p"))
        engine = EventRuntime([script("A", ADD, row("StopAnimation", instance="p")), other], data())
        engine.start("A", 384, 216)
        engine.advance(0)
        self.assertEqual((engine.result.error.code, engine.result.error.row), ("instance_kind_mismatch", 1))


class Playing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)

    def effect(self, *behaviors):
        return ParticleEffect(particle(self.root / behaviors[0]["simulationSpace"] / "Spark", *behaviors))

    @staticmethod
    def places(motion, now):
        """描く粒子の、画面の上の位置。"""
        found = [item.transform * outer if outer is not None else item.transform
                 for outer, sprites in motion.groups(now) for item in sprites]
        return sorted((round(item.dx(), 3), round(item.dy(), 3)) for item in found)

    def test_world_particles_stay_where_they_were_born(self):
        for space, expected in (("Local", [(50, 0)] * 6), ("World", [(x, 0) for x in range(0, 60, 10)])):
            motion = Emissions(self.effect({**behavior("B", loop=True, emitters=[steady()]), "simulationSpace": space}))
            for step in range(6):
                now = step / 10
                motion.follow(now, {"position": [step * 10, 0]})
                if not step:
                    motion.play(1, "B", now)
            with self.subTest(space):
                self.assertEqual(self.places(motion, .5), expected)

    def test_world_places_are_filled_between_updates(self):
        """更新の間に生まれた粒子も、その時刻の位置に置く。拡大率と左右反転も、生まれた時のものを使う。"""
        motion = Emissions(self.effect({**behavior("B", loop=True, emitters=[steady(offset={"x": 5, "y": 0})]), "simulationSpace": "World"}))
        motion.follow(0, {"position": [0, 0], "scale": 2, "flip": True})
        motion.play(1, "B", 0)
        motion.follow(.45, {"position": [45, 0], "scale": 2, "flip": True})
        self.assertEqual(self.places(motion, .45), [(x - 10, 0) for x in range(0, 50, 10)])

    def test_stopping_leaves_the_remaining_particles(self):
        motion = Emissions(self.effect(behavior("B", loop=True, warmup=2, emitters=[steady()])))
        motion.follow(5, {})
        motion.play(1, "B", 5)
        self.assertEqual(len(self.places(motion, 5)), 10, "始めた時点で、すでに出ている")
        motion.stop(6.05)
        self.assertEqual((len(self.places(motion, 6.55)), motion.finished(6.99)), (5, []))
        self.assertEqual((motion.finished(7.06), motion.finished(8)), ([1], []))

    def test_next_behavior_keeps_the_former_particles(self):
        motion = Emissions(self.effect(behavior("A", loop=True, emitters=[steady()]), behavior("B", emitters=[still(life=.2)])))
        motion.follow(0, {})
        motion.play(1, "A", 0)
        motion.play(2, "B", .45)
        self.assertEqual(len(self.places(motion, .5)), 5 + 3)
        self.assertEqual(motion.finished(.7), [2])
        self.assertEqual(motion.finished(1.5), [1])

    def test_too_many_particles_stop_the_event(self):
        window = self.window(behavior("B", loop=True, emitters=[steady(rate=20000)]), ADD, row("PlayParticle", instance="p", behavior="B"))
        self.assertEqual(window.play(automatic=False).error.code, "too_many_particles")

    def window(self, found, *rows):
        store = project(self.root, script("A", *rows))
        particle(self.root / "Sprites/Spark", found)
        token = store.start(os.getpid())["session"]
        store.set_asset(token, "粒", **data()["assets"]["粒"])
        store.commit(token)
        store.end(token)
        window = PreviewWindow(store, audio_factory=_Audio)
        self.addCleanup(window.close)
        return window

    def test_event_draws_moves_and_waits(self):
        window = self.window(behavior("B", emitters=[still(life=.5)]), ADD, row("PlayParticle", instance="p", behavior="B"),
                             row("Tween", instance="p", position={"to": [50, 100]}, duration=.2), row("WaitAll"), row("ShowMessage", text="文"))

        def color(x):
            return window.canvas.render_frame().pixelColor(192 + x, 216 - 100).name()
        window.play(automatic=False)
        self.assertEqual((color(0), window.debug.instances.topLevelItem(0).text(2)), ("#f02020", "パーティクル"))
        window.frame(.3)
        self.assertNotEqual(color(0), "#f02020")
        self.assertEqual((color(50), window.engine.prompt), ("#f02020", None))
        window.pause()
        window._pick("p")
        self.assertIsNotNone(window.canvas.outline)
        window.pause(False)
        window.frame(.5)
        self.assertNotEqual(color(50), "#f02020")
        self.assertIsNotNone(window.engine.prompt)

    def test_outline_of_a_full_screen_sprite_is_inside(self):
        window = self.window(behavior("B"), row("AddSprite", asset="actor", instance="a", y=108, scale=40), row("ShowMessage", text="文"))
        window.play(automatic=False)
        window._pick("a")
        self.assertEqual(window.canvas.render_frame().pixelColor(0, 100).name(), "#ffd400")

    def test_editor_offers_what_fits(self):
        store = self.window(behavior("B", name="飛び散る"), ADD, row("AddSprite", asset="actor", instance="a"),
                            row("PlayParticle", instance="p", behavior="B"), row("PlayAnimation", instance="a", animation="Blink"), row("RemoveSprite", instance="a")).store
        window = EditorWindow(store)
        self.addCleanup(window.close)
        for index, expected in ((2, {"p"}), (3, {"a"}), (4, {"p", "a"})):
            window.refresh([index])
            box = window._form.controls["instance"]
            self.assertEqual({box.itemData(place) for place in range(box.count())}, expected)
        window.refresh([2])
        self.assertEqual(window._form.controls["behavior"].currentText(), "飛び散る")
        self.assertFalse(window._problems)

    def test_editor_disables_waiting_for_repeating_behaviors(self):
        """繰り返す挙動を選ぶと、「待機」で待つ欄を使えなくし、動き方の表示も変える。"""
        store = self.window(behavior("B"), ADD, row("PlayParticle", instance="p", behavior="B"), row("StopParticle", instance="p", awaited=True)).store
        path = self.root / "Sprites/Spark/Spark.json"
        source = json.loads(path.read_text(encoding="utf-8"))
        source["behaviors"].append({**source["behaviors"][0], "id": "Loop", "loop": True})
        path.write_text(json.dumps(source), encoding="utf-8")
        window = EditorWindow(store)
        self.addCleanup(window.close)
        self.addCleanup(window.document.mark_saved)
        model = window.table.script
        for name, usable, kind in (("B", True, "parallel"), ("Loop", False, "background"), ("B", True, "parallel")):
            window.refresh([1])
            window._field_changed({"behavior": name}, True)
            box = window._form.controls["awaited"]
            self.assertEqual((box.isEnabled(), box.isChecked(), model.timing(1)), (usable, True, kind))
            self.assertEqual(window._form.timing_text.text(), TIMINGS[kind][0])
        window._field_changed({"behavior": "Loop"}, True)
        window.refresh([2])
        self.assertTrue(window._form.controls["awaited"].isEnabled(), "停止では、残りの粒子を待てる")


if __name__ == "__main__":
    unittest.main()
