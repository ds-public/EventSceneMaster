"""プレビューの右側に置く、実行の様子の表示。"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFormLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from .tips import put

NONE = "なし"


class DebugPanel(QWidget):
    """実行中の命令、BGM、表示中のインスタンスを示す。操作は通知で伝え、実行処理には触れない。"""

    # 選んだインスタンスの名前。選択を外したら空
    picked = Signal(str)
    locate_requested = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        layout.addLayout(form)
        self.lines = {}
        for name in ("スクリプト", "行", "命令", "呼び出し元", "BGM"):
            self.lines[name] = QLabel(NONE, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
            form.addRow(name, self.lines[name])
        self.locate = put(QPushButton("実行中のスクリプトの場所を開く"), "編集画面でこのスクリプトを開き、実行中の行を赤く示します")
        self.locate.clicked.connect(lambda: self.locate_requested.emit())
        layout.addWidget(self.locate)
        layout.addWidget(QLabel("表示中のインスタンス"))
        self.instances = put(QTreeWidget(rootIsDecorated=False, uniformRowHeights=True, allColumnsShowFocus=True),
                             "選ぶと、イベントを一時停止し、画面の中で太い線で囲みます")
        self.instances.setHeaderLabels(["名前", "素材", "種類"])
        self.instances.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.instances.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.instances.itemSelectionChanged.connect(lambda: self.picked.emit(self.chosen()))
        layout.addWidget(self.instances, 1)

    def chosen(self):
        return next((item.text(0) for item in self.instances.selectedItems()), "")

    def show_lines(self, **texts):
        """毎フレーム呼ぶため、変わったものだけを直す。"""
        for name, text in texts.items():
            if self.lines[name].text() != (text or NONE):
                self.lines[name].setText(text or NONE)

    def show_instances(self, rows):
        """rows は [(名前, 素材, 種類)]。作り直しと選択の解除は、picked で伝えない。"""
        self.instances.blockSignals(True)
        self.instances.clear()
        self.instances.addTopLevelItems([QTreeWidgetItem(list(row)) for row in rows])
        self.instances.blockSignals(False)

    def release(self):
        self.instances.blockSignals(True)
        self.instances.clearSelection()
        self.instances.blockSignals(False)
