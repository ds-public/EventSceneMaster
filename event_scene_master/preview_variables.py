"""プレビューの右側に置く、変数の今の値の表示。"""

from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget

from .theme import colors
from .tips import put, put_tabs

EXTERNAL, WORKING = "外部変数", "作業変数"
# 変わった値の色を変えておく秒数
SHOWN = 1.0


class VariablePanel(QWidget):
    """外部変数と作業変数の表。操作は通知で伝え、実行処理には触れない。"""

    # 一時停止中に書き換えた (名前, 値)
    edited = Signal(str, str)

    def __init__(self, variables):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.externals = self._table(EXTERNAL, "名前", "開始時の値", "今の値")
        self.workings = self._table(WORKING, "名前", "今の値", "最後に変えた行")
        put(self.externals, "「開始時の値」は、ゲームから渡す値の代わりです。ダブルクリックで変えると、次の再生から使います。"
                            "「今の値」は、一時停止中に書き換えられます。どちらも、変数の定義は変えません")
        put(self.workings, "代入や計算で作られた変数です。「今の値」は、一時停止中に書き換えられます")
        put_tabs(self.tabs.tabBar(), ("ゲームと受け渡しをする変数", "イベントの間だけ使う変数"))
        self.note = QLabel("台詞の {名前} に入ります", wordWrap=True)
        layout.addWidget(self.note)
        # 今の値の列。{名前: (表, 行)} と、変わった時刻
        self._rows, self._changed, self._editable, self._quiet = {}, {}, False, False
        self._starts = {}
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._fade)
        for table in (self.externals, self.workings):
            table.itemChanged.connect(self._item_changed)
        self.define(variables)

    def _table(self, title, *headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().hide()
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tabs.addTab(table, title)
        return table

    @staticmethod
    def _now_column(table):
        """今の値の列。"""
        return 2 if table.horizontalHeaderItem(2).text() == "今の値" else 1

    def _append(self, table, *texts):
        row = table.rowCount()
        table.insertRow(row)
        for column, text in enumerate(texts):
            item = QTableWidgetItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            table.setItem(row, column, item)
        self._rows[texts[0]] = table, row
        self._allow(table, row)
        return row

    def _allow(self, table, row):
        item = table.item(row, self._now_column(table))
        flags = item.flags() | Qt.ItemFlag.ItemIsEditable if self._editable else item.flags() & ~Qt.ItemFlag.ItemIsEditable
        if flags != item.flags():
            item.setFlags(flags)

    def define(self, variables):
        """外部変数の定義に合わせ、今の値を消す。変えてある開始時の値は残す。"""
        self._quiet = True
        self._rows.clear()
        self._changed.clear()
        self._defaults = {name: item["value"] for name, item in variables.items()}
        for table in (self.externals, self.workings):
            table.setRowCount(0)
        for name, text in self._defaults.items():
            row = self._append(self.externals, name, self._starts.get(name, text), "")
            start = self.externals.item(row, 1)
            start.setFlags(start.flags() | Qt.ItemFlag.ItemIsEditable)
        self._quiet = False

    def starts(self):
        """外部変数の、開始時の値。"""
        return {name: self._starts.get(name, text) for name, text in self._defaults.items()}

    def show_values(self, externals, working, places, editable):
        """今の値を示す。毎フレーム呼ぶため、変わったものだけを直す。places は、最後に変えた {名前: 場所の文}。"""
        self._quiet = True
        if editable != self._editable:
            self._editable = editable
            for table, row in self._rows.values():
                self._allow(table, row)
        for table, values in ((self.externals, externals), (self.workings, working)):
            column = self._now_column(table)
            for name, text in values.items():
                fresh = name not in self._rows
                row = self._append(table, name, "", "") if fresh else self._rows[name][1]
                item = table.item(row, column)
                if item.text() != text or fresh:
                    first = table is self.externals and not item.text() and name not in places
                    item.setText(text)
                    if not first:
                        self._mark(name, item)
                if table is self.workings and table.item(row, 2).text() != places.get(name, ""):
                    table.item(row, 2).setText(places.get(name, ""))
                    table.item(row, 2).setToolTip(places.get(name, ""))
        self._quiet = False

    def _mark(self, name, item):
        self._changed[name] = monotonic()
        item.setBackground(QColor(colors()["changed"]))
        self._timer.start()

    def _fade(self):
        self._quiet = True
        for name, at in list(self._changed.items()):
            if monotonic() - at >= SHOWN:
                del self._changed[name]
                table, row = self._rows[name]
                table.item(row, self._now_column(table)).setBackground(QBrush())
        self._quiet = False
        if not self._changed:
            self._timer.stop()

    def _item_changed(self, item):
        if self._quiet:
            return
        table = item.tableWidget()
        name = table.item(item.row(), 0).text()
        if item.column() == self._now_column(table):
            self.edited.emit(name, item.text())
        elif item.text() == self._defaults[name]:
            self._starts.pop(name, None)
        else:
            self._starts[name] = item.text()
