"""イベントスクリプトの編集画面。CLI への作業の引き継ぎも行う。"""

import json
from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QActionGroup, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMenuBar, QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QTabBar, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .asset_player import AssetPlayer
from .assets import ROOTS, AssetError, AssetLibrary, identity, shortened, titles
from .backup import drop_backup, read_backup, write_backup
from .commands import COMMANDS
from .deploy import deploy
from .document import Document, State
from .editor_dialogs import (
    AssetPicker, AssetSettings, EffectEditor, NameEditor, ResolutionSettings, RootSettings, ScriptSettings, VariableEditor, confirm,
)
from .editor_fields import RowForm
from .help import AboutDialog, open_page
from .hud_editor import HudEditor
from .preferences import preferences
from .preview import PreviewWindow, show_in_work_area
from .preview_audio import QtAudio
from .project_file import read_project
from .qt_dialogs import FileDialog
from .script import (
    BREAKS, DEFAULT_RESOLUTION, MAX_BREAKS, MAX_RESOLUTION, SCRIPT_VERSION, Blocks, Checker, added_instance, check_script, first_script,
    matched_rows, moved_breakpoints, script_role, variable_uses, without_choice_labels,
)
from .script_table import CommandPicker, ScriptTable
from .start import choose, examine, last, remember
from .software import load_software
from .storage import ProjectError, ProjectStore
from .text_conversion import TEXT_CONVERSIONS, Names, load_names, save_names
from .theme import THEME, THEMES, application, colors, current_theme, restore_theme, set_theme
from .tips import SETTING, SWITCH, Tips, put, put_borders, put_menu, put_menu_bar, put_tabs, restore_tips, watch
from .work_curtain import Curtain


ITEM = Qt.ItemDataRole.UserRole
ROLES = {"event": "イベントの起点", "middle": "途中のスクリプト（Jump で移る）", "sub": "サブルーチン（Call で呼ぶ）",
         "unused": "どこからも使われていない"}
# 素材の一覧のタブ（表示、含める種別）。最初の種別を、登録するときに付ける
TABS = (("スプライト", ("sprite", "particle")), ("SE", ("se",)), ("BGM", ("bgm",)), ("Jingle", ("jingle",)))
# バックアップの間隔（分）の選択肢と、既定。0 はバックアップしない。
BACKUP_INTERVALS, DEFAULT_BACKUP_INTERVAL = (0, 5, 10, 30, 60), 10
NOT_CHOSEN = "行を選んでいません"
MENU_TIPS = {
    "ファイル": "プロジェクトの選択、保存、デプロイ", "プロジェクトを開く…": "最近開いたプロジェクトから選びます。新しく作ることもできます",
    "プロジェクトを保存": "変更をファイルに保存します（Ctrl + S）", "デプロイ": "ゲームで読み込むファイルを出力します。先に、変更を保存します",
    "バックアップ間隔": "保存していない変更を、異常終了に備えて残す間隔",
    "無し": "バックアップを取りません。プロジェクトを開いた直後に、読み込むかも尋ねません",
    **{f"{minutes} 分": f"保存していない変更があれば、{minutes} 分ごとにバックアップを取ります" for minutes in BACKUP_INTERVALS if minutes},
    "閉じる": "この画面を閉じます。保存していない変更があれば、保存するか尋ねます",
    "編集": "選んでいる行のコピーや削除と、ブレークポイントの一括削除",
    "表示": "画面の配色と、説明の表示", "ライトモード": "明るい配色にします", "ダークモード": "暗い配色にします", "TIPS を表示": SWITCH,
    "ヘルプ": "このソフトウェアの情報、使い方、更新の履歴", "このソフトウェアについて": "名称、版、制作者、ライセンスを示します",
    "マニュアル": "使い方の説明を、ブラウザで開きます", "リリースノート": "更新の履歴を、ブラウザで開きます",
}



class EditorWindow(QWidget):
    """スクリプトと共有データを編集し、保存、プレビュー、デプロイを行う。"""

    def __init__(self, store, parent=None, *, poll_interval=100, backup_interval=DEFAULT_BACKUP_INTERVAL):
        super().__init__(parent)
        self.store = store
        self.editor_id = store.register_editor()
        self.resize(1600, 900)
        self.document = Document()
        self.names = Names()
        self.revision = None
        self.active_id = None
        self.locked = self._syncing = self._polling = self._loaded = False
        # AI の作業が終わったのに、内容を読み込めないか
        self._unreadable = False
        # 入力欄で、利用者が開閉した項目
        self._folds = {}
        # プレビューに渡したスクリプトと、印を最後に伝えたときのスクリプト
        self._played = self._sent = ()
        self._form = self._preview = self._snapshot = self._running = self._preview_place = None
        self.preview_zoom = 0
        self._problems = []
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

    @property
    def dirty(self):
        return self.document.dirty

    def _buttons(self, layout, *items):
        """items は (表示, 処理, 説明, 使えないときの理由) か、区切りの None。{処理: ボタン} を返す。"""
        found = {}
        for item in items:
            if item is None:
                layout.addSpacing(12)
                continue
            text, action, *tip = item
            button = put(QPushButton(text), *tip)
            button.clicked.connect(lambda _, run=action: run())
            layout.addWidget(button)
            found[action] = button
        return found

    def _ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 6)
        self._menus(outer)
        self.panel = QWidget()
        outer.addWidget(self.panel)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self._buttons(bar, ("変数…", self.edit_variables, "ゲームと値を受け渡しする変数を決め、イベントの中で使っている変数を調べます"),
                      ("画面演出…", self.edit_effects, "暗転など、画面全体の演出を作り、試し再生します"),
                      ("HUD の編集…", self.edit_hud, "メッセージウィンドウと選択肢の、プレビューでの位置、大きさ、文字、色を決めます"),
                      ("命令の名前…", self.edit_names, "この画面に表示する、命令や入力欄の名前を変えます"),
                      ("素材のフォルダ…", self.edit_roots, "スプライトと音声を置いたフォルダを決めます"),
                      ("解像度…", self.edit_resolution, "イベントを表示する画面の広さを決めます。スクリプトの位置の基準になります"))
        bar.addStretch()
        self.save_button = self._buttons(bar, ("保存", self.save, MENU_TIPS["プロジェクトを保存"], "保存していない変更がありません"),
                                         ("デプロイ", self.export, MENU_TIPS["デプロイ"]), None)[self.save]
        self.play_button = self._buttons(bar, ("▶ 再生", lambda: self.preview(start=True), "選んでいるスクリプトを、先頭から再生します。保存していない変更も反映します", "スクリプトがありません")).popitem()[1]
        split = QSplitter()
        layout.addWidget(split, 1)
        split.addWidget(self._side())
        split.addWidget(self._center())
        self.scroll = QScrollArea(widgetResizable=True)
        split.addWidget(self.scroll)
        split.setStretchFactor(1, 1)
        split.setSizes([290, 960, 350])
        put_borders(split)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.problem_line = put(QPushButton(flat=True), "次の問題のある行へ移ります", "問題のある行がありません")
        self.problem_line.clicked.connect(lambda: self.next_problem())
        foot.addWidget(self.problem_line)
        self.status_line = QLabel()
        self.status_line.setWordWrap(True)
        foot.addWidget(self.status_line, 1)
        self.tips_box = put(QCheckBox("TIPS", checked=Tips.enabled, focusPolicy=Qt.FocusPolicy.NoFocus), SWITCH)
        self.tips_box.clicked.connect(self.set_tips)
        foot.addWidget(self.tips_box)
        self.mask, self._working = Curtain(self, self._release), None

    def _side(self):
        side = QSplitter(Qt.Orientation.Vertical)
        top = QWidget()
        layout = QVBoxLayout(top)
        layout.setContentsMargins(0, 0, 0, 0)
        self.project_name = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        watch(self.project_name)
        layout.addWidget(self.project_name)
        self.script_list = QTreeWidget(headerHidden=True)
        put(self.script_list, "チェックを外したスクリプトは、デプロイに含めません")
        self.script_list.currentItemChanged.connect(self._script_selected)
        self.script_list.itemChanged.connect(self._deploy_changed)
        self.script_list.itemDoubleClicked.connect(lambda item, _: item.data(0, ITEM) and self.script_settings())
        layout.addWidget(self.script_list)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.script_buttons = self._buttons(row, ("追加", self.new_script, "新しいスクリプトを作ります"),
                                            ("設定", self.script_settings, "選んでいるスクリプトの ID と、イベントの起点にするかを決めます", "スクリプトを選んでいません"),
                                            ("削除", self.remove_script, "選んでいるスクリプトを消します", "スクリプトを選んでいません"))
        row.addStretch()
        side.addWidget(top)
        bottom = QWidget()
        layout = QVBoxLayout(bottom)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabBar(expanding=False)
        for label, _ in TABS:
            self.tabs.addTab(label)
        put_tabs(self.tabs, ("登録した複合スプライトとパーティクル", "登録した効果音", "登録した BGM", "登録した短い曲"))
        self.tabs.currentChanged.connect(lambda _: self._show_assets())
        layout.addWidget(self.tabs)
        self.asset_list = put(QListWidget(), "登録した素材。ダブルクリックで設定を開きます")
        self.asset_list.currentItemChanged.connect(lambda *_: self._show_asset())
        self.asset_list.itemDoubleClicked.connect(lambda _: self.asset_settings())
        layout.addWidget(self.asset_list, 1)
        self.listen_button = put(QPushButton("▶ 試聴"), "選んでいる音声を再生します。もう一度押すと止まります", "素材を選んでいません")
        self.listen_button.clicked.connect(lambda: self.listen())
        layout.addWidget(self.listen_button)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.asset_buttons = self._buttons(row, ("登録", self.add_asset, "素材のフォルダにあるファイルを、使えるようにします"),
                                           ("設定", self.asset_settings, "選んでいる素材の識別名、種別、ファイルを変えます", "素材を選んでいません"),
                                           ("削除", self.remove_asset, "選んでいる素材の登録を消します。ファイルは消しません", "素材を選んでいません"))
        row.addStretch()
        side.addWidget(bottom)
        self.player = AssetPlayer()
        side.addWidget(self.player)
        side.setSizes([240, 210, 360])
        put_borders(side)
        self.audio, self._listening = QtAudio(self), False
        return side

    def _center(self):
        center = QWidget()
        layout = QVBoxLayout(center)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.moves = up, down = lambda: self.move_rows(-1), lambda: self.move_rows(1)
        items = (("命令を追加", self.add_row, "Insert", "命令を選び、選んでいる行の下に加えます", "スクリプトがありません"),
                 ("削除", self.remove_rows, "Delete", "選んでいる行を消します", NOT_CHOSEN), None,
                 ("上へ", up, "Alt + ↑", "選んでいる行を 1 つ上へ移します", NOT_CHOSEN),
                 ("下へ", down, "Alt + ↓", "選んでいる行を 1 つ下へ移します", NOT_CHOSEN), None,
                 ("コピー", self.copy_rows, "Ctrl + C", "選んでいる行をコピーします", NOT_CHOSEN),
                 ("切り取り", self.cut_rows, "Ctrl + X", "選んでいる行をコピーして消します", NOT_CHOSEN),
                 ("貼り付け", self.paste_rows, "Ctrl + V", "コピーした行を、選んでいる行の下に加えます"), None,
                 ("元に戻す", self.undo, "Ctrl + Z", "直前の変更を取り消します", "取り消せる変更がありません"),
                 ("やり直し", self.redo, "Ctrl + Y", "取り消した変更を、もう一度行います", "取り消した変更がありません"))
        self.row_buttons = self._buttons(row, *(item and (*item[:2], f"{item[3]}（{item[2]}）", *item[4:]) for item in items))
        row.addStretch()
        self.table = ScriptTable()
        # 問題のある行の理由を示す
        watch(self.table)
        self.table.script.memo_edited.connect(self._memo_edited)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._selection_changed())
        self.table.parameter_clicked.connect(lambda _, name: self._form and self._form.focus(name))
        self.table.rows_dropped.connect(self.drop_rows)
        self.table.menu_requested.connect(self.open_row_menu)
        layout.addWidget(self.table)
        for _, action, key, *_ in (*(item for item in items if item), ("複製", self.duplicate_rows, "Ctrl + D")):
            shortcut = QShortcut(QKeySequence(key.replace(" ", "").replace("↑", "Up").replace("↓", "Down")), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
        QShortcut(QKeySequence("Ctrl+S"), self, self.save)
        return center

    def _menus(self, outer):
        self.menu_bar = QMenuBar(self)
        outer.setMenuBar(self.menu_bar)
        menu = self.menu_bar.addMenu("ファイル")
        menu.addAction("プロジェクトを開く…", self.open_project)
        menu.addSeparator()
        menu.addAction("プロジェクトを保存", self.save)
        menu.addAction("デプロイ", self.export)
        menu.addSeparator()
        intervals = menu.addMenu("バックアップ間隔")
        group = QActionGroup(self)
        self.backup_actions = {}
        for minutes in BACKUP_INTERVALS:
            action = intervals.addAction(f"{minutes} 分" if minutes else "無し")
            action.setCheckable(True)
            action.setChecked(minutes == self.backup_interval)
            action.triggered.connect(lambda _, minutes=minutes: self.set_backup_interval(minutes))
            group.addAction(action)
            self.backup_actions[minutes] = action
        menu.addSeparator()
        menu.addAction("閉じる", self.close)
        menu = self.menu_bar.addMenu("編集")
        # 右クリックのメニューと同じ項目。対象は、選んでいる行
        self.edit_actions = {}
        for name, key, run in (("コピー", "Ctrl+C", self.copy_rows), ("貼り付け", "Ctrl+V", self.paste_rows), ("切り取り", "Ctrl+X", self.cut_rows),
                               ("複製", "Ctrl+D", self.duplicate_rows), ("削除", "Delete", self.remove_rows), ("範囲を選ぶ", "", self.select_block)):
            action = menu.addAction(name + (f"\t{key}" if key else ""))
            action.triggered.connect(lambda _, run=run: run())
            self.edit_actions[name] = action
        menu.addSeparator()
        self.clear_action = menu.addAction("すべてのブレークポイントを削除")
        self.clear_action.triggered.connect(lambda _: self.clear_breaks())
        menu.aboutToShow.connect(self._show_edit_menu)
        menu = self.menu_bar.addMenu("表示")
        group = QActionGroup(self)
        self.theme_actions = {}
        for name, (label, _) in THEMES.items():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda _, name=name: self.choose_theme(name))
            group.addAction(action)
            self.theme_actions[name] = action
        self.theme_actions[current_theme()].setChecked(True)
        menu.addSeparator()
        self.tips_action = menu.addAction("TIPS を表示")
        self.tips_action.setCheckable(True)
        self.tips_action.setChecked(Tips.enabled)
        self.tips_action.triggered.connect(self.set_tips)
        menu = self.menu_bar.addMenu("ヘルプ")
        menu.addAction("このソフトウェアについて", self.show_about)
        menu.addSeparator()
        menu.addAction("マニュアル", lambda: self.show_page("マニュアル", "manual"))
        menu.addAction("リリースノート", lambda: self.show_page("リリースノート", "release_note"))
        put_menu_bar(self.menu_bar, MENU_TIPS)
        # 部品の色が変わり終えてから、画面側で決めている色を付け直す
        QApplication.styleHints().colorSchemeChanged.connect(self._theme_changed, Qt.ConnectionType.QueuedConnection)

    def _software(self):
        """ソフトウェアの情報。読めなければ、理由を示して None を返す。"""
        try:
            return load_software()
        except ValueError as error:
            self.status_line.setText(str(error))
            return None

    def show_about(self):
        if software := self._software():
            AboutDialog(self, software).exec()

    def show_page(self, label, name):
        """付属のページを、既定のブラウザで開く。"""
        software = self._software()
        if software and not open_page(getattr(software, name)):
            self.status_line.setText(f"{label}を開けません: {getattr(software, name)}")

    def choose_theme(self, name):
        """配色を変える。すべてのプロジェクトに共通。"""
        set_theme(name)
        self.keep_theme(name)

    def keep_theme(self, name):
        """次の起動でも同じ配色にする。run_editor で差し替える。"""

    def set_tips(self, on):
        """メニューとチェックボックスのどちらから切り替えても、両方を揃える。"""
        Tips.set_enabled(on)
        self.tips_action.setChecked(on)
        self.tips_box.setChecked(on)
        self.keep_tips(on)

    def keep_tips(self, on):
        """次の起動でも同じ設定にする。run_editor で差し替える。"""

    def _theme_changed(self):
        self.theme_actions[current_theme()].setChecked(True)
        self.refresh()

    def show_name(self):
        """タイトルバーと左上に、プロジェクトの名前を出す。"""
        try:
            name = read_project(self.store.root).get("name")
        except (OSError, ValueError):
            name = None  # 名前が読めなくても、編集はできる。
        name = name or self.store.root.name
        self.setWindowTitle(f"{name}[*] — EventSceneMaster")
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

    def _mask(self, enabled, reason="", elapsed=0):
        """画面を覆って操作を止める。reason は内容を読み込めない理由で、あれば画面を閉じられる。"""
        started = enabled and not self.locked
        self.locked, self._unreadable = enabled, bool(reason)
        if enabled:
            self._close_preview()
            self.stop_listening()
            self.player.halt()
        if started:
            # 作業中は繰り返し呼ばれるため、「強制解除」の説明まで消さない
            Tips.shared().hide()
        self.panel.setEnabled(not enabled)
        self.menu_bar.setEnabled(not enabled)
        if enabled:
            self.mask.cover(elapsed, reason)
        else:
            self.mask.uncover()

    def _release(self):
        """AI の作業を強制解除し、確定済みの内容から操作できるようにする。"""
        try:
            released = self.store.release_editor(self.editor_id, self._working)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.mask.fail(f"解除できません: {error}")
            return
        self.mask.confirm(False)
        self.poll()
        if released and not self.locked:
            self.status_line.setText("AI の作業を強制解除しました")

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
        """未保存の変更を控える。"""
        if self.locked or not self.dirty:
            return
        try:
            write_backup(self.store, self.revision, self.document.scripts, self.document.shared)
        except OSError as error:
            self.status_line.setText(f"バックアップを書き込めません: {error}")

    def _drop_backup(self):
        try:
            drop_backup(self.store)
        except OSError:
            pass  # 残っていても、保存した後なら版が違うため使われない。

    def _offer_backup(self):
        """最後に保存した後のバックアップがあれば、読み込むかを尋ねる。間隔が「無し」なら尋ねない。"""
        if not self.backup_interval or self.locked or self.dirty or not self.isVisible():
            return
        found = read_backup(self.store, self.revision)
        revision = self.revision
        if found is None or not self._ask_backup(found[0]):
            return
        if self.locked or self.revision != revision:
            self.status_line.setText("CLI の作業が行われたため、バックアップを読み込めませんでした")
            return
        document = Document(found[1], found[2])
        document.saved = State(self.document.scripts, self.document.shared)
        self.document = document
        self.refresh()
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
                self._working = status["session"]
                self._mask(True, elapsed=status["elapsed"])
                return
            if self.locked or not self._loaded or status["revision"] != self.revision:
                try:
                    self._load()
                except (OSError, ValueError, sqlite3.Error) as error:
                    # 続けて試し、読めたら覆いを外す
                    if self.locked:
                        self._mask(True, str(error))
                    raise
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
        unsaved = self.dirty
        decision = self._ask_handoff() if unsaved else "discard"
        if decision == "cancel":
            self.store.answer_editor(self.editor_id, request, "cancel")
            return
        self._mask(True)
        try:
            self.store.answer_editor(self.editor_id, request, decision, self.revision, self.document.scripts, self.document.shared)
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
        self.revision, self._snapshot, self._loaded = snapshot["revision"], snapshot, True
        self.document = Document(snapshot["scripts"], snapshot["shared"])
        status = "保存済みの内容を読み込みました"
        try:
            self.names = load_names(self.store.root, snapshot["textConversion"])
        except (OSError, ValueError) as error:
            self.names = Names()
            status = f"命令の名前を読み込めないため、共通名で表示します: {error}"
        self.refresh()
        self._show_edit_menu()
        self.status_line.setText(status)

    # --- 表示 ---

    @property
    def rows(self):
        return self.document.rows(self.active_id)

    def refresh(self, rows=None, *, form=True):
        """編集中の内容に合わせて、画面全体を直す。rows は選ぶ行で、省くと今の選択を保つ。"""
        document = self.document
        if document.entry(self.active_id) is None:
            self.active_id = first_script(document.scripts, document.shared["events"])
        # 文字を入力している間は、素材のファイルを調べ直さない
        assets_changed = form or self.library.shared is not document.shared
        if assets_changed:
            self.library = AssetLibrary(self.store.root, document.shared)
        self.checker = Checker((entry["script"] for entry in document.scripts), document.shared,
                               self.library.animations, self.library.states, self.library.behaviors)
        self._problems = self.checker.problems()
        self._show_scripts()
        if assets_changed:
            self._show_assets()
        chosen = self.table.chosen() if rows is None else rows
        found = {}
        for item in self._problems:
            if item.script == self.active_id:
                found.setdefault(item.row, []).append(item)
        self._syncing = True
        self.table.script.show(self.rows, found, self.names, document.shared["effects"],
                               lambda kind, row: titles(self.checker.candidates(kind, row) or {}), self.checker.repeats, self._running_row())
        chosen = chosen or ([0] if self.rows else [])
        if chosen != self.table.chosen():
            self.table.choose(chosen)
        self._syncing = False
        if form:
            self._build_form()
        elif self._form is not None:
            self._form.show_problems(found.get(self._form_row, []))
        self._show_state()
        self._send_breaks()

    def _show_state(self):
        document, chosen = self.document, bool(self.table.chosen())
        self.row_buttons[self.undo].setEnabled(document.can_undo)
        self.row_buttons[self.redo].setEnabled(document.can_redo)
        self.row_buttons[self.add_row].setEnabled(self.active_id is not None)
        for button in (self.row_buttons[action] for action in (self.remove_rows, *self.moves, self.copy_rows, self.cut_rows)):
            button.setEnabled(chosen)
        self.save_button.setEnabled(document.dirty)
        self.play_button.setEnabled(self.active_id is not None)
        for action in (self.script_settings, self.remove_script):
            self.script_buttons[action].setEnabled(self.active_id is not None)
        self.setWindowModified(document.dirty)
        count = len(self._problems)
        self.problem_line.setText(f"問題 {count} 件" if count else "問題なし")
        self.problem_line.setStyleSheet(f"color: {colors()['error']}; font-weight: bold;" if count else "")
        self.problem_line.setEnabled(bool(count))
        row = chosen and self.table.chosen()[0]
        problem = next((item for item in self._problems if chosen and item.script == self.active_id and item.row == row), None)
        self.status_line.setText(f"{row + 1} 行目: {problem.message}" if problem else "未保存の変更があります" if document.dirty else "")

    def _show_scripts(self):
        self._syncing = True
        tree, document = self.script_list, self.document
        tree.clear()
        bad = {item.script for item in self._problems}
        scripts = [entry["script"] for entry in document.scripts]
        groups = {role: [] for role in ROLES}
        for entry in document.scripts:
            groups[script_role(entry["scriptId"], scripts, document.shared["events"])].append(entry)
        for role, entries in groups.items():
            if not entries:
                continue
            group = QTreeWidgetItem(tree, [ROLES[role]])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled)
            # 配色を変えた直後は、一覧の側にまだ前の色が残っている
            group.setForeground(0, QApplication.palette().placeholderText())
            for entry in entries:
                item = QTreeWidgetItem(group, [entry["scriptId"]])
                item.setData(0, ITEM, entry["scriptId"])
                item.setCheckState(0, Qt.CheckState.Checked if entry["deploy"] else Qt.CheckState.Unchecked)
                if entry["scriptId"] in bad:
                    item.setForeground(0, QColor(colors()["error"]))
                    item.setToolTip(0, "問題のある行があります")
                if entry["scriptId"] == self.active_id:
                    tree.setCurrentItem(item)
        tree.expandAll()
        self._syncing = False

    def _script_selected(self, item, _):
        script_id = item.data(0, ITEM) if item is not None else None
        if self._syncing or script_id is None or script_id == self.active_id:
            return
        self.open_script(script_id)

    def open_script(self, script_id, row=0):
        self.active_id = script_id
        # 一覧の部品の処理中に、一覧を作り直さない
        QTimer.singleShot(0, self, lambda: self.refresh([row]))

    def _deploy_changed(self, item, _):
        if self._syncing or item.data(0, ITEM) is None:
            return
        script_id, checked = item.data(0, ITEM), item.checkState(0) == Qt.CheckState.Checked
        self.document.set_deploy(script_id, checked)
        QTimer.singleShot(0, self, self.refresh)

    def _selection_changed(self):
        if not self._syncing:
            self._build_form()
            self._show_state()

    def _build_form(self):
        """選んだ行の入力欄を作る。作り直す前に使っていた欄があれば、そこへ戻る。"""
        chosen = self.table.chosen()
        self._form = None
        self._form_row = chosen[0] if len(chosen) == 1 else None
        if self._form_row is None:
            text = f"{len(chosen)} 行を選んでいます" if chosen else "「命令を追加」で始めてください" if self.active_id else "スクリプトを追加してください"
            self.scroll.setWidget(QLabel(text, alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True))
            return
        row = self.rows[self._form_row]
        self._form = RowForm(row, self.names, self._choices, self._folds, self.checker.repeats)
        self._form.show_problems([item for item in self._problems if item.script == self.active_id and item.row == self._form_row])
        self._form.changed.connect(self._field_changed)
        self._form.replace_requested.connect(self.replace_command)
        self._form.label_dropped.connect(self._drop_label)
        self.scroll.setWidget(self._form)

    def _choices(self, kind, parameter, row):
        """選択式の入力欄の候補。"""
        shared = self.document.shared
        match kind:
            case "asset":
                names = sorted(name for name, item in shared["assets"].items() if item["kind"] in parameter.kinds)
                return [(name, name, shortened(self.library.about(name)["memo"])) for name in names]
            case "effect":
                return [(name, item["name"]) for name, item in shared["effects"].items()]
            case "script":
                names = [entry["scriptId"] for entry in self.document.scripts]
            case "variable":
                own = [name for name in variable_uses(entry["script"] for entry in self.document.scripts)
                       if name in self.checker.variables and name not in shared["variables"]]
                return [(name, name, f"外部変数{'：' + item['memo'] if item['memo'] else ''}") for name, item in shared["variables"].items()
                        if not (parameter.writes and item["readOnly"])] + [(name, name, "作業変数") for name in own]
            case "instance":
                # 同じスクリプトで追加するものを先に示す
                own = [added_instance(item) for item in self.rows]
                names = list(dict.fromkeys([name for name in own if name in self.checker.sources] + sorted(self.checker.sources)))
                names = [name for name in names if name and self.checker.suits(name, parameter.kinds)]
            case "animation" | "behavior" | "stateGroup" | "state" | "stateParameter":
                found = self.checker.candidates(kind, row) or {}
                first = [("", "最初のステート", "グループで決めた、最初のステートから始めます")] if kind == "state" else []
                return first + [(name, text, identity(name, found[name])) for name, text in titles(found).items()]
            case "animationEvent":
                names = self.checker.candidates(kind, row) or {}
            case "stateValue":
                found = (self.checker.candidates("stateParameter", row) or {}).get(row["parameters"].get("parameter"))
                return [] if found and found["type"] == "Number" else [(True, "オン"), (False, "オフ")]
        return [(name, name) for name in names]

    # --- 行の編集 ---

    def _field_changed(self, changes, rebuild):
        index = self._form_row
        key, row = ("field", self.active_id, index, *changes), self.rows[self._form_row]
        if any(parameter.writes and changes.get(parameter.name) for parameter in COMMANDS[row["command"]].parameters):
            # 選択肢の結果を変数で受け取るようにしたら、以前のラベルは要らない
            changes = {**{name: item for name, item in without_choice_labels(row)["parameters"].items() if item != row["parameters"][name]}, **changes}
        self.document.set_parameters(self.active_id, index, changes, key=key)
        self.refresh(form=rebuild)
        if rebuild:
            self._form.focus(key[3])

    def _drop_label(self):
        self.document.remove_label(self.active_id, self._form_row)
        QTimer.singleShot(0, self, self.refresh)

    def _memo_edited(self, index, text):
        self.document.set_row(self.active_id, index, {**self.rows[index], "memo": text})
        QTimer.singleShot(0, self, self.refresh)

    def _pick_command(self, title, inside=False):
        picker = CommandPicker(self.names, self, title, inside)
        return picker.command if picker.exec() else None

    def add_row(self):
        if self.active_id is None:
            return
        chosen = self.table.chosen()
        place = chosen[-1] + 1 if chosen else len(self.rows)
        if command := self._pick_command("命令を追加", Blocks(self.rows).splits(place)):
            self._insert([{"command": name, "parameters": {}} for name in (command, *self._closing(command))], place)
            self.table.choose([place])
            if self._form is not None and self._form.controls:
                self._form.focus(next(iter(self._form.controls)))

    @staticmethod
    def _closing(command):
        """範囲を始める命令なら、一緒に加える終わりの命令。"""
        return COMMANDS[command].partners if COMMANDS[command].block == "open" else ()

    def _insert(self, rows, index=None):
        """rows を index の行の前に加える。省くと、選んでいる行の下に加える。"""
        chosen = self.table.chosen()
        if index is None:
            index = chosen[-1] + 1 if chosen else len(self.rows)
        self.document.insert_rows(self.active_id, index, rows)
        self.refresh(list(range(index, index + len(rows))))

    def replace_command(self, index=None):
        """命令を選び直す。index を省くと、入力欄を出している行とする。"""
        index = self._form_row if index is None else index
        blocks = Blocks(self.rows)
        command = self._pick_command(f"別の命令に変える（{index + 1} 行目）", blocks.splits(index))
        if not command or command == self.rows[index]["command"]:
            return
        row, new = self.rows[index], COMMANDS[command]
        old = COMMANDS.get(row["command"])
        # 同じ名前と型の値は引き継ぐ
        kept = {name: item for name, item in row["parameters"].items() if (target := new.parameter(name)) and old
                and (source := old.parameter(name)) and source.type == target.type
                and (not source.kinds or not target.kinds or set(source.kinds) & set(target.kinds))}
        rows = [*self.rows[:index], {**row, "command": command, "parameters": kept}, *self.rows[index + 1:]]
        for name in self._closing(command):
            # 前の範囲の終わりがあれば、それを使う
            end = {"command": name, "parameters": {}}
            block = blocks.around(index)
            if block is not None and block.start == index and block.end is not None:
                rows[block.end] = {**rows[block.end], **end}
            else:
                rows.insert(index + 1, end)
        self.document.set_rows(self.active_id, rows)
        self.refresh()

    def remove_rows(self, rows=None):
        """rows を消す。省くと、選んでいる行とする。ほかに選んでいる行があれば、その選択を残す。"""
        chosen = self.table.chosen()
        if rows := chosen if rows is None else rows:
            self.document.remove_rows(self.active_id, rows)
            left = [index - sum(row < index for row in rows) for index in chosen if index not in rows]
            self.refresh(left or ([min(rows[0], len(self.rows) - 1)] if self.rows else []))

    def select_block(self, rows=None):
        """対象の行を含む範囲を、始まりから終わりまで選ぶ。"""
        rows = self.table.chosen() if rows is None else rows
        if block := self._closed_block(rows):
            self.table.choose(range(block.start, block.end + 1))

    def _closed_block(self, rows):
        block = Blocks(self.rows).around(rows[0]) if rows else None
        return block if block is not None and block.end is not None else None

    def cut_rows(self, rows=None):
        rows = self.table.chosen() if rows is None else rows
        self.copy_rows(rows)
        self.remove_rows(rows)

    def drop_rows(self, target):
        """選んでいる行を、target の行の前へ移す。"""
        chosen = self.table.chosen()
        moved = self.document.drop_rows(self.active_id, chosen, target)
        if moved != chosen:
            self.refresh(moved)

    def move_rows(self, offset):
        chosen = self.table.chosen()
        moved = self.document.move_rows(self.active_id, chosen, offset) if chosen else chosen
        if moved != chosen:
            self.refresh(moved)

    def _plain(self, rows):
        """行の写し。ブレークポイントは付けない。"""
        return [{key: item for key, item in self.rows[index].items() if key != "breaks"} for index in rows]

    def copy_rows(self, rows=None):
        if chosen := self.table.chosen() if rows is None else rows:
            rows = self._plain(chosen)
            QApplication.clipboard().setText(json.dumps({"type": "EventScriptRows", "formatVersion": SCRIPT_VERSION, "rows": rows}, ensure_ascii=False, indent="\t"))
            self.status_line.setText(f"{len(rows)} 行をコピーしました")

    @staticmethod
    def _copied():
        """コピーしてある行。なければ空。"""
        try:
            data = json.loads(QApplication.clipboard().text())
            if data["type"] != "EventScriptRows":
                return []
            # 形式版がないものは、形式版 3 のときにコピーしたもの
            return check_script({"type": "EventScript", "formatVersion": data.get("formatVersion", 3), "scriptId": "copied",
                                 "rows": data["rows"]})["rows"]
        except (ValueError, KeyError, TypeError):
            return []

    def duplicate_rows(self, rows=None):
        """同じ内容の行を、対象の行の下に加える。クリップボードは使わない。"""
        if chosen := self.table.chosen() if rows is None else rows:
            self._insert(self._plain(chosen), chosen[-1] + 1)

    def paste_rows(self, index=None):
        """コピーした行を index の行の前に加える。省くと、選んでいる行の下に加える。"""
        if self.active_id is None:
            return
        rows = self._copied()
        if not rows:
            self.status_line.setText("貼り付けられる行がありません。行を選んで「コピー」してください")
            return
        self._insert(rows, index)

    @staticmethod
    def _explain(action, tip, reason=""):
        """メニューの項目の説明と、使えるか。reason は、使えないときの理由。"""
        action.setToolTip(f"{tip}\n今は使えません: {reason}" if reason else tip)
        action.setEnabled(not reason)

    def _row_items(self, rows, copied, off):
        """右クリックのメニューと「編集」に共通の項目。{表示: (キー, 処理, 説明, 使えない理由)}。off は、行がないときの理由。"""
        off = "" if rows else off
        end = rows[-1] + 1 if rows else len(self.rows)
        return {
            "コピー": ("Ctrl+C", lambda: self.copy_rows(rows), "行をコピーします", off),
            "貼り付け": ("Ctrl+V", lambda: self.paste_rows(end), f"コピーした {len(copied)} 行を、{f'{end} 行目の下' if end else '先頭'}に加えます"
                     if copied else "コピーした行を、対象の行の下に加えます", "" if copied else "行をコピーしていません"),
            "切り取り": ("Ctrl+X", lambda: self.cut_rows(rows), "行をコピーして消します", off),
            "複製": ("Ctrl+D", lambda: self.duplicate_rows(rows), "同じ内容の行を、すぐ下に加えます。コピーした内容は変わりません", off),
            "削除": ("Delete", lambda: self.remove_rows(rows), "行を消します。コピーはしません", off),
            "範囲を選ぶ": ("", lambda: self.select_block(rows), "「もし」（If）や「繰り返す」（For）などの、始まりから終わりまでの行を選びます",
                      off or ("" if self._closed_block(rows) else "範囲の行ではありません"))}

    def _show_edit_menu(self):
        """「編集」を開くときに、選んでいる行に合わせる。"""
        items = self._row_items(self.table.chosen(), self._copied(), NOT_CHOSEN)
        for name, action in self.edit_actions.items():
            _, _, tip, reason = items[name]
            self._explain(action, tip, reason if self.active_id is not None else "スクリプトがありません")
        count = self.document.count_breaks()
        self._explain(self.clear_action, f"すべてのスクリプトのブレークポイント（{count} か所）を外します" if count else
                      "すべてのスクリプトのブレークポイントを外します", "" if count else "ブレークポイントがありません")

    def clear_breaks(self):
        count = self.document.count_breaks()
        if count:
            self.document.clear_breaks()
            self.refresh(form=False)

    def row_menu(self, row, boundary):
        """(メニュー, {項目: 処理}, 対象の行)。選んでいる行の上で開けば、選んでいるすべての行を対象とする。

        row は開いた場所の行、boundary は近くの境目の下の行で、なければ -1。
        """
        chosen, copied = self.table.chosen(), self._copied()
        rows = chosen if row in chosen else [row] if row >= 0 else []
        menu, actions = QMenu(self), {}

        def add(text, key, run, tip, reason=""):
            action = menu.addAction(text + (f"\t{key}" if key else ""))
            self._explain(action, tip, reason)
            actions[action] = run
        count = f"（{len(rows)} 行）" if len(rows) > 1 else ""
        for name, item in self._row_items(rows, copied, "ここには行がありません").items():
            if name == "削除":
                add("挿入", "", lambda: self.paste_rows(boundary), "コピーした行を、線で示した境目に加えます",
                    "行をコピーしていません" if not copied else "" if boundary >= 0 else "行と行の境目の近くで、メニューを開いてください")
            add(name + (count if name not in ("貼り付け", "範囲を選ぶ") else ""), *item)
        menu.addSeparator()
        add(f"別の命令に変える…（{row + 1} 行目）" if count else "別の命令に変える…", "", lambda: self.replace_command(row),
            "メニューを開いた行の命令を選び直します。同じ項目の値は残します", "" if row >= 0 else "ここには行がありません")
        menu.addSeparator()
        full = f"ブレークポイントは、プロジェクト全体で {MAX_BREAKS} か所までです" if self.document.count_breaks() >= MAX_BREAKS else ""
        for side, name in BREAKS.items():
            on = row < 0 or side not in self.rows[row].get("breaks", ())
            text = f"{name}{'にブレークポイントを追加' if on else 'のブレークポイントを削除'}" + (f"（{row + 1} 行目）" if count else "")
            add(text, "", lambda side=side, on=on: self.set_break(row, side, on),
                f"プレビューを、この命令の{name}で一時停止するようにします" if on else f"この命令の{name}では、止まらないようにします",
                "ここには行がありません" if row < 0 else full if on else "")
        put_menu(menu, {})
        return menu, actions, rows

    @staticmethod
    def _pick_action(menu, place):
        return menu.exec(place)

    def set_break(self, row, side, on):
        """プレビューを一時停止させる印を、付けるか外す。"""
        self.document.set_break(self.active_id, row, side, on)
        self.refresh(form=False)

    def _send_breaks(self):
        """編集中の印を、開いているプレビューに伝える。"""
        if self._preview is not None and self._sent is not self.document.scripts:
            self._sent = self.document.scripts
            now = {entry["scriptId"]: entry["script"] for entry in self._sent}
            self._preview.set_breaks(set().union(*(moved_breakpoints(played["script"], now[played["scriptId"]])
                                                   for played in self._played if played["scriptId"] in now)))

    def open_row_menu(self, row, boundary, place):
        if self.active_id is None:
            return
        menu, actions, rows = self.row_menu(row, boundary)
        self.table.mark(rows, boundary if self._copied() else -1)
        action = self._pick_action(menu, place)
        self.table.mark()
        menu.deleteLater()
        if action is not None:
            actions[action]()

    def undo(self):
        self._travel(self.document.undo)

    def redo(self):
        self._travel(self.document.redo)

    def _travel(self, action):
        """変わった行を選び、何が戻ったか分かるようにする。"""
        before = {entry["scriptId"]: entry for entry in self.document.scripts}
        if not action():
            return
        changed = next((entry for entry in self.document.scripts if before.get(entry["scriptId"]) is not entry), None)
        rows = None
        if changed is not None:
            old = before.get(changed["scriptId"], {"script": {"rows": []}})["script"]["rows"]
            new = changed["script"]["rows"]
            if old is not new:
                self.active_id = changed["scriptId"]
                first = next((index for index, pair in enumerate(zip(old, new)) if pair[0] != pair[1]), min(len(old), len(new)))
                rows = [max(0, min(first, len(new) - 1))]
        self.refresh(rows)

    def next_problem(self):
        """今の行より後の、最初の問題へ移る。"""
        if not self._problems:
            return
        order = [entry["scriptId"] for entry in self.document.scripts]
        places = sorted({(order.index(item.script), item.row) for item in self._problems})
        chosen = self.table.chosen()
        here = order.index(self.active_id), chosen[-1] if chosen else -1
        script, row = next((place for place in places if place > here), places[0])
        self.active_id = order[script]
        self.refresh([row])

    # --- スクリプトの編集 ---

    def new_script(self):
        dialog = ScriptSettings(self, self.document)
        if dialog.exec():
            self.active_id = dialog.script_id
            self.refresh([])

    def script_settings(self):
        if self.active_id is None:
            return
        dialog = ScriptSettings(self, self.document, self.active_id)
        if dialog.exec():
            self.active_id = dialog.script_id
            self.refresh()

    def remove_script(self):
        if self.active_id is not None and confirm(self, "スクリプトの削除", f"「{self.active_id}」を削除しますか？"):
            self.document.remove_script(self.active_id)
            self.active_id = None
            self.refresh([0])

    # --- 素材の編集 ---

    def _asset(self):
        item = self.asset_list.currentItem()
        return item.data(ITEM) if item is not None else None

    def _show_assets(self, selected=None):
        selected = selected or self._asset()
        kinds = TABS[self.tabs.currentIndex()][1]
        self.asset_list.blockSignals(True)
        self.asset_list.clear()
        for asset_id, entry in sorted(self.document.shared["assets"].items()):
            if entry["kind"] not in kinds:
                continue
            item = QListWidgetItem(asset_id + ("　［パーティクル］" if entry["kind"] == "particle" else ""))
            item.setData(ITEM, asset_id)
            problem = self.library.problem(asset_id)
            item.setToolTip(problem or entry["path"])
            if problem:
                item.setForeground(QColor(colors()["error"]))
            self.asset_list.addItem(item)
            if asset_id == selected:
                self.asset_list.setCurrentItem(item)
        if self.asset_list.currentItem() is None:
            self.asset_list.setCurrentRow(0)
        self.asset_list.blockSignals(False)
        self._show_asset()

    def _show_asset(self):
        """選んだ素材のプレビューか、試聴のボタンを示す。"""
        asset_id, sound = self._asset(), self.tabs.currentIndex() > 0
        entry = self.document.shared["assets"].get(asset_id)
        shown = asset_id, tuple(entry.values()) if entry else None, tuple(self.document.shared["roots"].values()), sound
        for action in (self.asset_settings, self.remove_asset):
            self.asset_buttons[action].setEnabled(entry is not None)
        if shown == getattr(self, "_shown_asset", None):
            return
        self._shown_asset = shown
        self.stop_listening()
        self.player.setVisible(not sound)
        self.listen_button.setVisible(sound)
        self.listen_button.setEnabled(entry is not None)
        if sound or entry is None:
            self.player.clear("" if sound else "素材を選んでいません")
            return
        try:
            self.player.open(entry["kind"], self.library.file(asset_id))
        except (AssetError, OSError) as error:
            self.player.clear(str(error))

    def listen(self):
        if self._listening:
            self.stop_listening()
            return
        asset_id = self._asset()
        try:
            path = self.library.file(asset_id)
        except (AssetError, OSError) as error:
            self.status_line.setText(str(error))
            return
        loop = self.document.shared["assets"][asset_id]["kind"] == "bgm"
        self._listening = True
        self.listen_button.setText("■ 停止")

        def failed(text):
            self.stop_listening()
            self.status_line.setText(f"再生できません: {text}")
        self.audio.start("listen", path, {"loop": loop, "volume": 1, "gain": 1}, self.stop_listening, failed)

    def stop_listening(self):
        if self._listening:
            self._listening = False
            self.audio.stop("listen")
            self.listen_button.setText("▶ 試聴")

    def add_asset(self):
        kind = TABS[self.tabs.currentIndex()][1][0]
        if not self.document.shared["roots"][ROOTS[kind]] and not self.edit_roots():
            return
        try:
            dialog = AssetPicker(self, self.document, self.store.root, ROOTS[kind], kind)
        except AssetError as error:
            self.status_line.setText(str(error))
            return
        if dialog.exec():
            self.refresh()
            self._show_assets(dialog.asset_id)

    def asset_settings(self):
        if (asset_id := self._asset()) is None:
            return
        dialog = AssetSettings(self, self.document, self.store.root, asset_id)
        if dialog.exec():
            self.refresh()
            kind = self.document.shared["assets"][dialog.asset_id]["kind"]
            self.tabs.setCurrentIndex(next(index for index, (_, kinds) in enumerate(TABS) if kind in kinds))
            self._show_assets(dialog.asset_id)

    def remove_asset(self):
        asset_id = self._asset()
        if asset_id is None or not confirm(self, "素材の登録の削除", f"「{asset_id}」の登録を削除しますか？ 素材のファイルは消しません。"):
            return
        try:
            self.document.remove_asset(asset_id)
        except ValueError as error:
            self.status_line.setText(str(error))
        else:
            self.refresh()

    # --- 共有データの画面 ---

    def edit_variables(self):
        VariableEditor(self, self.document).exec()
        self.refresh()

    def edit_effects(self):
        EffectEditor(self, self.document).exec()
        self.refresh()

    def edit_hud(self):
        HudEditor(self, self.document).exec()
        self.refresh()

    def edit_resolution(self):
        if ResolutionSettings(self, self.document).exec():
            self.refresh()

    def edit_roots(self):
        changed = RootSettings(self, self.document, self.store.root).exec() == QDialog.DialogCode.Accepted
        if changed:
            self.refresh()
        return changed

    def edit_names(self):
        def save(names):
            old = self._snapshot["textConversion"]
            reference = save_names(self.store.root, old, names)
            if reference != old:
                self.store.describe(textConversion=reference)
                self._snapshot["textConversion"] = reference
        dialog = NameEditor(self, self.names, save)
        if dialog.exec():
            self.names = dialog.names
            self.refresh()
            self.status_line.setText("命令の名前を保存しました")

    # --- 保存、再生、デプロイ ---

    def save(self):
        if self.locked or not self._loaded:
            return False
        if not self.dirty:
            return True
        try:
            result = self.store.save_editor(self.editor_id, self.revision, self.document.scripts, self.document.shared)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status_line.setText(f"保存できません: {error}")
            return False
        self.revision = result["revision"]
        self.document.mark_saved()
        self._drop_backup()
        self._show_state()
        self.status_line.setText("保存しました" + "".join("　警告: " + item["message"] for item in result["warnings"][:1])
                                 + (f"（ほか {len(result['warnings']) - 1} 件）" if len(result["warnings"]) > 1 else ""))
        return True

    def preview(self, *, start=False):
        if self.active_id is None:
            return
        self.stop_listening()
        self.player.halt()
        self._close_preview()
        snapshot = {**self._snapshot, "scripts": self.document.scripts, "shared": self.document.shared}
        self._preview = PreviewWindow(self.store, snapshot=snapshot, names=self.names, parent=self, zoom=self.preview_zoom)
        self._played = self._sent = self.document.scripts
        self._preview.scripts.setCurrentIndex(self._preview.scripts.findData(self.active_id))
        self._preview.failed.connect(self._preview_failed)
        self._preview.zoom_changed.connect(self._zoom_changed)
        self._preview.locate_requested.connect(self._show_running)
        # 印で止まったときは、プレビューを手前にしたまま、行だけを示す
        self._preview.broke.connect(lambda script_id, index: self._show_running(script_id, index, False))
        self._preview.pause_changed.connect(lambda on: on or self._clear_running())
        if self._preview_place is not None:
            # 前に閉じたときの位置と広さで開く
            self._preview.restoreGeometry(self._preview_place)
            self._preview.show()
        else:
            show_in_work_area(self._preview, anchor=self)
        if start:
            self._preview.play(self.active_id)

    def _close_preview(self):
        if self._preview is not None:
            self._preview_place = self._preview.saveGeometry()
            self._preview.close()
            # この画面に属しているため、参照をなくすだけでは残る
            self._preview.deleteLater()
            self._preview = None

    def _preview_failed(self, script_id, row):
        if self.document.entry(script_id) is not None and row < len(self.document.rows(script_id)):
            self.open_script(script_id, row)

    def _zoom_changed(self, zoom):
        self.preview_zoom = zoom
        self.keep_preview_zoom(zoom)

    def keep_preview_zoom(self, zoom):
        """次の起動でも同じ表示タイプにする。run_editor で差し替える。"""

    def _show_running(self, script_id, index, front=True):
        """プレビューで一時停止した行を開き、赤く示す。front なら、この画面を手前に出す。"""
        played = next(entry for entry in self._preview.playing if entry["scriptId"] == script_id)["script"]["rows"]
        self._running = script_id, index, played
        found = self._running_row(script_id)
        if found is None:
            self.status_line.setText(f"「{script_id}」の {index + 1} 行目は、再生を始めた後に変わったため、示せません")
            return
        self.open_script(script_id, found)
        if front:
            self.activateWindow()

    def _running_row(self, script_id=None):
        """赤く示す行の、編集中のスクリプトでの番号。行の追加や移動に合わせる。"""
        script_id = script_id or self.active_id
        if self._running is None or self._running[0] != script_id:
            return None
        _, index, before = self._running
        rows = self.document.rows(script_id)
        found = next((number for number, row in enumerate(rows) if row is before[index]), None)
        if found is None:
            # 値やブレークポイントだけを変えた
            found = next((number for number, place in matched_rows(rows, before).items()
                          if place == index and rows[number]["command"] == before[index]["command"]), None)
        self._running = None if found is None else (script_id, found, rows)
        return found

    def _clear_running(self):
        if self._running is not None:
            self._running = None
            QTimer.singleShot(0, self, lambda: self.refresh(form=False))

    def export(self):
        if self.locked:
            return
        folder = FileDialog.getExistingDirectory(self, "デプロイ先を選択")
        if not folder or not self.save():
            return
        try:
            result = deploy(self.store, Path(folder))
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status_line.setText("デプロイできません: " + str(error).splitlines()[0])
        else:
            self.status_line.setText(f"{len(result['scripts'])} 件をデプロイしました（警告 {len(result['warnings'])} 件）")

    def closeEvent(self, event):
        if self.locked and not self._unreadable:
            event.ignore()
            return
        # 覆う前に保存するかを尋ねているため、読み込めないときは、残っている内容を保存しない
        if self.dirty and not self.locked:
            decision = self._ask_close()
            if decision == "cancel" or decision == "save" and not self.save():
                event.ignore()
                return
            self._drop_backup()
        self.timer.stop()
        self.keeper.stop()
        self.stop_listening()
        self.player.halt()
        self._close_preview()
        self.store.close_editor(self.editor_id)
        super().closeEvent(event)


def _chosen_zoom(settings):
    """覚えているプレビューの表示タイプ。読めない値は「全体」になる。"""
    text = settings.value("previewZoom", "", str)
    return int(text) if text.isdecimal() else 0


def _new_project_resolution():
    dialog = QDialog()
    dialog.setWindowTitle("新規ゲームプロジェクト")
    form = QFormLayout(dialog)
    width, height = QSpinBox(), QSpinBox()
    for control, label, default in zip((width, height), ("幅", "高さ"), DEFAULT_RESOLUTION):
        control.setRange(1, MAX_RESOLUTION)
        control.setSuffix(" px")
        control.setValue(default)
        form.addRow(label, put(control, f"ゲームの画面の{label}"))
    conversion = put(QComboBox(), "画面に表示する命令の名前。後から変えられます")
    conversion.setObjectName("textConversion")
    for key, label in TEXT_CONVERSIONS.items():
        conversion.addItem(label, key)
    form.addRow("名称変換", conversion)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("作成")
    put(buttons.button(QDialogButtonBox.StandardButton.Ok), "この内容で、プロジェクトを作ります")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル")
    put(buttons.button(QDialogButtonBox.StandardButton.Cancel), "何も作らずに閉じます（Esc）")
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
    restore_theme(settings)
    restore_tips(settings)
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
        window.preview_zoom = _chosen_zoom(settings)
        window.keep_preview_zoom = lambda zoom: settings.setValue("previewZoom", zoom)
        window.keep_theme = lambda name: settings.setValue(THEME, name)
        window.keep_tips = lambda on: settings.setValue(SETTING, on)
        show_in_work_area(window)
        code = app.exec()
        root, given, notice = window.next_root, False, ""
        if not root:
            return code
        window.deleteLater()
