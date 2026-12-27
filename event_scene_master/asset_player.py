"""選んだスプライトの素材を示し、アニメーションとパーティクルの挙動を試しに再生する。

操作と動きは、SpriteMaster のプレビューに合わせる。制作データには何も書き込まない。
"""

from math import ceil, floor
from time import monotonic

from PySide6.QtCore import QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from .assets import described, identity, titles
from .particles import ParticleEffect
from .preview_sprites import CompositeSprite
from .theme import colors
from .tips import put, put_choice

BASE = "基本姿勢"
STEPS, MARGIN = 1000, 4
# 不正な素材を読んだときに起こり得る例外
BROKEN = ValueError, KeyError, TypeError, IndexError, AttributeError, ZeroDivisionError, OverflowError, OSError


class _Still:
    """複合スプライトの、基本姿勢かアニメーション 1 つ。"""

    additive = property(lambda self: self.sprite.additive)

    def __init__(self, sprite, name, loop):
        self.sprite, self.name, self.loop = sprite, name, loop
        self.span = sprite.duration(name) if name else 0

    def paint(self, painter, time):
        self.sprite.paint_still(painter, ((self.name, time * 60),) if self.name else ())


class _Behavior:
    """パーティクルの挙動 1 回分。"""

    additive = property(lambda self: self.playing.additive)
    loop = property(lambda self: self.playing.loop)

    def __init__(self, effect, name, loop, seed=None):
        self.effect, self.playing = effect, effect.play(name, loop, seed)
        self.span = self.playing.span

    def paint(self, painter, time):
        self.effect.paint(painter, self.playing.sprites(time))


class _View(QWidget):
    """素材の絵。小さなドット絵は、整数倍に拡大する。"""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(60, 100)
        self.motion, self.time, self.area, self.text = None, 0, QRect(), ""

    def show_text(self, text):
        self.motion, self.text = None, text
        self.update()

    def frame(self):
        """SpriteMaster のプレビューの、等倍の絵。加算は透明なままでは表せないため、黒の上に描く。"""
        image = QImage(self.area.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor("black") if self.motion.additive else 0)
        painter = QPainter(image)
        try:
            # area は、上が正の座標での範囲
            painter.translate(-self.area.left(), self.area.top() + self.area.height())
            painter.scale(1, -1)
            self.motion.paint(painter, self.time)
        finally:
            painter.end()
        return image

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            image = None
            if self.motion is not None:
                try:
                    image = self.frame()
                except BROKEN as error:
                    self.motion, self.text = None, f"表示できません: {error}"
            if image is None:
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.text)
                return
            if self.motion.additive:
                painter.fillRect(self.rect(), QColor("black"))
            else:
                # 透明な部分が分かるようにする
                tint, side = colors(), 8
                painter.fillRect(self.rect(), QColor(tint["checker"]))
                for y in range(0, self.height(), side):
                    for x in range(y // side % 2 * side, self.width(), side * 2):
                        painter.fillRect(x, y, side, side, QColor(tint["checker_back"]))
            wide, high = image.width(), image.height()
            scale = min((self.width() - MARGIN * 2) / wide, (self.height() - MARGIN * 2) / high)
            scale = int(scale) if scale >= 1 else max(scale, 0.01)
            if scale < 1:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            wide, high = wide * scale, high * scale
            painter.drawImage(QRectF((self.width() - wide) // 2, (self.height() - high) // 2, wide, high), image)
        finally:
            painter.end()


class AssetPlayer(QWidget):
    """素材の絵と、動きの選択、再生、停止、ループ、時刻。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.asset = self.motion = None
        self.about, self.still_loop, self.time, self.rest, self.running = {}, False, 0, 0, False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = _View()
        layout.addWidget(self.view, 1)
        self.names = QComboBox()
        self.names.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        put_choice(self.names, "再生するアニメーション（パーティクルでは挙動）を選びます")
        self.names.currentIndexChanged.connect(lambda _: self._choose())
        layout.addWidget(self.names)
        row = QHBoxLayout()
        layout.addLayout(row)
        reason = "動きがないか、「基本姿勢」を選んでいます"
        self.play_button = put(QPushButton("▶ 再生"), "再生と一時停止を切り替えます", reason)
        self.play_button.clicked.connect(self.toggle)
        self.stop_button = put(QPushButton("■ 停止"), "先頭に戻して止めます", reason)
        self.stop_button.clicked.connect(self.stop)
        self.loop_box = put(QCheckBox("ループ"), "確認用の一時的な切り替えです。素材の設定は変わりません", reason)
        self.loop_box.clicked.connect(self._loop_changed)
        for widget in (self.play_button, self.stop_button, self.loop_box):
            row.addWidget(widget)
        row.addStretch()
        row = QHBoxLayout()
        layout.addLayout(row)
        self.slider = put(QSlider(Qt.Orientation.Horizontal, maximum=STEPS), "動かすと、その時刻で止めて示します", reason)
        self.slider.valueChanged.connect(lambda value: self.seek(value / STEPS * self.motion.span))
        self.clock = QLabel()
        row.addWidget(self.slider, 1)
        row.addWidget(self.clock)
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.clear()

    @property
    def particle(self):
        return isinstance(self.asset, ParticleEffect)

    def clear(self, text=""):
        self.asset = None
        self._fill({})
        self.view.show_text(text)

    def open(self, kind, path):
        """素材を読んで示す。読めなければ、理由を示す。"""
        try:
            self.asset = (ParticleEffect if kind == "particle" else CompositeSprite)(path)
            about = ({key: described(item) for key, item in self.asset.behaviors.items()} if self.particle
                     else self.asset.about)
            self._fill(about)
        except BROKEN as error:
            self.clear(f"表示できません: {error}")

    def _fill(self, about):
        """選択欄を作り直し、先頭の項目を示す。"""
        self.about = about
        self.names.blockSignals(True)
        self.names.clear()
        if self.asset is not None and not self.particle:
            self.names.addItem(BASE)
        # 挙動の先頭は、省いて再生したときに使われるため、並びを変えない
        shown = titles(about)
        for key in about if self.particle else shown:
            self.names.addItem(shown[key], key)
            self.names.setItemData(self.names.count() - 1, identity(key, about[key]), Qt.ItemDataRole.ToolTipRole)
        self.names.blockSignals(False)
        self.names.setEnabled(self.names.count() > 1)
        self.names.currentIndexChanged.emit(self.names.currentIndex())

    def _choose(self, loop=None):
        """選択欄の項目を、先頭で止めて示す。"""
        self.halt()
        self.time = self.rest = 0
        self.motion = None
        name = self.names.currentData()
        if self.asset is not None and (name or not self.particle):
            try:
                self.motion = self._motion(name, loop)
                if self.particle:
                    self.view.area = self._whole(self.asset.area(self.asset.play(name, loop, self.motion.playing.seed)))
                    # 時刻 0 に粒子がないものは、途中の姿を見本にする
                    self.rest = 0 if self.motion.playing.behavior["warmupTime"] else self.motion.span * 0.3
                elif self.view.motion is None or getattr(self.view.motion, "sprite", None) is not self.asset:
                    self.view.area = self._whole(self.asset.area())
            except BROKEN as error:
                self.motion = None
                self.view.show_text(f"表示できません: {error}")
            else:
                self.view.motion, self.view.time = self.motion, self.rest
        elif self.asset is not None:
            self.view.show_text("挙動がありません")
        self._show()

    def _motion(self, name, loop=None):
        return _Behavior(self.asset, name, loop) if self.particle else _Still(self.asset, name, self.still_loop)

    @staticmethod
    def _whole(area):
        """端数を外へ広げた、整数の範囲。"""
        left, top = floor(area.left()), floor(area.top())
        return QRect(left, top, max(1, ceil(area.right()) - left), max(1, ceil(area.bottom()) - top))

    def toggle(self):
        if self.running:
            self.halt()
            return
        if self.motion is None or not self.motion.span:
            return
        if not self.time or not self.motion.loop and self.time >= self.motion.span:
            self.time = 0
            if self.particle:
                # 散り方を毎回変える設定では、始めるたびに乱数の値を選び直す
                self.motion = self.view.motion = self._motion(self.names.currentData(), self.motion.loop)
        self.running, self.last = True, monotonic()
        self.timer.start()
        self._show(self.time)

    def halt(self):
        """その時刻で止める。"""
        self.running = False
        self.timer.stop()
        self._show()

    def stop(self):
        self.halt()
        self.time = 0
        self._show(self.rest)

    def seek(self, time):
        self.halt()
        self.time = time
        self._show(time)

    def advance(self, seconds):
        self.time += seconds
        if self.motion.loop:
            if not self.particle:
                self.time %= self.motion.span
        elif self.time >= self.motion.span:
            self.time = self.motion.span
            self.halt()
        self._show(self.time)

    def _tick(self):
        # 描くのが遅れても、間のコマを省いて実際の速さを保つ
        now = monotonic()
        seconds, self.last = now - self.last, now
        if self.view.motion is None or not self.isVisible():
            self.halt()
        else:
            self.advance(seconds)

    def _loop_changed(self, on):
        """時刻を保ったまま、繰り返すかを切り替える。"""
        position = self._position()
        if self.particle:
            self.motion = self.view.motion = _Behavior(self.asset, self.names.currentData(), on, self.motion.playing.seed)
        else:
            self.motion.loop = self.still_loop = on
        self.time = min(position, self.motion.span)
        self._show(self.time if self.time or self.running else self.rest)

    def _position(self):
        """時刻の欄に示す時刻。"""
        return self.time % self.motion.span if self.motion.loop and self.time != self.motion.span else self.time

    def _show(self, shown=None):
        """操作の部品を、今の状態に合わせる。shown は、絵に示す時刻。"""
        ready = self.motion is not None and self.motion.span > 0
        for widget in (self.play_button, self.stop_button, self.loop_box, self.slider):
            widget.setEnabled(ready)
        self.play_button.setText("Ⅱ 一時停止" if self.running else "▶ 再生")
        self.loop_box.setChecked(self.motion.loop if ready else self.still_loop)
        position, span = (self._position(), self.motion.span) if ready else (0, 0)
        self.slider.blockSignals(True)
        self.slider.setValue(round(position / span * STEPS) if span else 0)
        self.slider.blockSignals(False)
        self.clock.setText(f"{position:.2f} / {span:.2f} 秒")
        if shown is not None:
            self.view.time = shown
        self.view.update()
