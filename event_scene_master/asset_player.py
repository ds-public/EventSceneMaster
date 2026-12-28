"""選んだスプライトの素材を示し、アニメーションとパーティクルの挙動を試しに再生する。

操作と動きは、SpriteMaster のプレビューに合わせる。制作データには何も書き込まない。
"""

from math import ceil, floor
from time import monotonic

from PySide6.QtCore import QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget

from .assets import described, identity, titles
from .motion import LAYERS, Motions, span
from .particles import ParticleEffect
from .preview_sprites import CompositeSprite
from .theme import colors
from .tips import put, put_choice, put_seconds

BASE = "基本姿勢"
PAUSE, RESUME = "Ⅱ 一時停止", "▶ 続ける"
STEPS, MARGIN = 1000, 4
# 不正な素材を読んだときに起こり得る例外
BROKEN = ValueError, KeyError, TypeError, IndexError, AttributeError, ZeroDivisionError, OverflowError, OSError


class _Layered:
    """複合スプライトの、基本姿勢か、重ねてつないだアニメーション。

    sole は、先頭から始めた 1 つだけを示している間は真。このときだけ、時刻をさかのぼれる。
    """

    additive = property(lambda self: self.sprite.additive)

    def __init__(self, sprite, name, loop, layer=0, blend=0):
        self.sprite, self.motions, self.sole, self.span, self.clip = sprite, Motions(sprite.animations), True, 0, None
        if name:
            self.motions.play(layer, name, loop, blend, 0)
            self.clip, = self.motions.layers.values()
            self.span = self.clip.delay + sprite.duration(name) if loop else span(blend, sprite.duration(name))

    @property
    def loop(self):
        return self.clip is not None and self.clip.loop

    @loop.setter
    def loop(self, on):
        self.clip.loop = on

    @property
    def finish(self):
        return self.motions.finish()

    def position(self, time):
        """時刻の欄に示す時刻。繰り返す間は、遅れを除いた 1 周の中の位置。"""
        if not self.loop or time <= self.span:
            return time
        return self.clip.delay + (time - self.clip.delay) % (self.span - self.clip.delay)

    def add(self, name, loop, layer, blend, time):
        """今の動きに重ねるか、つなぐ。name がなければ、レイヤーを元の姿に戻す。"""
        self.sole = False
        if name:
            self.motions.play(layer, name, loop, blend, time)
        else:
            self.motions.stop(layer, abs(blend), time)

    def paint(self, painter, time):
        self.sprite.paint_still(painter, self.motions, time)


class _Behavior:
    """パーティクルの挙動 1 回分。"""

    sole = True
    additive = property(lambda self: self.playing.additive)
    loop = property(lambda self: self.playing.loop)

    def __init__(self, effect, name, loop, seed=None):
        self.effect, self.playing = effect, effect.play(name, loop, seed)
        self.span = self.playing.span
        self.finish = None if self.playing.loop else self.span

    def position(self, time):
        return time % self.span if self.loop and time != self.span else time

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
    """素材の絵と、動きの選択、再生、一時停止、停止、ループ、時刻。

    複合スプライトでは、停止するまで、レイヤーを分けて重ねるか、同じレイヤーでつないで再生できる。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.asset = self.motion = None
        self.about, self.still_loop, self.time, self.rest, self.running = {}, False, 0, 0, False
        # 「再生」を押してから「停止」を押すまで真
        self.played = False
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
        self.play_button = put(QPushButton("▶ 再生"), "選んだ動きを始めます", reason)
        self.play_button.clicked.connect(self.play)
        self.pause_button = put(QPushButton(PAUSE), "その時刻で止めるか、続きを再生します", "再生していないか、終わりに達しています")
        self.pause_button.clicked.connect(self.pause)
        self.stop_button = put(QPushButton("■ 停止"), "すべての動きを止め、選んだ動きの先頭に戻します", reason)
        self.stop_button.clicked.connect(self.stop)
        for widget in (self.play_button, self.pause_button, self.stop_button):
            widget.setMinimumWidth(0)
            row.addWidget(widget, 1)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.slider = put(QSlider(Qt.Orientation.Horizontal, maximum=STEPS), "動かすと、その時刻で止めて示します",
                          "動きがないか、重ねたりつないだりしています。「停止」を押すと使えます")
        self.slider.valueChanged.connect(lambda value: self.seek(value / STEPS * self.motion.span))
        self.clock = QLabel()
        self.loop_box = put(QCheckBox("ループ"), "確認用の一時的な切り替えです。素材の設定は変わりません", reason)
        self.loop_box.clicked.connect(self._loop_changed)
        row.addWidget(self.slider, 1)
        row.addWidget(self.clock)
        row.addWidget(self.loop_box)
        self.links = QWidget()
        row = QHBoxLayout(self.links)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.links)
        self.layer, self.blend = QSpinBox(maximum=LAYERS - 1), QSpinBox(minimum=-600, maximum=600)
        put(self.layer, "再生するレイヤー。番号を分けると、今の動きに重ねます。同じ番号なら、今の動きと入れ替えます")
        put_seconds(self.blend, "モーションブレンド。今の姿からつなぐフレーム数です。マイナスにすると、つなぎ終わってから始めます")
        for text, box in (("レイヤー", self.layer), ("ブレンド", self.blend)):
            row.addWidget(QLabel(text))
            row.addWidget(box, 1)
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
        self.about, self.played = about, False
        self.links.setVisible(self.asset is not None and not self.particle)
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
        """選択欄の項目を、先頭で止めて示す。動かした後の複合スプライトでは、次に再生するものを選ぶだけにする。"""
        if self.played and not self.particle and self.motion is not None:
            self._show()
            return
        self.halt()
        self.played = False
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
        return _Behavior(self.asset, name, loop) if self.particle else _Layered(self.asset, name, self.still_loop)

    @staticmethod
    def _whole(area):
        """端数を外へ広げた、整数の範囲。"""
        left, top = floor(area.left()), floor(area.top())
        return QRect(left, top, max(1, ceil(area.right()) - left), max(1, ceil(area.bottom()) - top))

    def play(self):
        """選んだ動きを始める。複合スプライトを動かした後なら、今の動きに重ねるか、つなぐ。"""
        name = self.names.currentData()
        if self.motion is None or not self.play_button.isEnabled():
            return
        if self.particle:
            # 散り方を毎回変える設定では、始めるたびに乱数の値を選び直す
            self.motion, self.time = self._motion(name, self.motion.loop), 0
        elif self.played:
            self.motion.add(name, self.still_loop, self.layer.value(), self.blend.value(), self.time)
            layers = self.motion.motions.layers
            if name and len(layers) == 1 and not self.blend.value():
                # 1 つだけを先頭から始めるのと同じなので、時刻を選べるようにする
                self.motion, self.time = _Layered(self.asset, name, self.still_loop), 0
        else:
            self.motion, self.time = _Layered(self.asset, name, self.still_loop, self.layer.value(), self.blend.value()), 0
        self.view.motion, self.played = self.motion, True
        self._run()

    def pause(self):
        """止めるか、続きを再生する。"""
        if self.running:
            self.halt()
        elif self.pause_button.isEnabled():
            self.played = True
            self._run()

    def _run(self):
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
        self.time, self.played = 0, False
        if self.particle:
            self._show(self.rest)
        else:
            self._choose()

    def seek(self, time):
        self.halt()
        self.time = time
        self._show(time)

    def advance(self, seconds):
        self.time += seconds
        finish = self.motion.finish
        if finish is not None and self.time >= finish:
            if self.motion.sole:
                self.time = finish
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
        """繰り返すかを切り替える。1 つだけを示している間は、時刻を保ったまま、すぐに反映する。"""
        if not self.particle:
            self.still_loop = on
        if self.motion.sole:
            position = self.motion.position(self.time)
            if self.particle:
                self.motion = self.view.motion = _Behavior(self.asset, self.names.currentData(), on, self.motion.playing.seed)
            elif self.motion.clip is not None:
                self.motion.loop = on
            self.time = min(position, self.motion.span)
        self._show(self.time if self.time or self.running else self.rest)

    def _show(self, shown=None):
        """操作の部品を、今の状態に合わせる。shown は、絵に示す時刻。"""
        ready = self.motion is not None and (self.motion.span > 0 or self.played)
        sole = ready and self.motion.sole
        finish = self.motion.finish if ready else 0
        for widget in (self.play_button, self.stop_button, self.loop_box):
            widget.setEnabled(ready)
        self.slider.setEnabled(sole and self.motion.span > 0)
        self.links.setEnabled(ready)
        self.pause_button.setEnabled(ready and (self.running or self.time > 0 and (finish is None or self.time < finish)))
        self.pause_button.setText(RESUME if self.pause_button.isEnabled() and not self.running else PAUSE)
        self.loop_box.setChecked(self.motion.loop if self.particle and ready else self.still_loop)
        position, whole = (self.motion.position(self.time), self.motion.span) if sole else (0, 0)
        self.slider.blockSignals(True)
        self.slider.setValue(round(position / whole * STEPS) if whole else 0)
        self.slider.blockSignals(False)
        self.clock.setText(f"{self.time:.2f} 秒" if ready and not sole else f"{position:.2f} / {whole:.2f} 秒")
        if shown is not None:
            self.view.time = shown
        self.view.update()
