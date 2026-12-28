"""編集画面から開く画面。変数、画面演出、命令の名前、素材のフォルダ、素材の登録と設定、スクリプトの設定。"""

from math import gcd
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSlider, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .assets import ROOTS, AssetError, AssetLibrary, relative_root
from .preview import PreviewCanvas
from .qt_dialogs import FileDialog
from .script import DEFAULT_RESOLUTION, EFFECT_DEFAULTS, MAX_RESOLUTION, MOTIONS, SHAPES, effect_values, rgba, variable_uses
from .text_conversion import Names, check_names, common_names
from .tips import put, put_tabs

KIND_LABELS = {"sprite": "スプライト", "particle": "パーティクル", "se": "SE", "bgm": "BGM", "jingle": "Jingle"}
MOTION_LABELS = {"uniform": "全体が一様", "center": "中央から", "edges": "外側から", "left": "左から", "right": "右から",
                 "top": "上から", "bottom": "下から"}
SHAPE_LABELS = {"rectangle": "四角", "circle": "真円", "ellipse": "楕円"}
ITEM = Qt.ItemDataRole.UserRole
PROBLEM_COLOR = "#D9534F"
PROBLEM_STYLE = f"color: {PROBLEM_COLOR};"
# よく使う解像度。選ぶと、幅と高さの欄に入る
RESOLUTIONS = (320, 240), (384, 216), (480, 270), DEFAULT_RESOLUTION, (960, 540), (1280, 720), (1920, 1080)
assert set(MOTION_LABELS) == set(MOTIONS) and set(SHAPE_LABELS) == set(SHAPES)


def confirm(parent, title, text):
    yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
    return QMessageBox.question(parent, title, text, yes | no, no) == yes


class _Dialog(QDialog):
    """下に理由とボタンを置く画面。apply が文字列を返したら、閉じずに理由を示す。"""

    accept_text, accept_tip = "決定", "この内容を反映します。保存するまで、ファイルは変わりません"

    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.layout_ = QVBoxLayout(self)

    def finish_layout(self):
        self.notice = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.notice.setStyleSheet(PROBLEM_STYLE)
        self.layout_.addWidget(self.notice)
        buttons = QDialogButtonBox()
        self.accept_button = put(buttons.addButton(self.accept_text, QDialogButtonBox.ButtonRole.AcceptRole), self.accept_tip)
        put(buttons.addButton("キャンセル", QDialogButtonBox.ButtonRole.RejectRole), "何も変えずに閉じます（Esc）")
        buttons.accepted.connect(self.finish)
        buttons.rejected.connect(self.reject)
        self.layout_.addWidget(buttons)

    def finish(self):
        try:
            self.apply()
        except (ValueError, OSError) as error:
            self.notice.setText(str(error))
        else:
            self.accept()


class ScriptSettings(_Dialog):
    """スクリプトの追加と設定。script_id を省くと追加する。結果は script_id。"""

    def __init__(self, parent, document, script_id=None):
        super().__init__(parent, "スクリプトの設定" if script_id else "スクリプトの追加")
        self.document, self.old = document, script_id
        self.resize(420, 0)
        form = QFormLayout()
        self.name = QLineEdit(script_id or "", placeholderText="例: 森への旅立ち")
        put(self.name, "スクリプトの名前。変えると、このスクリプトを使う命令も変わります")
        form.addRow("ID", self.name)
        self.event = QCheckBox("イベントの起点にする（ゲームから直接始める）")
        put(self.event, "ゲームから始められるスクリプトにします。ほかのスクリプトからだけ使うものは外します")
        self.event.setChecked(script_id in document.shared["events"])
        form.addRow(self.event)
        self.layout_.addLayout(form)
        self.finish_layout()

    def apply(self):
        name = self.name.text().strip()
        if self.old is None:
            self.document.add_script(name)
            if self.event.isChecked():
                self.document.set_shared("events", [*self.document.shared["events"], name])
        elif name != self.old or self.event.isChecked() != (self.old in self.document.shared["events"]):
            self.document.configure_script(self.old, name, self.event.isChecked())
        self.script_id = name


class RootSettings(_Dialog):
    """素材のルートフォルダ。"""

    def __init__(self, parent, document, project):
        super().__init__(parent, "素材のフォルダ")
        self.document, self.project = document, project
        self.roots = dict(document.shared["roots"])
        self.resize(620, 0)
        self.layout_.addWidget(QLabel("プレビューで使う素材のルートフォルダを決めます。プロジェクトには、相対パスで保存します。", wordWrap=True))
        form = QFormLayout()
        self.layout_.addLayout(form)
        self.boxes = {}
        for name, label in (("sprites", "スプライトとパーティクル"), ("sounds", "SE、BGM、Jingle")):
            box = self.boxes[name] = QLineEdit(self.roots[name], readOnly=True, placeholderText="決まっていません")
            put(box, "素材のルートフォルダ。プロジェクトのフォルダから見た相対パスです")
            button = put(QPushButton("選ぶ…"), f"{label}を置いたフォルダを選びます")
            button.clicked.connect(lambda _, name=name: self.pick(name))
            row = QHBoxLayout()
            row.addWidget(box, 1)
            row.addWidget(button)
            form.addRow(label, row)
        self.finish_layout()

    def pick(self, name):
        start = (self.project / self.roots[name]).resolve() if self.roots[name] else self.project.parent
        folder = FileDialog.getExistingDirectory(self, "素材のルートフォルダを選ぶ", str(start))
        if not folder:
            return
        try:
            self.roots[name] = relative_root(self.project, self.project.__class__(folder))
            self.boxes[name].setText(self.roots[name])
            self.notice.setText("")
        except AssetError as error:
            self.notice.setText(str(error))

    def apply(self):
        self.document.set_shared("roots", self.roots)


class ResolutionSettings(_Dialog):
    """イベントの画面の解像度。"""

    def __init__(self, parent, document):
        super().__init__(parent, "解像度の設定")
        self.document = document
        self.resize(440, 0)
        self.layout_.addWidget(QLabel("イベントを表示する画面の広さです。スクリプトの位置は、この画面の下中央を (0, 0) とするピクセル数です。\n"
                                      "解像度を変えても、入力済みの位置と、編集した HUD の値は変わりません。", wordWrap=True))
        form = QFormLayout()
        self.layout_.addLayout(form)
        self.preset = put(QComboBox(), "よく使う解像度から選びます")
        self.preset.addItem("自由に決める", None)
        for size in RESOLUTIONS:
            self.preset.addItem("{} × {}（{}）".format(*size, self.ratio(*size)) + ("　既定" if size == DEFAULT_RESOLUTION else ""), size)
        self.preset.activated.connect(self.pick)
        form.addRow("よく使う解像度", self.preset)
        self.boxes = []
        for label, value in zip(("幅", "高さ"), document.shared["resolution"].values()):
            box = QSpinBox()
            box.setRange(1, MAX_RESOLUTION)
            box.setSuffix(" px")
            box.setValue(value)
            put(box, f"画面の{label}")
            box.valueChanged.connect(self.show_ratio)
            form.addRow(label, box)
            self.boxes.append(box)
        self.aspect = QLabel()
        form.addRow("縦横比", self.aspect)
        self.finish_layout()
        self.show_ratio()

    @staticmethod
    def ratio(width, height):
        common = gcd(width, height)
        return f"{width // common}:{height // common}"

    def size_(self):
        return tuple(box.value() for box in self.boxes)

    def pick(self):
        for box, value in zip(self.boxes, self.preset.currentData() or self.size_()):
            box.setValue(value)

    def show_ratio(self):
        self.aspect.setText(self.ratio(*self.size_()))
        self.preset.setCurrentIndex(1 + RESOLUTIONS.index(self.size_()) if self.size_() in RESOLUTIONS else 0)

    def apply(self):
        self.document.set_shared("resolution", dict(zip(("width", "height"), self.size_())))


class AssetPicker(_Dialog):
    """ルートフォルダにある候補から選んで登録する。複数を選ぶと、それぞれの名前を識別名にする。"""

    accept_text, accept_tip = "登録する", "選んだ素材を一覧に加えます。素材のファイルは複製しません"

    def __init__(self, parent, document, project, root, kind):
        super().__init__(parent, f"{KIND_LABELS[kind]}の登録")
        self.document, self.kind = document, kind
        library = AssetLibrary(project, document.shared)
        found = library.find(root)
        # 音声のファイルには、名前と種別の情報がない
        sprites = root == "sprites"
        self.resize(920 if sprites else 620, 520)
        self.layout_.addWidget(QLabel(f"素材のフォルダ: {library.root(root)}", wordWrap=True))
        words = "パス、名前、識別名" if sprites else "パス、識別名"
        self.search = QLineEdit(placeholderText=f"{words}で絞り込む", clearButtonEnabled=True)
        put(self.search, f"{words}の一部を入力すると、候補を絞り込みます")
        self.layout_.addWidget(self.search)
        self.list = put(QTreeWidget(rootIsDecorated=False, uniformRowHeights=True, allColumnsShowFocus=True),
                        "Ctrl か Shift を押しながら選ぶと、まとめて登録できます")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setHeaderLabels(["パス", *(("名前", "種別") if sprites else ()), "登録", "識別名"])
        for item in found:
            ids = item["assetIds"]
            about = (item["name"], "パーティクル" if item["kind"] == "particle" else "複合スプライト") if sprites else ()
            row = QTreeWidgetItem([item["path"], *about, "登録済み" if ids else "未登録", "、".join(ids)])
            row.setData(0, ITEM, item)
            for column in range(self.list.columnCount()):
                row.setToolTip(column, item.get("memo", ""))
            if ids:
                row.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addTopLevelItem(row)
        for column in range(self.list.columnCount() - 1):
            self.list.resizeColumnToContents(column)
            self.list.setColumnWidth(column, min(self.list.columnWidth(column) + 16, 320))
        self.layout_.addWidget(self.list, 1)
        form = QFormLayout()
        self.name = put(QLineEdit(), "命令で素材を選ぶときの名前。このプロジェクトの中で、重ならないように付けます",
                        "素材を 1 つだけ選ぶと、入力できます")
        form.addRow("プロジェクト内のユニークな識別名", self.name)
        self.reason = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText, styleSheet=PROBLEM_STYLE)
        # 理由が出ても消えても、部品の位置を変えない
        self.reason.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.reason.setFixedHeight(self.reason.fontMetrics().lineSpacing() * 2)
        form.addRow("", self.reason)
        self.layout_.addLayout(form)
        self.finish_layout()
        self.search.textChanged.connect(self.filter)
        self.list.itemSelectionChanged.connect(self.sync)
        self.name.textChanged.connect(self.check)
        self.sync()
        if not found:
            self.notice.setText("素材のフォルダに、候補がありません")

    def rows(self):
        return [self.list.topLevelItem(index) for index in range(self.list.topLevelItemCount())]

    def filter(self, text):
        for row in self.rows():
            item = row.data(0, ITEM)
            words = (item["path"], item.get("name", ""), *item["assetIds"])
            row.setHidden(not any(text.casefold() in word.casefold() for word in words))

    def picked(self):
        return [row.data(0, ITEM) for row in self.rows() if row.isSelected()]

    def unique(self, item, used):
        """識別名の初めの値。SpriteMaster で付けた名前が使えなければ、ファイルの名前から作る。"""
        if (name := item.get("name", "").strip()) and name not in used:
            return name
        stem = item["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        name, number = stem, 2
        while name in used:
            name, number = f"{stem}{number}", number + 1
        return name

    def sync(self):
        picked = self.picked()
        self.name.setEnabled(len(picked) == 1)
        self.name.setText(self.unique(picked[0], self.document.shared["assets"]) if len(picked) == 1 else
                          "（それぞれの名前を使います）" if picked else "")
        self.check()

    def problem(self):
        """登録できない理由。登録できれば空。"""
        picked, name = self.picked(), self.name.text().strip()
        if not picked:
            return "登録する素材を選んでください"
        if len(picked) == 1 and not name:
            return "識別名を入力してください"
        if len(picked) == 1 and name in self.document.shared["assets"]:
            return f"「{name}」は、このプロジェクトのほかの素材で使っています。別の識別名にしてください"
        return ""

    def check(self):
        problem = self.problem()
        self.reason.setText(problem)
        self.accept_button.setProperty("tipsReason", problem)
        self.accept_button.setEnabled(not problem)

    def apply(self):
        if problem := self.problem():
            raise ValueError(problem)
        picked = self.picked()
        assets, names = dict(self.document.shared["assets"]), []
        for item in picked:
            name = self.name.text().strip() if len(picked) == 1 else self.unique(item, assets)
            assets[name] = {"kind": item.get("kind", self.kind), "path": item["path"]}
            names.append(name)
        self.document.set_shared("assets", assets)
        self.asset_id = names[0]


class AssetSettings(_Dialog):
    """登録した素材の ID、種別、ファイル。"""

    def __init__(self, parent, document, project, asset_id):
        super().__init__(parent, "素材の設定")
        self.document, self.old = document, asset_id
        self.resize(480, 0)
        entry = document.shared["assets"][asset_id]
        root = ROOTS[entry["kind"]]
        form = QFormLayout()
        self.layout_.addLayout(form)
        self.name = put(QLineEdit(asset_id), "命令で素材を選ぶときの名前。変えると、この素材を使う命令も変わります")
        form.addRow("識別名", self.name)
        self.kind = QComboBox()
        for kind in (entry["kind"],) if root == "sprites" else (kind for kind, item in ROOTS.items() if item == root):
            self.kind.addItem(KIND_LABELS[kind], kind)
        self.kind.setCurrentIndex(self.kind.findData(entry["kind"]))
        put(self.kind, "素材の種別。音声は SE、BGM、Jingle から選びます")
        form.addRow("種別", self.kind)
        self.path = QComboBox()
        self.path.addItem(entry["path"], entry["path"])
        try:
            for item in AssetLibrary(project, document.shared).find(root):
                if item["path"] != entry["path"] and item.get("kind", entry["kind"]) == entry["kind"]:
                    self.path.addItem(item["path"], item["path"])
        except AssetError:
            pass  # ルートフォルダがなくても、ID と種別は変えられる
        put(self.path, "使うファイル。素材のフォルダにあるものから選びます")
        form.addRow("ファイル", self.path)
        self.finish_layout()

    def apply(self):
        self.asset_id = self.name.text().strip()
        entry = {"kind": self.kind.currentData(), "path": self.path.currentData()}
        if self.asset_id != self.old or entry != self.document.shared["assets"][self.old]:
            self.document.set_asset(self.asset_id, entry, self.old)


class _Swatch(QWidget):
    """半透明が分かるよう、市松模様の上に色を示す。"""

    def __init__(self):
        super().__init__()
        self.setFixedSize(48, 48)
        self.color = QColor("black")

    def paintEvent(self, event):
        painter = QPainter(self)
        for y in range(0, 48, 8):
            for x in range(0, 48, 8):
                painter.fillRect(x, y, 8, 8, QColor("#FFFFFF" if (x + y) // 8 % 2 else "#B8C4D1"))
        painter.fillRect(self.rect(), self.color)
        painter.end()


class ColorInput(QWidget):
    """不透明度と赤、緑、青を選ぶ欄。値は #AARRGGBB。

    Qt の色を選ぶ画面は、作った色をレジストリに保存するため使わない。
    """

    def __init__(self, changed):
        super().__init__()
        self.changed, self._quiet = changed, False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        side = QVBoxLayout()
        self.swatch = _Swatch()
        side.addWidget(self.swatch)
        self.text = QLabel()
        side.addWidget(self.text)
        layout.addLayout(side)
        form = QFormLayout()
        layout.addLayout(form, 1)
        self.boxes = []
        for label in ("不透明度", "赤", "緑", "青"):
            slider, box = QSlider(Qt.Orientation.Horizontal), QSpinBox()
            for control in (slider, box):
                control.setRange(0, 255)
            slider.valueChanged.connect(box.setValue)
            box.valueChanged.connect(slider.setValue)
            box.valueChanged.connect(self._edited)
            for control in (slider, box):
                put(control, "不透明度。0 で透明、255 で不透明です" if label == "不透明度" else f"{label}の強さ")
            row = QHBoxLayout()
            row.addWidget(slider, 1)
            row.addWidget(box)
            form.addRow(label, row)
            self.boxes.append(box)

    def value(self):
        return "#" + "".join(f"{box.value():02X}" for box in self.boxes)

    def set_value(self, text):
        red, green, blue, alpha = rgba(text)
        self._quiet = True
        for box, item in zip(self.boxes, (alpha, red, green, blue)):
            box.setValue(item)
        self._quiet = False
        self._show()

    def _show(self):
        self.text.setText(self.value())
        self.swatch.color = QColor(*rgba(self.value()))
        self.swatch.update()

    def _edited(self):
        if not self._quiet:
            self._show()
            self.changed()


class EffectEditor(QDialog):
    """画面演出の追加、編集、削除と、その場での再生。変更は、すぐに編集中の内容へ反映する。"""

    def __init__(self, parent, document):
        super().__init__(parent)
        self.setWindowTitle("画面演出")
        self.resize(960, 640)
        self.document, self.current, self._quiet = document, None, False
        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        layout.addLayout(left)
        self.list = put(QListWidget(), "登録した画面演出。選ぶと、右側で編集できます")
        self.list.setFixedWidth(210)
        self.list.currentItemChanged.connect(lambda item, _: self.select(item.data(ITEM) if item else None))
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        left.addLayout(row)
        for text, action, tip in (("追加", self.add, "新しい画面演出を加えます"), ("削除", self.remove, "選んでいる画面演出を消します。使用中のものは消せません")):
            button = put(QPushButton(text, autoDefault=False), tip)
            button.clicked.connect(lambda _, run=action: run())
            row.addWidget(button)
        right = QVBoxLayout()
        layout.addLayout(right, 1)
        self.form = QWidget()
        right.addWidget(self.form)
        form = QFormLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        self.id = put(QLineEdit(), "スクリプトから参照する名前。変えると、使っている命令も変わります")
        self.id.editingFinished.connect(self.rename)
        form.addRow("ID（スクリプトで使う）", self.id)
        self.name = put(QLineEdit(), "命令の入力欄と、この一覧に表示する名前")
        self.name.textEdited.connect(self.edited)
        form.addRow("名前（画面に表示する）", self.name)
        self.memo = put(QLineEdit(), "用途などの覚え書き。一覧でマウスを止めると表示します")
        self.memo.textEdited.connect(self.edited)
        form.addRow("メモ", self.memo)
        self.color = ColorInput(self.edited)
        form.addRow("塗りつぶす色", self.color)
        self.motion = put(QComboBox(), "色が画面を覆っていく動き")
        for key, label in MOTION_LABELS.items():
            self.motion.addItem(label, key)
        self.motion.activated.connect(self.edited)
        form.addRow("動き", self.motion)
        self.shape = put(QComboBox(), "広がる範囲の形。楕円は、画面の縦横比に合わせます", "「中央から」「外側から」で使えます")
        for key, label in SHAPE_LABELS.items():
            self.shape.addItem(label, key)
        self.shape.activated.connect(self.edited)
        form.addRow("形", self.shape)
        self.gradient = put(QSpinBox(maximum=MAX_RESOLUTION, singleStep=8, suffix=" px"),
                            "塗った部分と透明な部分の境目を、この幅で少しずつ透明にします。0 なら、はっきり分けます。楕円では、横方向の幅です",
                            "「全体が一様」には、境目がありません")
        self.gradient.valueChanged.connect(self.edited)
        form.addRow("グラデーションの幅", self.gradient)
        self.duration = put(QDoubleSpinBox(decimals=2, maximum=600, singleStep=0.1, suffix=" 秒"), "動きが終わるまでの時間。0 なら、すぐに切り替わります")
        self.duration.valueChanged.connect(self.edited)
        form.addRow("再生時間", self.duration)
        self.canvas = PreviewCanvas(*document.shared["resolution"].values())
        right.addWidget(self.canvas, 1)
        self.notice = QLabel(wordWrap=True)
        self.notice.setStyleSheet(PROBLEM_STYLE)
        right.addWidget(self.notice)
        row = QHBoxLayout()
        right.addLayout(row)
        self.play_buttons = []
        for text, direction in (("画面を隠す", "hide"), ("画面を見せる", "show")):
            button = put(QPushButton("▶ " + text, autoDefault=False), f"「{text}」の向きで、上の画面に再生します", "画面演出を選んでいません")
            button.clicked.connect(lambda _, direction=direction: self.play(direction))
            row.addWidget(button)
            self.play_buttons.append(button)
        row.addStretch()
        close = put(QPushButton("閉じる", autoDefault=False), "この画面を閉じます。変更は、編集中の内容に反映済みです")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        self.timer = QTimer(self, interval=16)
        self.timer.timeout.connect(self.advance)
        self.fill()

    def fill(self, selected=None):
        self.list.clear()
        for effect_id, effect in self.document.shared["effects"].items():
            row = QListWidgetItem(effect["name"])
            row.setData(ITEM, effect_id)
            row.setToolTip(effect_id + (f"\n{effect['memo']}" if effect["memo"] else ""))
            self.list.addItem(row)
            if effect_id == selected:
                self.list.setCurrentItem(row)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        if not self.list.count():
            self.select(None)

    def select(self, effect_id):
        self.current = effect_id
        self.stop()
        for widget in (self.form, *self.play_buttons):
            widget.setEnabled(effect_id is not None)
        effect = self.document.shared["effects"].get(effect_id)
        if effect is None:
            return
        effect = effect_values(effect)
        self._quiet = True
        self.id.setText(effect_id)
        self.name.setText(effect["name"])
        self.memo.setText(effect["memo"])
        self.color.set_value(effect["color"])
        self.motion.setCurrentIndex(self.motion.findData(effect["motion"]))
        self.shape.setCurrentIndex(self.shape.findData(effect["shape"]))
        self.gradient.setValue(effect["gradient"])
        self.duration.setValue(effect["duration"])
        self._quiet = False
        self._show_usable()
        self.notice.setText("")

    def _show_usable(self):
        """動きに関わらない項目を、使えなくする。"""
        motion = self.motion.currentData()
        self.shape.setEnabled(motion in ("center", "edges"))
        self.gradient.setEnabled(motion != "uniform")

    def add(self):
        effects = self.document.shared["effects"]
        number = next(item for item in range(1, len(effects) + 2) if f"effect{item}" not in effects)
        effect_id = f"effect{number}"
        self.document.set_effect(effect_id, {"name": f"演出{number}", "memo": "", "color": "#FF000000", "motion": "uniform", **EFFECT_DEFAULTS,
                                             "duration": 0.5})
        self.fill(effect_id)
        self.name.setFocus()
        self.name.selectAll()

    def remove(self):
        if self.current is None or not confirm(self, "画面演出の削除", f"「{self.name.text()}」を削除しますか？"):
            return
        try:
            self.document.remove_effect(self.current)
        except ValueError as error:
            self.notice.setText(str(error))
        else:
            self.fill()

    def rename(self):
        name = self.id.text().strip()
        if self.current is None or name == self.current:
            return
        try:
            self.document.set_effect(name, self.document.shared["effects"][self.current], self.current)
        except ValueError as error:
            self.notice.setText(str(error))
            self.id.setText(self.current)
        else:
            self.fill(name)

    def edited(self, *_):
        if self._quiet or self.current is None:
            return
        self._show_usable()
        effect = {"name": self.name.text().strip(), "memo": self.memo.text(), "color": self.color.value(),
                  "motion": self.motion.currentData(), "shape": self.shape.currentData(), "gradient": self.gradient.value(),
                  "duration": round(self.duration.value(), 2)}
        try:
            self.document.set_effect(self.current, effect, self.current, key=("effect", self.current))
        except ValueError as error:
            self.notice.setText(str(error))
            return
        self.notice.setText("")
        self.list.currentItem().setText(effect["name"])

    def play(self, direction):
        self.canvas.screen = {**self.document.shared["effects"][self.current], "direction": direction, "progress": 0.0}
        self.started = monotonic()
        self.timer.start()
        self.advance()

    def advance(self):
        screen = self.canvas.screen
        elapsed = monotonic() - self.started
        screen["progress"] = min(1.0, elapsed / screen["duration"]) if screen["duration"] else 1.0
        if screen["progress"] >= 1:
            self.timer.stop()
        self.canvas.update()

    def stop(self):
        self.timer.stop()
        self.canvas.screen = None
        self.canvas.update()

    def done(self, result):
        self.stop()
        super().done(result)


class VariableEditor(QDialog):
    """外部変数の定義と、使用中の作業変数の一覧。変更は、すぐに編集中の内容へ反映する。"""

    NAME, VALUE, READ_ONLY, MEMO, USES = range(5)

    def __init__(self, parent, document):
        super().__init__(parent)
        self.setWindowTitle("変数")
        self.resize(820, 520)
        self.document, self._quiet = document, False
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        page = QWidget()
        inside = QVBoxLayout(page)
        inside.addWidget(QLabel("ゲームと値を受け渡しする変数です。値は、イベントを始めるときにゲームから受け取り、終わるとゲームへ返します。"
                                "数値も文字列として扱います。", wordWrap=True))
        self.table = put(self._table(inside, "名前", "既定値", "イベントから書き換えない", "メモ", "使用箇所"),
                         "ダブルクリックすると、名前、既定値、メモを変えられます。名前を変えると、使っている命令と文も変わります")
        self.table.itemChanged.connect(self._edited)
        row = QHBoxLayout()
        inside.addLayout(row)
        for text, action, tip in (("追加", self.add, "新しい外部変数を加えます"), ("削除", self.remove, "選んでいる外部変数を消します。使用中のものは消せません")):
            button = put(QPushButton(text, autoDefault=False), tip)
            button.clicked.connect(lambda _, run=action: run())
            row.addWidget(button)
        row.addStretch()
        self.tabs.addTab(page, "外部変数")
        page = QWidget()
        inside = QVBoxLayout(page)
        inside.addWidget(QLabel("命令で値を入れると作られ、イベントが終わると消える変数です。スクリプトを移っても、値は残ります。"
                                "値を入れるだけで読まないものは、名前の打ち間違いかもしれないため、色を変えて示します。", wordWrap=True))
        self.working = put(self._table(inside, "名前", "値を入れる箇所", "読む箇所"), "マウスを止めると、使っている場所を示します")
        self.tabs.addTab(page, "作業変数")
        put_tabs(self.tabs.tabBar(), ("ゲームと受け渡しをする変数", "イベントの間だけ使う変数"))
        self.notice = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.notice.setStyleSheet(PROBLEM_STYLE)
        layout.addWidget(self.notice)
        close = put(QPushButton("閉じる", autoDefault=False), "この画面を閉じます。変更は、編集中の内容に反映済みです")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self.fill()

    @staticmethod
    def _table(layout, *headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().hide()
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(table, 1)
        return table

    def fill(self, selected=None):
        self._quiet = True
        self.uses = variable_uses(entry["script"] for entry in self.document.scripts)
        variables = self.document.shared["variables"]

        def places(found):
            shown = [f"「{script}」の {row + 1} 行目" for script, row in found]
            return "\n".join(shown[:10] + ([f"ほか {len(shown) - 10} か所"] if len(shown) > 10 else []))

        def put_cells(table, row, *cells):
            for column, (text, tip) in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                table.setItem(row, column, item)
        self.table.setRowCount(len(variables))
        for row, (name, entry) in enumerate(variables.items()):
            found = [place for part in self.uses.get(name, {}).values() for place in part]
            put_cells(self.table, row, (name, ""), (entry["value"], ""), ("", "ゲームから受け取るだけで、イベントでは変えない変数にします"), (entry["memo"], entry["memo"]),
                      (f"{len(found)} か所", places(found)))
            self.table.item(row, self.NAME).setData(ITEM, name)
            check = self.table.item(row, self.READ_ONLY)
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Checked if entry["readOnly"] else Qt.CheckState.Unchecked)
            self.table.item(row, self.USES).setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if name == selected:
                self.table.setCurrentCell(row, self.NAME)
        working = [(name, uses) for name, uses in self.uses.items() if name not in variables]
        self.working.setRowCount(len(working))
        for row, (name, uses) in enumerate(working):
            put_cells(self.working, row, (name, ""), *((f"{len(uses[key])} か所", places(uses[key])) for key in ("writes", "reads")))
            for column in range(3):
                item = self.working.item(row, column)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if not uses["reads"] or not uses["writes"]:
                    item.setForeground(QColor(PROBLEM_COLOR))
        self._quiet = False

    def add(self):
        used = {*self.document.shared["variables"], *self.uses}
        name = next(text for number in range(1, len(used) + 2) if (text := f"変数{number}") not in used)
        self.document.set_variable(name, {"value": "", "readOnly": False, "memo": ""})
        self.notice.setText("")
        self.fill(name)
        self.table.setFocus()
        self.table.editItem(self.table.currentItem())

    def remove(self):
        row = self.table.currentRow()
        if row < 0:
            return
        try:
            self.document.remove_variable(self.table.item(row, self.NAME).data(ITEM))
        except ValueError as error:
            self.notice.setText(str(error))
        else:
            self.notice.setText("")
            self.fill()

    def _edited(self, item):
        if self._quiet:
            return
        old = self.table.item(item.row(), self.NAME).data(ITEM)
        name = self.table.item(item.row(), self.NAME).text().strip()
        texts = [self.table.item(item.row(), column).text() for column in (self.VALUE, self.MEMO)]
        entry = {"value": texts[0], "readOnly": self.table.item(item.row(), self.READ_ONLY).checkState() == Qt.CheckState.Checked, "memo": texts[1]}
        message = ""
        if name != old and name in self.uses and name not in self.document.shared["variables"]:
            where = "、".join(dict.fromkeys(script for places in self.uses[name].values() for script, _ in places))
            if not confirm(self, "変数の名前", f"「{name}」は、作業変数として使用中です（{where}）。\n外部変数に変えると、値をゲームと受け渡すようになります。続けますか？"):
                QTimer.singleShot(0, self, lambda: self.fill(old))
                return
        try:
            if name != old or entry != self.document.shared["variables"][old]:
                self.document.set_variable(name, entry, old)
        except ValueError as error:
            message, name = str(error), old
        self.notice.setText(message)
        # 表の部品の処理が終わってから、作り直す
        QTimer.singleShot(0, self, lambda: self.fill(name))


class NameEditor(_Dialog):
    """命令、入力パラメータ、選択肢の、個別名の表。結果は names。"""

    accept_text, accept_tip = "保存する", "表示名を、直ちにファイルへ保存します"

    def __init__(self, parent, names, save):
        super().__init__(parent, "命令の名前")
        self.resize(620, 600)
        self.save = save
        self.layout_.addWidget(QLabel(
            "この画面での表示名を決めます。保存するデータと CLI は、いつも共通名を使います。空にすると、共通名で表示します。", wordWrap=True))
        tabs = QTabWidget()
        self.layout_.addWidget(tabs, 1)
        self.tables = {}
        self.extra = {}
        for section, label in (("commands", "命令"), ("parameters", "入力パラメータ"), ("options", "選択肢")):
            common = common_names()[section]
            # 知らない名前は、別の版のものとして、消さずに残す
            self.extra[section] = {key: item for key, item in names.data[section].items() if key not in common}
            table = self.tables[section] = put(QTableWidget(len(common), 2), "右の列をダブルクリックすると、表示名を変えられます")
            table.setHorizontalHeaderLabels(["共通名", "表示名"])
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            table.verticalHeader().hide()
            for row, key in enumerate(common):
                fixed = QTableWidgetItem(key)
                fixed.setFlags(Qt.ItemFlag.ItemIsEnabled)
                table.setItem(row, 0, fixed)
                table.setItem(row, 1, QTableWidgetItem(names.data[section].get(key, "")))
            tabs.addTab(table, label)
        put_tabs(tabs.tabBar(), ("命令の表示名", "命令の入力欄の表示名", "入力欄で選ぶ項目の表示名"))
        self.finish_layout()

    def apply(self):
        data = {}
        for section, table in self.tables.items():
            # 入力の途中の欄も反映する
            table.setCurrentItem(None)
            found = {table.item(row, 0).text(): table.item(row, 1).text().strip() for row in range(table.rowCount())}
            data[section] = {**{key: item for key, item in found.items() if item}, **self.extra[section]}
        shown = Names(data)
        check_names({"formatVersion": 2, "commands": {key: shown.command(key) for key in common_names()["commands"]}})
        self.save(shown)
        self.names = shown
