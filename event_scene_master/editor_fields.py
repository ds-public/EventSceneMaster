"""選んだ行の入力欄。値の型ごとに入力の手段を分け、誤った値を入れられないようにする。

命令ごとの分岐は書かない。新しい型を増やすときだけ、_FIELDS に入力欄を加える。
"""

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QToolButton, QVBoxLayout, QWidget,
)

from .commands import COMMANDS, TIMINGS, TWEEN_DEFAULTS, TWEEN_PROPERTIES, can_be_awaited, timing_of, tween_text, unused, value
from .theme import colors
from .timing_icons import timing_icon, timing_tip
from .tips import put, put_choice, put_inside, put_seconds

FRAMES = "フレーム"
EMPTY = "（選んでください）"


class _WheelGuard(QObject):
    """欄を選んでいない間は、画面を動かすためのホイールで値を変えない。"""

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and not watched.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(watched, event)


def _guard(widget):
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    widget.installEventFilter(_WheelGuard(widget))
    return widget


def combo(options, current, changed):
    """options は [(値, 表示)] か [(値, 表示, 説明)]。今の値が候補になければ、その値も示す。"""
    box = _guard(QComboBox())
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    if current in (None, "") and "" not in [item for item, *_ in options]:
        box.addItem(EMPTY, "")
    elif current not in (None, "") and current not in [item for item, *_ in options]:
        box.addItem(f"{current}（見つかりません）", current)
    for item, text, *tip in options:
        box.addItem(text, item)
        if tip:
            box.setItemData(box.count() - 1, tip[0], Qt.ItemDataRole.ToolTipRole)
    box.setCurrentIndex(max(0, box.findData(current if current is not None else "")))
    box.activated.connect(lambda _: changed(box.currentData()))
    return box


def number(current, minimum, maximum, decimals, unit, changed):
    box = _guard(QDoubleSpinBox())
    box.setDecimals(decimals)
    box.setRange(minimum, maximum)
    box.setSingleStep(1 if decimals == 0 or maximum - minimum > 1000 else 0.1)
    box.setCorrectionMode(QDoubleSpinBox.CorrectionMode.CorrectToNearestValue)
    if unit:
        box.setSuffix(" " + unit)
    box.setValue(current if isinstance(current, (int, float)) else 0)

    def send(item):
        item = round(item, decimals)
        changed(int(item) if item == int(item) else item)
    box.valueChanged.connect(send)
    return box


def _pair(*widgets):
    box = QWidget()
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        layout.addWidget(widget, 1 if not isinstance(widget, (QPushButton, QLabel)) else 0)
    return box


class _TweenField(QWidget):
    """Tween の 1 項目。動かすかのチェックと、折りたためる開始値と終了値の欄。

    folds は、利用者が開閉した {項目: 開いているか}。開閉していなければ、動かす項目だけを開く。
    """

    def __init__(self, parameter, current, label, folds, changed):
        super().__init__()
        self.name, self.folds, self.changed = parameter.name, folds, changed
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.arrow = put(QToolButton(autoRaise=True), "開始値と終了値の欄を、開くか閉じます。ほかの行を選んでも、同じ開き方にします")
        self.arrow.clicked.connect(self._toggle)
        self.use = put(QCheckBox(label), parameter.description)
        self.use.setChecked(current is not None)
        self.text = QLabel()
        self.text.setForegroundRole(self.text.palette().ColorRole.PlaceholderText)
        line = _pair(self.arrow, self.use, self.text)
        line.layout().setStretch(1, 0)
        line.layout().setStretch(2, 1)
        layout.addWidget(line)
        self.body = QWidget()
        self.form = form = QFormLayout(self.body)
        form.setContentsMargins(26, 0, 0, 6)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addWidget(self.body)
        item = current if isinstance(current, dict) else {}
        self.now = put(QCheckBox("現在の値から始める"), "この行に達したときの値から変え始めます。外すと、開始値を決められます", "この項目を動かしません")
        self.now.setChecked(item.get("from") is None)
        self.start, self._starts = self._values(item.get("from"))
        self.end, self._ends = self._values(item.get("to"))
        put_inside(self.start, "変わり始めの値", "この項目を動かしません")
        put_inside(self.end, "変わり終わりの値", "この項目を動かしません")
        form.addRow("開始値", self.now)
        form.addRow("", self.start)
        form.addRow("終了値", self.end)
        self.use.toggled.connect(self._used)
        self.now.toggled.connect(self._edited)
        self._show()
        self.unfold(folds.get(self.name, current is not None))

    def _values(self, item):
        """(入力欄, 数値欄の一覧)。形が合わない値は、既定値で示す。"""
        low, high, decimals, unit = TWEEN_PROPERTIES[self.name]
        pair, default = self.name == "position", TWEEN_DEFAULTS[self.name]
        items = item if pair else [item]
        if not isinstance(items, list) or len(items) != (2 if pair else 1) or not all(type(part) in (int, float) for part in items):
            items = default if pair else [default]
        boxes = [number(part, low, high, decimals, unit, self._edited) for part in items]
        if pair:
            # 2 つ並べても、入力欄の幅に収める
            for box in boxes:
                box.setMinimumWidth(72)
        return (_pair(QLabel("横"), boxes[0], QLabel("縦"), boxes[1]) if pair else boxes[0]), boxes

    def value(self):
        if not self.use.isChecked():
            return None

        def read(boxes):
            found = [round(box.value(), box.decimals()) for box in boxes]
            found = [int(item) if item == int(item) else item for item in found]
            return found if self.name == "position" else found[0]
        return {**({} if self.now.isChecked() else {"from": read(self._starts)}), "to": read(self._ends)}

    def _used(self, on):
        if on:
            self.unfold(True)
        self._edited()

    def _edited(self, *_):
        self._show()
        self.changed(self.value())

    def _show(self):
        used, value = self.use.isChecked(), self.value()
        self.now.setEnabled(used)
        self.end.setEnabled(used)
        self.start.setEnabled(used)
        # 使わない間は、縦の長さを抑えるために隠す
        self.form.setRowVisible(self.start, not self.now.isChecked())
        self.text.setText(tween_text(self.name, value) if used else "")

    def _toggle(self):
        self.folds[self.name] = self.body.isHidden()
        self.unfold(self.folds[self.name])

    def unfold(self, on):
        self.body.setVisible(on)
        self.text.setVisible(not on)
        self.arrow.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)

    def focus_target(self):
        """表の値を押したときに移る欄。"""
        self.unfold(True)
        return self._ends[0] if self.use.isChecked() else self.use


class _OperandField(QWidget):
    """固定値か、変数の今の値。"""

    def __init__(self, options, current, changed):
        super().__init__()
        item = current if isinstance(current, dict) else {}
        by_name = "variable" in item
        self.kind = combo([(False, "固定値"), (True, "変数")], by_name, lambda on: on != by_name and changed({"variable" if on else "value": ""}, True))
        self.kind.setMinimumWidth(92)
        put(self.kind, "決まった値を使うか、変数の今の値を使うか")
        if by_name:
            self.field = combo(options, item["variable"], lambda name: changed({"variable": name}))
        else:
            self.field = QLineEdit(str(item.get("value", "")))
            self.field.textEdited.connect(lambda text: changed({"value": text}))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.kind)
        layout.addWidget(self.field, 1)

    def focus_target(self):
        """表の値を押したときに移る欄。"""
        return self.field


class RowForm(QWidget):
    """1 行分の入力欄。値を変えるたびに changed({項目: 値}, 入力欄を作り直すか) を送る。

    folds は、折りたためる項目の開閉の記録で、行を選び直しても使い回す。
    repeats(行) は、使う素材が終わらずに繰り返すかを返す。
    choices(型, パラメータ, 行) は、選択式の型の候補を [(値, 表示)] か [(値, 表示, 説明)] で返す。
    """

    changed = Signal(dict, bool)
    replace_requested = Signal()
    # 以前の形式のラベルを消す
    label_dropped = Signal()

    def __init__(self, row, names, choices, folds=None, repeats=lambda row: False, parent=None):
        super().__init__(parent)
        self.row, self.names, self.choices = row, names, choices
        self.repeats = repeats
        self.controls, self.folds = {}, {} if folds is None else folds
        layout = QVBoxLayout(self)
        command = COMMANDS.get(row["command"])
        title = QLabel(names.command(row["command"]))
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)
        if names.command(row["command"]) != row["command"]:
            layout.addWidget(self._weak(row["command"]))
        if command:
            self.timing_icon, self.timing_text = QLabel(), self._weak("")
            line = _pair(self.timing_icon, self.timing_text)
            line.layout().setStretch(1, 1)
            layout.addWidget(line)
            layout.addWidget(self._weak(command.description))
        self.problem = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.problem.setStyleSheet(f"color: {colors()['error']}; font-weight: bold;")
        layout.addWidget(self.problem)
        if row.get("label"):
            drop = put(QPushButton(f"ラベル「{row['label']}」を消す"), "流れを If などで書き直してから、残っているラベルを消します")
            drop.clicked.connect(self.label_dropped)
            layout.addWidget(drop, 0, Qt.AlignmentFlag.AlignLeft)
        self.form = form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        for parameter in command.parameters if command else ():
            widget = getattr(self, "_" + parameter.type)(parameter, value(row, parameter))
            if parameter.type in ("bool", "tween"):
                # 名前は、チェックボックスに付ける
                form.addRow(widget)
            else:
                suffix = "" if parameter.required else "（省略できます）"
                form.addRow(names.parameter(parameter.name) + suffix, widget)
            if isinstance(widget, QPlainTextEdit):
                put(widget, parameter.description)
            elif isinstance(widget, QComboBox):
                put_choice(widget, parameter.description)
            else:
                put_inside(widget, parameter.description, self._needed(command, parameter))
            if parameter.unit == FRAMES:
                put_seconds(widget, parameter.description)
            if parameter.needs:
                widget.setProperty("tipsReason", self._needed(command, parameter))
            self.controls[parameter.name] = widget
        if command:
            self._show_timing()
            # 入力欄を作り直さない変更でも、動き方の表示を合わせる
            self.changed.connect(self._follow)
        change = put(QPushButton("別の命令に変える…"), "この行の命令を選び直します。同じ項目の値は残します")
        change.clicked.connect(self.replace_requested)
        layout.addSpacing(12)
        layout.addWidget(change, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()

    def _needed(self, command, parameter):
        """ほかの項目が空のため、使えないときの理由。"""
        if not parameter.needs:
            return ""
        return "変数を選んでいません" if command.parameter(parameter.needs).type == "variable" else f"「{self.names.parameter(parameter.needs)}」が空です"

    @staticmethod
    def _weak(text):
        label = QLabel(text, wordWrap=True)
        label.setForegroundRole(label.palette().ColorRole.PlaceholderText)
        return label

    def _follow(self, changes, _):
        self.row = {**self.row, "parameters": {**self.row["parameters"], **changes}}
        self._show_timing()

    def _show_timing(self):
        """今の入力値での動き方を示し、「待機」で待つかを選べない間は、その欄を使えなくする。"""
        repeats = self.repeats(self.row)
        kind = timing_of(self.row, repeats)
        self.timing_icon.setPixmap(timing_icon(kind).pixmap(20, 20))
        self.timing_text.setText(TIMINGS[kind][0])
        for label in (self.timing_icon, self.timing_text):
            put(label, timing_tip(kind))
        for parameter in COMMANDS[self.row["command"]].parameters:
            if parameter.needs:
                self.controls[parameter.name].setEnabled(not unused(self.row, parameter))
        if box := self.controls.get("awaited"):
            box.setEnabled(can_be_awaited(self.row, repeats))
            box.setProperty("tipsReason", "終わらずに繰り返すものと、時間が 0 のものは、待つかどうかを選べません")

    def show_problems(self, problems):
        self.problem.setText("\n".join(
            (f"{self.names.parameter(item.parameter)}: " if item.parameter else "") + item.message for item in problems))
        self.problem.setVisible(bool(problems))

    def focus(self, name):
        """項目の入力欄へ移る。"""
        widget = self.controls.get(name)
        if widget is None:
            return
        target = widget.focus_target() if hasattr(widget, "focus_target") else widget if widget.focusPolicy() != Qt.FocusPolicy.NoFocus else next(
            (item for item in widget.findChildren(QWidget)
             if item.focusPolicy() != Qt.FocusPolicy.NoFocus and item.isEnabled()), widget)
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        if isinstance(target, (QLineEdit, QDoubleSpinBox)):
            target.selectAll()

    def _send(self, name, item, rebuild=False):
        # 自分を作り直す場合があるため、部品の処理が終わってから伝える
        if rebuild:
            QTimer.singleShot(0, self, lambda: self.changed.emit({name: item}, True))
        else:
            self.changed.emit({name: item}, False)

    # --- 型ごとの入力欄 ---

    def _bool(self, parameter, current):
        box = QCheckBox(self.names.parameter(parameter.name))
        box.setChecked(current is True)
        box.toggled.connect(lambda on: self._send(parameter.name, on))
        return box

    def _number(self, parameter, current):
        return number(current, parameter.minimum, parameter.maximum, parameter.decimals, parameter.unit,
                      lambda item: self._send(parameter.name, item))

    def _choice(self, parameter, current):
        def send(item):
            self._send(parameter.name, item, True)
        return combo([(item, self.names.option(parameter.name, item)) for item in parameter.options], current, send)

    def _reference(self, parameter, current):
        return combo(self.choices(parameter.type, parameter, self.row), current,
                     lambda item: self._send(parameter.name, item, True))

    _asset = _animation = _behavior = _instance = _script = _effect = _state = _animationEvent = _reference

    def _parent(self, parameter, current, dependent, initial):
        """選び直すと、型が dependent の値を決め直す選択欄。initial は、新しい行から初めの値を返す関数。"""
        def send(item):
            row = {**self.row, "parameters": {**self.row["parameters"], parameter.name: item}}
            changes = {parameter.name: item, **{other.name: initial(row) for other in COMMANDS[self.row["command"]].parameters
                                                if other.type == dependent}}
            QTimer.singleShot(0, self, lambda: self.changed.emit(changes, True))
        return combo(self.choices(parameter.type, parameter, self.row), current, send)

    def _stateGroup(self, parameter, current):
        return self._parent(parameter, current, "state", lambda row: "")

    def _stateParameter(self, parameter, current):
        return self._parent(parameter, current, "stateValue", lambda row: True if self.choices("stateValue", None, row) else 0)

    def _stateValue(self, parameter, current):
        """候補がなければ、数値の欄とする。"""
        if options := self.choices(parameter.type, parameter, self.row):
            return combo(options, current, lambda item: self._send(parameter.name, item))
        return number(current, -1000000, 1000000, 3, "", lambda item: self._send(parameter.name, item))

    def _text(self, parameter, current):
        box = QLineEdit(str(current))
        box.textEdited.connect(lambda text: self._send(parameter.name, text))
        return box

    def _newInstance(self, parameter, current):
        box = self._text(parameter, current)
        box.setPlaceholderText("例: 少年")
        box.textEdited.disconnect()
        box.textEdited.connect(lambda text: self._send(parameter.name, text.strip()))
        return box

    def _longText(self, parameter, current):
        box = QPlainTextEdit(str(current), tabChangesFocus=True)
        box.setFixedHeight(box.fontMetrics().height() * 5 + 14)
        box.textChanged.connect(lambda: self._send(parameter.name, box.toPlainText()))
        return box

    def _tween(self, parameter, current):
        return _TweenField(parameter, current, self.names.parameter(parameter.name), self.folds, lambda item: self._send(parameter.name, item))

    def _choices(self, parameter, current):
        # 以前の形式のラベルは、結果を入れる変数を決めるまで残す
        items = [{"text": "", **item} for item in current if isinstance(item, dict)] if isinstance(current, list) else []
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)

        def send(rebuild=False):
            self._send(parameter.name, [dict(item) for item in items], rebuild)

        def change(item, text):
            item["text"] = text
            send()

        def remove(index):
            del items[index]
            send(True)

        def add():
            items.append({"text": ""})
            send(True)
        for index, item in enumerate(items):
            text = put(QLineEdit(str(item["text"]), placeholderText="選択肢の文"), "選択肢として表示する文。{名前} と書くと、変数の値に置き換わります")
            text.textEdited.connect(lambda found, item=item: change(item, found))
            drop = put(QPushButton("×"), "この選択肢を削除します。後の選択肢の番号が変わります")
            drop.setFixedWidth(28)
            drop.clicked.connect(lambda _, index=index: remove(index))
            layout.addWidget(_pair(QLabel(f"{index + 1}:"), text, drop))
        plus = put(QPushButton("選択肢を追加"), "選択肢を、終わりに加えます")
        plus.clicked.connect(lambda _: add())
        layout.addWidget(plus, 0, Qt.AlignmentFlag.AlignLeft)
        return box

    def _variable(self, parameter, current):
        """値を変える項目では、新しい名前も入力できる。"""
        options = self.choices(parameter.type, parameter, self.row)
        if not parameter.writes:
            first = [] if parameter.required else [("", "（条件なし）", "いつも実行します")]
            return combo(first + options, current, lambda item: self._send(parameter.name, item))
        box = _guard(QComboBox(editable=True, insertPolicy=QComboBox.InsertPolicy.NoInsert))
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for name, text, tip in options:
            box.addItem(text, name)
            box.setItemData(box.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
        # 入力の途中で、似た名前に置き換えない
        box.setCompleter(None)
        box.setCurrentIndex(-1)
        box.setEditText(str(current))
        box.lineEdit().setPlaceholderText("選ぶか、新しい名前を入力")
        box.editTextChanged.connect(lambda text: self._send(parameter.name, text.strip()))
        return box

    def _operand(self, parameter, current):
        return _OperandField(self.choices("variable", parameter, self.row), current, lambda item, rebuild=False: self._send(parameter.name, item, rebuild))
