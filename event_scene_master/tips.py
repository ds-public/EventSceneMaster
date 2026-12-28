"""部品の説明（TIPS）を、マウスを重ねた瞬間に示す。

Qt 標準のツールチップは表示が遅れ、下の部品への操作も受け止める。そのため、マウスを妨げない専用の表示を使う。
仕組みは DungeonModelMaster と同じ。説明の文は、部品を作る場所で put に渡す。
"""

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox,
    QLabel, QLineEdit, QScrollBar, QSplitterHandle, QTabBar, QToolButton, QWidget,
)
from shiboken6 import isValid

SETTING = "tips"
SWITCH = "マウスを重ねた部品の説明を、表示するか切り替えます"
BORDER = "ドラッグで広さを変えます"
SHOW_TIME, GAP, WIDTH = 12000, 3, 480
CONTROLS = (QAbstractButton, QComboBox, QLineEdit, QAbstractSpinBox, QAbstractSlider)
# 部品の一部だけが説明の対象になるもの
PARTS = (QTabBar, QSplitterHandle)
HIDING = {QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel, QEvent.Type.KeyPress}
CHANGING = {QEvent.Type.ToolTipChange, QEvent.Type.EnabledChange}
MOVING = {QEvent.Type.Enter, QEvent.Type.HoverMove, QEvent.Type.MouseMove}


class Tips(QObject):
    """すべての画面で共通の説明表示。"""

    enabled = True
    _shared = None

    def __init__(self, parent):
        super().__init__(parent)
        self.target = self.label = self.part = None
        self.timer = QTimer(self, singleShot=True, interval=SHOW_TIME)
        self.timer.timeout.connect(self.hide)
        parent.applicationStateChanged.connect(self._state_changed)

    @classmethod
    def shared(cls):
        if cls._shared is None or not isValid(cls._shared):
            cls._shared = cls(QApplication.instance())
        return cls._shared

    @classmethod
    def set_enabled(cls, on):
        cls.enabled = on
        if not on:
            cls.shared().hide()

    def _state_changed(self, state):
        if state != Qt.ApplicationState.ApplicationActive:
            self.hide()

    def eventFilter(self, target, event):
        kind = event.type()
        inner = target.property("tipsInner")
        if kind == QEvent.Type.ToolTip:
            wide = target.parent() if inner else target
            # 一覧の中の一部分の説明を出している間は、そちらを残す
            if is_wide(wide) and self.target is not target:
                self.show(wide, item_message(wide, event.globalPos()), QRect(event.globalPos(), QSize(1, 16)))
            # 標準の表示は、どの部品でも使わない
            return True
        if isinstance(target, PARTS):
            if kind in MOVING:
                self._follow(target, event.position().toPoint())
            elif kind in HIDING and target is self.target:
                self.hide()
        elif kind == QEvent.Type.Enter:
            if not is_wide(target) and not inner:
                self.show(target, message(target))
        elif self.target is not None and (target is self.target or inner and target.parent() is self.target):
            if kind in HIDING or kind == QEvent.Type.HoverMove and is_wide(self.target):
                self.hide()
            elif kind in CHANGING and target is self.target:
                self.show(target, message(target))
        return False

    def _follow(self, target, pos):
        """部品の中の、マウスのある部分に合わせる。"""
        text, rect = part_of(target, pos)
        if not text:
            if target is self.target:
                self.hide()
        elif (target, text) != (self.target, self.part):
            self.show(target, text, QRect(target.mapToGlobal(rect.topLeft()), rect.size()))
            self.part = text if self.target is target else None

    def show(self, target, text, rect=None, side=False):
        """rect は、説明を添える画面上の四角。side なら右に、ほかは下に出す。"""
        self.hide()
        # ほかのアプリの使用中に出すと、Windows が主画面をダイアログの手前へ移してしまう
        if not Tips.enabled or not text or not active():
            return
        rect = rect or QRect(target.mapToGlobal(QPoint(0, 0)), target.size())
        label = label_of(target.window())
        # 前に決めた大きさが残っていると、測る大きさに影響する
        label.setMinimumSize(0, 0)
        label.setWordWrap(False)
        label.setText(text)
        size = label.sizeHint()
        if size.width() > WIDTH:
            label.setWordWrap(True)
            size = QSize(WIDTH, label.heightForWidth(WIDTH))
        label.setFixedSize(size)
        area = target.screen().availableGeometry()
        if side:
            x, y = rect.right() + GAP, rect.top()
            if x + size.width() > area.right():
                x = rect.left() - size.width() - GAP
        else:
            x, y = rect.left(), rect.bottom() + GAP
            if y + size.height() > area.bottom():
                y = rect.top() - size.height() - GAP
        label.move(max(area.left(), min(x, area.right() - size.width())),
                   max(area.top(), min(y, area.bottom() - size.height())))
        label.show()
        label.raise_()
        self.target, self.label = target, label
        self.timer.start()

    def hide(self):
        # ダイアログごと消えた場合は、表示も先に消えている
        if self.label is not None and isValid(self.label):
            self.label.hide()
        self.target = self.label = self.part = None
        self.timer.stop()

    def hover_menu(self, menu, action):
        """メニューの項目の説明を、メニューの横に出す。"""
        rect = menu.actionGeometry(action)
        self.show(menu, action_message(action),
                  QRect(menu.mapToGlobal(QPoint(0, rect.y())), QSize(menu.width(), rect.height())), True)

    def hover_bar(self, bar, action):
        """メニューを開いていない間だけ、メニューの名前の説明を出す。"""
        if not any(item.menu() and item.menu().isVisible() for item in bar.actions()):
            rect = bar.actionGeometry(action)
            self.show(bar, action_message(action), QRect(bar.mapToGlobal(rect.topLeft()), rect.size()))


def restore_tips(settings):
    """前に選んだ、表示するかどうかに合わせる。既定は表示する。"""
    Tips.set_enabled(settings.value(SETTING, True, bool))


def active():
    return QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive


def is_wide(widget):
    """一覧など、重ねてすぐに出すと操作の邪魔になる広い部品。マウスが止まったときに出す。"""
    return isinstance(widget, QAbstractScrollArea)


def label_of(window):
    """画面ごとの表示。画面と一緒に消えるよう、画面の子にする。"""
    label = window.findChild(QLabel, "tips", Qt.FindChildOption.FindDirectChildrenOnly)
    if label is None:
        kind = Qt.WindowType
        label = QLabel(window, kind.ToolTip | kind.WindowTransparentForInput | kind.WindowDoesNotAcceptFocus)
        label.setObjectName("tips")
        label.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setStyleSheet("background: #34373C; color: #F0F0F0; border: 1px solid #FFB000; padding: 5px 8px;"
                            " font-size: 12px; font-weight: normal;")
    return label


def part_of(widget, pos):
    """(説明, 部品の中の四角)。"""
    if isinstance(widget, QTabBar):
        index = widget.tabAt(pos)
        return (widget.tabToolTip(index), widget.tabRect(index)) if index >= 0 else ("", QRect())
    # 境目は長いため、マウスの近くに出す
    return widget.toolTip(), QRect(pos + QPoint(10, 0), QSize(1, 12))


def message(widget):
    """説明に、入力できる範囲と、使えない理由を、当てはまる場合だけ添える。"""
    lines = [widget.toolTip()]
    if not lines[0]:
        return ""
    if isinstance(widget, QAbstractSpinBox):
        lines.append(f"入力できる範囲: {widget.minimum():.10g}～{widget.maximum():.10g}")
    if not widget.isEnabled() and widget.property("tipsReason"):
        lines.append(f"今は使えません: {widget.property('tipsReason')}")
    return "\n".join(lines)


def item_message(widget, pos):
    """一覧では、マウスのある項目そのものの説明を優先する。"""
    if isinstance(widget, QAbstractItemView):
        text = widget.indexAt(widget.viewport().mapFromGlobal(pos)).data(Qt.ItemDataRole.ToolTipRole)
        if text:
            return text
    return message(widget)


def action_message(action):
    """メニューの項目の説明。付けていない項目は空とする。"""
    text = action.toolTip()
    # Qt は、説明がなければ項目名を返す
    return "" if text == action.text().replace("&", "").removesuffix("…") else text


def put(widget, text, reason=""):
    """部品に説明を付けて返す。reason は、使えないときに添える理由。"""
    widget.setToolTip(text)
    widget.setProperty("tipsReason", reason)
    watch(widget)
    if isinstance(widget, QLineEdit):
        for button in widget.findChildren(QToolButton):
            put(button, "入力した文字を消します")
    return widget


def put_choice(box, text):
    """選択欄の説明。選んでいる項目に説明があれば、それを示す。一覧の項目の説明も、重ねるとすぐに示す。"""
    tips, view = Tips.shared(), box.view()

    def follow(*_):
        box.setToolTip(box.currentData(Qt.ItemDataRole.ToolTipRole) or text)

    def enter(index):
        rect = view.visualRect(index)
        tips.show(view.viewport(), index.data(Qt.ItemDataRole.ToolTipRole),
                  QRect(view.viewport().mapToGlobal(rect.topLeft()), rect.size()), True)

    put(box, text)
    follow()
    box.currentIndexChanged.connect(follow)
    view.setMouseTracking(True)
    view.entered.connect(enter)
    watch(view.viewport())


def put_seconds(box, text):
    """フレーム数の欄の説明。今の値の秒数を添える。"""
    def follow(frames):
        box.setToolTip(f"{text}\n今の値: {abs(frames) / 60:.2f} 秒")

    put(box, text)
    follow(box.value())
    box.valueChanged.connect(follow)


def put_inside(box, text, reason=""):
    """複数の部品をまとめた入力欄で、説明のない部品に付ける。"""
    for widget in (box, *box.findChildren(QWidget)):
        if needs(widget):
            put(widget, text, reason)


def needs(widget):
    """説明が要るのに、まだない部品か。ほかの部品の内側にあるものは除く。"""
    return (isinstance(widget, CONTROLS) and not isinstance(widget, QScrollBar) and not widget.toolTip()
            and not widget.objectName().startswith("qt_") and not isinstance(widget.parent(), (*CONTROLS, *PARTS, QAbstractItemView)))


def watch(widget):
    tips = Tips.shared()
    if isinstance(widget, PARTS):
        widget.setAttribute(Qt.WidgetAttribute.WA_Hover)
    widget.installEventFilter(tips)
    if is_wide(widget):
        # 一覧の中身へのマウスの操作でも、消せるようにする
        inner = widget.viewport()
        inner.setProperty("tipsInner", True)
        inner.setAttribute(Qt.WidgetAttribute.WA_Hover)
        inner.installEventFilter(tips)


def put_tabs(bar, texts):
    for index, text in enumerate(texts):
        bar.setTabToolTip(index, text)
    watch(bar)


def put_borders(split):
    for index in range(1, split.count()):
        put(split.handle(index), BORDER)


def put_menu(menu, table):
    """項目に説明を付け、マウスを重ねた瞬間に示す。"""
    for action in menu.actions():
        if action.text() in table:
            action.setToolTip(table[action.text()])
        if action.menu():
            put_menu(action.menu(), table)
    tips = Tips.shared()
    menu.installEventFilter(tips)
    menu.hovered.connect(lambda action: tips.hover_menu(menu, action))
    menu.aboutToHide.connect(tips.hide)


def put_menu_bar(bar, table):
    for action in bar.actions():
        action.setToolTip(table[action.text()])
        put_menu(action.menu(), table)
    bar.hovered.connect(lambda action: Tips.shared().hover_bar(bar, action))
    watch(bar)
