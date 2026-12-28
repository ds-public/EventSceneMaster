"""スクリプトの行を並べた表と、命令を選ぶ画面。"""

from PySide6.QtCore import QAbstractTableModel, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QContextMenuEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTableView, QVBoxLayout, QWidget,
)

from .commands import CATEGORIES, COMMANDS, SYMBOLS, TIMINGS, timing_of, tween_text, unused, value
from .script import BREAKS, Blocks
from .theme import colors
from .timing_icons import timing_icon, timing_tip
from .tips import Tips, put

# STOP は、ブレークポイントの印だけを示す細い列
STOP, COMMAND, PARAMETERS, MEMO = range(4)
HEADERS = "", "命令", "入力パラメータ", "メモ"
PARTS = Qt.ItemDataRole.UserRole
MISSING, EMPTY = "（未設定）", "（空）"
# 保存データには ID を入れ、画面には素材の制作ツールで付けた名前を示す型
TITLED = {"animation", "behavior", "stateGroup", "state", "stateParameter"}


def summary(row, names, effects, titled=lambda kind, row: {}):
    """入力値の要約。[(項目名, 表示名, 値)]。既定値のままの、省いても分かるものは除く。

    titled は、型と行から、素材で決まる値の {ID: 表示名} を返す関数。
    """
    command = COMMANDS.get(row["command"])
    if command is None:
        return [(name, name, str(item)) for name, item in row["parameters"].items()]
    parts, told = [], set()
    for before, name in command.phrase:
        parameter = command.parameter(name)
        item = value(row, parameter)
        told.add(name)
        if unused(row, parameter) or not parameter.required and item in (None, ""):
            continue
        text = SYMBOLS.get(item) if parameter.type == "choice" and isinstance(item, str) else None
        parts.append((name, before, text or (MISSING if item in (None, "", {"variable": ""}) else _text(parameter, item, names, effects))))
    for parameter in command.parameters:
        if parameter.name in told:
            continue
        item = value(row, parameter)
        blank = item is None or item == "" or item == []
        if blank and not parameter.required or not blank and item == parameter.default and not parameter.always_shown:
            continue
        if parameter.type in TITLED and isinstance(item, str):
            item = titled(parameter.type, row).get(item, item)
        parts.append((parameter.name, names.parameter(parameter.name),
                      MISSING if blank else _text(parameter, item, names, effects)))
    known = {parameter.name for parameter in command.parameters}
    return parts + [(name, name, str(item)) for name, item in row["parameters"].items() if name not in known]


def is_variable(row, name):
    """表の要約で、値が変数の名前か。"""
    command = COMMANDS.get(row["command"])
    parameter = command.parameter(name) if command else None
    if parameter is None:
        return False
    item = value(row, parameter)
    return parameter.type == "variable" or parameter.type == "operand" and isinstance(item, dict) and "variable" in item


def _text(parameter, item, names, effects):
    if parameter.type == "tween":
        return tween_text(parameter.name, item)
    if parameter.type == "bool":
        return "する" if item is True else "しない"
    if parameter.type == "stateValue" and type(item) is bool:
        return "オン" if item else "オフ"
    if parameter.type == "choice":
        return names.option(parameter.name, item)
    if parameter.type == "effect":
        return effects.get(item, {}).get("name", item) if isinstance(item, str) else str(item)
    if parameter.type == "choices" and isinstance(item, list):
        return " / ".join(f"{number}: {part.get('text', '')}" for number, part in enumerate(item, 1) if isinstance(part, dict))
    if parameter.type == "operand" and isinstance(item, dict) and len(item) == 1:
        return " ".join(str(next(iter(item.values()))).splitlines()) or EMPTY
    if isinstance(item, list):
        return ", ".join(map(str, item))
    note = f"（{parameter.negative}）" if parameter.negative and isinstance(item, (int, float)) and item < 0 else ""
    return " ".join(str(item).splitlines()) + (f" {parameter.unit}" if parameter.unit else "") + note


class ScriptModel(QAbstractTableModel):
    """表示だけを受け持つ。変更は memo_edited で伝える。"""

    memo_edited = Signal(int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.problems, self.names, self.effects, self.titled = [], {}, None, {}, None
        self.repeats = lambda row: False
        # プレビューで一時停止した行
        self.running = None
        # 行ごとの字下げの段
        self.depths = []

    def show(self, rows, problems, names, effects, titled, repeats, running=None):
        """problems は {行: [問題]}、repeats は使う素材が終わらずに繰り返すかを行から返す関数、running は赤く示す行。行の数が同じなら、選択を保ったまま描き直す。"""
        same = len(rows) == len(self.rows)
        if not same:
            self.beginResetModel()
        self.rows, self.problems, self.names, self.effects, self.titled = rows, problems, names, effects, titled
        self.repeats, self.running, self.depths = repeats, running, Blocks(rows).depths
        if not same:
            self.endResetModel()
        elif rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(rows) - 1, len(HEADERS) - 1))
            self.headerDataChanged.emit(Qt.Orientation.Vertical, 0, len(rows) - 1)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal:
                return HEADERS[section]
            if section == self.running:
                return f"▶ {section + 1}"
            return f"！{section + 1}" if section in self.problems else str(section + 1)
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, column = self.rows[index.row()], index.column()
        if role == Qt.ItemDataRole.ToolTipRole:
            notes = ["プレビューで実行中の行（一時停止中）"] if index.row() == self.running else []
            if column == STOP:
                notes += [f"プレビューを、この命令の{BREAKS[side]}で一時停止します" for side in row.get("breaks", ())]
            return "\n".join(notes + [item.message for item in self.problems.get(index.row(), ())]) or None
        if role == PARTS and column == PARAMETERS:
            return self._summary(row)
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return None
        if column == PARAMETERS:
            return "　".join(f"{label} {text}" for _, label, text in self._summary(row))
        return ("", self.names.command(row["command"]), "", row.get("memo", ""))[column]

    def timing(self, index):
        """index 行目の動き方。"""
        return timing_of(self.rows[index], self.repeats(self.rows[index]))

    def _summary(self, row):
        return summary(row, self.names, self.effects, self.titled)

    def flags(self, index):
        flags = super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled
        return flags | Qt.ItemFlag.ItemIsEditable if index.isValid() and index.column() == MEMO else flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or index.column() != MEMO:
            return False
        text = str(value).strip()
        if text != self.data(index, role):
            self.memo_edited.emit(index.row(), text)
        return True


class _Delegate(QStyledItemDelegate):
    """分類の色、動き方のアイコン、問題の背景、終わるまで進まない命令の下の線、入力値の要約を描く。"""

    GAP, SPACE, ICON, BREAK, INDENT = 5, 16, 20, 12, 20

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(option.fontMetrics.height() + 12)
        return size

    def _parts(self, option, index):
        """[(項目名, 表示名, 値, 表示名の位置, 値の位置)]"""
        left, metrics, found = option.rect.left() + 8, option.fontMetrics, []
        command = COMMANDS.get(index.model().rows[index.row()]["command"])
        # 1 つの文として読む並びは、間を詰める
        close = len(command.phrase) if command else 0
        for number, (name, label, text) in enumerate(index.data(PARTS), 1):
            first, second = metrics.horizontalAdvance(label), metrics.horizontalAdvance(text)
            gap = self.GAP if label else 0
            found.append((name, label, text, left, left + first + gap))
            left += first + gap + second + (self.GAP if number < close else self.SPACE)
        return found

    def icon_rect(self, rect, depth=0):
        """命令の欄の中の、アイコンの位置。depth は、字下げの段。"""
        return QRect(rect.left() + 10 + depth * self.INDENT, rect.top() + (rect.height() - self.ICON) // 2, self.ICON, self.ICON)

    def part_at(self, option, index, x):
        """x の位置にある項目名。"""
        found = None
        for name, _, _, left, _ in self._parts(option, index):
            if x >= left:
                found = name
        return found

    def paint(self, painter, option, index):
        model, tint = index.model(), colors()
        row = model.rows[index.row()]
        command, depth = COMMANDS.get(row["command"]), model.depths[index.row()]
        option = QStyleOptionViewItem(option)
        running = index.row() == model.running
        # 実行中の行は、選んでいなくても、選んだ行と同じ描き方で赤くする
        selected = running or bool(option.state & QStyle.StateFlag.State_Selected)
        option.state &= ~QStyle.StateFlag.State_HasFocus
        # 文字の位置をずらすときに、一緒に変わらないようにする
        rect = QRect(option.rect)
        if running:
            option.palette.setColor(QPalette.ColorRole.Highlight, QColor(tint["running"]))
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor("white"))
        painter.save()
        if index.row() in model.problems and not selected:
            painter.fillRect(rect, QColor(tint["error_back"]))
        if index.column() == PARAMETERS:
            if selected:
                painter.fillRect(rect, option.palette.color(QPalette.ColorRole.Highlight))
            painter.setClipRect(rect)
            role = QPalette.ColorRole
            strong = option.palette.color(role.HighlightedText if selected else role.Text)
            weak = strong if selected else option.palette.color(role.PlaceholderText)
            for name, label, text, first, second in self._parts(option, index):
                painter.setPen(weak)
                painter.drawText(QRect(first, rect.top(), 10000, rect.height()), Qt.AlignmentFlag.AlignVCenter, label)
                painter.setPen(strong if selected else QColor(tint["error"]) if text == MISSING else
                               QColor(tint["variable"]) if is_variable(row, name) else strong)
                painter.drawText(QRect(second, rect.top(), 10000, rect.height()), Qt.AlignmentFlag.AlignVCenter, text)
            painter.setClipping(False)
        else:
            if selected:
                painter.fillRect(rect, option.palette.color(QPalette.ColorRole.Highlight))
                option.state &= ~QStyle.StateFlag.State_Selected
                option.palette.setColor(QPalette.ColorRole.Text, option.palette.color(QPalette.ColorRole.HighlightedText))
            option.state &= ~QStyle.StateFlag.State_MouseOver
            if index.column() == COMMAND:
                option.rect = rect.adjusted(self.ICON + 12 + depth * self.INDENT, 0, 0, 0)
            super().paint(painter, option, index)
        if index.column() == COMMAND:
            painter.fillRect(rect.left(), rect.top(), 4, rect.height(), QColor(tint[command.category] if command else tint["error"]))
            painter.setPen(QPen(QColor("white" if selected else tint["control"]), 1))
            for step in range(depth):
                # 範囲の中を通る縦の線
                left = rect.left() + 20 + step * self.INDENT
                painter.drawLine(left, rect.top(), left, rect.bottom())
            if command is not None:
                timing_icon(model.timing(index.row())).paint(painter, self.icon_rect(rect, depth))
        if command is not None and command.timing == "blocking":
            painter.setPen(QPen(QColor(tint["strong"]), 2))
            painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())
        if index.column() == STOP:
            for side in row.get("breaks", ()):
                self._paint_break(painter, rect, side == "before", QColor(tint["running"]))
        painter.restore()

    def _paint_break(self, painter, rect, above, tint):
        """ブレークポイント。行の上端か下端の線と、丸に縦の 2 本線。"""
        size = self.BREAK
        top = rect.top() if above else rect.bottom() + 1 - size
        painter.fillRect(rect.left(), rect.top() if above else rect.bottom() - 1, rect.width(), 2, tint)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("white"), 1))
        painter.setBrush(tint)
        painter.drawEllipse(QRectF(rect.left() + 2.5, top + .5, size - 1, size - 1))
        for left in (6, 9):
            painter.fillRect(QRectF(rect.left() + left, top + 3.5, 1.6, size - 7), QColor("white"))


class ScriptTable(QTableView):
    """行を選び、並べ替える表。内容の変更は、受け取った側が行う。

    左ボタンは、押すと選び、ドラッグすると選んだ行を移す。右ボタンは、押すと選択を変えずにメニューを求め、
    ドラッグすると範囲を選ぶ。
    """

    # 入力パラメータの値を押した（行、項目名）
    parameter_clicked = Signal(int, str)
    # 選んでいる行を、この行の前へ移す
    rows_dropped = Signal(int)
    # メニューを開く（行、近くの境目の下の行、画面上の位置）。なければ -1
    menu_requested = Signal(int, int, QPoint)
    MARK = "#FFB000"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.script = ScriptModel(self)
        self.setModel(self.script)
        self.setItemDelegate(_Delegate(self))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
                             | QAbstractItemView.EditTrigger.SelectedClicked)
        self.setWordWrap(False)
        self.setDragEnabled(True)
        # 右ボタンを押した位置と行、右ボタンで範囲を選んでいるか、左ボタンで行を移しているか
        self._pressed, self._ranging, self._moving = None, False, False
        # 印を付けて示す行と、境目の下の行
        self._marked, self._boundary = (), -1
        self._pointer = 0
        self._scroller = QTimer(self, interval=60)
        self._scroller.timeout.connect(self._scroll)
        self.viewport().setMouseTracking(True)
        header = self.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(PARAMETERS, QHeaderView.ResizeMode.Stretch)
        for column, width in ((STOP, 18), (COMMAND, 236), (MEMO, 160)):
            self.setColumnWidth(column, width)
        header.setMinimumSectionSize(18)
        self.setColumnWidth(STOP, 18)
        header.setSectionResizeMode(STOP, QHeaderView.ResizeMode.Fixed)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.verticalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def chosen(self):
        """選んでいる行の番号。"""
        return sorted({index.row() for index in self.selectionModel().selectedRows()})

    def choose(self, rows, current=None):
        """行を選ぶ。current を省くと、最初の行を入力欄に出す行とする。"""
        model, selection = self.selectionModel(), QItemSelection()
        last = self.script.rowCount() - 1
        rows = [row for row in rows if 0 <= row <= last]
        for row in rows:
            selection.select(self.script.index(row, 0), self.script.index(row, len(HEADERS) - 1))
        flags = QItemSelectionModel.SelectionFlag
        current = current if current is not None else rows[0] if rows else None
        index = self.script.index(current, COMMAND) if current is not None else QModelIndex()
        model.setCurrentIndex(index, flags.NoUpdate)
        model.select(selection, flags.ClearAndSelect)
        if rows:
            self.scrollTo(index)

    # --- 右ボタンのメニューと範囲選択、左ボタンでの移動 ---

    def mark(self, rows=(), boundary=-1):
        """操作の対象になる行と、行を入れる境目を示す。"""
        if (rows, boundary) != (self._marked, self._boundary):
            self._marked, self._boundary = rows, boundary
            self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._marked and self._boundary < 0:
            return
        painter = QPainter(self.viewport())
        width = self.viewport().width()
        painter.setPen(QPen(QColor(self.MARK), 1))
        for row in self._marked:
            painter.drawRect(0, self.rowViewportPosition(row), width - 1, self.rowHeight(row) - 2)
        if self._boundary >= 0:
            count = self.script.rowCount()
            top = self.rowViewportPosition(self._boundary) if self._boundary < count else self._bottom()
            painter.fillRect(0, max(0, top - 2), width, 4, QColor(self.MARK))
        painter.end()

    def _bottom(self):
        """最後の行の下端。"""
        last = self.script.rowCount() - 1
        return self.rowViewportPosition(last) + self.rowHeight(last) if last >= 0 else 0

    def _place(self, y):
        """(y の位置の行, 近い方の境目の下の行, 境目の付近か)。最後の行より下では、行を -1 とする。"""
        row = self.rowAt(y)
        if row < 0:
            return -1, self.script.rowCount(), True
        inside, height = y - self.rowViewportPosition(row), self.rowHeight(row)
        return row, row + (inside * 2 >= height), min(inside, height - 1 - inside) * 3 < height

    def _drag(self, y):
        """ドラッグ中の位置に合わせる。表の外に出ている間は、その向きへ送り続ける。"""
        self._pointer, height = y, self.viewport().height()
        if 0 <= y < height:
            self._scroller.stop()
        elif not self._scroller.isActive():
            self._scroller.start()
        row, boundary, _ = self._place(max(0, min(y, height - 1)))
        if self._moving:
            self.mark(boundary=boundary)
        elif (last := self.script.rowCount() - 1) >= 0:
            row = last if row < 0 else row
            first = min(self._pressed[1], last)
            rows = list(range(min(first, row), max(first, row) + 1))
            if rows != self.chosen():
                self.choose(rows, row)

    def _scroll(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + (-1 if self._pointer < 0 else 1) * bar.singleStep())
        self._drag(self._pointer)

    def _end_drag(self):
        self._pressed, self._ranging, self._moving = None, False, False
        self._scroller.stop()
        self.viewport().unsetCursor()
        self.mark()

    def startDrag(self, actions):
        """選んだ行の移動を始める。ほかの画面へは渡さないため、Qt のドラッグは使わない。"""
        self._moving = True
        Tips.shared().hide()
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)

    def keyPressEvent(self, event):
        if self._moving and event.key() == Qt.Key.Key_Escape:
            self._end_drag()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        """右ボタンは mouseReleaseEvent で扱うため、ここではキーだけを受ける。"""
        event.accept()
        if event.reason() == QContextMenuEvent.Reason.Keyboard and (chosen := self.chosen()):
            row = self.currentIndex().row()
            row = row if row in chosen else chosen[0]
            rect = self.visualRect(self.script.index(row, COMMAND))
            self.menu_requested.emit(row, -1, self.viewport().mapToGlobal(rect.center()))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self._end_drag()
            point = event.position().toPoint()
            row = self.rowAt(point.y())
            self._pressed = point, row if row >= 0 else self.script.rowCount() - 1
            Tips.shared().hide()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """動き方のアイコンに重ねている間だけ、その説明をすぐに示す。"""
        point = event.position().toPoint()
        if self._pressed is not None and event.buttons() & Qt.MouseButton.RightButton:
            self._ranging |= (point - self._pressed[0]).manhattanLength() >= QApplication.startDragDistance()
            if self._ranging:
                self._drag(point.y())
            return
        if self._moving:
            if event.buttons() & Qt.MouseButton.LeftButton:
                self._drag(point.y())
                return
            self._end_drag()
        super().mouseMoveEvent(event)
        tips, view, index = Tips.shared(), self.viewport(), self.indexAt(event.position().toPoint())
        kind = self.script.timing(index.row()) if index.isValid() and index.column() == COMMAND else ""
        rect = self.itemDelegate().icon_rect(self.visualRect(index), self.script.depths[index.row()]) if kind else QRect()
        if event.buttons() or not rect.contains(event.position().toPoint()):
            if tips.target is view:
                tips.hide()
        elif (tips.target, tips.part) != (view, index.row()):
            tips.show(view, timing_tip(kind), QRect(view.mapToGlobal(rect.topLeft()), rect.size()))
            tips.part = index.row() if tips.target is view else None

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            asked = self._pressed is not None and not self._ranging
            self._end_drag()
            if asked:
                row, boundary, near = self._place(event.position().toPoint().y())
                self.menu_requested.emit(row, boundary if near else -1, event.globalPosition().toPoint())
            return
        if self._moving and event.button() == Qt.MouseButton.LeftButton:
            boundary = self._boundary
            self._end_drag()
            if boundary >= 0:
                self.rows_dropped.emit(boundary)
            return
        super().mouseReleaseEvent(event)
        index = self.indexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and index.isValid() and index.column() == PARAMETERS \
                and not event.modifiers() and len(self.chosen()) == 1:
            option = QStyleOptionViewItem()
            self.initViewItemOption(option)
            option.rect = self.visualRect(index)
            if name := self.itemDelegate().part_at(option, index, event.position().x()):
                self.parameter_clicked.emit(index.row(), name)


class CommandPicker(QDialog):
    """命令を、分類別の一覧と検索から選ぶ。結果は command。inside なら、範囲を始める命令を選べない。"""

    # 1 段に並べる数
    COLUMNS = 7

    def __init__(self, names, parent=None, title="命令を追加", inside=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 0)
        self.command = None
        layout = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText="名前で探す（Enter で最初の候補を選ぶ）", clearButtonEnabled=True)
        put(self.search, "命令の名前の一部を入力すると、絞り込みます")
        layout.addWidget(self.search)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.note = QLabel(wordWrap=True)
        self.note.setMinimumHeight(self.note.fontMetrics().height() * 3)
        self.note.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.note)
        self.buttons, tint = {}, colors()
        for line, (category, label) in enumerate(CATEGORIES.items()):
            grid.addWidget(QLabel(f'<span style="color:{tint[category]}">■</span>&nbsp;{label}&nbsp;&nbsp;'), line, 0)
            box = QWidget()
            lines = QVBoxLayout(box)
            lines.setContentsMargins(0, 2, 0, 2)
            lines.setSpacing(2)
            found = [command for command in COMMANDS.values() if command.category == category]
            for first in range(0, len(found), self.COLUMNS):
                row = QHBoxLayout()
                lines.addLayout(row)
                for command in found[first:first + self.COLUMNS]:
                    kind = timing_of({"command": command.id, "parameters": {}})
                    button = put(QPushButton(names.command(command.id), autoDefault=False), f"{command.description}\n{TIMINGS[kind][0]}",
                                 "範囲の中に、別の範囲は置けません。中の処理を別のスクリプトに分けてください")
                    button.setEnabled(not (inside and command.block == "open"))
                    button.setIcon(timing_icon(kind))
                    button.setProperty("words", f"{command.id} {names.command(command.id)}".casefold())
                    button.clicked.connect(lambda _, name=command.id: self.choose(name))
                    button.installEventFilter(self)
                    row.addWidget(button)
                    self.buttons[command.id] = button
                row.addStretch()
            grid.addWidget(box, line, 1)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._first)
        self.search.setFocus()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Enter, QEvent.Type.FocusIn):
            self.note.setText(watched.toolTip())
        return super().eventFilter(watched, event)

    def _filter(self, text):
        for button in self.buttons.values():
            button.setVisible(text.strip().casefold() in button.property("words"))

    def _first(self):
        for name, button in self.buttons.items():
            if not button.isHidden() and button.isEnabled():
                self.choose(name)
                return

    def choose(self, name):
        self.command = name
        self.accept()
