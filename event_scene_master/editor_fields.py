"""共通命令定義を Qt の型付き入力欄へ変換する。"""

from copy import deepcopy
from decimal import Decimal, DecimalException
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .commands import Field, POSE
from .validation import _priority


_MISSING = object()
_TARGET = (Field("scope", "scene|local"), Field("name", "id"))
_DECLARATION_TYPES = "bool|int|float|string"
_OBJECTS = {
    "target": _TARGET,
    "condition": (Field("left", "value"), Field("operator", "==|!=|<|<=|>|>="), Field("right", "value")),
    "pose": POSE,
    "pivot": (Field("x", "unit"), Field("y", "unit")),
    "case": (Field("match", "scalar"),),
    "choice": (Field("id", "id"), Field("text", "string")),
    "declaration": (Field("type", _DECLARATION_TYPES), Field("initialValue", "scalar")),
    "inputDeclaration": (Field("type", _DECLARATION_TYPES), Field("defaultValue", "scalar", False)),
    "outputDeclaration": (Field("type", _DECLARATION_TYPES),),
}
_COLLECTIONS = {"cases": ("case", False), "choices": ("choice", False),
                "valueMap": ("value", True), "targetMap": ("target", True),
                "variables": ("declaration", True), "inputs": ("inputDeclaration", True),
                "outputs": ("outputDeclaration", True)}


def _summary(value, labels=None, *, named=False):
    labels = labels or {}
    if isinstance(value, dict):
        if value.get("kind") == "literal":
            return _summary(value["value"], labels)
        if "scope" in value and "name" in value:
            return f"{value['scope']}.{value['name']}"
        return " / ".join(f"{key if named else labels.get(key, key)}: {_summary(item, labels)}"
                          for key, item in value.items() if key != "commands" or named)
    if isinstance(value, list):
        return f"{len(value)} 件"
    return str(value)


class FieldInput(QWidget):
    changed = Signal()

    def __init__(self, field, value=_MISSING, *, options=None, labels=None, parent=None):
        super().__init__(parent)
        self.field = field
        self.labels = labels or {}
        self.options = options or {}
        self.current = value if value is _MISSING else deepcopy(value)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enabled_field = None
        if not field.required:
            self.enabled_field = QCheckBox("指定")
            self.enabled_field.setChecked(value is not _MISSING)
            layout.addWidget(self.enabled_field)
        initial = (json.loads(field.default_json) if field.default_json is not None else _MISSING) if value is _MISSING else value
        rule = field.rule
        if rule in _OBJECTS or rule in _COLLECTIONS or rule in {"value", "scalar"}:
            self.control = QPushButton("設定…" if initial is _MISSING else self._summary(initial) or "設定…")
            self.control.clicked.connect(self._open)
        elif "|" in rule or rule == "bool" or field.name in self.options:
            self.control = QComboBox()
            if "|" in rule:
                items = rule.split("|")
            elif rule == "bool":
                items = ["true", "false"]
            else:
                self.control.setEditable(True)
                items = ["", *self.options[field.name]]
            self.control.addItems(items)
            if initial is not _MISSING:
                text = str(initial).lower() if rule == "bool" else str(initial)
                self.control.setCurrentText(text)
            self.control.currentTextChanged.connect(self.changed)
        else:
            self.control = QLineEdit("" if initial is _MISSING else str(initial))
            if rule == "priority":
                self.control.setToolTip("表示優先順位（-10000.0～10000.0、0.1刻み）")
            self.control.textChanged.connect(self.changed)
        self.control.setObjectName(field.name)
        layout.addWidget(self.control, 1)
        if self.enabled_field is not None:
            self.control.setEnabled(self.enabled_field.isChecked())
            self.enabled_field.toggled.connect(self.control.setEnabled)
            self.enabled_field.toggled.connect(self.changed)

    def _open(self):
        rule = self.field.rule
        if rule in _COLLECTIONS:
            dialog = _Collection(rule, self.current, self.options, self)
        elif rule in {"value", "scalar", "condition"}:
            dialog = _Variant(rule, self.current, self.options, self)
        else:
            dialog = _ObjectDialog(rule, self.current, self.options, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.current = dialog.result_value
            self.control.setText(self._summary(self.current) or "設定…")
            self.changed.emit()

    def _summary(self, value):
        return _summary(value, self.labels, named=self.field.rule in {"valueMap", "targetMap"})

    def value(self):
        if self.enabled_field is not None and not self.enabled_field.isChecked():
            return _MISSING
        if isinstance(self.control, QPushButton):
            if self.current is _MISSING and self.field.default_json is not None:
                return json.loads(self.field.default_json)
            if self.current is _MISSING:
                raise ValueError(f"{self.field.name} を設定してください。")
            return deepcopy(self.current)
        if isinstance(self.control, QComboBox):
            text = self.control.currentText()
        else:
            text = self.control.text()
        rule = self.field.rule
        if rule == "bool":
            return text == "true"
        if rule == "priority":
            try:
                number = Decimal(text)
                if number.is_finite() and _priority(number):
                    return float(number)
            except DecimalException as error:
                raise ValueError("表示優先順位に数値を入力してください。") from error
            raise ValueError("表示優先順位は -10000.0～10000.0 の 0.1 刻みで指定してください。")
        if rule in {"unit", "duration", "number", "pan", "positive"}:
            try:
                return float(text)
            except ValueError as error:
                raise ValueError(f"{self.field.name} に数値を入力してください。") from error
        if rule in {"id", "coordinate", "color"} and not text.strip():
            raise ValueError(f"{self.field.name} を入力してください。")
        return text


class Fields(QWidget):
    changed = Signal()

    def __init__(self, fields, values=None, options=None, parent=None, *, labels=None):
        super().__init__(parent)
        self.inputs = {}
        layout = QFormLayout(self)
        for field in fields:
            widget = FieldInput(field, (values or {}).get(field.name, _MISSING), options=options, labels=labels)
            widget.changed.connect(self.changed)
            self.inputs[field.name] = widget
            layout.addRow((labels or {}).get(field.name, field.name), widget)

    def values(self):
        result = {}
        for name, widget in self.inputs.items():
            value = widget.value()
            if value is not _MISSING:
                result[name] = value
        return result


class _ValueDialog(QDialog):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.body = QVBoxLayout(self)
        self.result_value = None

    def buttons(self):
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        self.body.addWidget(buttons)

    def _accept(self):
        try:
            self.result_value = self.collect()
        except ValueError as error:
            QMessageBox.warning(self, "入力を確認", str(error))
            return
        self.accept()


class _ObjectDialog(_ValueDialog):
    def __init__(self, rule, value, options, parent):
        super().__init__(rule, parent)
        self.form = Fields(_OBJECTS[rule], {} if value is _MISSING else value, options, labels=parent.labels)
        self.body.addWidget(self.form)
        self.buttons()

    def collect(self):
        return self.form.values()


class _Variant(_ValueDialog):
    def __init__(self, rule, value, options, parent):
        super().__init__(rule, parent)
        self.rule = rule
        self.value = value
        self.options = options
        self.labels = parent.labels
        self.kind = QComboBox()
        if rule == "condition":
            self.kind.addItems(["比較", "インスタンスの有無"])
            selected = int(isinstance(value, dict) and "instanceExists" in value)
        else:
            self.kind.addItems(["文字列", "整数", "実数", "真偽値"] + (["変数"] if rule == "value" else []))
            raw = value.get("value", _MISSING) if isinstance(value, dict) else value
            selected = 4 if isinstance(value, dict) and value.get("kind") == "variable" else {
                str: 0, int: 1, float: 2, bool: 3,
            }.get(type(raw), 0)
        self.kind.setCurrentIndex(selected)
        self.body.addWidget(self.kind)
        self.slot = QVBoxLayout()
        self.body.addLayout(self.slot)
        self.kind.currentIndexChanged.connect(self._rebuild)
        self._rebuild()
        self.buttons()

    def _rebuild(self):
        if self.slot.count():
            widget = self.slot.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        index = self.kind.currentIndex()
        if self.rule == "condition":
            fields = (Field("instanceExists", "value"),) if index else _OBJECTS["condition"]
            self.form = Fields(fields, self.value if isinstance(self.value, dict) else {}, self.options, labels=self.labels)
        elif index == 4:
            self.form = Fields(_TARGET, self.value if isinstance(self.value, dict) else {}, self.options, labels=self.labels)
        else:
            value = self.value.get("value", _MISSING) if isinstance(self.value, dict) else self.value
            value_rule = ("string", "string", "number", "bool")[index]
            initial = {} if value is _MISSING else {"value": value}
            self.form = Fields((Field("value", value_rule),), initial, self.options, labels=self.labels)
        self.slot.addWidget(self.form)

    def collect(self):
        values = self.form.values()
        index = self.kind.currentIndex()
        if self.rule == "condition":
            return values
        if index == 4:
            return {"kind": "variable", **values}
        value = values["value"]
        if index == 1:
            value = int(value)
        return {"kind": "literal", "value": value} if self.rule == "value" else value


class _Collection(_ValueDialog):
    def __init__(self, rule, value, options, parent):
        super().__init__(rule, parent)
        self.rule, self.named = _COLLECTIONS[rule]
        self.options = options
        self.labels = parent.labels
        self.rows = []
        area = QScrollArea(widgetResizable=True)
        content = QWidget()
        self.rows_layout = QVBoxLayout(content)
        area.setWidget(content)
        self.body.addWidget(area)
        self.resize(540, 350)
        if value is not _MISSING:
            for name, item in (value.items() if self.named else enumerate(value)):
                self._add(str(name), item)
        add = QPushButton("項目を追加")
        add.clicked.connect(lambda: self._add("", _MISSING))
        self.body.addWidget(add)
        self.buttons()

    def _add(self, name, value):
        card = QWidget()
        layout = QVBoxLayout(card)
        name_box = QLineEdit(name) if self.named else None
        if name_box is not None:
            name_box.setPlaceholderText("名前")
            layout.addWidget(name_box)
        existing = value if isinstance(value, dict) else {}
        if self.rule in ("target", "value"):
            config = FieldInput(Field("value", self.rule), value, options=self.options, labels=self.labels)
        else:
            config = Fields(_OBJECTS[self.rule], existing, self.options, labels=self.labels)
        layout.addWidget(config)
        record = (card, name_box, config, existing.get("commands"))
        self.rows.append(record)
        remove = QPushButton("項目を削除")
        remove.clicked.connect(lambda: self._remove(record))
        layout.addWidget(remove)
        self.rows_layout.addWidget(card)

    def _remove(self, record):
        self.rows.remove(record)
        record[0].hide()
        record[0].deleteLater()

    def collect(self):
        result = {} if self.named else []
        for _, name, widget, commands in self.rows:
            item = widget.value() if isinstance(widget, FieldInput) else widget.values()
            if commands is not None:
                item["commands"] = deepcopy(commands)
            if self.named:
                key = name.text().strip()
                if not key or key in result:
                    raise ValueError("空欄または重複した名前があります。")
                result[key] = item
            else:
                if self.rule == "case":
                    item.setdefault("commands", [])
                result.append(item)
        return result
