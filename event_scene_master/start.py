"""プロジェクトの選択と作成。起動時と「プロジェクトを開く」で使う。

手順の参考: SpriteMaster sprite_master/gui/start.py
コミット: 0e748e06387244224fe918f501c840e22a612c3c
変更点: フォルダを作るときに、解像度と名称変換を決めて初期化する。
"""

from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import NamedTuple

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QSpinBox, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QVBoxLayout, QWidget,
)

from . import menu_icons
from .preferences import preferences
from .project_file import MEMO_LENGTH, NAME_LENGTH, SUFFIX, project_file, read_project, saved_at
from .qt_dialogs import FileDialog
from .script import DEFAULT_RESOLUTION, MAX_RESOLUTION
from .storage import ProjectError, ProjectStore
from .text_conversion import TEXT_CONVERSIONS
from .tips import put, put_menu

LIMIT, RECENT, AUTO = 10, "recentProjects", "autoOpen"
PATH, PARTS, FOUND = (Qt.ItemDataRole.UserRole + i for i in range(3))
MORE, MORE_WIDTH = "⋯", 34
MEMO_LINES = 15
DATABASE = "Project.sqlite3"
FILTER = f"EventSceneMaster のプロジェクト (*{SUFFIX} {DATABASE})"
ERRORS = (OSError, ValueError, sqlite3.Error)


def recent() -> list[str]:
    """最近開いたプロジェクト。記録が壊れていても起動を妨げないよう、読めない値は無視する。"""
    try:
        names = json.loads(preferences().value(RECENT, "[]", str))
    except ValueError:
        return []
    return [name for name in names if isinstance(name, str)][:LIMIT] if isinstance(names, list) else []


def keep(names):
    preferences().setValue(RECENT, json.dumps(names[:LIMIT], ensure_ascii=False))


def forget(root):
    """記録から除く。フォルダとファイルには触れない。"""
    keep([name for name in recent() if name.casefold() != str(root).casefold()])


def remember(root):
    name = str(Path(root).resolve())
    keep([name, *(item for item in recent() if item.casefold() != name.casefold())])


def auto_open() -> bool:
    return preferences().value(AUTO, False, bool)


class Found(NamedTuple):
    """管理ファイルから読んだ内容。problem は開けない理由、broken は一覧から除くべきか。"""

    name: str = ""
    memo: str = ""
    saved: datetime | None = None
    problem: str = ""
    broken: bool = False


def examine(path):
    root = Path(path)
    try:
        if not root.is_dir():
            # 外したドライブのように、置き場所ごと見えないものは、削除されたとみなさない。
            return Found(problem="見つかりません", broken=Path(root.anchor).is_dir())
        database = ProjectStore(root).database
        if not database.is_file():
            return Found(problem="プロジェクトがありません", broken=True)
        values = read_project(root)
        return Found(values.get("name", ""), values.get("memo", ""), saved_at(root, database))
    except ValueError as error:
        return Found(problem=str(error), broken=True)
    except OSError as error:
        return Found(problem=f"読み込めません　{error}")


def existing():
    """削除されたものと、管理ファイルを正しく読めないものを、記録から除いた一覧。"""
    names = recent()
    kept = [name for name in names if not examine(name).broken]
    if kept != names:
        keep(kept)
    return kept


def last():
    """自動で開くプロジェクト。設定がオフか、開いたことがなければ None。"""
    return next(iter(recent()), None) if auto_open() else None


def filer():
    """フォルダを表示する、OS のアプリの呼び名。"""
    return {"win32": "エクスプローラー", "darwin": "Finder"}.get(sys.platform, "ファイルマネージャー")


class Describe(QDialog):
    """プロジェクトの名前と説明。"""

    title, accept_text, accept_tip = "プロジェクトの表示名を設定", "設定する", "名前と説明を、直ちに保存します"

    def __init__(self, parent, name="", memo=""):
        super().__init__(parent)
        self.setWindowTitle(self.title)
        self.resize(560, 0)
        self.layout_ = layout = QFormLayout(self)
        self.name = QLineEdit(name, maxLength=NAME_LENGTH, placeholderText="日本語も使えます")
        self.memo = QPlainTextEdit(memo, placeholderText="省略できます。プロジェクトのリストで、マウスを重ねると表示します",
                                   tabChangesFocus=True)
        self.memo.setFixedHeight(96)
        self.notice = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.notice.setStyleSheet("color: #D9534F;")
        put(self.name, "一覧と画面の上に表示する名前")
        put(self.memo, "プロジェクトの説明。一覧でマウスを止めると表示します")
        layout.addRow("プロジェクト名", self.name)
        self.add_rows()
        layout.addRow(self.notice)
        buttons = QDialogButtonBox()
        self.accept_button = put(buttons.addButton(self.accept_text, QDialogButtonBox.ButtonRole.AcceptRole), self.accept_tip,
                                 "入力した内容に、使えないものがあります")
        put(buttons.addButton("キャンセル", QDialogButtonBox.ButtonRole.RejectRole), "何も変えずに閉じます（Esc）")
        buttons.accepted.connect(self.finish)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.name.textChanged.connect(self.check)
        self.memo.textChanged.connect(self.check)
        self.check()

    def add_rows(self):
        self.layout_.addRow("説明", self.memo)

    def problem(self):
        if not self.name.text().strip():
            return "プロジェクト名を入力してください"
        length = len(self.memo.toPlainText())
        return f"説明を {MEMO_LENGTH} 文字以内にしてください（現在 {length} 文字）" if length > MEMO_LENGTH else ""

    def check(self):
        text = self.problem()
        self.notice.setText(text)
        self.accept_button.setEnabled(not text)

    def finish(self):
        self.accept()

    def values(self):
        return dict(name=self.name.text().strip(), memo=self.memo.toPlainText().strip())


class NewProject(Describe):
    """プロジェクト名、フォルダ名、解像度、名称変換を決めて作る。"""

    title, accept_text, accept_tip = "新規にプロジェクトを作成する", "プロジェクト作成", "フォルダと管理ファイルを作ります"

    def __init__(self, parent, place):
        self.place, self.path = Path(place), None
        super().__init__(parent)

    def add_rows(self):
        self.folder = QLineEdit(maxLength=NAME_LENGTH, placeholderText="半角英数字、ハイフン、アンダースコア")
        self.width_box, self.height_box = QSpinBox(), QSpinBox()
        for box, value in zip((self.width_box, self.height_box), DEFAULT_RESOLUTION):
            box.setRange(1, MAX_RESOLUTION)
            box.setSuffix(" px")
            box.setValue(value)
        self.conversion = QComboBox()
        for key, label in TEXT_CONVERSIONS.items():
            self.conversion.addItem(label, key)
        put(self.folder, "作るフォルダの名前。半角英数字、ハイフン、アンダースコアを使えます")
        put(self.width_box, "ゲームの画面の幅。プレビューの広さと、位置の基準になります。後から変えられます")
        put(self.height_box, "ゲームの画面の高さ。プレビューの広さと、位置の基準になります。後から変えられます")
        put(self.conversion, "画面に表示する命令の名前。後から変えられます")
        self.target = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        for label, widget in (("プロジェクトフォルダ名", self.folder), ("説明", self.memo), ("解像度の幅", self.width_box),
                              ("解像度の高さ", self.height_box), ("名称変換", self.conversion),
                              ("作成先", self.target)):
            self.layout_.addRow(label, widget)
        self.folder.textChanged.connect(self.check)

    def problem(self):
        if text := super().problem():
            return text
        folder = self.folder.text()
        if not re.fullmatch("[A-Za-z0-9_-]+", folder):
            return "プロジェクトフォルダ名を、半角英数字、ハイフン、アンダースコアで入力してください"
        if re.fullmatch("con|prn|aux|nul|(com|lpt)[0-9]", folder, re.IGNORECASE):
            return "この名前は使えません。別の名前にしてください"
        try:
            path = self.place / folder
            if path.exists() and (not path.is_dir() or any(path.iterdir())):
                return "同じ名前のフォルダかファイルがあります。別の名前にしてください"
        except OSError as error:
            return str(error)
        return ""

    def check(self):
        self.target.setText(str(self.place / self.folder.text()))
        super().check()

    def finish(self):
        values, path = self.values(), self.place / self.folder.text()
        try:
            path.mkdir(exist_ok=True)
            ProjectStore(path).initialize(self.width_box.value(), self.height_box.value(),
                                          self.conversion.currentData(), **values)
        except ERRORS as error:
            self.notice.setText(f"プロジェクトを作れません\n{error}")
            return
        self.path = str(path)
        self.accept()


class Row(QStyledItemDelegate):
    """名前と保存した日時を 1 行目、パスを 2 行目に描く。右端は、メニューのボタンのために空ける。"""

    def sizeHint(self, option, index):
        return QSize(0, option.fontMetrics.height() * 2 + 18)

    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        option.text = ""
        option.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        title, date, path = index.data(PARTS)
        selected = option.state & QStyle.StateFlag.State_Selected
        enabled = option.state & QStyle.StateFlag.State_Enabled
        colors = option.palette
        if selected:
            # Windows 11 の標準の表示は選択の色が薄く、文字の色と合わない。
            painter.fillRect(option.rect, colors.color(QPalette.ColorRole.Highlight))
        text = colors.color(QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text)
        weak = text if selected else colors.color(QPalette.ColorRole.PlaceholderText)
        area = option.rect.adjusted(10, 7, -MORE_WIDTH - 20, -7)
        metrics, line = option.fontMetrics, option.fontMetrics.height() + 4
        top, left = Qt.AlignmentFlag.AlignTop, Qt.AlignmentFlag.AlignLeft
        painter.save()
        painter.setPen(weak)
        painter.drawText(area, Qt.AlignmentFlag.AlignRight | top, date)
        painter.drawText(area.adjusted(0, line, 0, 0), left | top,
                         metrics.elidedText(path, Qt.TextElideMode.ElideMiddle, area.width()))
        painter.setPen(text if enabled else weak)
        painter.drawText(area, left | top, metrics.elidedText(
            title, Qt.TextElideMode.ElideRight, area.width() - metrics.horizontalAdvance(date) - 16))
        painter.restore()


class Start(QDialog):
    """最近開いたプロジェクトから選ぶか、作るか、一覧にないものを探す。結果は path。

    opened は、開いているプロジェクトのフォルダ。
    """

    def __init__(self, names, parent=None, notice="", opened=None):
        super().__init__(parent)
        self.setWindowTitle("EventSceneMaster　プロジェクトを開く")
        self.resize(720, 500)
        self.path, self.opened = None, opened
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("プロジェクトを選んでください。プロジェクトは、1 つのゲームのイベントシーンをまとめるフォルダです。", wordWrap=True))
        self.rows = put(QListWidget(), "最近開いたプロジェクト。ダブルクリックで開きます。右クリックで、名前の設定や一覧からの削除をします")
        self.rows.setItemDelegate(Row(self.rows))
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rows.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout.addWidget(self.rows, 1)
        self.notice = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.notice.setStyleSheet("color: #D9534F;")
        layout.addWidget(self.notice)
        for text, tip, action in (
                ("新規にプロジェクトを作成する", "フォルダを作る場所を選び、プロジェクトの名前と解像度を決めます", self.create),
                ("リストに無い既存のプロジェクトフォルダを選ぶ",
                 f"プロジェクトフォルダの中の *{SUFFIX} を選びます。開いたものは、次からリストに出ます", self.browse)):
            button = put(QPushButton(text, autoDefault=False), tip)
            button.clicked.connect(action)
            layout.addWidget(button)
        self.auto = QCheckBox("最後に開いたプロジェクトを自動で開く", checked=auto_open())
        put(self.auto, "次の起動から、この画面を出さずに開きます\nこの画面は「ファイル」の「プロジェクトを開く」でも出せます")
        self.auto.toggled.connect(lambda on: preferences().setValue(AUTO, on))
        layout.addWidget(self.auto)
        buttons = QDialogButtonBox()
        self.open_button = put(buttons.addButton("開く", QDialogButtonBox.ButtonRole.AcceptRole), "選んだプロジェクトを開きます（Enter）",
                               "開けるプロジェクトを選んでいません")
        put(buttons.addButton("キャンセル", QDialogButtonBox.ButtonRole.RejectRole), "何も変えずに閉じます（Esc）")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.rows.itemActivated.connect(lambda _: self.path and self.accept())
        self.rows.currentItemChanged.connect(lambda *_: self.sync())
        self.rows.customContextMenuRequested.connect(self.context_menu)
        self.fill(names)
        self.show_notice(notice)

    def fill(self, names, selected=None):
        """一覧を作り直す。selected がなければ、開ける最初のものを選ぶ。"""
        self.rows.clear()
        for name in names:
            self.add_row(name)
        usable = [row for row in map(self.rows.item, range(self.rows.count())) if row.flags()]
        chosen = [row for row in usable if row.data(PATH) == selected] or usable
        if chosen:
            self.rows.setCurrentItem(chosen[0])
        self.sync()

    def add_row(self, name):
        found = examine(name)
        title = found.name or Path(name).name or name
        is_open = self.opened is not None and Path(name) == Path(self.opened)
        mark = f"　（{found.problem}）" if found.problem else "　（開いています）" if is_open else ""
        date = f"保存 {found.saved:%Y/%m/%d %H:%M}" if found.saved else ""
        row = QListWidgetItem("\n".join((title + mark, date, name)))
        for role, value in ((PATH, name), (PARTS, (title + mark, date, name)), (FOUND, found._replace(name=title))):
            row.setData(role, value)
        lines = found.memo.splitlines()
        if lines:
            shown = lines[:MEMO_LINES] + ["…"] * (len(lines) > MEMO_LINES)
            row.setToolTip("\n".join(shown))
        if found.problem:
            row.setFlags(Qt.ItemFlag.NoItemFlags)
        self.rows.addItem(row)
        box = QWidget(objectName="more")
        box.setStyleSheet("QWidget#more { background:transparent; }")
        side = QHBoxLayout(box)
        side.setContentsMargins(0, 0, 6, 0)
        side.addStretch()
        button = put(QPushButton(MORE, autoDefault=False), "このプロジェクトのメニューを開きます。右クリックでも開けます")
        button.setFixedSize(MORE_WIDTH, 28)
        button.setStyleSheet("font-size:18px; font-weight:bold; padding:0;")
        button.clicked.connect(lambda: self.open_menu(row, button.mapToGlobal(button.rect().bottomLeft())))
        side.addWidget(button)
        self.rows.setItemWidget(row, box)

    def context_menu(self, point):
        row = self.rows.itemAt(point)
        if row:
            self.open_menu(row, self.rows.viewport().mapToGlobal(point))

    def open_menu(self, row, point):
        self.rows.setCurrentItem(row)
        self.menu(row).exec(point)

    def menu(self, row):
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        name, usable = row.data(PATH), bool(row.flags())
        for draw, text, action, enabled, tip in (
                (menu_icons.folder, f"{filer()}で表示", self.reveal, usable, "プロジェクトのフォルダを開きます"),
                (menu_icons.pen, "プロジェクトの表示名を設定", self.rename, usable, "名前と説明を変えます。フォルダの名前は変わりません"),
                (menu_icons.trash, "リストからプロジェクトを削除", self.remove, True, "この一覧から外します。プロジェクトのファイルは消しません")):
            entry = menu.addAction(menu_icons.menu_icon(draw, menu.palette().text().color()), text)
            entry.setEnabled(enabled)
            entry.setToolTip(tip)
            # メニューを閉じてから動かす。一覧を作り直すと、押したボタンも消えるため。
            entry.triggered.connect(lambda _, run=action: QTimer.singleShot(0, self, lambda: run(name)))
        put_menu(menu, {})
        return menu

    def reveal(self, name):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(name)):
            self.show_notice(f"フォルダを表示できません\n{name}")

    def names(self):
        return [self.rows.item(i).data(PATH) for i in range(self.rows.count())]

    def remove(self, name):
        forget(name)
        self.fill([item for item in self.names() if item != name])

    def rename(self, name):
        found = self.rows.item(self.names().index(name)).data(FOUND)
        dialog = Describe(self, found.name, found.memo)
        if not dialog.exec():
            return
        notice = ""
        try:
            ProjectStore(Path(name)).describe(**dialog.values())
        except ERRORS as error:
            notice = f"名前と説明を設定できません\n{error}"
        self.fill(self.names(), name)
        self.show_notice(notice)

    def sync(self):
        """選んだ行に合わせる。"""
        row = self.rows.currentItem()
        self.path = row.data(PATH) if row and row.flags() else None
        self.show_notice("")
        self.open_button.setEnabled(self.path is not None)

    def show_notice(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def create(self):
        place = FileDialog.getExistingDirectory(self, "プロジェクトフォルダを作る場所を選ぶ", self.place())
        if not place:
            return
        dialog = NewProject(self, place)
        if dialog.exec():
            self.path = dialog.path
            self.accept()

    def browse(self):
        picked, _ = FileDialog.getOpenFileName(self, "既存のプロジェクトを開く", self.place(), FILTER)
        if not picked:
            return
        path = Path(picked)
        # 以前の版で作ったプロジェクトには、管理ファイルがない。
        root = path.parent.parent if path.name.casefold() == DATABASE.casefold() else path.parent
        problem = examine(root).problem
        if not problem and path.parent == root and project_file(root) != path:
            problem = f"このフォルダでは {project_file(root).name} を使います"
        if problem:
            self.show_notice(f"プロジェクトを開けません\n{path}\n{problem}")
            return
        self.path = str(root)
        self.accept()

    def place(self):
        """フォルダとファイルの選択を始める場所。並べて置くことが多いため、選択中のプロジェクトの隣とする。"""
        row = self.rows.currentItem() or self.rows.item(0)
        return str(Path(row.data(PATH)).parent) if row else ""


def choose(parent=None, **options):
    """選んだプロジェクトのフォルダ。やめたら None。"""
    dialog = Start(existing(), parent, **options)
    path = dialog.path if dialog.exec() else None
    dialog.deleteLater()
    return path
