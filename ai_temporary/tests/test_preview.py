"""プレビューの描画、操作、音声との接続。"""

import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from event_scene_master.editor import EditorWindow
from event_scene_master.preview import PreviewWindow, paint_screen
from event_scene_master.preview_audio import FRAME, QtAudio, _loop_range, _LoopStream, _panned
from event_scene_master.script import MOTIONS, SHAPES
from runtime_support import project, row, script, sprite, variable, wav


class _Audio:
    def __init__(self, parent):
        self.live, self.started, self.gains = {}, [], {}

    def start(self, operation_id, path, data, finished, failed):
        self.live[operation_id] = finished
        self.started.append((Path(path).name, data["volume"], data["loop"]))

    def set_gain(self, operation_id, gain):
        self.gains[operation_id] = gain

    def set_paused(self, on):
        self.paused = on

    def stop(self, operation_id):
        self.live.pop(operation_id, None)


class Preview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.sound = self.root / "Music.wav"
        wav(self.sound, loop=True)

    def window(self, width, height, *scripts, **options):
        window = PreviewWindow(project(self.root, *scripts, width=width, height=height, **options), audio_factory=_Audio)
        self.addCleanup(window.close)
        return window

    def pixel(self, window, x, y):
        """仮想画面の左下を原点とした位置の色。"""
        frame, (width, height) = window.canvas.render_frame(), window.canvas.virtual_size
        scale = min(frame.width() / width, frame.height() / height)
        return frame.pixelColor(int((frame.width() - width * scale) / 2 + x * scale),
                                int((frame.height() - height * scale) / 2 + (height - y) * scale))

    def test_position_scale_flip_and_priority(self):
        window = self.window(384, 216, script("A", row("AddSprite", asset="actor", instance="a", x=100, y=150, scale=2, flip=True),
                                              row("AddSprite", asset="actor", instance="b", x=100, y=150, alpha=.5, priority=-1),
                                              row("ShowMessage", text="文")))
        window.play(automatic=False)
        self.assertEqual(self.pixel(window, 292 + 14, 150 + 14).name(), "#f02020")
        self.assertNotEqual(self.pixel(window, 292 + 18, 150).name(), "#f02020")

    def test_animation_holds_the_last_frame(self):
        window = self.window(384, 216, script("A", row("AddSprite", asset="actor", instance="a", y=150),
                                              row("PlayAnimation", instance="a", animation="Blink"), row("WaitAll"), row("ShowMessage", text="文")))
        window.play(automatic=False)
        self.assertEqual(self.pixel(window, 192, 150).name(), "#f02020")
        window.frame(.5)
        self.assertEqual(self.pixel(window, 192, 150).name(), "#d0a020")
        self.assertIsNone(window.engine.prompt)
        window.frame(1)
        self.assertIsNotNone(window.engine.prompt)
        self.assertEqual(self.pixel(window, 192, 150).name(), "#d0a020")

    def test_states_start_at_the_exact_time(self):
        """更新の間に遷移しても、遷移した時刻から動かす。"""
        window = self.window(384, 216, script("A", row("AddSprite", asset="actor", instance="a", y=150),
                                              row("PlayState", instance="a", group="G"), row("WaitEvent", instance="a", event="変わる"),
                                              row("ShowMessage", text="文")))
        folder = self.root / "Sprites/Actor"
        path = folder / "Animations/Blink.json"
        path.write_text(json.dumps({**json.loads(path.read_bytes()), "events": [{"frame": 15, "name": "変わる", "value": ""}]}), encoding="utf-8")
        states = [{"id": name, "animation": animation, "x": 0, "y": 0} for name, animation in (("Empty", None), ("Blink", "Blink"))]
        (folder / "Animation.json").write_text(json.dumps({"type": "AnimationStates", "formatVersion": 1, "groups": [
            {"id": "G", "parameters": [], "layers": [{"layer": 0, "initial": "Empty", "states": states, "transitions": [
                {"from": "Empty", "to": "Blink", "when": "End"}]}]}]}), encoding="utf-8")
        window.play(automatic=False)
        window.frame(.2)
        self.assertEqual((self.pixel(window, 192, 150).name(), window.engine.prompt), ("#f02020", None))
        window.frame(.3)
        self.assertEqual(self.pixel(window, 192, 150).name(), "#d0a020")
        self.assertIsNotNone(window.engine.prompt)
        (folder / "Animation.json").write_text("{}", encoding="utf-8")
        window.play(automatic=False)
        self.assertEqual(window.engine.result.error.code, "invalid_states")

    def test_sprite_color_is_argb(self):
        sprite(self.root / "Sprites/Actor", colors=(("Idle", "#FFFFFF"), ("Blink", "#FFFFFF")), tint="#80FF0000")
        wav(self.root / "Sounds/曲.wav")
        wav(self.root / "Sounds/音.wav")
        window = self.window(384, 216, script("A", row("AddSprite", asset="actor", instance="a", y=150), row("ShowMessage", text="文")))
        window.play(automatic=False)
        color = self.pixel(window, 188, 154)
        self.assertGreater(color.red(), 200)
        self.assertTrue(80 < color.green() < 140, color.name())

    def test_screen_motions(self):
        """隠す途中と見せる途中の、塗られている場所。半透明の色も使える。"""
        places = {"middle": (50, 50), "left": (5, 50), "right": (95, 50), "top": (50, 5), "bottom": (50, 95)}
        hidden = {"center": {"middle"}, "edges": {"left", "right", "top", "bottom"}, "left": {"left"}, "right": {"right"},
                  "top": {"top"}, "bottom": {"bottom"}}
        for motion in MOTIONS:
            for direction in ("hide", "show"):
                with self.subTest(motion, direction=direction):
                    image = QImage(100, 100, QImage.Format.Format_RGB32)
                    image.fill(QColor("white"))
                    painter = QPainter(image)
                    paint_screen(painter, {"color": "#80000000", "motion": motion, "direction": direction, "progress": .4}, QRectF(0, 0, 100, 100))
                    painter.end()
                    painted = {name for name, place in places.items() if image.pixelColor(*place).name() != "#ffffff"}
                    if motion == "uniform":
                        self.assertEqual(painted, set(places))
                        self.assertAlmostEqual(image.pixelColor(50, 50).red(), 255 * (1 - 128 / 255 * (.4 if direction == "hide" else .6)), delta=2)
                    else:
                        self.assertEqual(painted, hidden[motion] if direction == "hide" else set(places) - hidden[motion])
                        self.assertAlmostEqual(min(image.pixelColor(*place).red() for place in places.values()), 127, delta=2)

    def screen(self, **changes):
        """画面演出を描いた、不透明度の絵。"""
        image = QImage(160, 90, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        paint_screen(painter, {"color": "#FF000000", "direction": "hide", **changes}, QRectF(0, 0, 160, 90))
        painter.end()
        return image

    def test_screen_edges_are_graded(self):
        """境目の不透明度は、幅の中で 0 から 255 まで一定の割合で変わる。"""
        for motion, place in (("left", lambda step: (step, 45)), ("right", lambda step: (159 - step, 45)),
                              ("top", lambda step: (80, step)), ("bottom", lambda step: (80, 89 - step))):
            # 境目を、40 から 60 までに置く
            length = 160 if motion in ("left", "right") else 90
            for direction in ("hide", "show"):
                image = self.screen(motion=motion, gradient=20, progress=60 / (length + 20), direction=direction)
                for step, expected in ((5, 255), (39, 255), (45, 185), (50, 121), (55, 57), (61, 0), (80, 0)):
                    with self.subTest(motion, direction=direction, step=step):
                        expected = 255 - expected if direction == "show" else expected
                        self.assertAlmostEqual(image.pixelColor(*place(step)).alpha(), expected, delta=3)

    def test_screen_shapes(self):
        """中央からの形。同じ半径で、真円は縦横が同じ長さ、楕円と四角は画面の縦横比になる。"""
        for shape, wide, high in (("rectangle", 40, 22.5), ("circle", 45.9, 45.9), ("ellipse", 56.6, 31.8)):
            for motion in ("center", "edges"):
                image = self.screen(motion=motion, shape=shape, progress=.5)
                inside, outside = (255, 0) if motion == "center" else (0, 255)
                with self.subTest(shape, motion=motion):
                    if high < 44:
                        self.assertEqual([image.pixelColor(80, 45 - int(high + move)).alpha() for move in (-3, 3)], [inside, outside])
                    self.assertEqual([image.pixelColor(80 + int(wide + move), 45).alpha() for move in (-3, 3)], [inside, outside])
                    corner = image.pixelColor(80 + int(wide - 3), 45 - int(min(high, 44) - 3)).alpha()
                    self.assertEqual(corner, inside if shape == "rectangle" else outside)

    def test_screen_starts_empty_and_ends_filled(self):
        """境目の幅や形によらず、初めは何も塗らず、終わりは四隅まで塗る。途中は、中央から外へ順に変わる。"""
        for motion in MOTIONS:
            for shape in SHAPES:
                for gradient in (0, 30, 500):
                    for direction in ("hide", "show"):
                        with self.subTest(motion, shape=shape, gradient=gradient, direction=direction):
                            found = [{self.screen(motion=motion, shape=shape, gradient=gradient, direction=direction, progress=progress)
                                      .pixelColor(x, y).alpha() for x in (0, 40, 80, 159) for y in (0, 20, 45, 89)} for progress in (0, 1)]
                            self.assertEqual(found, [{0}, {255}] if direction == "hide" else [{255}, {0}])
                if motion in ("center", "edges"):
                    image = self.screen(motion=motion, shape=shape, gradient=40, progress=.5)
                    row = [image.pixelColor(x, 45).alpha() for x in range(80, 160)]
                    self.assertEqual(row, sorted(row, reverse=motion == "center"))
                    self.assertGreater(len(set(row)), 20)

    def test_values_choices_and_audio(self):
        window = self.window(384, 216, script("A", row("PlayBgm", asset="曲", volume=.5, fadeIn=1), row("PlaySe", asset="音"),
                                              row("ShowMessage", text="{名前1}さん", speaker="人"),
                                              row("ShowChoices", choices=[{"text": "はい"}, {"text": "いいえ"}], result="答"),
                                              row("ShowMessage", text="{答}")))
        window.play(automatic=False)
        self.assertIn("名前1", window.result_text.text())
        window._snapshot["shared"]["variables"]["名前1"] = variable("既定")
        window._fixed_snapshot = window._snapshot
        window.play(automatic=False)
        panel = window.variables

        def cells(table):
            return [[table.item(line, column).text() for column in range(3)] for line in range(table.rowCount())]
        self.assertEqual(cells(panel.externals), [["名前1", "既定", "既定"]])
        panel.externals.item(0, 1).setText("アキラ")
        self.assertEqual((window.canvas.message, window._snapshot["shared"]["variables"]["名前1"]["value"]), ("既定さん", "既定"), "次の再生から使う")
        window.audio.started.clear()
        window.play(automatic=False)
        self.assertEqual((window.canvas.message, window.canvas.speaker), ("アキラさん", "人"))
        self.assertEqual(window.audio.started, [("曲.wav", .5, True), ("音.wav", 1, False)])
        window.frame(.5)
        self.assertIn(.5, window.audio.gains.values())
        for _ in range(2):
            QTest.keyClick(window.canvas, Qt.Key.Key_Return)
        self.assertEqual(len(window.canvas.choices), 2)
        self.assertIsNone(window.canvas.message)
        QTest.keyClick(window.canvas, Qt.Key.Key_2)
        self.assertEqual(window.canvas.message, "2")
        self.assertEqual((cells(panel.externals), cells(panel.workings)), ([["名前1", "アキラ", "アキラ"]], [["答", "2", "4 行目（A）"]]))
        now = panel.workings.item(0, 1)
        self.assertFalse(now.flags() & Qt.ItemFlag.ItemIsEditable)
        self.assertEqual(now.background().style(), Qt.BrushStyle.SolidPattern, "変わった値の色を変える")
        panel._changed["答"] -= 2
        panel._fade()
        self.assertEqual(now.background().style(), Qt.BrushStyle.NoBrush)
        window.pause()
        self.assertTrue(now.flags() & Qt.ItemFlag.ItemIsEditable)
        now.setText("9")
        self.assertEqual(window.engine.working, {"答": "9"})
        window.pause(False)
        self.assertFalse(now.flags() & Qt.ItemFlag.ItemIsEditable)
        window.stop()
        self.assertEqual(cells(panel.workings)[0][1], "9", "終わった後も、最後の値を残す")
        self.assertFalse(window.audio.live or window.canvas.sprites)

    def test_zoom_is_limited_by_the_area(self):
        window = self.window(100, 50, script("A", row("ShowMessage", text="文")))
        canvas, model = window.canvas, window.zooms.model()
        changed = []
        window.zoom_changed.connect(changed.append)

        def resize(width, height):
            canvas.resize(width, height)
            # 表示していない部品には、広さの変化がすぐに届かない
            canvas.resized.emit()
            return [model.item(index).isEnabled() for index in range(5)]
        canvas.setMinimumSize(0, 0)
        window.play(automatic=False)
        self.assertEqual(resize(320, 170), [True, True, True, True, False])
        self.assertEqual(canvas._viewport(), QRectF(0, 5, 320, 160))
        window.zooms.setCurrentIndex(3)
        window.zooms.activated.emit(3)
        self.assertEqual((canvas._viewport(), changed), (QRectF(10, 10, 300, 150), [3]))
        image = canvas.grab().toImage()
        self.assertEqual([image.pixelColor(*place).name() for place in ((5, 5), (315, 165))], ["#000000"] * 2)
        # 狭くなった間は小さくし、広げれば選んだ倍率に戻す
        self.assertEqual(resize(210, 110), [True, True, True, False, False])
        self.assertEqual((canvas.zoom, window.zooms.currentText()), (2, "2倍"))
        resize(320, 170)
        self.assertEqual(canvas.zoom, 3)
        self.assertEqual(resize(90, 40), [True, False, False, False, False])
        self.assertEqual((canvas.zoom, changed), (0, [3]))

    def test_pause_and_debug_panel(self):
        now = [0]
        window = PreviewWindow(project(self.root, script("A", row("PlayBgm", asset="曲", volume=.5), row("Call", script="B")),
                                       script("B", row("AddSprite", asset="actor", instance="a", y=100), row("AddSprite", asset="actor", instance="外", x=900),
                                              row("Tween", instance="a", position={"to": [100, 100]}, duration=1), row("Wait", duration=1),
                                              row("ShowMessage", text="文"))),
                               audio_factory=_Audio, clock=lambda: now[0])
        self.addCleanup(window.close)
        lines, tree = lambda: {name: label.text() for name, label in window.debug.lines.items()}, window.debug.instances
        self.assertFalse(window.pause_button.isEnabled())
        window.play("A", automatic=False)
        now[0] = .5
        window._on_timer()
        self.assertEqual(lines(), {"スクリプト": "B", "行": "4 行目", "命令": "Wait", "呼び出し元": "A", "BGM": "曲（音量 50%）"})
        self.assertEqual([[tree.topLevelItem(index).text(column) for column in range(3)] for index in range(2)],
                         [["a", "actor", "複合スプライト"], ["外", "actor", "複合スプライト"]])
        plain = window.canvas.render_frame()
        tree.setCurrentItem(tree.topLevelItem(0))
        self.assertTrue(window.paused and window.audio.paused)
        self.assertEqual(window.pause_button.text(), "続ける")
        # 絵（16×16）の外側だけに線を引く
        x = 192 + 50
        self.assertEqual([self.pixel(window, x + side, 100).name() for side in (0, 9, -10)], ["#f02020", "#ffd400", "#ffd400"])
        tree.setCurrentItem(tree.topLevelItem(1))
        self.assertIn("画面の外", window.result_text.text())
        self.assertEqual(window.canvas.render_frame(), plain)
        self.assertFalse(window.debug.locate.isEnabled())
        now[0] = 100
        window.pause(False)
        self.assertEqual((tree.selectedItems(), window.audio.paused, window.canvas.outline), ([], False, None))
        now[0] = 100.4
        window._on_timer()
        self.assertAlmostEqual(window.canvas.now, .9)
        self.assertIsNone(window.engine.prompt)
        now[0] = 100.6
        window._on_timer()
        window.pause()
        window.frame(10)
        self.assertFalse(window.next_button.isEnabled())
        QTest.keyClick(window.canvas, Qt.Key.Key_Return)
        self.assertIsNotNone(window.engine.prompt)
        window.stop()
        self.assertFalse(window.paused or window.pause_button.isEnabled() or tree.topLevelItemCount())
        self.assertEqual(set(lines().values()), {"なし"})
        window.play("A", automatic=False)
        self.assertFalse(window.paused)

    def test_errors_tell_the_place(self):
        window = self.window(384, 216, script("A", row("WaitAll"), row("RemoveSprite", instance="a")), script("B", row("AddSprite", asset="actor", instance="a")))
        places = []
        window.failed.connect(lambda *place: places.append(place))
        self.assertEqual(window.play("A", automatic=False).status, "error")
        self.assertEqual(places, [("A", 1)])
        self.assertIn("A の 2 行目", window.result_text.text())

    def test_events_come_first(self):
        store = project(self.root, script("サブ", row("RemoveSprite", instance="a")), script("起点", row("AddSprite", asset="actor", instance="a"), row("Call", script="サブ")))
        token = store.start(os.getpid())["session"]
        store.set_event(token, "起点", True)
        store.commit(token)
        store.end(token)
        window = PreviewWindow(store, audio_factory=_Audio)
        self.addCleanup(window.close)
        self.assertEqual([window.scripts.itemText(index) for index in range(2)], ["起点", "サブ"])
        self.assertEqual(window.play(automatic=False).status, "completed")
        self.assertEqual(window.play("サブ", automatic=False).status, "error")
        self.assertIn("「サブ」はイベントの起点ではありません", window.result_text.text())
        editor = EditorWindow(store)
        self.addCleanup(editor.close)
        self.assertEqual(editor.active_id, "起点")

    def test_missing_files(self):
        """音声がなければ知らせて続け、スプライトがなければ止まる。"""
        window = self.window(384, 216, script("A", row("PlaySe", asset="音"), row("AddSprite", asset="actor", instance="a")))
        (self.root / "Sounds/音.wav").unlink()
        self.assertEqual(window.play(automatic=False).status, "completed")
        self.assertIn("音声「音」を再生できません", window.result_text.text())
        (self.root / "Sprites/Actor/Actor.json").unlink()
        self.assertEqual(window.play(automatic=False).error.code, "missing_asset_file")

    def test_atlas(self):
        window = self.window(384, 216, script("A", row("AddSprite", asset="actor", instance="a", y=150), row("ShowMessage", text="文")))
        folder = self.root / "Sprites/Actor"
        atlas = QImage(16, 16, QImage.Format.Format_RGBA8888)
        atlas.fill(QColor("#00FF00"))
        self.assertTrue(atlas.save(str(folder / "Atlas.png")))
        (folder / "Atlas.json").write_text(json.dumps({"type": "SpriteAtlas", "formatVersion": 1, "rects": [
            {"image": "Idle", "x": 1, "y": 1, "width": 4, "height": 4}, {"image": "Blink", "x": 8, "y": 1, "width": 4, "height": 4}]}), encoding="utf-8")
        definition = json.loads((folder / "Actor.json").read_bytes())
        (folder / "Actor.json").write_text(json.dumps({**definition, "atlas_image": "Atlas", "atlas_rects": "Atlas"}), encoding="utf-8")
        window.play(automatic=False)
        self.assertEqual(self.pixel(window, 192, 150).name(), "#00ff00")

    def test_loop_range(self):
        self.assertEqual(_loop_range(self.sound), (4410, 8820, 44100))
        samples = Path(__file__).resolve().parents[2] / "Samples/SoundAssets/BGM"
        for path in samples.glob("*.ogg"):
            start, end, _ = _loop_range(path)
            self.assertLess(start, end)

    def test_message_reveals_graphemes_then_waits_for_a_separate_enter(self):
        scene = script("Scene",
            row("ShowMessage", text="か\u3099😀です"),
            row("ShowMessage", text="次の台詞"))
        window = self.window(320, 240, scene)
        window.show()
        window.play(automatic=False)
        canvas = window.canvas
        self.assertEqual(canvas.virtual_size, (320, 240))
        self.assertEqual(canvas.render_frame().size().toTuple(), (320, 240))
        self.assertEqual(canvas.visible_message, "")
        self.assertFalse(canvas.message_waiting)
        window.frame(.04)
        self.assertEqual(canvas.visible_message, "か\u3099")
        window.frame(.08)
        self.assertEqual(canvas.visible_message, "か\u3099😀")
        guide_pixel = (267, 209)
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

    def test_qt_multimedia_connection_and_channel_gains(self):
        self.assertEqual(struct.unpack("<hh", _panned(struct.pack("<hh", 200, -200), -1)), (200, 0))
        audio = QtAudio()
        errors = []
        audio.start("qt", self.sound, {"gain": 1, "loop": False, "pan": 0,
                            "volume": .25, "pitch": 1.1}, lambda: None, errors.append)
        voice = audio.voices["qt"]
        self.assertEqual(Path(voice.player.source().toLocalFile()), self.sound)
        self.assertAlmostEqual(voice.output.volume(), .25)
        self.assertAlmostEqual(voice.player.playbackRate(), 1.1)
        audio.set_gain("qt", .5)
        self.assertAlmostEqual(voice.output.volume(), .125)
        states = QMediaPlayer.PlaybackState
        audio.set_paused(True)
        self.assertNotEqual(voice.player.playbackState(), states.PlayingState)
        audio.set_paused(False)
        audio.stop("qt")
        self.assertFalse(audio.voices)

    def test_loop_is_joined_by_the_sample(self):
        """ループの終わりの次は、始まりのサンプルになる。読む大きさによらず、間も重なりもない。"""
        frames = [struct.pack("<hh", index, -index) for index in range(100)]
        for loop, first, last in (((30, 90), 30, 90), (None, 0, 100), ((30, 101), 0, 100)):
            stream = _LoopStream(None, loop)
            stream.pcm += b"".join(frames[:50])
            stream.open(stream.OpenModeFlag.ReadOnly)
            found = stream.readData(40 * FRAME + 3)
            stream.pcm += b"".join(frames[50:])
            stream.finish()
            for size in (7, 1, 64, 300, 13):
                found += stream.readData(size * FRAME)
            expected, place = b"", 0
            while len(expected) < len(found):
                expected += frames[place]
                place = first if place + 1 == last else place + 1
            self.assertEqual(found, expected, loop)

    def test_bgm_is_decoded_and_keeps_its_place(self):
        audio, errors = QtAudio(), []
        self.addCleanup(audio.stop, "bgm")
        audio.start("bgm", self.sound, {"gain": .5, "loop": True, "volume": .5}, self.fail, errors.append)
        voice = audio.voices["bgm"]
        for _ in range(100):
            if voice.stream.complete or errors:
                break
            QTest.qWait(20)
        self.assertEqual((errors, voice.stream.first, voice.stream.last), ([], 4410 * FRAME, 8820 * FRAME))
        self.assertEqual(struct.unpack_from("<hh", voice.stream.pcm), (200, -200))
        # 音声デバイスがない環境では、鳴らさずに続ける
        if voice.sink is not None:
            self.assertAlmostEqual(voice.sink.volume(), .25)
            audio.set_gain("bgm", 1)
            self.assertAlmostEqual(voice.sink.volume(), .5)
            audio.set_paused(True)
            played = voice.sink.processedUSecs()
            QTest.qWait(150)
            self.assertEqual(voice.sink.processedUSecs(), played)
            audio.set_paused(False)
        audio.stop("bgm")
        self.assertFalse(audio.voices or errors)

    def test_qt_decoder_outputs_stereo_with_requested_pan(self):
        audio = QtAudio()
        self.addCleanup(audio.stop, "qt")
        errors = []
        # 音声デバイスの有無に依存せず、デコード結果の左右 PCM を検証する。
        audio.start("qt", self.sound, {"gain": 1, "loop": False, "pan": -1,
                            "volume": .5, "pitch": 1}, lambda: None, errors.append)
        voice = audio.voices["qt"]
        for _ in range(100):
            if voice.buffer is not None or errors:
                break
            QTest.qWait(20)
        self.assertIsNotNone(voice.buffer, errors)
        rendered = bytes(voice.buffer.data())
        self.assertEqual(struct.unpack_from("<hh", rendered, rendered.index(b"data") + 8), (200, 0))
