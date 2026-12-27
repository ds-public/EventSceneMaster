"""T06 保存済み素材を使う PySide6 プレビューのオフスクリーン検証。"""

import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from event_scene_master.original import CommandRow, SceneOriginal
from event_scene_master.preview import PreviewWindow
from event_scene_master.preview_audio import QtAudio, _loop_range, _stereo_gain
from event_scene_master.storage import ProjectStore


def _json(path, document):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _element(name, image, width, height, pivot=(.5, .5), parent=None):
    return {"id": name, "image": image, "parentId": parent,
            "size": {"width": width, "height": height}, "pivot": dict(zip(("x", "y"), pivot))}


def _sprite(root, name, width, height, colors, pivot=(.5, .5), animated=False):
    root.mkdir()
    (root / "Elements").mkdir()
    for image_name, color in colors.items():
        image = QImage(width, height, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        assert image.save(str(root / "Elements" / f"{image_name}.png"))
    path = root / f"{name}.json"
    _json(path, {"type": "CompositeSprite", "formatVersion": 2,
                 "elements": [_element("main", next(iter(colors)), width, height, pivot)]})
    if animated:
        _json(root / "Animations" / "Blink.json", {"type": "Animation", "formatVersion": 2,
              "durationFrames": 60, "tracks": [{"elementId": "main", "image": [{"frame": 15, "value": "Blink"}]}]})
    return path


def _sound(path):
    with wave.open(str(path), "wb") as sample:
        sample.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        sample.writeframes(struct.pack("<hh", 200, -200) * 22050)
    original = path.read_bytes()
    chunk = b"smpl" + struct.pack("<I15I", 60, 0, 0, 0, 60, 0, 0, 0, 1, 0, 0, 0, 4410, 8819, 0, 0)
    path.write_bytes(original[:4] + struct.pack("<I", len(original) + len(chunk) - 8) + original[8:] + chunk)


def _row(command, **fields):
    return CommandRow(command, fields=fields)


class _Audio:
    def __init__(self, parent):
        self.live = {}
        self.started = []
        self.stopped = []

    def start(self, operation_id, data, finished, failed):
        self.live[operation_id] = finished
        self.started.append((operation_id, data))

    def stop(self, operation_id):
        self.live.pop(operation_id, None)
        self.stopped.append(operation_id)


class T06(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.actor = _sprite(self.root / "actor", "Actor", 16, 16,
                             {"Idle": "#f02020", "Blink": "#d0a020"}, pivot=(.25, .25), animated=True)
        self.background = _sprite(self.root / "background", "Background", 16, 9, {"Stage": "#2050c0"})
        self.sound = self.root / "Music.wav"
        _sound(self.sound)

    def window(self, width, height, *scripts):
        store = ProjectStore(self.root / f"game-{width}")
        store.initialize(width, height)
        token = store.start(os.getpid())["session"]
        store.import_asset(token, "actor", "SpriteMaster", self.actor)
        store.import_asset(token, "bg", "SpriteMaster", self.background)
        store.import_asset(token, "music", "RetroMusicMaster", self.sound)
        for script in scripts:
            store.put_scene(token, script)
        store.commit(token)
        store.end(token)
        window = PreviewWindow(store, audio_factory=_Audio)
        self.addCleanup(window.close)
        return window

    def test_checker_virtual_size_coordinates_and_root_pivot_at_two_resolutions(self):
        for width, height in ((384, 216), (640, 360)):
            with self.subTest(width=width):
                script = SceneOriginal("Scene", [
                    _row("ShowSprite", assetId="actor", instanceName="a", position_x="120px", position_y="130px"),
                    _row("ShowSprite", assetId="actor", instanceName="b", position_x="+120px", position_y="+130px"),
                    _row("ShowSprite", assetId="actor", instanceName="outside", position_x="-2", position_y="0.5"),
                    _row("ShowMessage", text="テスト"),
                ])
                window = self.window(width, height, script)
                self.assertIsNone(window.play(automatic=False))
                frame = window.canvas.render_frame()
                self.assertEqual((frame.width(), frame.height()), (width, height))
                self.assertEqual(frame.pixelColor(0, 0).name(), "#ffffff")
                self.assertEqual(frame.pixelColor(8, 0).name(), "#b8c4d1")
                poses = window.engine.timeline.sprites
                self.assertEqual((poses["a"]["x"], poses["a"]["y"]), (poses["b"]["x"], poses["b"]["y"]))
                self.assertLess(poses["outside"]["x"], 0)
                x, y = width // 2 + 120, height - 130
                self.assertEqual(frame.pixelColor(x - 4, y - 12).name(), "#f02020")
                self.assertNotEqual(frame.pixelColor(x - 5, y - 12).name(), "#f02020")
                self.assertNotEqual(frame.pixelColor(x - 4, y - 13).name(), "#f02020")
                self.assertEqual(window.canvas.message, "テスト")

    def test_unified_sprite_layers_at_full_hd_in_both_preview_modes(self):
        scene = SceneOriginal("Scene", [
            _row("AddSprite", assetId="bg", instanceName="near", scale=120, position_y="0.5", priority=3.0),
            _row("AddSprite", assetId="bg", instanceName="far", scale=120, position_y="0.5",
                 color="#000000", priority=-0.1),
            _row("AddSprite", assetId="actor", instanceName="red", position_y="0.5", priority=10.0),
            _row("AddSprite", assetId="actor", instanceName="front", position_y="0.5",
                 color="#000000", priority=10.0),
            _row("PlaySpriteAnimation", instanceName="front", animationId="Blink", mode="loop"),
            _row("Tween", instanceName="front", duration=20, waitable=False,
                 **{"from": {"rotation": 0}, "to": {"rotation": 0}}),
            _row("Wait", duration=1), _row("WaitAll"),
            _row("RemoveSprite", instanceName="front"),
            _row("Wait", duration=1), _row("WaitAll"),
            _row("ClearAllSprites"),
            _row("Wait", duration=1), _row("WaitAll"),
        ])
        window = self.window(1920, 1080, scene)
        for compiled in (False, True):
            with self.subTest(compiled=compiled):
                window._compiled = compiled
                self.assertIsNone(window.play(automatic=False))
                frame = window.canvas.render_frame()
                self.assertEqual((frame.width(), frame.height()), (1920, 1080))
                self.assertEqual(frame.pixelColor(0, 0).name(), "#2050c0")
                self.assertEqual(frame.pixelColor(960, 540).name(), "#000000")
                window.frame(1)
                self.assertEqual(window.canvas.render_frame().pixelColor(960, 540).name(), "#f02020")
                self.assertFalse(any(item.target == "front" for item in window.engine.timeline.operations.values()))
                window.frame(2)
                self.assertEqual(window.canvas.render_frame().pixelColor(0, 0).name(), "#ffffff")
                self.assertEqual(window.canvas.sprites, {})
                window.frame(3)

    def test_background_animation_audio_and_tween_continue_across_call(self):
        main = SceneOriginal("Scene", [
            _row("ShowBackground", assetId="bg"),
            _row("ShowSprite", assetId="actor", instanceName="a", position_y="150px"),
            _row("PlaySpriteAnimation", instanceName="a", animationId="Blink", mode="oneShot"),
            _row("PlayAudio", kind="bgm", assetId="music", loop=True, pan=-.5, pitch=1.2, volume=.5),
            _row("Tween", instanceName="a", duration=1, **{"from": {"relative_position_x": "0px"},
                                                           "to": {"relative_position_x": "40px"}}),
            _row("Call", targetScriptId="Sub"),
            _row("ShowSprite", assetId="actor", instanceName="after", position_y="110px"),
            _row("ShowMessage", text="次へ"),
        ])
        sub = SceneOriginal("Sub", [_row("ShowSprite", assetId="actor", instanceName="sub", position_y="20px"),
                                    _row("Wait", duration=.5), _row("WaitAll")])
        sub.declarations["viewportPivot"] = {"x": .25, "y": .25}
        window = self.window(384, 216, main, sub)
        window.play(automatic=False)
        frame = window.canvas.render_frame()
        self.assertEqual(frame.pixelColor(0, 0).name(), "#2050c0")
        self.assertEqual(frame.pixelColor(192, 66).name(), "#f02020")
        self.assertEqual(window.engine.timeline.sprites["sub"]["x"], 96)
        self.assertEqual(len(window.audio.started), 1)
        operation, audio = window.audio.started[0]
        self.assertEqual((audio["pan"], audio["pitch"], audio["volume"], audio["loop"]), (-.5, 1.2, .5, True))
        self.assertEqual(_loop_range(Path(audio["asset"]["path"])), (100, 200))
        window.frame(.5)
        self.assertEqual(window.canvas.render_frame().pixelColor(212, 66).name(), "#d0a020")
        self.assertIsNone(window.canvas.message)
        window.frame(1)
        self.assertEqual(window.engine.timeline.sprites["a"]["x"], 232)
        self.assertEqual(window.engine.timeline.sprites["after"]["x"], 192)
        self.assertEqual(window.canvas.message, "次へ")
        window.frame(1.1)
        window.acknowledge()
        self.assertIn(operation, window.audio.stopped)
        self.assertEqual(json.loads(window.result_text.toPlainText())["status"], "completed")

    def test_test_inputs_keyboard_choices_output_and_fade(self):
        scene = SceneOriginal("Scene", [
            _row("ShowMessage", text="ようこそ %Player%"),
            _row("ShowChoices", choices=[{"id": "a", "text": "赤"}, {"id": "b", "text": "青"}],
                 target={"scope": "local", "name": "answer"}),
            _row("SetGameOutput", name="picked", value={"kind": "variable", "scope": "local", "name": "answer"}),
            _row("Fade", mode="out", duration=1, color="#000000"), _row("WaitAll"),
        ], {"gameInputs": {"Player": {"type": "string", "defaultValue": "試験"}},
            "localVariables": {"answer": {"type": "string", "initialValue": ""}},
            "gameOutputs": {"picked": {"type": "string"}}})
        window = self.window(384, 216, scene)
        window.show()
        window._inputs["Player"][1].setText("プレイヤー")
        window.play(automatic=False)
        self.assertEqual(window.canvas.message, "ようこそ プレイヤー")
        QTest.keyClick(window.canvas, Qt.Key.Key_Space)
        self.assertTrue(window.canvas.message_waiting)
        self.assertFalse(window.canvas.choices)
        QTest.keyClick(window.canvas, Qt.Key.Key_Space)
        self.assertEqual(len(window.canvas.choices), 2)
        QTest.keyClick(window.canvas, Qt.Key.Key_2)
        window.frame(.5)
        self.assertEqual(window.canvas.render_frame().pixelColor(0, 0).red(), 127)
        window.frame(1)
        result = json.loads(window.result_text.toPlainText())
        self.assertEqual((result["status"], result["outputs"]), ("completed", {"picked": "b"}))
        self.assertIsNone(window.canvas.fade)

    def test_message_reveals_graphemes_then_waits_for_a_separate_enter(self):
        scene = SceneOriginal("Scene", [
            _row("ShowMessage", text="か\u3099😀です"),
            _row("ShowMessage", text="次の台詞"),
        ])
        window = self.window(320, 240, scene)
        window.show()
        window.play(automatic=False)
        canvas = window.canvas
        self.assertEqual(canvas.virtual_size, (320, 240))
        self.assertEqual(canvas.render_frame().size().toTuple(), (432, 243))
        self.assertEqual(canvas.visible_message, "")
        self.assertFalse(canvas.message_waiting)
        window.frame(.04)
        self.assertEqual(canvas.visible_message, "か\u3099")
        window.frame(.08)
        self.assertEqual(canvas.visible_message, "か\u3099😀")
        guide_pixel = (374, 205)
        self.assertNotEqual(canvas.render_frame().pixelColor(*guide_pixel).name(), "#344969")

        QTest.keyClick(canvas, Qt.Key.Key_Return)
        self.assertEqual(canvas.visible_message, "か\u3099😀です")
        self.assertTrue(canvas.message_waiting)
        self.assertEqual(canvas.render_frame().pixelColor(*guide_pixel).name(), "#344969")
        self.assertIsNone(window.engine.result)

        QTest.keyClick(canvas, Qt.Key.Key_Return)
        self.assertEqual(canvas.message, "次の台詞")
        self.assertEqual(canvas.visible_message, "")
        self.assertFalse(canvas.message_waiting)
        window.frame(.12)
        self.assertEqual(canvas.visible_message, "次")
        window.frame(.25)
        self.assertEqual(canvas.visible_message, "次の台詞")
        self.assertTrue(canvas.message_waiting)
        QTest.keyClick(canvas, Qt.Key.Key_Enter)
        self.assertIsNone(canvas.visible_message)
        self.assertEqual(window.engine.result.status, "completed")

    def test_dissolve_and_atlas_with_tint(self):
        atlas = QImage(16, 16, QImage.Format.Format_RGBA8888)
        atlas.fill(QColor("white"))
        self.assertTrue(atlas.save(str(self.actor.parent / "Atlas.png")))
        _json(self.actor.parent / "Atlas.json", {"type": "SpriteAtlas", "formatVersion": 1, "rects": [
            {"image": "Idle", "x": 1, "y": 1, "width": 4, "height": 4},
            {"image": "Blink", "x": 8, "y": 1, "width": 4, "height": 4},
        ]})
        definition = json.loads(self.actor.read_bytes())
        definition.update(atlas_image="Atlas", atlas_rects="Atlas", useGroupOpacity=True)
        _json(self.actor, definition)
        scene = SceneOriginal("Scene", [
            _row("ShowSprite", assetId="actor", instanceName="a", position_y="150px", color="#00FF00", alpha=.5),
            _row("Fade", mode="dissolve", duration=1, color="#000000"), _row("WaitAll"),
        ])
        window = self.window(384, 216, scene)
        window.play(automatic=False)
        pixel = window.canvas.render_frame().pixelColor(192, 66)
        self.assertGreater(pixel.green(), pixel.red())
        window.frame(.5)
        frame = window.canvas.render_frame()
        self.assertEqual(frame.pixelColor(0, 0).name(), "#000000")
        self.assertNotEqual(frame.pixelColor(1, 0).name(), "#000000")

    def test_qt_multimedia_connection_and_channel_gains(self):
        self.assertEqual(struct.unpack("<hh", _stereo_gain(struct.pack("<hh", 200, -200), -1, .5)), (100, 0))
        audio = QtAudio()
        errors = []
        audio.start("qt", {"asset": {"path": str(self.sound)}, "loop": True, "pan": 0,
                            "volume": .25, "pitch": 1.1}, lambda: None, errors.append)
        voice = audio.voices["qt"]
        self.assertEqual(Path(voice.player.source().toLocalFile()), self.sound)
        self.assertAlmostEqual(voice.output.volume(), .25)
        self.assertAlmostEqual(voice.player.playbackRate(), 1.1)
        audio.stop("qt")
        self.assertFalse(audio.voices)

    def test_qt_decoder_outputs_stereo_with_requested_pan(self):
        audio = QtAudio()
        self.addCleanup(audio.stop, "qt")
        errors = []
        # 音声デバイスの有無に依存せず、デコード結果の左右 PCM を検証する。
        audio.start("qt", {"asset": {"path": str(self.sound)}, "loop": False, "pan": -1,
                            "volume": .5, "pitch": 1}, lambda: None, errors.append)
        voice = audio.voices["qt"]
        for _ in range(100):
            if voice.buffer is not None or errors:
                break
            QTest.qWait(20)
        self.assertIsNotNone(voice.buffer, errors)
        rendered = bytes(voice.buffer.data())
        self.assertEqual(struct.unpack_from("<hh", rendered, rendered.index(b"data") + 8), (100, 0))
