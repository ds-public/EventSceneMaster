"""イベントを再生するプレビュー。ゲームの再生ランタイムとは別の、確認用のエミュレーター。"""

from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QRectF, Qt, QTextBoundaryFinder, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .assets import AssetError, AssetLibrary
from .preferences import preferences
from .preview_audio import QtAudio
from .preview_sprites import CompositeSprite
from .runtime import EventRuntime, PlaybackError
from .script import rgba
from .text_conversion import Names
from .theme import application, restore_theme
from .tips import put, put_borders, restore_tips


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
    instance: str
    name: str
    started: float
    duration: float
    loop: bool
    # 終わった後に見せ続けるフレーム
    held: float | None = None

    def frame(self, now):
        if self.held is not None:
            return self.name, self.held
        elapsed = max(0.0, now - self.started)
        if self.loop and self.duration:
            elapsed %= self.duration
        return self.name, min(self.duration, elapsed) * 60


def screen_region(motion, progress, area):
    """画面演出が動いた範囲。隠すときは塗る範囲、見せるときは消す範囲になる。"""
    x, y, width, height = area.getRect()
    path = QPainterPath()

    def middle(rate):
        return QRectF(x + width * (1 - rate) / 2, y + height * (1 - rate) / 2, width * rate, height * rate)
    match motion:
        case "center":
            path.addRect(middle(progress))
        case "edges":
            path.addRect(area)
            inside = QPainterPath()
            inside.addRect(middle(1 - progress))
            path = path.subtracted(inside)
        case "left":
            path.addRect(QRectF(x, y, width * progress, height))
        case "right":
            path.addRect(QRectF(x + width * (1 - progress), y, width * progress, height))
        case "top":
            path.addRect(QRectF(x, y, width, height * progress))
        case "bottom":
            path.addRect(QRectF(x, y + height * (1 - progress), width, height * progress))
    return path


def paint_screen(painter, screen, area):
    """画面演出の状態（color、motion、direction、progress）を描く。"""
    color, progress = QColor(*rgba(screen["color"])), screen["progress"]
    if screen["motion"] == "uniform":
        color.setAlphaF(color.alphaF() * (progress if screen["direction"] == "hide" else 1 - progress))
        painter.fillRect(area, color)
        return
    path = screen_region(screen["motion"], progress, area)
    if screen["direction"] == "show":
        whole = QPainterPath()
        whole.addRect(area)
        path = whole.subtracted(path)
    painter.fillPath(path, color)


class PreviewCanvas(QWidget):
    """仮想ピクセルで描画し、ウィンドウでは縦横比を維持する。"""

    advance_requested = Signal()
    choice_requested = Signal(int)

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
        self.speaker = ""
        self.choices = []
        self.screen = None
        self._buttons = []
        tile = QImage(16, 16, QImage.Format.Format_RGB32)
        tile.fill(QColor("#FFFFFF"))
        painter = QPainter(tile)
        painter.fillRect(8, 0, 8, 8, QColor("#B8C4D1"))
        painter.fillRect(0, 8, 8, 8, QColor("#B8C4D1"))
        painter.end()
        self._tile = tile

    def reset(self):
        self.screen = None
        self.set_prompt(None)
        self.sprites.clear()
        self.animations.clear()
        self._buttons.clear()
        self.now = 0.0
        self.update()

    def set_prompt(self, prompt):
        """メッセージか選択肢。prompt は speaker、text、choices（選択肢でなければ None）を持つ。"""
        prompt = prompt or {"speaker": "", "text": None, "choices": None}
        self.speaker, self.choices = prompt["speaker"], prompt["choices"] or []
        self._set_message(prompt["text"] if prompt["text"] or not self.choices else None)

    def _set_message(self, text):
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
            for name, (sprite, pose) in sorted(self.sprites.items(), key=lambda item: item[1][1]["priority"]):
                sprite.paint(painter, pose, self._animation_frames(name))
            painter.restore()
            painter.restore()
            self._draw_input(painter, display_width, display_height)
            if self.screen is not None:
                paint_screen(painter, self.screen, QRectF(0, 0, display_width, display_height))
        finally:
            painter.end()
        return frame

    def _animation_frames(self, name):
        return [frame for item in self.animations.values()
                if item.instance == name for frame in (item.frame(self.now),)]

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
            if self.speaker:
                name_width = min(width - 2 * margin, painter.fontMetrics().horizontalAdvance(self.speaker) + 2 * margin)
                name_height = painter.fontMetrics().height() + 4
                name_box = QRectF(margin, box.top() - name_height, name_width, name_height)
                painter.fillRect(name_box, QColor(40, 56, 88, 246))
                painter.drawText(name_box, Qt.AlignmentFlag.AlignCenter, self.speaker)
            flags = Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere | Qt.AlignmentFlag.AlignTop
            painter.save()
            painter.setClipRect(box)
            guide_width = max(40, width / 11)
            guide_height = max(14, height / 13)
            guide = QRectF(box.right() - guide_width - margin / 2,
                           box.bottom() - guide_height - margin / 2, guide_width, guide_height)
            painter.drawText(box.adjusted(margin, margin / 2, -margin, guide.top() - box.bottom() - 2),
                             flags, self.visible_message)
            if self.message_waiting and not self.choices:
                painter.fillRect(guide, QColor("#344969"))
                painter.drawText(guide, Qt.AlignmentFlag.AlignCenter, "Enter")
            painter.restore()
        if self.choices:
            # 問いかけの文があれば、その上に収める
            room = height * (.64 if self.message is not None else 1)
            line = min(max(20, height // 8), (room - margin) / len(self.choices))
            top = (room - line * len(self.choices)) / 2
            for index, choice in enumerate(self.choices):
                box = QRectF(width * .15, top + index * line, width * .7, max(1.0, line - 2))
                self._buttons.append((box, index))
                painter.fillRect(box, QColor(36, 50, 76, 246))
                painter.save()
                painter.setClipRect(box)
                painter.drawText(box.adjusted(margin, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter,
                                 f"{index + 1}. {choice['text']}")
                painter.restore()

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
            self.choice_requested.emit(index)
        elif not self.choices and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self.advance_requested.emit()
        else:
            super().keyPressEvent(event)


class ValueTable(QWidget):
    """ゲームから渡される値の代わりに使う、名前と値の表。"""

    changed = Signal(dict)

    def __init__(self, values):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("外部の値（台詞の %名前% に入る）"))
        self.table = put(QTableWidget(0, 2), "ダブルクリックすると、名前と値を変えられます")
        self.table.setHorizontalHeaderLabels(["名前", "値"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        layout.addWidget(self.table)
        self.notice = QLabel(wordWrap=True)
        self.notice.setStyleSheet("color: #D9534F;")
        layout.addWidget(self.notice)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        for text, action, tip in (("追加", self.add, "名前と値の組を加えます"), ("削除", self.remove, "選んでいる組を消します")):
            button = put(QPushButton(text), tip)
            button.clicked.connect(lambda _, run=action: run())
            buttons.addWidget(button)
        buttons.addStretch()
        for pair in values.items():
            self._append(*pair)
        self.table.itemChanged.connect(lambda _: self._edited())
        self._edited(quiet=True)

    def _append(self, name, value):
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column, text in enumerate((name, value)):
            self.table.setItem(row, column, QTableWidgetItem(text))

    def add(self):
        names = self.values()
        number = next(index for index in range(1, len(names) + 2) if f"名前{index}" not in names)
        self.table.blockSignals(True)
        self._append(f"名前{number}", "")
        self.table.blockSignals(False)
        self.table.editItem(self.table.item(self.table.rowCount() - 1, 0))
        self._edited()

    def remove(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())
            self._edited()

    def _pairs(self):
        # 行を足している途中は、項目がまだない
        return [tuple(item.text() if item else "" for item in (self.table.item(row, 0), self.table.item(row, 1)))
                for row in range(self.table.rowCount())]

    def values(self):
        return {name: value for name, value in self._pairs() if name.strip() and "%" not in name}

    def _edited(self, quiet=False):
        names = [name for name, _ in self._pairs()]
        self.notice.setText("名前は、空にせず、% を含めないでください" if any(not name.strip() or "%" in name for name in names) else
                            "同じ名前があります。下のものを使います" if len(set(names)) < len(names) else "")
        self.notice.setVisible(bool(self.notice.text()))
        if not quiet:
            self.changed.emit(self.values())


class PreviewWindow(QWidget):
    """スクリプトを選んで再生する画面。snapshot を渡すと、保存前の内容を再生する。"""

    # 再生を止めた問題の場所（スクリプトの ID、行）
    failed = Signal(str, int)
    values_changed = Signal(dict)

    def __init__(self, store, token=None, *, snapshot=None, names=None, audio_factory=QtAudio, clock=monotonic):
        super().__init__()
        self.store, self.token, self.clock = store, token, clock
        self.names = names or Names()
        self.engine = None
        self._fixed_snapshot = snapshot
        self._snapshot = snapshot if snapshot is not None else self.store.inspect(token)
        self._library = None
        self._decoded = {}
        self._issues = []
        self.audio = audio_factory(self)
        self.timer = QTimer(self, interval=16)
        self.timer.timeout.connect(self._on_timer)
        self.setWindowTitle("EventSceneMaster プレビュー")
        self.resize(1120, 640)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.scripts = put(QComboBox(), "再生するスクリプト。イベントの起点が先に並びます")
        controls.addWidget(self.scripts, 1)
        self.play_button = put(QPushButton("再生"), "選んだスクリプトを、先頭から再生します", "スクリプトがありません")
        self.play_button.clicked.connect(lambda: self.play())
        controls.addWidget(self.play_button)
        stop = put(QPushButton("停止"), "再生をやめて、画面を片付けます")
        stop.clicked.connect(self.stop)
        controls.addWidget(stop)
        self.next_button = put(QPushButton("次へ"), "メッセージを送ります。画面のクリック、Enter、Space でも送れます", "メッセージを表示していません")
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.acknowledge)
        controls.addWidget(self.next_button)
        size = self._snapshot["resolution"]
        self.canvas = PreviewCanvas(size["width"], size["height"], self)
        self.canvas.advance_requested.connect(self.acknowledge)
        self.canvas.choice_requested.connect(self.choose)
        self.values = ValueTable(self._snapshot["shared"]["previewValues"])
        self.values.changed.connect(self.values_changed)
        split = QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(self.values)
        split.setStretchFactor(0, 1)
        split.setSizes([860, 240])
        put_borders(split)
        layout.addWidget(split, 1)
        self.result_text = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.result_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.result_text)
        events = self._snapshot["shared"]["events"]
        for entry in sorted(self._snapshot["scripts"], key=lambda item: item["scriptId"] not in events):
            self.scripts.addItem(entry["scriptId"], entry["scriptId"])
        self.play_button.setEnabled(self.scripts.count() > 0)

    def _sprite(self, asset_id):
        if asset_id not in self._decoded:
            try:
                self._decoded[asset_id] = CompositeSprite(self._library.file(asset_id))
            except AssetError as error:
                raise PlaybackError(error.code, str(error)) from error
            except (ValueError, KeyError, TypeError, OSError) as error:
                raise PlaybackError("invalid_sprite", f"素材「{asset_id}」を読み込めません: {error}") from error
        return self._decoded[asset_id]

    def play(self, script_id=None, inputs=None, *, automatic=True):
        """再生する。自動更新を止めて frame に仮想時刻を渡すこともできる。"""
        self.stop()
        self.canvas.reset()
        self._issues = []
        self._decoded.clear()
        self._show("再生中")
        try:
            snapshot = self._fixed_snapshot or self.store.inspect(self.token)
        except (OSError, ValueError) as error:
            self._show(str(error))
            return None
        self._library = AssetLibrary(self.store.root, snapshot["shared"])
        self.engine = EventRuntime([entry["script"] for entry in snapshot["scripts"]], snapshot["shared"], emit=self._event,
                                   duration=lambda asset, animation: self._sprite(asset).duration(animation),
                                   inputs=self.values.values() if inputs is None else inputs)
        self._first = script_id or self.scripts.currentData()
        self.engine.start(self._first, *self.canvas.virtual_size)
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
            self._show_result(result)
        return result

    def _show(self, text):
        self.result_text.setText("\n".join([text, *self._issues]))

    def _show_result(self, result):
        issue = result.error
        if issue is None:
            self._show({"completed": "イベントが終わりました", "cancelled": "停止しました"}[result.status])
            return
        place = f"{issue.script} の {issue.row + 1} 行目（{self.names.command(issue.command)}）" if issue.row is not None else ""
        calls = f"　呼び出し元: {' → '.join(issue.calls)}" if issue.calls else ""
        events = self._snapshot["shared"]["events"]
        hint = f"\n「{self._first}」はイベントの起点ではありません。起点から再生すると、続けて実行されます" if events and self._first not in events else ""
        self._show(f"エラーで止まりました: {issue.message}\n{place}{calls}{hint}")
        if issue.row is not None:
            self.failed.emit(issue.script, issue.row)

    def acknowledge(self):
        if self.canvas.reveal_message():
            return
        if self.engine is not None and self.engine.acknowledge():
            self.frame(self.canvas.now)

    def choose(self, index):
        if self.engine is not None and self.engine.choose(index):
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
            case "sprite_shown":
                canvas.sprites[event["instance"]] = self._sprite(event["asset"]), event["pose"]
            case "sprite_updated":
                canvas.sprites[event["instance"]][1].update(event["pose"])
            case "sprite_removed":
                canvas.sprites.pop(event["instance"], None)
                canvas.animations = {key: item for key, item in canvas.animations.items() if item.instance != event["instance"]}
            case "screen":
                canvas.screen = event["screen"]
            case "prompt":
                canvas.set_prompt(event["prompt"])
                self.next_button.setEnabled(event["prompt"] is not None and event["prompt"]["choices"] is None)
            case "started":
                self._started_operation(event)
            case "volume":
                self.audio.set_gain(event["id"], event["gain"])
            case "ended":
                self._ended_operation(event)

    def _started_operation(self, event):
        operation_id, data = event["id"], event["data"]
        if event["kind"] in ("bgm", "se"):
            engine = self.engine

            def finished():
                engine.media_finished(operation_id)

            def failed(description):
                # 音が鳴らなくても、イベントの確認は続けられるようにする
                self._issues.append(f"音声「{data['asset']}」を再生できません: {description}")
                self._show("再生中")
                finished()
            try:
                self.audio.start(operation_id, self._library.file(data["asset"]), data, finished, failed)
            except (AssetError, OSError) as error:
                failed(str(error))
        elif event["kind"] == "animation":
            animations = self.canvas.animations
            for key, item in tuple(animations.items()):
                if item.instance == data["instance"] and (item.name == data["animation"] or item.held is not None):
                    del animations[key]
            animations[operation_id] = _Animation(data["instance"], data["animation"], event["time"], data["length"], data["loop"])

    def _ended_operation(self, event):
        if event["kind"] in ("bgm", "se"):
            self.audio.stop(event["id"])
        elif event["id"] in self.canvas.animations:
            animation = self.canvas.animations[event["id"]]
            animation.held = animation.frame(event["time"])[1]


def run_preview(store, token=None):
    """CLI から独立のプレビューウィンドウを起動する。"""
    app = application()
    settings = preferences()
    restore_theme(settings)
    restore_tips(settings)
    window = PreviewWindow(store, token)
    show_in_work_area(window)
    return app.exec()
