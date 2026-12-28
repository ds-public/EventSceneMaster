"""イベントを再生するプレビュー。ゲームの再生ランタイムとは別の、確認用のエミュレーター。"""

from math import cos, floor, hypot, pi, sin
from time import monotonic

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTextBoundaryFinder, QTimer, Signal
from PySide6.QtGui import (
    QBitmap, QColor, QCursor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPolygonF, QRadialGradient, QRegion,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QPushButton, QSplitter, QVBoxLayout, QWidget,
)

from .assets import AssetError, AssetLibrary
from .hud import default_styles, styles
from .particles import Emissions, read_asset
from .preferences import preferences
from .preview_audio import QtAudio
from .preview_debug import DebugPanel
from .preview_variables import VariablePanel
from .runtime import EventRuntime, PlaybackError
from .script import BREAKS, breakpoints, effect_values, rgba
from .text_conversion import Names
from .theme import application, restore_theme
from .tips import put, put_borders, put_choice, restore_tips


MESSAGE_CHARACTERS_PER_SECOND = 30
WINDOW_EDGE_MARGIN = 8
# 表示タイプ。0 は、縦横比を保って表示領域いっぱいに広げる
ZOOMS = {0: "全体", 1: "1倍", 2: "2倍", 3: "3倍", 4: "4倍"}
OUTLINE, OUTLINE_EDGE = "#FFD400", "#000000"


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


def paint_screen(painter, screen, area):
    """画面演出の状態（color、motion、shape、gradient、direction、progress）を描く。"""
    screen = effect_values(screen)
    color, progress, motion, show = QColor(*rgba(screen["color"])), screen["progress"], screen["motion"], screen["direction"] == "show"
    painter.save()
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    if motion == "uniform":
        color.setAlphaF(color.alphaF() * (1 - progress if show else progress))
        painter.fillRect(area, color)
    else:
        # 「外側から」は、「中央から」の逆回しで、塗る側と透明な側を入れ替えたもの
        reverse = motion == "edges"
        clear = QColor(color)
        clear.setAlpha(0)
        colors = (color, clear) if show == reverse else (clear, color)
        if motion in ("center", "edges"):
            rate = 1 - progress if reverse else progress
            if screen["shape"] == "rectangle":
                _paint_rectangle(painter, area, rate, screen["gradient"], *colors)
            else:
                _paint_ellipse(painter, area, rate, screen["gradient"], *colors, screen["shape"] == "circle")
        else:
            _paint_side(painter, area, motion, progress, screen["gradient"], *colors)
    painter.restore()


def _ramp(gradient, inner, outer):
    gradient.setColorAt(0, inner)
    gradient.setColorAt(1, outer)
    return gradient


def _paint_side(painter, area, motion, progress, width, inner, outer):
    """1 つの辺から広がる範囲を inner で、残りを outer で塗る。境目は width の幅で少しずつ変える。"""
    x, y, wide, high = area.getRect()
    # 初めは境目の全体が画面の手前に、終わりは画面の先に出るまで動かす
    reach = progress * ((wide if motion in ("left", "right") else high) + width)
    start, step = {"left": (QPointF(x, y), QPointF(1, 0)), "right": (QPointF(x + wide, y), QPointF(-1, 0)),
                   "top": (QPointF(x, y), QPointF(0, 1)), "bottom": (QPointF(x, y + high), QPointF(0, -1))}[motion]
    if width:
        painter.fillRect(area, _ramp(QLinearGradient(start + step * (reach - width), start + step * reach), inner, outer))
        return
    parts = {"left": QRectF(x, y, reach, high), "right": QRectF(x + wide - reach, y, reach, high),
             "top": QRectF(x, y, wide, reach), "bottom": QRectF(x, y + high - reach, wide, reach)}
    _paint_split(painter, area, parts[motion], inner, outer)


def _paint_split(painter, area, part, inner, outer):
    """四角の part の中を inner で、外を outer で塗る。"""
    inside, whole = QPainterPath(), QPainterPath()
    inside.addRect(part)
    whole.addRect(area)
    painter.fillPath(inside, inner)
    painter.fillPath(whole.subtracted(inside), outer)


def _paint_rectangle(painter, area, rate, width, inner, outer):
    """中央の四角。境目の幅は、上下左右で同じにする。"""
    half, tall = (area.width() / 2 + width) * rate, (area.height() / 2 + width) * rate
    middle = area.center()
    whole = QRectF(middle.x() - half, middle.y() - tall, half * 2, tall * 2)
    if not width or not rate:
        _paint_split(painter, area, whole, inner, outer)
        return
    around, frame = QPainterPath(), QPainterPath()
    around.addRect(area)
    frame.addRect(whole)
    painter.fillPath(around.subtracted(frame), outer)
    # 四角が境目より小さい間は、中心まで境目の途中の色にする
    depth = min(width, half, tall)
    core = whole.adjusted(depth, depth, -depth, -depth)
    painter.fillRect(core, inner)
    corners = [(whole.topLeft(), core.topLeft()), (whole.topRight(), core.topRight()),
               (whole.bottomRight(), core.bottomRight()), (whole.bottomLeft(), core.bottomLeft())]
    for index, step in enumerate((QPointF(0, 1), QPointF(-1, 0), QPointF(0, -1), QPointF(1, 0))):
        (first, first_core), (second, second_core) = corners[index], corners[(index + 1) % 4]
        side = QPainterPath()
        side.addPolygon(QPolygonF([first, second, second_core, first_core]))
        painter.fillPath(side, _ramp(QLinearGradient(first + step * width, first), inner, outer))


def _paint_ellipse(painter, area, rate, width, inner, outer, circle):
    """中央の真円か、画面の縦横比に合わせた楕円。楕円の境目の幅は、横方向の長さとする。"""
    squash = 1 if circle else area.height() / area.width()
    # 終わりに四隅まで届く半径
    radius = (hypot(area.width() / 2, area.height() / 2 / squash) + width) * rate
    painter.translate(area.center())
    painter.scale(1, squash)
    whole = QRectF(-area.width() / 2, -area.height() / 2 / squash, area.width(), area.height() / squash)
    if width and radius:
        gradient = QRadialGradient(QPointF(0, 0), radius)
        if radius > width:
            gradient.setColorAt(0, inner)
            gradient.setColorAt(1 - width / radius, inner)
        else:
            # 円が境目より小さい間は、中心も境目の途中の色にする
            middle, part = QColor(inner), radius / width
            middle.setAlphaF(inner.alphaF() * part + outer.alphaF() * (1 - part))
            gradient.setColorAt(0, middle)
        gradient.setColorAt(1, outer)
        painter.fillRect(whole, gradient)
        return
    inside, around = QPainterPath(), QPainterPath()
    inside.addEllipse(QPointF(0, 0), radius, radius)
    around.addRect(whole)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillPath(inside if inner.alpha() else around.subtracted(inside), inner if inner.alpha() else outer)


def outlined(image, thickness):
    """絵の外側を囲む太い線。どの背景でも見えるよう、外側に黒い縁を付ける。絵がなければ None。"""
    if QRegion(QBitmap.fromImage(image.createAlphaMask())).isEmpty():
        return None
    # 影などの半透明の部分も、中に線の色が残らないよう、不透明に近づける
    for _ in range(5):
        copy = QImage(image)
        painter = QPainter(image)
        painter.drawImage(0, 0, copy)
        painter.end()
    result = QImage(image.size(), QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(0)
    painter, modes = QPainter(result), QPainter.CompositionMode
    for color, reach in ((OUTLINE_EDGE, thickness + max(1, thickness // 2)), (OUTLINE, thickness)):
        shape = QImage(image)
        filler = QPainter(shape)
        filler.setCompositionMode(modes.CompositionMode_SourceIn)
        filler.fillRect(shape.rect(), QColor(color))
        filler.end()
        # 細い絵でも線との間に隙間ができないよう、内側から順にずらして重ねる
        for radius in range(1, reach + 1):
            for step in range(16):
                painter.drawImage(round(cos(step * pi / 8) * radius), round(sin(step * pi / 8) * radius), shape)
    painter.setCompositionMode(modes.CompositionMode_DestinationOut)
    painter.drawImage(0, 0, image)
    painter.end()
    if QRegion(QBitmap.fromImage(result.createAlphaMask())).isEmpty():
        # 背景のように画面を埋める絵では、線が画面の外に出るため、縁の内側に引く
        edge = thickness + max(1, thickness // 2)
        painter = QPainter(result)
        for color, start, stop in ((OUTLINE, 0, thickness), (OUTLINE_EDGE, thickness, edge)):
            painter.setPen(QColor(color))
            for inset in range(start, stop):
                painter.drawRect(result.rect().adjusted(inset, inset, -inset - 1, -inset - 1))
        painter.end()
    return result


def _blended(color, other, rate):
    """color を other に rate だけ近づけた色。不透明度は color のまま。"""
    return QColor(*(round(first + (second - first) * rate) for first, second in zip(color.getRgb()[:3], other.getRgb()[:3])), color.alpha())


class PreviewCanvas(QWidget):
    """仮想ピクセルで描画し、縦横比を保って中央に示す。余った領域は黒く塗る。"""

    advance_requested = Signal()
    choice_requested = Signal(int)
    # 表示領域の広さか、画面の拡大率が変わった
    resized = Signal()

    def __init__(self, width, height, parent=None):
        super().__init__(parent)
        self.virtual_size = (width, height)
        # HUD のスタイルと、メッセージウィンドウと選択肢で使う番号
        self.hud = default_styles({"width": width, "height": height})
        self.hud_style = {"message": 0, "choices": 0}
        self.zoom = 0
        self.outline = None
        self.setMinimumSize(192, 108)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sprites = {}
        self.motions = {}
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
        self.screen = self.outline = None
        self.set_prompt(None)
        self.sprites.clear()
        self.motions.clear()
        self._buttons.clear()
        self.now = 0.0
        self.update()

    def set_prompt(self, prompt):
        """メッセージか選択肢。prompt は speaker、text、choices（選択肢でなければ None）と、スタイルの番号を持つ。"""
        prompt = prompt or {"speaker": "", "text": None, "choices": None, "messageStyle": 0, "choiceStyle": 0}
        self.hud_style = {"message": prompt["messageStyle"], "choices": prompt["choiceStyle"]}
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

    def highlight(self, name):
        """インスタンスの、今の姿を太い線で囲む。None なら囲みを消す。見える部分がなければ False を返す。"""
        self.outline = None
        if name in self.sprites:
            width, height = self.virtual_size
            image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            painter.translate(0, height)
            painter.scale(1, -1)
            sprite, pose = self.sprites[name]
            sprite.paint(painter, pose, self.motions.get(name), self.now)
            painter.end()
            self.outline = outlined(image, max(2, height // 120))
        self.update()
        return self.outline is not None

    def render_frame(self):
        """仮想画面と同じ大きさの画像を返す。"""
        width, height = self.virtual_size
        frame = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(frame)
        try:
            painter.save()
            for y in range(0, height, 16):
                for x in range(0, width, 16):
                    painter.drawImage(x, y, self._tile)
            painter.save()
            painter.translate(0, height)
            painter.scale(1, -1)
            # 安定ソートで同じ優先順位のインスタンスを追加順に描画する。
            for name, (sprite, pose) in sorted(self.sprites.items(), key=lambda item: item[1][1]["priority"]):
                sprite.paint(painter, pose, self.motions.get(name), self.now)
            painter.restore()
            painter.restore()
            self._draw_input(painter)
            if self.screen is not None:
                paint_screen(painter, self.screen, QRectF(0, 0, width, height))
            if self.outline is not None:
                painter.drawImage(0, 0, self.outline)
        finally:
            painter.end()
        return frame

    def _draw_input(self, painter):
        """メッセージウィンドウと選択肢を、HUD のスタイルで描く。"""
        self._buttons = []
        for kind, draw in (("message", self._draw_message if self.message is not None else None),
                           ("choices", self._draw_choices if self.choices else None)):
            if draw is None:
                continue
            style = self.hud[kind][self.hud_style[kind]]
            font = QFont(self.font())
            font.setPixelSize(style["fontSize"])
            painter.save()
            painter.setFont(font)
            painter.setPen(QColor(*rgba(style["textColor"])))
            draw(painter, QRectF(*(style[name] for name in ("x", "y", "width", "height"))), style)
            painter.restore()

    def _draw_message(self, painter, box, style):
        size, back = style["fontSize"], QColor(*rgba(style["color"]))
        margin = max(4, size * 5 / 6)
        painter.fillRect(box, back)
        if self.speaker:
            metrics = painter.fontMetrics()
            high = metrics.height() + 4
            # 上に余地がなければ、ウィンドウの下に付ける
            place = QRectF(box.x(), box.top() - high if box.top() >= high else box.bottom(),
                           min(box.width(), metrics.horizontalAdvance(self.speaker) + 2 * margin), high)
            painter.fillRect(place, _blended(back, painter.pen().color(), .12))
            painter.drawText(place, Qt.AlignmentFlag.AlignCenter, self.speaker)
        painter.setClipRect(box)
        guide = QRectF(0, 0, size * 2.5, size * 7 / 6)
        guide.moveBottomRight(box.bottomRight() - QPointF(margin, margin) / 2)
        flags = Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere | Qt.AlignmentFlag.AlignTop
        painter.drawText(box.adjusted(margin, margin / 2, -margin, -margin / 2), flags, self.visible_message)
        if self.message_waiting and not self.choices:
            painter.fillRect(guide, QColor("#344969"))
            painter.setPen(QColor("white"))
            painter.drawText(guide, Qt.AlignmentFlag.AlignCenter, "Enter")

    def _draw_choices(self, painter, area, style):
        """範囲の上から並べる。収まらなければ、1 つずつの高さを縮める。"""
        size, back = style["fontSize"], QColor(*rgba(style["color"]))
        line = min(max(20, size * 15 / 8), area.height() / len(self.choices))
        for index, choice in enumerate(self.choices):
            box = QRectF(area.x(), area.y() + index * line, area.width(), max(1.0, line - 2))
            self._buttons.append((box, index))
            painter.fillRect(box, back)
            painter.save()
            painter.setClipRect(box)
            painter.drawText(box.adjusted(max(4, size * 5 / 6), 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, f"{index + 1}. {choice['text']}")
            painter.restore()

    def _viewport(self):
        """絵を置く範囲。倍率は、Windows の拡大率によらず、モニターのピクセルを単位とする。"""
        (width, height), ratio = self.virtual_size, self.devicePixelRatioF()
        scale = self.zoom / ratio if self.zoom else min(self.width() / width, self.height() / height)
        width, height = width * scale, height * scale
        return QRectF(round((self.width() - width) / 2 * ratio) / ratio, round((self.height() - height) / 2 * ratio) / ratio,
                      width, height)

    def largest_zoom(self):
        """表示領域に収まる、最大の整数の倍率。等倍も収まらなければ 0。"""
        (width, height), ratio = self.virtual_size, self.devicePixelRatioF()
        return floor(min(self.width() * ratio / width, self.height() * ratio / height) + 1e-6)

    def event(self, event):
        found = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.DevicePixelRatioChange):
            self.resized.emit()
        return found

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("black"))
            painter.drawImage(self._viewport(), self.render_frame())
        finally:
            painter.end()

    def mousePressEvent(self, event):
        viewport = self._viewport()
        if event.button() == Qt.MouseButton.LeftButton and viewport.contains(event.position()):
            point = event.position() - viewport.topLeft()
            point *= self.virtual_size[0] / viewport.width()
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


class PreviewWindow(QWidget):
    """スクリプトを選んで再生する画面。snapshot を渡すと、保存前の内容を再生する。

    parent を渡すと、その画面より常に手前に表示する。
    """

    # 再生を止めた問題の場所（スクリプトの ID、行）
    failed = Signal(str, int)
    zoom_changed = Signal(int)
    pause_changed = Signal(bool)
    # 編集画面で開いてほしい、実行中の場所（スクリプトの ID、行）
    locate_requested = Signal(str, int)
    # ブレークポイントで止まった場所（スクリプトの ID、行）
    broke = Signal(str, int)

    def __init__(self, store, token=None, *, snapshot=None, names=None, audio_factory=QtAudio, clock=monotonic, parent=None, zoom=0):
        super().__init__(parent, Qt.WindowType.Window)
        self.store, self.token, self.clock = store, token, clock
        self.names = names or Names()
        self.engine = None
        self.paused = self._automatic = False
        self._fixed_snapshot = snapshot
        self._snapshot = snapshot if snapshot is not None else self.store.inspect(token)
        self._library = None
        self._decoded = {}
        self._assets = {}
        self._issues = []
        # 編集画面から受け取ったブレークポイント。なければ、再生する内容のものを使う
        self._breaks = None
        # 再生したスクリプトの一覧。編集画面が、実行中の行を探すために使う
        self.playing = ()
        self.audio = audio_factory(self)
        self.timer = QTimer(self, interval=16)
        self.timer.timeout.connect(self._on_timer)
        self.setWindowTitle("EventSceneMaster プレビュー")
        self.resize(1200, 760)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.scripts = put(QComboBox(), "再生するスクリプト。イベントの起点が先に並びます")
        controls.addWidget(self.scripts, 1)
        self.play_button = put(QPushButton("再生"), "選んだスクリプトを、先頭から再生します", "スクリプトがありません")
        self.play_button.clicked.connect(lambda: self.play())
        controls.addWidget(self.play_button)
        self.pause_button = put(QPushButton("一時停止"), "動きと音を、その場で止めます。もう一度押すと続けます", "再生していません")
        self.pause_button.clicked.connect(lambda: self.pause(not self.paused))
        controls.addWidget(self.pause_button)
        stop = put(QPushButton("停止"), "再生をやめて、画面を片付けます")
        stop.clicked.connect(self.stop)
        controls.addWidget(stop)
        self.next_button = put(QPushButton("次へ"), "メッセージを送ります。画面のクリック、Enter、Space でも送れます", "メッセージを表示していません")
        self.next_button.clicked.connect(self.acknowledge)
        controls.addWidget(self.next_button)
        controls.addSpacing(12)
        controls.addWidget(QLabel("表示"))
        self.zooms = QComboBox()
        for value, label in ZOOMS.items():
            self.zooms.addItem(label, value)
        put_choice(self.zooms, "イベントの画面の大きさ。「全体」は、縦横比を保って、できるだけ大きく示します")
        self.zooms.activated.connect(lambda _: self._choose_zoom(self.zooms.currentData()))
        controls.addWidget(self.zooms)
        size = self._snapshot["shared"]["resolution"]
        self.canvas = PreviewCanvas(size["width"], size["height"], self)
        self.canvas.advance_requested.connect(self.acknowledge)
        self.canvas.choice_requested.connect(self.choose)
        self.variables = VariablePanel(self._snapshot["shared"]["variables"])
        self.variables.edited.connect(self._change_variable)
        self.debug = DebugPanel()
        self.debug.picked.connect(self._pick)
        self.debug.locate_requested.connect(lambda: self.locate_requested.emit(*self._place()[:2]))
        side = QSplitter(Qt.Orientation.Vertical)
        side.addWidget(self.debug)
        side.addWidget(self.variables)
        side.setSizes([400, 260])
        put_borders(side)
        split = QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 300])
        put_borders(split)
        self._zoom = zoom if zoom in ZOOMS else 0
        self.canvas.resized.connect(self._fit_zoom)
        self._fit_zoom()
        layout.addWidget(split, 1)
        self.result_text = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.result_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.result_text)
        events = self._snapshot["shared"]["events"]
        for entry in sorted(self._snapshot["scripts"], key=lambda item: item["scriptId"] not in events):
            self.scripts.addItem(entry["scriptId"], entry["scriptId"])
        self.play_button.setEnabled(self.scripts.count() > 0)
        self._show_controls()

    @property
    def running(self):
        return self.engine is not None and self.engine.result is None

    # --- 表示 ---

    def _choose_zoom(self, zoom):
        self._zoom = zoom
        self._fit_zoom()
        self.zoom_changed.emit(zoom)

    def _fit_zoom(self):
        """収まらない倍率を選べなくする。選んでいた倍率が収まらない間は、収まる最大の倍率で示す。"""
        largest = self.canvas.largest_zoom()
        for index, value in enumerate(ZOOMS):
            fits = value <= largest
            self.zooms.model().item(index).setEnabled(fits)
            self.zooms.setItemData(index, None if fits else "表示領域に収まりません。ウィンドウを広げると選べます", Qt.ItemDataRole.ToolTipRole)
        self.canvas.zoom = min(self._zoom, largest)
        self.zooms.setCurrentIndex(self.zooms.findData(self.canvas.zoom))
        self.canvas.update()

    def _show_controls(self):
        """再生の状態に合わせて、使えるボタンを決める。"""
        prompt = self.engine.prompt if self.running else None
        self.pause_button.setEnabled(self.running)
        self.pause_button.setText("続ける" if self.paused else "一時停止")
        self.next_button.setProperty("tipsReason", "一時停止しています" if self.paused else "メッセージを表示していません")
        self.next_button.setEnabled(prompt is not None and prompt["choices"] is None and not self.paused)
        attached = self.parent() is not None
        self.debug.locate.setProperty("tipsReason", "一時停止すると使えます" if attached else "編集画面から開いたときだけ使えます")
        self.debug.locate.setEnabled(attached and self.paused and self._place()[1] is not None)

    def _place(self):
        """今の行（スクリプトの ID、行、命令）。最後に始めた行か、ブレークポイントで止まった行。"""
        if not self.running:
            return "", None, ""
        if self.engine.broken is not None:
            script, row, _ = self.engine.broken
            return script, row, self.engine.scripts[script]["rows"][row]["command"]
        return self.engine.current or ("", None, "")

    def _show_debug(self):
        script, row, command = self._place()
        bgm, text = self.engine.bgm if self.running else None, ""
        if bgm is not None:
            text = f"{bgm['asset']}（音量 {round(bgm['volume'] * bgm['gain'] * 100)}%{'、フェード中' if bgm['fade'] else ''}）"
        self.debug.show_lines(**{"スクリプト": script, "行": f"{row + 1} 行目" if row is not None else "",
                                 "命令": self.names.command(command) if command else "",
                                 "呼び出し元": " → ".join(self.engine.calls) if self.running else "", "BGM": text})

    def _show_variables(self):
        if self.engine is not None:
            places = {name: f"{row + 1} 行目（{script}）" for name, (script, row) in self.engine.places.items()}
            self.variables.show_values(self.engine.externals, self.engine.working, places, self.running and self.paused)

    def _change_variable(self, name, value):
        """一時停止中に書き換えた値を、この再生だけで使う。"""
        if self.running and self.paused:
            self.engine.change(name, value)

    def _show_instances(self):
        self.debug.show_instances([(name, self._assets[name], sprite.LABEL)
                                   for name, (sprite, _) in self.canvas.sprites.items()])

    # --- 一時停止 ---

    def pause(self, on=True):
        if on == self.paused or on and not self.running:
            return
        self.paused = on
        self.audio.set_paused(on)
        if on:
            self.timer.stop()
        else:
            self.debug.release()
            self.canvas.highlight(None)
            self._started = self.clock() - self.canvas.now
            if self.running:
                if self._automatic:
                    self.timer.start()
                self.canvas.setFocus()
        self._show_progress()
        self._show_controls()
        self._show_variables()
        self.pause_changed.emit(on)
        if not on and self.running and self.engine.broken is not None:
            self._advanced(self.engine.resume())

    def set_breaks(self, breaks):
        """ブレークポイントを変える。再生中でも、次に達したときから使う。"""
        self._breaks = set(breaks)
        if self.engine is not None:
            self.engine.breaks = self._breaks

    def _pick(self, name):
        """選んだインスタンスを囲む。動いていれば、先に一時停止する。"""
        if name:
            self.pause()
        found = self.canvas.highlight(name or None)
        self._show_progress("" if found or not name else f"「{name}」は、画面の外にあるか、透明なため見えません")

    def _sprite(self, asset_id):
        if asset_id not in self._decoded:
            try:
                kind = self._library.shared["assets"][asset_id]["kind"]
                self._decoded[asset_id] = read_asset(kind, self._library.file(asset_id))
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
        self._show_progress()
        try:
            snapshot = self._fixed_snapshot or self.store.inspect(self.token)
        except (OSError, ValueError) as error:
            self._show(str(error))
            return None
        self.playing = snapshot["scripts"]
        size = snapshot["shared"]["resolution"]
        if self.canvas.virtual_size != (size["width"], size["height"]):
            self.canvas.virtual_size = size["width"], size["height"]
            self._fit_zoom()
        self.canvas.hud = styles(snapshot["shared"])
        self._library = AssetLibrary(self.store.root, snapshot["shared"])
        self.variables.define(snapshot["shared"]["variables"])
        self.engine = EventRuntime([entry["script"] for entry in snapshot["scripts"]], snapshot["shared"], emit=self._event,
                                   duration=lambda asset, animation: self._sprite(asset).duration(animation),
                                   states=lambda asset: self._sprite(asset).states(),
                                   loops=lambda asset, behavior: self._sprite(asset).behavior(behavior)["loop"],
                                   inputs=self.variables.starts() if inputs is None else inputs)
        self.engine.breaks = breakpoints(entry["script"] for entry in snapshot["scripts"]) if self._breaks is None else self._breaks
        self._first = script_id or self.scripts.currentData()
        self.engine.start(self._first, *self.canvas.virtual_size)
        self._started = self.clock()
        self._automatic = automatic
        result = self.frame(0)
        if result is None and automatic and not self.paused:
            self.timer.start()
        self.canvas.setFocus()
        return result

    def _on_timer(self):
        self.frame(self.clock() - self._started)

    def frame(self, now):
        if self.engine is None:
            return None
        self.canvas.now = now
        for _, motion in self._emissions():
            for operation in motion.finished(now):
                self.engine.media_finished(operation)
        return self._advanced(self.engine.advance(now))

    def _advanced(self, result):
        """実行を進めた後の表示を直す。"""
        now, broken = self.canvas.now, self.engine.broken
        for name, motion in self._emissions():
            motion.follow(now, self.canvas.sprites[name][1])
        self.canvas.update()
        if result is not None:
            self.timer.stop()
            self.pause(False)
            self._show_result(result)
        elif broken is not None:
            self.pause()
        self._show_debug()
        self._show_variables()
        self._show_controls()
        if broken is not None:
            self.broke.emit(*broken[:2])
        return result

    def _emissions(self):
        """パーティクルの (インスタンスの名前, 再生の状態)。"""
        return [item for item in self.canvas.motions.items() if isinstance(item[1], Emissions)]

    def _show_progress(self, note=""):
        text = "一時停止中" if self.paused else "再生中"
        if self.paused and self.engine.broken is not None:
            script, row, command = self._place()
            text += f"　「{script}」の {row + 1} 行目（{self.names.command(command)}）の{BREAKS[self.engine.broken[2]]}"
        self._show(text + (f"　{note}" if note else ""))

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
        if self.paused or self.canvas.reveal_message():
            return
        if self.engine is not None and self.engine.acknowledge():
            self.frame(self.canvas.now)

    def choose(self, index):
        if not self.paused and self.engine is not None and self.engine.choose(index):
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
                asset = self._sprite(event["asset"])
                canvas.sprites[event["instance"]] = asset, event["pose"]
                canvas.motions[event["instance"]] = asset.motion()
                self._assets[event["instance"]] = event["asset"]
                self._show_instances()
            case "sprite_updated":
                canvas.sprites[event["instance"]][1].update(event["pose"])
            case "sprite_removed":
                canvas.sprites.pop(event["instance"], None)
                canvas.motions.pop(event["instance"], None)
                self._show_instances()
            case "particle_stopped":
                canvas.motions[event["instance"]].stop(event["time"])
            case "motion":
                self._move(event, event["at"])
            case "screen":
                canvas.screen = event["screen"]
            case "prompt":
                canvas.set_prompt(event["prompt"])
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
                self._show_progress()
                finished()
            try:
                self.audio.start(operation_id, self._library.file(data["asset"]), data, finished, failed)
            except (AssetError, OSError) as error:
                failed(str(error))
        elif event["kind"] == "animation":
            # 終わった後も最後の姿を保つため、終わりの通知では何もしない
            self._move(data, event["time"])
        elif event["kind"] == "particle":
            motion = self.canvas.motions[data["instance"]]
            motion.follow(event["time"], self.canvas.sprites[data["instance"]][1])
            motion.play(operation_id, data["behavior"], event["time"])

    def _move(self, data, at):
        """レイヤーの動きを、時刻 at から始めるか、止める。"""
        motions = self.canvas.motions[data["instance"]]
        if data["animation"] is None:
            motions.stop(data["layer"], data["blend"], at)
        else:
            motions.play(data["layer"], data["animation"], data["loop"], data["blend"], at)

    def _ended_operation(self, event):
        if event["kind"] in ("bgm", "se"):
            self.audio.stop(event["id"])


def run_preview(store, token=None):
    """CLI から独立のプレビューウィンドウを起動する。"""
    app = application()
    settings = preferences()
    restore_theme(settings)
    restore_tips(settings)
    window = PreviewWindow(store, token)
    show_in_work_area(window)
    return app.exec()
