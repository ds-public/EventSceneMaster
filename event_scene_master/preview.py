"""保存済み・編集中のシーンを再生する PySide6 プレビュー。"""

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import random
from time import monotonic

from PySide6.QtCore import QRectF, Qt, QTextBoundaryFinder, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from .preview_audio import QtAudio
from .deploy import compile_scene
from .preview_sprites import CompositeSprite, rgba
from .runtime import EventRuntime
from .theme import application
from .timeline import PlaybackError
from .validation import DocumentKind, dump_document, load_document


MESSAGE_CHARACTERS_PER_SECOND = 30
WINDOW_EDGE_MARGIN = 8


def show_in_work_area(window, *, anchor=None):
    """モニターの作業領域内にタイトルバーを含むウィンドウを配置する。"""
    screen = anchor.screen() if anchor is not None else QApplication.screenAt(QCursor.pos())
    screen = screen or QApplication.primaryScreen()
    if screen is None:
        window.show()
        return
    area = screen.availableGeometry().adjusted(
        WINDOW_EDGE_MARGIN, WINDOW_EDGE_MARGIN, -WINDOW_EDGE_MARGIN, -WINDOW_EDGE_MARGIN)
    # 初回表示前に対象モニターへ移し、表示後に実際のウィンドウ枠を計測する。
    window.move(area.topLeft())
    window.show()
    decoration = window.frameGeometry().size() - window.size()
    window.resize(window.size().boundedTo(area.size() - decoration))
    frame = window.frameGeometry()
    window.move(area.x() + max(0, (area.width() - frame.width()) // 2),
                area.y() + max(0, (area.height() - frame.height()) // 2))


@dataclass
class _Animation:
    instance: str | None
    name: str
    started: float
    duration: float
    mode: str
    pause: float
    held: float | None = None

    def frame(self, now):
        if self.held is not None:
            return self.name, self.held
        elapsed = max(0.0, now - self.started)
        if self.mode == "loop" and self.duration:
            elapsed %= self.duration
        elif self.mode == "random" and self.duration:
            elapsed %= self.duration + self.pause
            if elapsed >= self.duration:
                return None
        return self.name, min(self.duration, elapsed) * 60


class PreviewCanvas(QWidget):
    """仮想ピクセルで描画し、ウィンドウでは縦横比を維持する。"""

    advance_requested = Signal()
    choice_requested = Signal(str)

    def __init__(self, width, height, parent=None):
        super().__init__(parent)
        self.virtual_size = (width, height)
        display_units = max((width + 15) // 16, (height + 8) // 9)
        self.display_size = (16 * display_units, 9 * display_units)
        self.setMinimumSize(192, 108)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sprites = {}
        self.animations = {}
        self.now = 0.0
        self.message = None
        self._message_started = 0.0
        self._message_ends = []
        self._message_revealed = False
        self.choices = []
        self.fade = None
        self._buttons = []
        tile = QImage(16, 16, QImage.Format.Format_RGB32)
        tile.fill(QColor("#FFFFFF"))
        painter = QPainter(tile)
        painter.fillRect(8, 0, 8, 8, QColor("#B8C4D1"))
        painter.fillRect(0, 8, 8, 8, QColor("#B8C4D1"))
        painter.end()
        self._tile = tile

    def reset(self):
        self.fade = None
        self.set_message(None)
        self.sprites.clear()
        self.animations.clear()
        self.choices = []
        self._buttons.clear()
        self.now = 0.0
        self.update()

    def set_message(self, text):
        self.message = text
        self._message_started = self.now
        self._message_revealed = False
        self._message_ends.clear()
        if text:
            finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
            encoded = text.encode("utf-16-le")
            previous = offset = 0
            while (boundary := finder.toNextBoundary()) != -1:
                # Qt の UTF-16 オフセットを Python の文字列位置に変換する。
                offset += len(encoded[previous * 2:boundary * 2].decode("utf-16-le"))
                self._message_ends.append(offset)
                previous = boundary

    @property
    def _visible_count(self):
        return max(0, int((self.now - self._message_started) * MESSAGE_CHARACTERS_PER_SECOND))

    @property
    def message_waiting(self):
        return self.message is not None and (
            self._message_revealed or self._visible_count >= len(self._message_ends))

    @property
    def visible_message(self):
        if self.message is None or self.message_waiting:
            return self.message
        count = self._visible_count
        return self.message[:self._message_ends[count - 1]] if count else ""

    def reveal_message(self):
        if self.message is None or self.message_waiting:
            return False
        self._message_revealed = True
        self.update()
        return True

    def render_frame(self):
        """シーンの仮想座標と比率を保ち、16:9 の描画用画像を返す。"""
        width, height = self.virtual_size
        display_width, display_height = self.display_size
        frame = QImage(display_width, display_height, QImage.Format.Format_ARGB32_Premultiplied)
        frame.fill(QColor("#252932"))
        painter = QPainter(frame)
        try:
            painter.save()
            scale = min(display_width / width, display_height / height)
            painter.translate((display_width - width * scale) / 2, (display_height - height * scale) / 2)
            painter.scale(scale, scale)
            painter.setClipRect(QRectF(0, 0, width, height))
            for y in range(0, height, 16):
                for x in range(0, width, 16):
                    painter.drawImage(x, y, self._tile)
            painter.save()
            painter.translate(0, height)
            painter.scale(1, -1)
            # 安定ソートで同じ優先順位のインスタンスを追加順に描画する。
            layers = sorted(self.sprites.items(), key=lambda item: (item[0] is not None, item[1][1].get("priority", 0)))
            for name, (sprite, pose) in layers:
                sprite.paint(painter, pose, self._animation_frames(name),
                             background_size=self.virtual_size if name is None else None)
            painter.restore()
            painter.restore()
            self._draw_input(painter, display_width, display_height)
            if self.fade is not None:
                self._draw_fade(painter, display_width, display_height)
        finally:
            painter.end()
        return frame

    def _animation_frames(self, name):
        return [frame for item in self.animations.values()
                if item.instance == name and (frame := item.frame(self.now)) is not None]

    def _draw_input(self, painter, width, height):
        self._buttons = []
        margin = max(4, width // 32)
        font = QFont(self.font())
        font.setPixelSize(max(10, height // 15))
        painter.setFont(font)
        painter.setPen(QColor("white"))
        if self.message is not None:
            box = QRectF(margin, height * .66, width - 2 * margin, height * .34 - margin)
            painter.fillRect(box, QColor(18, 24, 38, 236))
            flags = Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere | Qt.AlignmentFlag.AlignTop
            painter.save()
            painter.setClipRect(box)
            guide_width = max(40, width / 11)
            guide_height = max(14, height / 13)
            guide = QRectF(box.right() - guide_width - margin / 2,
                           box.bottom() - guide_height - margin / 2, guide_width, guide_height)
            painter.drawText(box.adjusted(margin, margin / 2, -margin, guide.top() - box.bottom() - 2),
                             flags, self.visible_message)
            if self.message_waiting:
                painter.fillRect(guide, QColor("#344969"))
                painter.drawText(guide, Qt.AlignmentFlag.AlignCenter, "Enter")
            painter.restore()
        if self.choices:
            line = min(max(20, height // 8), (height - margin) / len(self.choices))
            top = (height - line * len(self.choices)) / 2
            for index, choice in enumerate(self.choices):
                box = QRectF(width * .15, top + index * line, width * .7, max(1.0, line - 2))
                self._buttons.append((box, choice["id"]))
                painter.fillRect(box, QColor(36, 50, 76, 246))
                painter.save()
                painter.setClipRect(box)
                painter.drawText(box.adjusted(margin, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter,
                                 f"{index + 1}. {choice['text']}")
                painter.restore()

    def _draw_fade(self, painter, width, height):
        color = QColor(*rgba(self.fade["color"]))
        if self.fade["mode"] != "dissolve":
            color.setAlpha(round(color.alpha() * self.fade["opacity"]))
            painter.fillRect(0, 0, width, height, color)
            return
        # 固定の順序行列でピクセルを覆い、同じ時刻の再描画を決定的にする。
        threshold = round(self.fade["progress"] * 16)
        if threshold in (0, 16):
            if threshold:
                painter.fillRect(0, 0, width, height, color)
            return
        mask = QImage(4, 4, QImage.Format.Format_ARGB32_Premultiplied)
        mask.fill(0)
        for index, value in enumerate((0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)):
            if value < threshold:
                mask.setPixelColor(index % 4, index // 4, color)
        painter.drawTiledPixmap(0, 0, width, height, QPixmap.fromImage(mask))

    def _viewport(self):
        width, height = self.display_size
        scale = min(self.width() / width, self.height() / height)
        return QRectF((self.width() - width * scale) / 2, (self.height() - height * scale) / 2,
                      width * scale, height * scale)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("#252932"))
            painter.drawImage(self._viewport(), self.render_frame())
        finally:
            painter.end()

    def mousePressEvent(self, event):
        viewport = self._viewport()
        if event.button() == Qt.MouseButton.LeftButton and viewport.contains(event.position()):
            point = event.position() - viewport.topLeft()
            point *= self.display_size[0] / viewport.width()
            for box, choice in self._buttons:
                if box.contains(point):
                    self.choice_requested.emit(choice)
                    return
            if not self.choices:
                self.advance_requested.emit()

    def keyPressEvent(self, event):
        index = event.key() - Qt.Key.Key_1
        if 0 <= index < min(9, len(self.choices)):
            self.choice_requested.emit(self.choices[index]["id"])
        elif not self.choices and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self.advance_requested.emit()
        else:
            super().keyPressEvent(event)


class PreviewWindow(QWidget):
    """工程 7 のエディタからも呼び出せる、独立した再生ウィンドウ。"""

    def __init__(self, store, token=None, *, snapshot=None, compiled=False,
                 audio_factory=QtAudio, clock=monotonic):
        super().__init__()
        self.store, self.token, self.clock = store, token, clock
        self.engine = None
        self._fixed_snapshot = snapshot
        self._compiled = compiled
        self._snapshot = snapshot if snapshot is not None else self.store.inspect(token)
        self._decoded = {}
        self._issues = []
        self._random = random.Random(0)
        self.audio = audio_factory(self)
        self.timer = QTimer(self, interval=16)
        self.timer.timeout.connect(self._on_timer)
        self.setWindowTitle("EventSceneMaster プレビュー")
        self.resize(900, 680)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.scenes = QComboBox()
        controls.addWidget(self.scenes, 1)
        self.play_button = QPushButton("再生")
        self.play_button.clicked.connect(lambda: self.play())
        controls.addWidget(self.play_button)
        stop = QPushButton("停止")
        stop.clicked.connect(self.stop)
        controls.addWidget(stop)
        self.next_button = QPushButton("次へ")
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.acknowledge)
        controls.addWidget(self.next_button)
        size = self._snapshot["resolution"]
        self.canvas = PreviewCanvas(size["width"], size["height"], self)
        self.canvas.advance_requested.connect(self.acknowledge)
        self.canvas.choice_requested.connect(self.choose)
        layout.addWidget(self.canvas, 1)
        self.input_form = QFormLayout()
        layout.addLayout(self.input_form)
        layout.addWidget(QLabel("再生結果"))
        self.result_text = QPlainTextEdit(readOnly=True)
        self.result_text.setMaximumHeight(110)
        layout.addWidget(self.result_text)
        for item in self._snapshot["scenes"]:
            self.scenes.addItem(item["name"], item["scriptId"])
        self.play_button.setEnabled(self.scenes.count() > 0)
        self.scenes.currentIndexChanged.connect(self._build_inputs)
        self._build_inputs()

    def _build_inputs(self):
        while self.input_form.rowCount():
            self.input_form.removeRow(0)
        self._inputs = {}
        scene = next((item for item in self._snapshot["scenes"]
                      if item["scriptId"] == self.scenes.currentData()), None)
        if scene is None:
            return
        for name, spec in scene["original"].get("gameInputs", {}).items():
            if spec["type"] == "bool":
                control = QComboBox()
                control.addItem("true", True)
                control.addItem("false", False)
                default = spec.get("defaultValue", False)
                control.setCurrentIndex(0 if default else 1)
            else:
                control = QLineEdit(str(spec.get("defaultValue", "")))
                control.setPlaceholderText(spec["type"])
            self._inputs[name] = spec["type"], control
            self.input_form.addRow(str(name), control)

    def _test_values(self):
        values = {}
        for name, (kind, control) in self._inputs.items():
            try:
                if kind == "bool":
                    value = control.currentData()
                else:
                    text = control.text()
                    value = {"int": int, "float": float, "string": str}[kind](text)
            except ValueError as error:
                raise ValueError(f"{name} の試験入力には {kind} 型を指定してください。") from error
            values[name] = value
        return values

    def _sprite(self, asset):
        path = asset["path"]
        if path not in self._decoded:
            try:
                self._decoded[path] = CompositeSprite(asset)
            except (ValueError, KeyError, TypeError, OSError) as error:
                raise PlaybackError("invalid_sprite", f"複合スプライトを読み込めません: {path}: {error}") from error
        return self._decoded[path]

    def _duration(self, asset, animation):
        return self._sprite(asset).duration(animation) if animation is not None else None

    def play(self, script_id=None, inputs=None, *, automatic=True):
        """試験入力で再生する。自動更新を止めて frame に仮想時刻を渡すこともできる。"""
        self.stop()
        self.canvas.reset()
        self.result_text.clear()
        self._issues = []
        self._decoded.clear()
        self._random.seed(0)
        try:
            if inputs is None:
                inputs = self._test_values()
            script_id = script_id or self.scenes.currentData()
            snapshot = self._fixed_snapshot
            if snapshot is None:
                snapshot = self.store.inspect(self.token)
            kind = DocumentKind.ORIGINAL
            if self._compiled:
                kind = DocumentKind.SCENE
                snapshot = {**snapshot, "scenes": [
                    {**scene, "original": load_document(
                        dump_document(compile_scene(scene["original"]), kind), kind)}
                    for scene in snapshot["scenes"]
                ]}
            self.engine = EventRuntime.from_snapshot(self.store, snapshot, emit=self._event,
                                                     media_duration=self._duration, document_kind=kind)
            self.engine.start(script_id, *self.canvas.virtual_size, inputs)
        except (OSError, ValueError) as error:
            self.result_text.setPlainText(str(error))
            return None
        self._started = self.clock()
        result = self.frame(0)
        if result is None and automatic:
            self.timer.start()
        self.canvas.setFocus()
        return result

    def _on_timer(self):
        self.frame(self.clock() - self._started)

    def frame(self, now):
        if self.engine is None:
            return None
        self.canvas.now = now
        result = self.engine.advance(now)
        self.canvas.update()
        if result is not None:
            self.timer.stop()
            self.result_text.setPlainText(json.dumps({**asdict(result), "previewWarnings": self._issues},
                                                     ensure_ascii=False, indent=2))
        return result

    def acknowledge(self):
        if self.canvas.reveal_message():
            return
        if self.engine is not None and self.engine.acknowledge():
            self.frame(self.canvas.now)

    def choose(self, choice):
        if self.engine is not None and self.engine.choose(choice):
            self.frame(self.canvas.now)

    def stop(self):
        self.timer.stop()
        if self.engine and self.engine.result is None:
            self.engine.cancel()
            self.frame(self.canvas.now)

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)

    def _event(self, event):
        canvas = self.canvas
        match event["type"]:
            case "background_changed":
                if event["assetId"] is None:
                    canvas.sprites.pop(None, None)
                else:
                    canvas.sprites[None] = self._sprite(event["asset"]), {}
                canvas.animations = {key: item for key, item in canvas.animations.items() if item.instance is not None}
            case "sprite_shown":
                canvas.sprites[event["instanceName"]] = self._sprite(event["asset"]), event["pose"]
            case "sprite_updated":
                canvas.sprites[event["instanceName"]][1].update(event["pose"])
            case "sprite_removed":
                name = event["instanceName"]
                canvas.sprites.pop(name, None)
                canvas.animations = {key: item for key, item in canvas.animations.items() if item.instance != name}
            case "fade_changed":
                canvas.fade = event["fade"]
            case "message_shown" | "message_cleared":
                canvas.set_message(event.get("text"))
                self.next_button.setEnabled(canvas.message is not None)
            case "choices_shown" | "choices_cleared":
                canvas.choices = event.get("choices", [])
            case "operation_started":
                self._operation_started(event)
            case "operation_ended":
                self._operation_ended(event)

    def _operation_started(self, event):
        operation_id, data = event["operationId"], event["data"]
        if event["kind"] == "audio":
            def finished():
                self.engine.media_finished(operation_id)

            def failed(description):
                self._issues.append(f"音声 {data['assetId']}: {description}")
                self.result_text.setPlainText("\n".join(self._issues))
                finished()
            try:
                self.audio.start(operation_id, data, finished, failed)
            except OSError as error:
                failed(str(error))
        elif event["kind"] == "animation":
            sprite = self._sprite(data["asset"])
            name = data["animationId"]
            duration = sprite.duration(name)
            for key, item in tuple(self.canvas.animations.items()):
                if item.instance == event["target"] and (item.name == name or item.held is not None):
                    self.canvas.animations.pop(key)
            self.canvas.animations[operation_id] = _Animation(
                event["target"], name, event["time"], duration, data["mode"], self._random.uniform(.35, 1.4),
            )

    def _operation_ended(self, event):
        operation_id = event["operationId"]
        if event["kind"] == "audio":
            self.audio.stop(operation_id)
        elif event["kind"] == "animation":
            animation = self.canvas.animations.get(operation_id)
            if animation is not None:
                frame = animation.frame(event["time"])
                animation.held = frame[1] if frame is not None else 0


def run_preview(store, token=None):
    """CLI から独立のプレビューウィンドウを起動する。"""
    app = application()
    window = PreviewWindow(store, token)
    show_in_work_area(window)
    return app.exec()
