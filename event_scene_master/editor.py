"""プロジェクト原本を編集し、CLI への作業引き継ぎを行う Qt GUI。"""

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenuBar, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QSplitter, QTableView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .assets import PRODUCERS
from .backup import drop_backup, read_backup, write_backup
from .commands import COMMANDS, LEGACY_COMMANDS, SCENE_VERSION, Field
from .deploy import deploy
from .editor_fields import Fields, _summary
from .preferences import preferences
from .project_file import read_project
from .preview import PreviewWindow, show_in_work_area
from .qt_dialogs import FileDialog
from .start import choose, examine, last, remember
from .storage import ProjectError, ProjectStore, script_folder
from .text_conversion import TEXT_CONVERSIONS, load_text_conversion
from .theme import application


_COMMAND_DEFINITIONS = {**LEGACY_COMMANDS, **COMMANDS}
_FOLDER_ROLE = Qt.ItemDataRole.UserRole + 1
_CHILDREN = {"commands", "then", "else", "default"}
# バックアップの間隔（分）の選択肢と、既定。0 はバックアップしない。
BACKUP_INTERVALS, DEFAULT_BACKUP_INTERVAL = (0, 5, 10, 30, 60), 10


@dataclass
class _Row:
    node: dict
    owner: list | None
    depth: int
    title: str = ""
    branch: str = ""


class CommandTable(QAbstractTableModel):
    """分岐を見出し行で表し、実際の命令列を順序どおり編集する。"""

    edited = Signal()
    headers = ("ラベル・構造", "命令・入力値", "インスタンス", "引数")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.commands = []
        self.folded = set()
        self.labels = {}
        self.argument_labels = {}

    def show_commands(self, commands):
        self.commands = commands
        self.folded.clear()
        self.rebuild()

    def rebuild(self):
        self.beginResetModel()
        self.rows = list(self._flatten(self.commands, 0))
        self.endResetModel()

    def _flatten(self, commands, depth):
        for node in commands:
            yield _Row(node, commands, depth)
            if id(node) in self.folded:
                continue
            fields = _COMMAND_DEFINITIONS[node["command"]].fields
            for field in fields:
                name = field.name
                if name in _CHILDREN:
                    title = {"then": "成立時", "else": "不成立時", "default": "その他", "commands": "繰り返し"}[name]
                    yield _Row(node, None, depth + 1, title, name)
                    yield from self._flatten(node.get(name, []), depth + 2)
                elif name in {"choices", "cases"}:
                    for item in node.get(name, []):
                        title = item.get("text", _summary(item.get("match", "")))
                        yield _Row(item, None, depth + 1, title, "commands")
                        yield from self._flatten(item.get("commands", []), depth + 2)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if section == 2:
                return self.argument_labels.get("instanceName", "instanceName")
            return self.headers[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return None
        row = self.rows[index.row()]
        column = index.column()
        if row.owner is None:
            return "　" * row.depth + row.title if column == 0 else ""
        node = row.node
        if column == 0:
            if role == Qt.ItemDataRole.EditRole:
                return node.get("label", "")
            return "　" * row.depth + node.get("label", "")
        if column == 1:
            label = self.labels.get(node["command"], node["command"])
            if "assetId" in node or "targetScriptId" in node:
                label += f"（{node.get('assetId', node.get('targetScriptId'))}）"
            return label
        if column == 2:
            return node.get("instanceName", "")
        if role == Qt.ItemDataRole.EditRole and node["command"] == "ShowMessage":
            return node.get("text", "")
        fields = {field.name: field for field in _COMMAND_DEFINITIONS[node["command"]].fields}
        return "  |  ".join(
            f"{self.argument_labels.get(name, name)}="
            f"{_summary(value, self.argument_labels, named=fields[name].rule in {'valueMap', 'targetMap'})}"
            for name, value in node.items() if name in fields
            and name not in _CHILDREN | {"instanceName", "assetId", "targetScriptId"}
        )

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid():
            row = self.rows[index.row()]
            if row.owner is not None and (index.column() == 0 or
                    index.column() == 3 and row.node["command"] == "ShowMessage"):
                flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not self.flags(index) & Qt.ItemFlag.ItemIsEditable:
            return False
        node = self.rows[index.row()].node
        if index.column() == 3:
            node["text"] = str(value)
        elif value:
            node["label"] = str(value)
        else:
            node.pop("label", None)
        self.dataChanged.emit(index, index)
        self.edited.emit()
        return True


class EditorWindow(QWidget):
    """複数の原本を下書きとして編集し、保存・プレビュー・配布を実行する。"""

    def __init__(self, store, parent=None, *, poll_interval=100, backup_interval=DEFAULT_BACKUP_INTERVAL):
        super().__init__(parent)
        self.store = store
        self.editor_id = store.register_editor()
        self.resize(1600, 900)
        self.scenes = []
        self.revision = None
        self.active_id = None
        self.dirty = self.field_dirty = self.locked = self._syncing = self._polling = False
        self._row = self._fields = self._command = self._apply = self._preview = None
        self._loaded = False
        self._assets = {"assets": {}}
        self.backup_interval = backup_interval if backup_interval in BACKUP_INTERVALS else DEFAULT_BACKUP_INTERVAL
        self.next_root = None
        self._ui()
        self.show_name()
        self.timer = QTimer(self, interval=poll_interval)
        self.timer.timeout.connect(self.poll)
        self._offered = False
        self.keeper = QTimer(self)
        self.keeper.timeout.connect(self.backup)
        self._start_keeper()
        self.poll()
        self.timer.start()

    def _ui(self):
        outer = QVBoxLayout(self)
        self._menus(outer)
        self.panel = QWidget()
        outer.addWidget(self.panel)
        layout = QVBoxLayout(self.panel)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for label, action in (("保存", self.save), ("デプロイ", self.export)):
            button = QPushButton(label)
            button.clicked.connect(action)
            bar.addWidget(button)
        bar.addStretch()
        self.play_button = QPushButton("再生")
        self.play_button.clicked.connect(lambda: self.preview(start=True))
        bar.addWidget(self.play_button)
        self.compile_preview = QCheckBox("JSON にコンパイルして再生")
        self.compile_preview.setToolTip("編集中の全シーンを変換して再読込し、選択中のシーンから再生します")
        bar.addWidget(self.compile_preview)
        split = QSplitter()
        layout.addWidget(split, 1)
        side = QWidget()
        lists = QVBoxLayout(side)
        self.project_name = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        lists.addWidget(self.project_name)
        lists.addWidget(QLabel("イベントスクリプト一覧"))
        script_tools = QHBoxLayout()
        lists.addLayout(script_tools)
        self.script_add = QPushButton("スクリプト追加")
        self.script_settings = QPushButton("スクリプト設定")
        self.script_remove = QPushButton("スクリプト削除")
        for button, action in ((self.script_add, self.new_scene), (self.script_settings, self.scene_settings),
                               (self.script_remove, self.remove_scene)):
            button.clicked.connect(action)
            script_tools.addWidget(button)
        self.script_settings.setEnabled(False)
        self.script_remove.setEnabled(False)
        self.scene_list = QTreeWidget()
        self.scene_list.setHeaderHidden(True)
        self.scene_list.currentItemChanged.connect(self._activate)
        self.scene_list.itemChanged.connect(self._deploy_changed)
        lists.addWidget(self.scene_list)
        lists.addWidget(QLabel("アセットブラウザ"))
        asset_tools = QHBoxLayout()
        lists.addLayout(asset_tools)
        self.asset_add = QPushButton("アセット追加")
        self.asset_remove = QPushButton("アセット削除")
        for button, action in ((self.asset_add, self.add_asset), (self.asset_remove, self.remove_asset)):
            button.clicked.connect(action)
            asset_tools.addWidget(button)
        self.asset_remove.setEnabled(False)
        self.asset_list = QListWidget()
        self.asset_list.currentItemChanged.connect(lambda current, _: self.asset_remove.setEnabled(current is not None))
        lists.addWidget(self.asset_list)
        split.addWidget(side)
        center = QWidget()
        rows = QVBoxLayout(center)
        tools = QHBoxLayout()
        rows.addLayout(tools)
        for label, action in (("命令を追加", self.add_row), ("削除", self.remove_row), ("上へ", lambda: self.move_row(-1)),
                              ("下へ", lambda: self.move_row(1)), ("折りたたみ", self.fold_row)):
            button = QPushButton(label)
            button.clicked.connect(action)
            tools.addWidget(button)
        self.model = CommandTable(self)
        self.model.edited.connect(self._inline_edited)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 128)
        self.table.setColumnWidth(1, 230)
        self.table.setColumnWidth(2, 116)
        self.table.selectionModel().currentChanged.connect(self._select_row)
        rows.addWidget(self.table)
        split.addWidget(center)
        scroll = QScrollArea(widgetResizable=True)
        properties = QWidget()
        self.properties = QVBoxLayout(properties)
        scroll.setWidget(properties)
        split.addWidget(scroll)
        split.setStretchFactor(1, 1)
        split.setSizes([340, 910, 350])
        self.status_line = QLabel()
        self.status_line.setWordWrap(True)
        layout.addWidget(self.status_line)
        self.mask = QLabel("AIが作業中です", self, alignment=Qt.AlignmentFlag.AlignCenter)
        self.mask.setStyleSheet("background-color: rgba(16, 22, 34, 195); color: white; font-size: 22px;")
        self.mask.hide()

    def _menus(self, outer):
        self.menu_bar = QMenuBar(self)
        outer.setMenuBar(self.menu_bar)
        menu = self.menu_bar.addMenu("ファイル")
        menu.addAction("プロジェクトを開く…", self.open_project)
        menu.addSeparator()
        menu.addAction("保存", self.save)
        menu.addAction("デプロイ", self.export)
        menu.addSeparator()
        intervals = menu.addMenu("バックアップ間隔")
        intervals.setToolTipsVisible(True)
        group = QActionGroup(self)
        self.backup_actions = {}
        for minutes in BACKUP_INTERVALS:
            action = intervals.addAction(f"{minutes} 分" if minutes else "無し")
            action.setCheckable(True)
            action.setChecked(minutes == self.backup_interval)
            action.setToolTip(f"保存していない変更があれば、{minutes} 分ごとにバックアップを取ります" if minutes else
                              "バックアップを取りません。プロジェクトを開いた直後に、読み込むかも尋ねません")
            action.triggered.connect(lambda _, minutes=minutes: self.set_backup_interval(minutes))
            group.addAction(action)
            self.backup_actions[minutes] = action
        menu.addSeparator()
        menu.addAction("閉じる", self.close)

    def show_name(self):
        """タイトルバーと左上に、プロジェクトの名前を出す。"""
        try:
            name = read_project(self.store.root).get("name")
        except (OSError, ValueError):
            name = None  # 名前が読めなくても、編集はできる。
        name = name or self.store.root.name
        self.setWindowTitle(f"{name} — EventSceneMaster")
        self.project_name.setText(f"ゲームプロジェクト  {name}")
        self.project_name.setToolTip(str(self.store.root))

    def open_project(self):
        """一覧から選ぶか、新しく作る。今の画面を閉じられたら、起動した側が選んだものを開く。"""
        root = choose(self, opened=self.store.root)
        self.show_name()
        if root and Path(root) != self.store.root:
            self.next_root = root
            if not self.close():
                self.next_root = None

    def set_backup_interval(self, minutes):
        """バックアップの間隔（分）を変える。0 なら、取らず、開いた直後にも尋ねない。"""
        self.backup_interval = minutes
        self.backup_actions[minutes].setChecked(True)
        self._start_keeper()
        self.keep_backup_interval(minutes)

    def keep_backup_interval(self, minutes):
        """次の起動でも同じ間隔にする。run_editor で差し替える。"""

    def _start_keeper(self):
        self.keeper.setInterval(self.backup_interval * 60000)
        if self.backup_interval:
            self.keeper.start()
        else:
            self.keeper.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.mask.setGeometry(self.rect())

    def _mark_dirty(self):
        self.dirty = True
        self.status_line.setText("未保存の変更があります")

    def _inline_edited(self):
        self._mark_dirty()
        if self._row is not None and self._row.owner is not None and not self.field_dirty:
            self._build_fields()

    def _mask(self, enabled):
        self.locked = enabled
        if enabled and self._preview is not None:
            self._preview.close()
            self._preview = None
        self.panel.setEnabled(not enabled)
        self.menu_bar.setEnabled(not enabled)
        self.mask.setVisible(enabled)
        if enabled:
            self.mask.raise_()

    def _ask_handoff(self):
        box = QMessageBox(QMessageBox.Icon.Question, "CLI 作業の開始", "未保存の変更箇所があります。保存しますか？", parent=self)
        save = box.addButton("保存する", QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton("保存せず作業", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        return "save" if box.clickedButton() == save else "discard" if box.clickedButton() == discard else "cancel"

    def _ask_close(self):
        box = QMessageBox(QMessageBox.Icon.Question, "編集画面を閉じる", "未保存の変更箇所があります。保存しますか？", parent=self)
        save = box.addButton("保存する", QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton("破棄する", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        return "save" if box.clickedButton() == save else "discard" if box.clickedButton() == discard else "cancel"

    def _ask_backup(self, saved_at):
        box = QMessageBox(QMessageBox.Icon.Question, "バックアップ",
                          "保存していない変更のバックアップがあります。読み込みますか？", parent=self)
        box.setInformativeText(f"バックアップの日時: {saved_at:%Y/%m/%d %H:%M}\n\n読み込んでも、保存するまで原本は変わりません。")
        load = box.addButton("読み込む", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("読み込まない", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(load)
        box.exec()
        return box.clickedButton() == load

    def backup(self):
        """未保存の変更を控える。入力中の欄は、画面を変えずに写しへ反映する。"""
        if self.locked or not (self.dirty or self.field_dirty):
            return
        try:
            copies = {}
            scenes = deepcopy(self.scenes, copies)
            if self.field_dirty and self._fields is not None and id(self._row.node) in copies:
                try:
                    new = self._input()
                except ValueError:
                    pass  # 入力の途中で値が定まらない欄は、反映済みの内容だけを控える。
                else:
                    node = copies[id(self._row.node)]
                    node.clear()
                    node.update(deepcopy(new))
            write_backup(self.store, self.revision, scenes)
        except OSError as error:
            self.status_line.setText(f"バックアップを書き込めません: {error}")

    def _drop_backup(self):
        try:
            drop_backup(self.store)
        except OSError:
            pass  # 残っていても、保存した後なら版が違うため使われない。

    def _offer_backup(self):
        """最後に保存した後のバックアップがあれば、読み込むかを尋ねる。間隔が「無し」なら尋ねない。"""
        if not self.backup_interval or self.locked or self.dirty or self.field_dirty or not self.isVisible():
            return
        found = read_backup(self.store, self.revision)
        revision = self.revision
        if found is None or not self._ask_backup(found[0]):
            return
        if self.locked or self.revision != revision:
            self.status_line.setText("CLI の作業が行われたため、バックアップを読み込めませんでした")
            return
        self._release_form()
        self.scenes = found[1]
        self._populate_scenes(self.active_id)
        self._mark_dirty()
        self.status_line.setText("バックアップを読み込みました。残すときは、保存してください")

    def poll(self):
        if self._polling:
            return
        self._polling = True
        try:
            status = self.store.editor_status(self.editor_id)
            if status["pending"]:
                # モーダルの入力内容は確定または取消を待ってから引き継ぐ。
                if QApplication.activeModalWidget() is None:
                    self._handoff(status["pending"])
                return
            if status["active"] or status["approved"]:
                self._mask(True)
                return
            if self.locked or not self._loaded or status["revision"] != self.revision:
                self._load()
            self._mask(False)
            if not self._offered:
                self._offered = True
                QTimer.singleShot(0, self._offer_backup)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status_line.setText(str(error))
        finally:
            self._polling = False

    def _handoff(self, request):
        # モーダル確認中の再入を防ぎ、承認前に編集画面を無効化する。
        unsaved = self.dirty or self.field_dirty
        decision = self._ask_handoff() if unsaved else "discard"
        if decision == "cancel":
            self.store.answer_editor(self.editor_id, request, "cancel")
            return
        self._mask(True)
        try:
            if decision == "save":
                self._flush()
            self.store.answer_editor(self.editor_id, request, decision, self.revision, self.scenes)
            if unsaved:
                self._drop_backup()
        except (OSError, ValueError, sqlite3.Error) as error:
            self._mask(False)
            self.status_line.setText(f"保存できません: {error}")
            try:
                self.store.answer_editor(self.editor_id, request, "save_failed")
            except ProjectError:
                pass  # 確認中に CLI 操作者が終了した場合、引き継ぎは不要。

    def _load(self):
        snapshot = self.store.inspect()
        self.revision = snapshot["revision"]
        self.scenes = snapshot["scenes"]
        self._assets = snapshot["assets"]
        self._snapshot = snapshot
        self._loaded = True
        self.dirty = self.field_dirty = False
        self._release_form()
        status = "保存済みの原本を読み込みました"
        try:
            self.model.labels, self.model.argument_labels = load_text_conversion(
                self.store.root, snapshot["textConversion"])
        except (OSError, ValueError) as error:
            self.model.labels, self.model.argument_labels = {}, {}
            status = f"名称変換を読み込めません: {error}"
        self._populate_scenes(self.active_id)
        self._populate_assets()
        self.status_line.setText(status)

    def _populate_assets(self, selected=None):
        self.asset_list.clear()
        for asset_id, entry in sorted(self._assets["assets"].items()):
            kind = "Sprite" if entry["kind"] == "sprite" else "Sound"
            item = QListWidgetItem(f"{asset_id}  [{kind}]")
            item.setData(Qt.ItemDataRole.UserRole, asset_id)
            self.asset_list.addItem(item)
            if selected == asset_id:
                self.asset_list.setCurrentItem(item)

    def _scene(self):
        return next((scene for scene in self.scenes if scene["scriptId"] == self.active_id), None)

    def _populate_scenes(self, selected):
        self._syncing = True
        self.scene_list.clear()
        current = first = None
        root = self.scene_list.invisibleRootItem()
        folders = {"": root}
        for scene in self.scenes:
            folder = scene.get("folder", "")
            parent = root
            path = ""
            for component in folder.split("/") if folder else ():
                path = f"{path}/{component}" if path else component
                if path not in folders:
                    group = QTreeWidgetItem(parent, [component])
                    group.setData(0, _FOLDER_ROLE, path)
                    folders[path] = group
                parent = folders[path]
            item = QTreeWidgetItem(parent, [scene["name"]])
            item.setData(0, Qt.ItemDataRole.UserRole, scene["scriptId"])
            item.setData(0, _FOLDER_ROLE, folder)
            item.setToolTip(0, scene["scriptId"])
            item.setCheckState(0, Qt.CheckState.Checked if scene["deploy"] else Qt.CheckState.Unchecked)
            if first is None:
                first = item
            if scene["scriptId"] == selected:
                current = item
        current = current or first
        self.scene_list.expandAll()
        self.scene_list.setCurrentItem(current)
        self._syncing = False
        self._activate(current, None)

    def _activate(self, current, previous):
        if self._syncing:
            return
        try:
            self._flush()
        except ValueError as error:
            self.status_line.setText(str(error))
            self._syncing = True
            self.scene_list.setCurrentItem(previous)
            self._syncing = False
            return
        self.active_id = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        scene = self._scene()
        self.script_settings.setEnabled(scene is not None)
        self.script_remove.setEnabled(scene is not None)
        self._refresh(scene["original"]["commands"] if scene else [])

    def _deploy_changed(self, item, column):
        if self._syncing or self.locked:
            return
        script_id = item.data(column, Qt.ItemDataRole.UserRole)
        if script_id is None:
            return
        scene = next(scene for scene in self.scenes if scene["scriptId"] == script_id)
        scene["deploy"] = item.checkState(column) == Qt.CheckState.Checked
        self._mark_dirty()
        if not scene["deploy"]:
            from .project import script_references
            callers = [other["name"] for other in self.scenes if other["deploy"] and any(
                ref["targetScriptId"] == scene["scriptId"] for ref in script_references(other["original"]))]
            if callers:
                self.status_line.setText("配布対象外への参照: " + "、".join(callers))

    def _release_form(self):
        self._row = self._fields = self._command = self._apply = None
        self.field_dirty = False
        while self.properties.count():
            widget = self.properties.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _refresh(self, commands=None, node=None):
        self._release_form()
        self._syncing = True
        if commands is None:
            self.model.rebuild()
        else:
            self.model.show_commands(commands)
        self._syncing = False
        for index, row in enumerate(self.model.rows):
            if row.owner is not None and (node is None or row.node is node):
                self.table.setCurrentIndex(self.model.index(index, 0))
                return

    def _select_row(self, current, previous):
        if self._syncing:
            return
        requested = self.model.rows[current.row()] if current.isValid() else None
        try:
            self._flush()
        except ValueError as error:
            self.status_line.setText(str(error))
            self._syncing = True
            self.table.setCurrentIndex(previous)
            self._syncing = False
            return
        self._release_form()
        if requested is not None:
            index = next((i for i, row in enumerate(self.model.rows)
                          if row.node is requested.node and row.branch == requested.branch), None)
            if index is None:
                return
            row = self.model.rows[index]
            if not self.table.currentIndex().isValid() or self.table.currentIndex().row() != index:
                self._syncing = True
                self.table.setCurrentIndex(self.model.index(index, 0))
                self._syncing = False
            self._row = row
            if row.owner is not None:
                self._command = QComboBox()
                commands = LEGACY_COMMANDS if self._scene()["original"]["formatVersion"] == 1 else COMMANDS
                for key in commands:
                    self._command.addItem(self.model.labels.get(key, key), key)
                self._command.setCurrentIndex(self._command.findData(row.node["command"]))
                self.properties.addWidget(self._command)
                self._command.currentIndexChanged.connect(self._command_changed)
                self._build_fields()

    def _command_changed(self):
        self._build_fields()
        self._field_changed()

    def _build_fields(self):
        if self._fields is not None:
            self.properties.removeWidget(self._fields)
            self._fields.hide()
            self._fields.deleteLater()
        command = self._command.currentData()
        assets = self._assets["assets"]
        sprite_kind = "audio" if command == "PlayAudio" else "sprite"
        scene = self._scene()
        variables = set()
        for item in self.scenes:
            variables.update(item["original"].get("sceneVariables", {}))
        for name in ("localVariables", "parameters", "returns", "gameOutputs"):
            variables.update(scene["original"].get(name, {}))
        options = {"assetId": [name for name, asset in assets.items() if asset["kind"] == sprite_kind],
                   "targetScriptId": [scene["scriptId"] for scene in self.scenes], "name": sorted(variables),
                   "instanceName": sorted({node.node["instanceName"] for node in self.model.rows
                                           if node.owner is not None and "instanceName" in node.node})}
        fields = tuple(field for field in _COMMAND_DEFINITIONS[command].fields if field.name not in _CHILDREN)
        existing = self._row.node if self._row.node["command"] == command else {}
        self._fields = Fields(fields, existing, options, labels=self.model.argument_labels)
        self._fields.changed.connect(self._field_changed)
        self.properties.insertWidget(1, self._fields)
        if self._apply is None:
            self._apply = QPushButton("行に反映")
            self._apply.clicked.connect(self._apply_row)
            self.properties.addWidget(self._apply)

    def _apply_row(self):
        node = self._row.node if self._row is not None else None
        if self._ready() and node is not None:
            self._refresh(node=node)

    def _field_changed(self):
        self.field_dirty = True
        self.status_line.setText("未保存の変更があります")

    def _input(self):
        """選択中の行に、入力欄の値を当てはめた命令。"""
        node = self._row.node
        command = self._command.currentData()
        fields = self._fields.values()
        if node["command"] == command:
            fields.update({key: value for key, value in node.items() if key in _CHILDREN})
        if "label" in node:
            fields["label"] = node["label"]
        return {"command": command, **fields}

    def _flush(self):
        if not self.field_dirty or self._fields is None:
            return
        node = self._row.node
        new = self._input()
        structural = new["command"] != node["command"] or any(new.get(key) != node.get(key) for key in ("cases", "choices"))
        if new != node:
            node.clear()
            node.update(new)
            self._mark_dirty()
            if structural:
                self._syncing = True
                self.model.rebuild()
                self._syncing = False
            else:
                self.model.layoutChanged.emit()
        self.field_dirty = False

    def _ready(self):
        if self.locked:
            return False
        try:
            self._flush()
            return True
        except ValueError as error:
            self.status_line.setText(str(error))
            return False

    def new_scene(self):
        if not self._ready():
            return
        name, accepted = QInputDialog.getText(self, "スクリプト追加", "一意のスクリプト ID")
        if not accepted:
            return
        name = name.strip()
        if not name or any(scene["scriptId"] == name for scene in self.scenes):
            self.status_line.setText("重複しないスクリプト ID を指定してください")
            return
        selected = self.scene_list.currentItem()
        folder = selected.data(0, _FOLDER_ROLE) if selected is not None else ""
        self.scenes.append({"scriptId": name, "name": name, "folder": folder, "deploy": True,
                            "original": {"formatVersion": SCENE_VERSION, "scriptId": name, "commands": []}})
        self._mark_dirty()
        self._populate_scenes(name)

    def scene_settings(self):
        if not self._ready() or not (scene := self._scene()):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("スクリプト設定")
        layout = QVBoxLayout(dialog)
        name = QLineEdit(scene["name"])
        name.setPlaceholderText("一覧の表示名")
        layout.addWidget(QLabel("表示名"))
        layout.addWidget(name)
        layout.addWidget(QLabel("分類（例：第1章/街）"))
        folder = QLineEdit(scene.get("folder", ""))
        folder.setPlaceholderText("未設定の場合はルートに表示")
        layout.addWidget(folder)
        fields = (Field("viewportPivot", "pivot", False), Field("sceneVariables", "variables", False), Field("localVariables", "variables", False),
                  Field("parameters", "inputs", False), Field("returns", "outputs", False),
                  Field("gameInputs", "inputs", False), Field("gameOutputs", "outputs", False))
        config = Fields(fields, scene["original"])
        layout.addWidget(config)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            values = config.values()
            category = script_folder(folder.text())
            if not name.text().strip():
                raise ValueError("表示名を入力してください。")
        except ValueError as error:
            self.status_line.setText(str(error))
            return
        scene["name"] = name.text().strip()
        scene["folder"] = category
        for field in fields:
            scene["original"].pop(field.name, None)
        scene["original"].update(values)
        self._mark_dirty()
        self._populate_scenes(scene["scriptId"])

    def remove_scene(self):
        if not self._ready() or not (scene := self._scene()):
            return
        answer = QMessageBox.question(
            self, "スクリプト削除", f"「{scene['name']}」を削除しますか？ 保存すると削除が確定します。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.scenes.remove(scene)
            self._mark_dirty()
            self._populate_scenes(None)

    def add_asset(self):
        if not self._ready():
            return
        producer, accepted = QInputDialog.getItem(self, "アセット追加", "制作ツール", list(PRODUCERS), editable=False)
        if not accepted:
            return
        formats = {"SpriteMaster": "スプライト (*.json)", "RetroSoundMaster": "音声 (*.wav *.ogg)",
                   "RetroMusicMaster": "音声 (*.wav *.ogg)"}
        source, _ = FileDialog.getOpenFileName(self, "アセットの出力ファイルを選択", "", formats[producer])
        if not source:
            return
        path = Path(source)
        asset_id, accepted = QInputDialog.getText(self, "アセット追加", "アセット識別名", text=path.stem)
        if accepted:
            self._edit_asset(asset_id.strip(), producer=producer, source=path)

    def remove_asset(self):
        if not self._ready() or not (selected := self.asset_list.currentItem()):
            return
        asset_id = selected.data(Qt.ItemDataRole.UserRole)
        answer = QMessageBox.question(
            self, "アセット削除", f"「{asset_id}」の登録を削除しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._edit_asset(asset_id)

    def _edit_asset(self, asset_id, *, producer=None, source=None):
        try:
            result = self.store.edit_editor_asset(self.editor_id, self.revision, asset_id,
                                                  producer=producer, source=source, scenes=self.scenes)
            self.revision = result["revision"]
            self._snapshot = self.store.inspect()
            self._assets = self._snapshot["assets"]
            self._populate_assets(asset_id if source else None)
            if self._row is not None and self._row.owner is not None:
                self._build_fields()
            # 登録の変更で版が変わるため、未保存の変更があれば新しい版で控え直す。
            if self.backup_interval:
                self.backup()
            message = "アセットを追加しました" if source else "アセットの登録を削除しました"
            self.status_line.setText(message + ("（スクリプトに未保存の変更があります）" if self.dirty else ""))
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status_line.setText(str(error))

    def add_row(self):
        if not self._ready() or not (scene := self._scene()):
            return
        row = self._row
        if row is not None and row.owner is None:
            owner = row.node.setdefault(row.branch, [])
            index = len(owner)
        elif row is not None:
            owner = row.owner
            index = next(i for i, item in enumerate(owner) if item is row.node) + 1
        else:
            owner = scene["original"]["commands"]
            index = len(owner)
        node = {"command": "ShowMessage", "text": ""}
        owner.insert(index, node)
        self._mark_dirty()
        self._refresh(node=node)

    def remove_row(self):
        if self._ready() and self._row is not None and (owner := self._row.owner) is not None:
            owner[:] = [item for item in owner if item is not self._row.node]
            self._mark_dirty()
            self._refresh()

    def move_row(self, offset):
        if self._ready() and self._row is not None and (owner := self._row.owner) is not None:
            node = self._row.node
            index = next(i for i, item in enumerate(owner) if item is node)
            other = index + offset
            if 0 <= other < len(owner):
                owner[index], owner[other] = owner[other], owner[index]
                self._mark_dirty()
                self._refresh(node=node)

    def fold_row(self):
        if self._ready() and self._row is not None and self._row.owner is not None:
            node = self._row.node
            self.model.folded.symmetric_difference_update({id(node)})
            self._refresh(node=node)

    def save(self):
        if not self._ready() or not self._loaded:
            return False
        if not self.dirty:
            return True
        try:
            result = self.store.save_editor(self.editor_id, self.revision, self.scenes)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status_line.setText(f"保存できません: {error}")
            return False
        self.revision = result["revision"]
        self.dirty = False
        self._drop_backup()
        warnings = result["warnings"]
        self.status_line.setText("保存しました" if not warnings else "保存しました・警告: " + "、".join(warning["targetScriptId"] for warning in warnings))
        return True

    def preview(self, *, start=False):
        if not self._ready() or self._scene() is None:
            return
        if self._preview is not None:
            self._preview.close()
        snapshot = {**self._snapshot, "scenes": deepcopy(self.scenes)}
        self._preview = PreviewWindow(self.store, snapshot=snapshot, compiled=self.compile_preview.isChecked())
        self._preview.scenes.setCurrentIndex(self._preview.scenes.findData(self.active_id))
        show_in_work_area(self._preview, anchor=self)
        if start:
            self._preview.play(self.active_id)

    def export(self):
        if self.locked:
            return
        folder = FileDialog.getExistingDirectory(self, "デプロイ先を選択")
        if not folder or not self.save():
            return
        try:
            result = deploy(self.store, Path(folder))
            self.status_line.setText(f"{len(result['scenes'])} 件をデプロイしました（警告 {len(result['warnings'])} 件）")
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status_line.setText(str(error))

    def closeEvent(self, event):
        if self.locked:
            event.ignore()
            return
        if self.dirty or self.field_dirty:
            decision = self._ask_close()
            if decision == "cancel" or decision == "save" and not self.save():
                event.ignore()
                return
            self._drop_backup()
        self.timer.stop()
        self.keeper.stop()
        if self._preview is not None:
            self._preview.close()
        self.store.close_editor(self.editor_id)
        super().closeEvent(event)


def _new_project_resolution():
    dialog = QDialog()
    dialog.setWindowTitle("新規ゲームプロジェクト")
    form = QFormLayout(dialog)
    width, height = QSpinBox(), QSpinBox()
    for control, label, default in ((width, "幅", 384), (height, "高さ", 216)):
        control.setRange(1, 2_147_483_647)
        control.setSuffix(" px")
        control.setValue(default)
        form.addRow(label, control)
    conversion = QComboBox()
    conversion.setObjectName("textConversion")
    for key, label in TEXT_CONVERSIONS.items():
        conversion.addItem(label, key)
    form.addRow("名称変換", conversion)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("作成")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return width.value(), height.value(), conversion.currentData()
    return None


def _chosen_interval(settings):
    """覚えているバックアップの間隔（分）。読めない値は None で、既定になる。"""
    text = settings.value("backup", "", str)
    return int(text) if text.isdecimal() else None


def run_editor(store=None, *, initialize=False):
    """store を省くと、選択画面で決める。画面から別のプロジェクトを選んだら、開き直す。"""
    app = application()
    given = store is not None
    if initialize:
        if not store.root.is_dir():
            raise ProjectError("invalid_project_folder", "存在するフォルダを指定してください。")
        try:
            store.status()
        except ProjectError as error:
            if error.code != "project_missing":
                raise
            resolution = _new_project_resolution()
            if resolution is None:
                return 0
            try:
                store.initialize(*resolution)
            except ProjectError as initialize_error:
                if initialize_error.code != "project_exists":
                    raise
    # 個人の設定なので、プロジェクトではなくツールのフォルダに覚える。
    settings = preferences()
    root, notice = store.root if given else last(), ""
    while True:
        try:
            if not root:
                root = choose(notice=notice)
                if not root:
                    return 0
            if not given and (problem := examine(root).problem):
                raise ProjectError("project_unusable", problem)
            window = EditorWindow(ProjectStore(Path(root)), backup_interval=_chosen_interval(settings))
        except (ProjectError, OSError, ValueError, sqlite3.Error) as error:
            if given:
                raise
            # 開けなければ、理由を添えて選び直す。
            root, notice = None, f"プロジェクトを開けませんでした\n{root}\n{error}"
            continue
        remember(root)
        window.keep_backup_interval = lambda minutes: settings.setValue("backup", minutes)
        show_in_work_area(window)
        code = app.exec()
        root, given, notice = window.next_root, False, ""
        if not root:
            return code
        window.deleteLater()
