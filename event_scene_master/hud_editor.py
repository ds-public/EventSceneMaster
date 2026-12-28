"""HUD（メッセージウィンドウと選択肢）の位置、大きさ、文字、色を決める画面。変更は、すぐに編集中の内容へ反映する。"""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .editor_dialogs import ColorInput
from .hud import GRID, KINDS, MAXIMUM_FONT, MINIMUM_SIZE, STYLES, snap, styles
from .preview import OUTLINE, OUTLINE_EDGE, PreviewCanvas
from .script import MAX_RESOLUTION
from .tips import put

LABELS = {"message": "メッセージウィンドウ", "choices": "選択肢"}
SAMPLE = {"speaker": "話者名", "text": "メッセージの文が、ここに表示されます。長い文は、ウィンドウの幅で折り返します。",
          "choices": [{"text": f"選択肢{number}"} for number in "一二三"]}
PLACES = {"x": ("横位置", "左端の位置。画面の左端が 0 です"), "y": ("縦位置", "上端の位置。画面の上端が 0 で、下が正です"),
          "width": ("幅", "表示する範囲の幅"), "height": ("高さ", "表示する範囲の高さ。選択肢は、この範囲の上から並べ、収まらなければ縮めます")}
# つまみの半径と、つかめる距離（画面のピクセル）
HANDLE, REACH = 4, 9
# 濃い線を引く間隔（マス）
MAJOR = 8


class HudCanvas(PreviewCanvas):
    """方眼の上に見本を示し、マウスで選び、動かし、大きさを変える。"""

    selected = Signal(str)
    # 種類、変えた後の範囲、操作の番号（1 回のドラッグの間は同じ）
    moved = Signal(str, QRectF, int)

    def __init__(self, width, height, parent=None):
        super().__init__(width, height, parent)
        self.kind, self.snapping = "message", True
        self._grab, self._operation = None, 0
        self.setMouseTracking(True)

    def set_styles(self, found, numbers):
        self.hud = found
        self.set_prompt({**SAMPLE, "messageStyle": numbers["message"], "choiceStyle": numbers["choices"]})
        self.reveal_message()
        self.update()

    def box(self, kind):
        style = self.hud[kind][self.hud_style[kind]]
        return QRectF(*(style[name] for name in PLACES))

    # --- 描画 ---

    def paintEvent(self, event):
        width, height = self.virtual_size
        view, scale = self._viewport(), self._scale()
        frame = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        frame.fill(0)
        painter = QPainter(frame)
        self._draw_input(painter)
        painter.end()
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("black"))
            painter.fillRect(view, QColor("#5A6472"))
            self._draw_grid(painter, view, scale)
            painter.drawImage(view, frame)
            place = self._shown(self.box(self.kind))
            for color, thickness in ((OUTLINE_EDGE, 4), (OUTLINE, 2)):
                painter.setPen(QPen(QColor(color), thickness))
                painter.drawRect(place)
            painter.setPen(QColor(OUTLINE_EDGE))
            for point in self._handles(place).values():
                painter.fillRect(QRectF(point.x() - HANDLE, point.y() - HANDLE, HANDLE * 2, HANDLE * 2), QColor(OUTLINE))
                painter.drawRect(QRectF(point.x() - HANDLE, point.y() - HANDLE, HANDLE * 2, HANDLE * 2))
        finally:
            painter.end()

    def _draw_grid(self, painter, view, scale):
        """GRID ごとの線と、その MAJOR 本ごとの濃い線。細かくて見えない間は、濃い線だけを引く。"""
        for size, start, end, line in ((self.virtual_size[0], view.left(), view.right(), lambda at: (at, view.top(), at, view.bottom())),
                                       (self.virtual_size[1], view.top(), view.bottom(), lambda at: (view.left(), at, view.right(), at))):
            for index in range(size // GRID + 1):
                strong = index % MAJOR == 0
                if strong or GRID * scale >= 3:
                    painter.setPen(QPen(QColor(255, 255, 255, 90 if strong else 34), 1))
                    painter.drawLine(*(QPointF(*point) for point in _pairs(line(min(end, start + index * GRID * scale)))))

    def _scale(self):
        return self._viewport().width() / self.virtual_size[0]

    def _shown(self, box):
        """仮想画面の範囲を、この部品の上の範囲にする。"""
        view, scale = self._viewport(), self._scale()
        return QRectF(view.x() + box.x() * scale, view.y() + box.y() * scale, box.width() * scale, box.height() * scale)

    @staticmethod
    def _handles(place):
        """つまみの位置。{(横, 縦): 点}。-1 は左か上、1 は右か下、0 は中ほど。"""
        middle, half, tall = place.center(), place.width() / 2, place.height() / 2
        return {(x, y): QPointF(middle.x() + x * half, middle.y() + y * tall) for y in (-1, 0, 1) for x in (-1, 0, 1) if x or y}

    # --- 操作 ---

    def _side(self, point):
        """選んでいる範囲の、つかんだ辺か角。(横, 縦)。つかめなければ None。"""
        found = min(((point - at).manhattanLength(), side) for side, at in self._handles(self._shown(self.box(self.kind))).items())
        return found[1] if found[0] <= REACH else None

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point, side = event.position(), self._side(event.position())
        if side is None:
            # 重なっていれば、選んでいるほうを優先する。次は、手前に描く選択肢
            kind = next((kind for kind in dict.fromkeys((self.kind, *reversed(KINDS))) if self._shown(self.box(kind)).contains(point)), None)
            if kind is None:
                return
            if kind != self.kind:
                self.selected.emit(kind)
            side = (0, 0)
        self._operation += 1
        self._grab = side, point, self.box(self.kind)

    def mouseMoveEvent(self, event):
        if self._grab is None:
            self._show_cursor(event.position())
            return
        side, start, box = self._grab
        step = (event.position() - start) / self._scale()
        self.moved.emit(self.kind, self._changed(box, side, step.x(), step.y()), self._operation)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = None

    def _show_cursor(self, point):
        shapes, side = Qt.CursorShape, self._side(point)
        if side is None:
            inside = any(self._shown(self.box(kind)).contains(point) for kind in KINDS)
            self.setCursor(shapes.SizeAllCursor if inside else shapes.ArrowCursor)
        elif 0 in side:
            self.setCursor(shapes.SizeHorCursor if side[0] else shapes.SizeVerCursor)
        else:
            self.setCursor(shapes.SizeFDiagCursor if side[0] == side[1] else shapes.SizeBDiagCursor)

    def keyPressEvent(self, event):
        keys = Qt.Key
        step = {keys.Key_Left: (-1, 0), keys.Key_Right: (1, 0), keys.Key_Up: (0, -1), keys.Key_Down: (0, 1)}.get(event.key())
        if step is None:
            # Esc で画面を閉じられるよう、親へ渡す
            event.ignore()
            return
        if not event.isAutoRepeat():
            self._operation += 1
        size = GRID if self.snapping else 1
        self.moved.emit(self.kind, self._changed(self.box(self.kind), (0, 0), step[0] * size, step[1] * size), self._operation)

    def _changed(self, box, side, x, y):
        """side が (0, 0) なら動かし、ほかは、その辺を動かす。画面の外には出さない。"""
        fit = snap if self.snapping else round
        edges = []
        for low, high, step, part, limit in ((box.left(), box.right(), x, side[0], self.virtual_size[0]),
                                             (box.top(), box.bottom(), y, side[1], self.virtual_size[1])):
            if side == (0, 0):
                size = min(high - low, limit)
                low = max(0, min(limit - size, fit(low + step))) if step else low
                high = low + size
            elif part < 0:
                low = min(high - MINIMUM_SIZE, max(0, fit(low + step)))
            elif part > 0:
                high = max(low + MINIMUM_SIZE, min(limit, fit(high + step)))
            edges.append((low, high))
        return QRectF(QPointF(edges[0][0], edges[1][0]), QPointF(edges[0][1], edges[1][1]))


def _pairs(line):
    return line[:2], line[2:]


class HudEditor(QDialog):
    """左の画面で選んで動かし、右の欄で値を決める。"""

    def __init__(self, parent, document):
        super().__init__(parent)
        self.setWindowTitle("HUD の編集")
        self.resize(1240, 720)
        self.document, self._quiet = document, False
        self.numbers = dict.fromkeys(KINDS, 0)
        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        layout.addLayout(left, 1)
        self.canvas = HudCanvas(*document.shared["resolution"].values())
        self.canvas.selected.connect(self.select)
        self.canvas.moved.connect(self._moved)
        left.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        left.addLayout(row)
        self.snapping = put(QCheckBox("グリッドに揃える", checked=True), f"動かすときと大きさを変えるときに、{GRID} px ごとの線に揃えます")
        self.snapping.toggled.connect(self._set_snapping)
        row.addWidget(self.snapping)
        row.addWidget(QLabel("クリックで選び、ドラッグで動かします。端の印で大きさを、矢印キーで位置を変えられます。"), 1)
        side = QWidget()
        inside = QVBoxLayout(side)
        scroll = QScrollArea(widgetResizable=True, horizontalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(side)
        scroll.setFixedWidth(370)
        right = QVBoxLayout()
        layout.addLayout(right)
        right.addWidget(scroll, 1)
        self.kinds = self._switch(inside, "編集する UI", {kind: (label, f"{label}を選びます。左の画面でクリックしても選べます") for kind, label in LABELS.items()}, self.select)
        self.slots = self._switch(inside, "スタイル", {number: (str(number), f"番号 {number} のスタイルを編集します。命令の「スタイル」で、この番号を選びます")
                                                   for number in range(STYLES)}, self._set_number)
        line = QHBoxLayout()
        inside.addLayout(line)
        self.state = QLabel()
        line.addWidget(self.state, 1)
        self.reset = put(QPushButton("既定に戻す", autoDefault=False), "このスタイルを、解像度から決まる既定の形に戻します", "既定の形のままです")
        self.reset.clicked.connect(lambda: self._store(None))
        line.addWidget(self.reset)
        form = QFormLayout()
        inside.addLayout(form)
        self.boxes = {}
        for name, (label, tip) in PLACES.items():
            low = -MAX_RESOLUTION if name in ("x", "y") else MINIMUM_SIZE
            self.boxes[name] = self._number(form, label, tip, low, MAX_RESOLUTION, GRID)
        self.boxes["fontSize"] = self._number(form, "フォントサイズ", "文字の大きさ。選択肢の 1 つずつの高さも、これに合わせて変わります", 1, MAXIMUM_FONT, 1)
        self.colors = {}
        for name, label in (("color", "ウィンドウの色"), ("textColor", "文字の色")):
            group = QGroupBox(label)
            QVBoxLayout(group).addWidget(field := ColorInput(self._edited))
            inside.addWidget(group)
            self.colors[name] = field
        inside.addStretch()
        note = QLabel("プレビューで見るための設定です。デプロイにはスタイルの番号だけを含め、ゲームでの形はゲームの側で決めます。", wordWrap=True)
        right.addWidget(note)
        note.setFixedWidth(370)
        close = put(QPushButton("閉じる", autoDefault=False), "この画面を閉じます。変更は、編集中の内容に反映済みです")
        close.clicked.connect(self.accept)
        right.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.kind = "message"
        self.show_style()
        self.canvas.setFocus()

    @staticmethod
    def _switch(layout, title, items, chosen):
        """1 つを選ぶボタンの並び。{値: ボタン} を返す。"""
        layout.addWidget(QLabel(title))
        row, group = QHBoxLayout(), QButtonGroup(layout.parentWidget())
        layout.addLayout(row)
        found = {}
        for key, (text, tip) in items.items():
            button = found[key] = put(QPushButton(text, checkable=True, autoDefault=False), tip)
            button.clicked.connect(lambda _, key=key: chosen(key))
            group.addButton(button)
            row.addWidget(button)
        return found

    def _number(self, form, label, tip, low, high, step):
        box = put(QSpinBox(minimum=low, maximum=high, singleStep=step, suffix=" px"), tip)
        box.valueChanged.connect(self._edited)
        form.addRow(label, box)
        return box

    def _set_snapping(self, on):
        self.canvas.snapping = on

    def select(self, kind):
        self.kind = self.canvas.kind = kind
        self.show_style()

    def _set_number(self, number):
        self.numbers[self.kind] = number
        self.show_style()

    def show_style(self):
        """今の内容を、左の画面と右の欄に示す。"""
        found, number = styles(self.document.shared), self.numbers[self.kind]
        style, edited = found[self.kind][number], self.document.shared["hud"][self.kind][number] is not None
        self.canvas.set_styles(found, self.numbers)
        self._quiet = True
        for name, box in self.boxes.items():
            box.setValue(style[name])
        for name, field in self.colors.items():
            field.set_value(style[name])
        self._quiet = False
        self.kinds[self.kind].setChecked(True)
        self.slots[number].setChecked(True)
        self.state.setText("編集した形" if edited else "既定の形（解像度から決まる）")
        self.reset.setEnabled(edited)

    def _edited(self, *_):
        if not self._quiet:
            self._store({**{name: box.value() for name, box in self.boxes.items()}, **{name: field.value() for name, field in self.colors.items()}})

    def _moved(self, kind, box, operation):
        place = dict(zip(PLACES, (round(item) for item in box.getRect())))
        self._store({**self.canvas.hud[kind][self.numbers[kind]], **place}, operation)

    def _store(self, style, operation=None):
        """1 回のドラッグと、続けて行った欄の入力は、まとめて 1 回で元に戻せるようにする。"""
        number = self.numbers[self.kind]
        if style != styles(self.document.shared)[self.kind][number]:
            self.document.set_hud_style(self.kind, number, style, None if style is None else ("hud", self.kind, number, operation))
        self.show_style()
