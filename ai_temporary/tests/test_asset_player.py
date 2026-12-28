"""素材のプレビュー。乱数と運動の値は、SpriteMaster の「パーティクル仕様書」第 3 章の検算と比べる。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from event_scene_master import tips
from event_scene_master.asset_player import BASE, PAUSE, RESUME, AssetPlayer
from event_scene_master.assets import AssetLibrary, identity, titles
from event_scene_master.editor import EditorWindow
from event_scene_master.particles import ParticleEffect, draw, stream, travel
from event_scene_master.system_folder import VARIABLE
from event_scene_master.theme import application, colors
from runtime_support import project, row, script, sprite

FIXED = {"min": 0, "max": 0}


def emitter(name, **changes):
    data = {
        "id": name, "elementId": "main", "blendMode": "Alpha",
        "emission": {"startTime": 0, "endTime": 0, "rate": 0, "bursts": [{"time": 0, "count": 3}]},
        "offset": {"x": 0, "y": 0}, "shape": {"type": "Point"},
        "initial": {"lifetime": {"min": 0.5, "max": 1}, "directionMode": "Outward", "direction": 0, "spread": 0,
                    "speed": {"min": 20, "max": 40}, "rotation": FIXED, "angularVelocity": FIXED,
                    "scale": {"min": 1, "max": 1}, "color": {"min": "#FFFFFFFF", "max": "#FFFFFFFF"}},
        "forces": {"gravity": {"x": 0, "y": -50}, "drag": {"min": 1, "max": 1}, "radialAcceleration": FIXED,
                   "tangentialAcceleration": FIXED},
        "orientation": "Free", "scaleOverLife": [], "colorOverLife": [{"time": 1, "value": "#00FFFFFF"}],
        "animation": {"name": "Blink", "mode": "FitLifetime", "speed": 1, "randomStart": False}}
    return data | changes


def behavior(key, mode="Fixed", loop=False, warmup=0, emitters=None, **about):
    return {"id": key, **about, "duration": 0.5, "loop": loop, "warmupTime": warmup, "simulationSpace": "Local",
            "random": {"mode": mode, "seed": 7}, "emitters": [emitter("E")] if emitters is None else emitters}


def particle(folder, *behaviors):
    path = sprite(folder)
    data = json.loads(path.read_text(encoding="utf-8"))
    element = {**data["elements"][0], "pivot": {"x": 0.5, "y": 0.5}}
    path.write_text(json.dumps({"type": "Particle", "formatVersion": 2, "elements": [element], "behaviors": behaviors}),
                    encoding="utf-8")
    return path


def describe(path, **about):
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **about}), encoding="utf-8")


class ParticleRulesTest(unittest.TestCase):
    def test_random_numbers(self):
        for seed, cycle, index, channel, expected in ((12345, 0, 0, 0, 0x9575ACE3), (12345, 0, 0, 1, 0x09369342),
                                                      (12345, 0, 1, 0, 0x557E8462), (12345, 1, 0, 0, 0xC0799AF2),
                                                      (0, 0, 0, 0, 0xDCF52322)):
            self.assertEqual(draw(stream(seed, "Spark"), cycle, index, channel), expected)

    def test_motion(self):
        for place, speed, gravity, drag, tangential, ticks, expected in (
                ((0, 0), (0, 100), (0, -100), 0, 0, 60, (0, 50)), ((0, 0), (0, 100), (0, -100), 0, 0, 30.5, (0, 37.909722)),
                ((0, 0), (100, 0), (0, 0), 2, 0, 60, (43.237239, 0)),
                ((0, 0), (60, 80), (0, -120), 1, 0, 30, (23.608707, 18.801915)),
                ((10, 0), (0, 0), (0, 0), 0, 20, 60, (8.491556, 9.722979))):
            found, _, state = travel(place, speed, gravity, drag, 0, tangential, ticks / 2)
            # 途中から続けても、初めから計算しても同じになる
            for again in (state, None):
                found, _, _ = travel(place, speed, gravity, drag, 0, tangential, ticks, again)
                for value, answer in zip(found, expected):
                    self.assertAlmostEqual(value, answer, 5)

    def test_same_seed_gives_same_picture_at_any_order(self):
        with TemporaryDirectory() as area:
            effect = ParticleEffect(particle(Path(area) / "Spark", behavior("Burst")))
            first, second = effect.play("Burst"), effect.play("Burst")
            self.assertEqual([len(first.sprites(time)) for time in (0, 0.4, 1)], [3, 3, 0])
            for time in (0.45, 0.2, 0.1):
                self.assertEqual(first.sprites(time), second.sprites(time))
            self.assertNotEqual(effect.play("Burst", seed=8).sprites(0.2), first.sprites(0.2))
            self.assertTrue(0.5 < first.finish() <= 1)
            looped = effect.play("Burst", loop=True)
            self.assertGreater(len(looped.sprites(0.6)), 3)
            self.assertEqual(looped.span, 0.5)

    def test_too_many_particles(self):
        with TemporaryDirectory() as area:
            many = emitter("E", emission={"startTime": 0, "endTime": 0, "rate": 0, "bursts": [{"time": 0, "count": 10 ** 9}]})
            effect = ParticleEffect(particle(Path(area) / "Spark", behavior("Burst", emitters=[many])))
            with self.assertRaisesRegex(ValueError, "粒子が多すぎます"):
                effect.play("Burst").sprites(0)


class AssetPlayerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.player = AssetPlayer()
        self.player.resize(280, 260)
        self.player.show()
        self.addCleanup(self.player.close)

    def items(self):
        names = self.player.names
        return [names.itemText(index) for index in range(names.count())]

    def controls(self):
        player = self.player
        return {item.isEnabled() for item in (player.play_button, player.stop_button, player.loop_box, player.slider)}

    def pixel(self, x=None):
        """絵の中央の色。x を渡すと、左上に近い下地の色。"""
        view = self.player.view
        image = view.grab().toImage()
        return image.pixelColor(*((x, 4) if x else (view.width() // 2, view.height() // 2))).name()

    def test_sprite_without_animation_stays_in_base_pose(self):
        path = sprite(self.root / "Still")
        (self.root / "Still/Animations/Blink.json").unlink()
        self.player.open("sprite", path)
        self.assertEqual(self.items(), [BASE])
        self.assertFalse(self.player.names.isEnabled())
        self.assertEqual(self.controls(), {False})
        self.assertEqual(self.pixel(), "#f02020")
        self.assertEqual({self.pixel(4), self.pixel(12)}, {colors()["checker"], colors()["checker_back"]})
        self.player.play()
        self.assertFalse(self.player.running)

    def test_sprite_animation(self):
        player, path = self.player, sprite(self.root / "Actor")
        describe(self.root / "Actor/Animations/Blink.json", name="まばたき", memo="1 行目\n2 行目")
        player.open("sprite", path)
        self.assertEqual(self.items(), [BASE, "まばたき"])
        self.assertEqual(self.controls(), {False})
        self.assertNotIn("ID:", player.names.toolTip())
        player.names.setCurrentIndex(1)
        self.assertEqual(player.names.toolTip(), "ID: Blink\n1 行目\n2 行目")
        self.assertEqual((self.controls(), player.clock.text()), ({True}, "0.00 / 1.00 秒"))
        player.play_button.click()
        self.assertEqual((player.running, player.pause_button.text()), (True, PAUSE))
        player.advance(0.5)
        self.assertEqual((self.pixel(), player.clock.text()), ("#d0a020", "0.50 / 1.00 秒"))
        player.pause_button.click()
        self.assertEqual((player.running, player.time, player.pause_button.text()), (False, 0.5, RESUME))
        player.pause_button.click()
        self.assertEqual((player.running, player.time), (True, 0.5))
        player.stop_button.click()
        self.assertEqual((self.pixel(), player.time), ("#f02020", 0))
        # 1 回の再生は終わりで止まり、もう一度押すと先頭から始まる
        player.play()
        player.advance(5)
        self.assertEqual((player.running, player.time, player.pause_button.isEnabled()), (False, 1, False))
        player.play()
        self.assertEqual((player.running, player.time), (True, 0))
        player.loop_box.click()
        player.advance(1.25)
        self.assertEqual((player.running, player.clock.text()), (True, "0.25 / 1.00 秒"))
        player.slider.setValue(500)
        self.assertEqual((player.running, player.time), (False, 0.5))
        # ループの選択は、ほかのアニメーションに移っても保つ
        player.stop()
        player.names.setCurrentIndex(0)
        player.names.setCurrentIndex(1)
        self.assertTrue(player.loop_box.isChecked())

    def test_layers_and_blend(self):
        """「停止」までは、選び直しても動きを続け、「再生」で重ねるか、つなぐ。"""
        player, path = self.player, sprite(self.root / "Actor")
        turn = {"type": "Animation", "formatVersion": 2, "durationFrames": 60, "tracks": [
            {"elementId": "main", "position": [{"frame": 0, "x": 30, "y": 0}]}]}
        (self.root / "Actor/Animations/Move.json").write_text(json.dumps(turn), encoding="utf-8")
        player.open("sprite", path)
        self.assertTrue(player.links.isVisible())

        def x():
            motion = player.view.motion
            return motion.sprite._elements_at(motion.motions, player.view.time)[0]["position"]["x"]
        player.names.setCurrentIndex(1)
        player.loop_box.click()
        player.play()
        player.advance(0.5)
        player.names.setCurrentIndex(2)
        self.assertEqual((player.running, player.time), (True, 0.5))
        player.layer.setValue(1)
        player.blend.setValue(30)
        self.assertIn("0.50 秒", player.blend.toolTip())
        player.play()
        self.assertEqual((player.slider.isEnabled(), sorted(player.motion.motions.layers)), (False, [0, 1]))
        player.advance(0.25)
        self.assertAlmostEqual(x(), 15)
        player.advance(0.25)
        self.assertEqual((x(), player.clock.text()), (30, "1.00 秒"))
        # 「基本姿勢」は、レイヤーを元の姿に戻す
        player.names.setCurrentIndex(0)
        player.play()
        player.advance(0.25)
        self.assertAlmostEqual(x(), 15)
        player.advance(1)
        self.assertEqual((x(), player.running), (0, True))
        player.stop()
        self.assertEqual((player.running, self.controls(), player.time), (False, {False}, 0))

    def test_particle(self):
        glow = emitter("G", blendMode="Additive")
        path = particle(self.root / "Spark", behavior("Pop", "Time", name="はぜる", memo="一度だけ"),
                        behavior("Burn", loop=True, warmup=1, emitters=[glow]))
        player = self.player
        player.open("particle", path)
        self.assertEqual(self.items(), ["はぜる", "Burn"])
        self.assertFalse(player.links.isVisible())
        self.assertEqual(player.names.toolTip(), "ID: Pop\n一度だけ")
        # 止まっている間も、何が出るか分かる
        self.assertGreater(player.view.time, 0)
        self.assertEqual(player.time, 0)
        self.assertFalse(player.loop_box.isChecked())
        with patch("event_scene_master.particles.new_seed", side_effect=(1, 2)):
            player.play()
            self.assertEqual(player.motion.playing.seed, 1)
            player.advance(0.1)
            player.loop_box.click()
            self.assertEqual((player.motion.playing.seed, player.motion.loop), (1, True))
            player.advance(3)
            self.assertTrue(player.running)
            player.stop()
            player.play()
            self.assertEqual(player.motion.playing.seed, 2)
        player.names.setCurrentIndex(1)
        self.assertEqual((player.running, player.loop_box.isChecked()), (False, True))
        # 加算は、黒の上に示す
        self.assertEqual(self.pixel(4), "#000000")

    def test_broken_files_show_the_reason(self):
        for text in ("{", "[]", '{"type": "Particle", "formatVersion": 2, "elements": [], "behaviors": [{"id": "A"}]}'):
            path = self.root / "Broken.json"
            path.write_text(text, encoding="utf-8")
            self.player.open("particle", path)
            self.assertIn("表示できません", self.player.view.text)
            self.assertEqual(self.controls(), {False})
            self.player.grab()

    def test_hidden_player_stops(self):
        self.player.open("sprite", sprite(self.root / "Actor"))
        self.player.names.setCurrentIndex(1)
        self.player.play()
        self.player.hide()
        self.player._tick()
        self.assertFalse(self.player.running)


class AnimationNamesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def test_titles_and_identity(self):
        items = {"B": {"name": "歩き", "memo": ""}, "A": {"name": " ", "memo": "x\n" * 20}, "C": {"name": "歩き", "memo": ""}}
        self.assertEqual(titles(items), {"A": "A", "B": "歩き（B）", "C": "歩き（C）"})
        self.assertEqual(identity("B", items["B"]), "ID: B")
        self.assertEqual(len(identity("A", items["A"]).splitlines()), 17)

    def test_editor_uses_names(self):
        with TemporaryDirectory() as area, patch.dict(os.environ, {VARIABLE: str(Path(area) / ".system")}), \
                patch.object(tips, "active", lambda: True):
            root = Path(area)
            store = project(root, script("A", row("AddSprite", asset="actor", instance="役者"),
                                         row("PlayAnimation", instance="役者", animation="Blink")))
            describe(root / "Sprites/Actor/Animations/Blink.json", name="まばたき", memo="目を閉じます")
            editor = EditorWindow(store, poll_interval=100000)
            editor.show()
            try:
                editor.refresh([1])
                box = editor._form.controls["animation"]
                self.assertEqual((box.currentText(), box.currentData()), ("まばたき", "Blink"))
                self.assertEqual(box.toolTip(), "ID: Blink\n目を閉じます")
                self.assertIn("まばたき", editor.table.script.index(1, 2).data())
                self.assertFalse(editor.dirty)
                # 開いた一覧の項目でも、すぐに示す
                box.showPopup()
                view = box.view()
                view.entered.emit(view.model().index(box.currentIndex(), 0))
                label = view.window().findChild(QLabel, "tips", Qt.FindChildOption.FindDirectChildrenOnly)
                self.assertEqual((label.isVisible(), label.text()), (True, "ID: Blink\n目を閉じます"))
                box.hidePopup()
                self.assertFalse(label.isVisible())
                # 再生中に AI の作業が始まったら止める
                editor.tabs.setCurrentIndex(0)
                editor.player.names.setCurrentIndex(1)
                editor.player.play()
                editor._mask(True)
                self.assertFalse(editor.player.running)
                editor._mask(False)
                editor.tabs.setCurrentIndex(1)
                self.assertFalse(editor.player.isVisible())
            finally:
                editor.close()

    def test_asset_lists_show_the_memo(self):
        """音声の説明は、隣の制作データから読む。"""
        with TemporaryDirectory() as area, patch.dict(os.environ, {VARIABLE: str(Path(area) / ".system")}), \
                patch.object(tips, "active", lambda: True):
            root = Path(area)
            store = project(root, script("A", row("PlayBgm", asset="曲"), row("PlaySe", asset="音"),
                                         row("AddSprite", asset="actor", instance="役者")))
            editor = EditorWindow(store, poll_interval=100000)
            editor.show()
            try:
                def box(index):
                    editor.refresh([index])
                    return editor._form.controls["asset"]
                # 制作データがなければ、入力欄の説明のままにする
                usual = box(0).toolTip()
                self.assertTrue(usual)
                for path, memo in (("Sounds/曲.rsm.json", "音色の説明"), ("Sounds/曲.rmm.json", "静かな曲"),
                                   ("Sounds/音.rsm.json", "短い音\n2 行目")):
                    (root / path).write_text(json.dumps({"memo": memo}), encoding="utf-8")
                describe(root / "Sprites/Actor/Actor.json", memo="立っている人")
                for index, memo in enumerate(("静かな曲", "短い音\n2 行目", "立っている人")):
                    choice = box(index)
                    self.assertEqual(choice.toolTip(), memo)
                    choice.showPopup()
                    view = choice.view()
                    view.entered.emit(view.model().index(choice.currentIndex(), 0))
                    label = view.window().findChild(QLabel, "tips", Qt.FindChildOption.FindDirectChildrenOnly)
                    self.assertEqual((label.isVisible(), label.text()), (True, memo))
                    choice.hidePopup()
                # 壊れた制作データでも、選べるままにする
                (root / "Sounds/曲.rmm.json").write_text("{", encoding="utf-8")
                self.assertEqual(box(0).toolTip(), usual)
                self.assertFalse(editor.dirty)
            finally:
                editor.close()

    def test_sound_in_output_folder(self):
        with TemporaryDirectory() as area:
            root = Path(area) / "sounds/song"
            (root / "output").mkdir(parents=True)
            (root / "output/song.ogg").write_bytes(b"")
            (root / "song.rmm.json").write_text(json.dumps({"name": "曲名", "memo": "説明"}), encoding="utf-8")
            library = AssetLibrary(Path(area), {"roots": {"sounds": "sounds"}, "assets": {
                "曲": {"kind": "bgm", "path": "song/output/song.ogg"}, "なし": {"kind": "se", "path": "x.wav"}}})
            self.assertEqual(library.about("曲"), {"name": "曲名", "memo": "説明"})
            self.assertEqual(library.about("なし"), {"name": "", "memo": ""})


if __name__ == "__main__":
    unittest.main()
