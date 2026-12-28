"""AI の作業中に、編集画面を覆う暗い幕。見た目と確認の流れは SpriteMaster に揃える。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .tips import put

WORKING, UNREADABLE = "AI が作業中です", "AI の作業は終わりましたが、内容を読み込めません"
CONFIRM = "解除すると、AI の確定していない編集は失われ、AI は作業を始め直すまで変更できません。\n解除しますか？"
WARNING, QUIET = "#FFB454", "#CCCCCC"


class Curtain(QWidget):
    """強制解除だけを受け付ける。release は「解除する」を押したときに呼ぶ。"""

    def __init__(self, window, release):
        super().__init__(window)
        self.elapsed, self.reason, self.problem, self.confirming = 0, "", "", False
        self.setObjectName("curtain")
        # 画面全体のスタイルで塗られる背景を消し、下の画面を透かす
        self.setStyleSheet("QLabel { background: transparent; }")
        layout = QVBoxLayout(self)
        layout.addStretch()
        self.title, self.detail = QLabel(), QLabel()
        for label in (self.title, self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addSpacing(24)
        row = QHBoxLayout()
        layout.addLayout(row)
        layout.addStretch()
        row.addStretch()
        self.ask, self.accept, self.cancel = (QPushButton(text) for text in ("強制解除", "解除する", "やめる"))
        for button in (self.ask, self.accept, self.cancel):
            button.setMinimumSize(120, 34)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            row.addWidget(button)
        row.addStretch()
        put(self.ask, "AI の作業を待たずに、画面の操作を取り戻します。押すと確認します")
        put(self.accept, "AI の作業を終わらせ、最後に確定した内容から操作できるようにします")
        put(self.cancel, "解除せずに、AI の作業が終わるのを待ちます")
        self.ask.clicked.connect(lambda: self.confirm(True))
        self.accept.clicked.connect(release)
        self.cancel.clicked.connect(lambda: self.confirm(False))
        self.hide()

    def cover(self, elapsed=0, reason=""):
        """画面を覆う。reason は、作業の後に内容を読み込めない理由。"""
        self.elapsed, self.reason = elapsed, reason
        self._display()
        if not self.isVisible():
            self.show()
            self.raise_()

    def uncover(self):
        self.confirming, self.problem = False, ""
        self.hide()

    def confirm(self, on):
        self.confirming, self.problem = on, ""
        self._display()

    def fail(self, problem):
        """解除できなかった理由を示す。"""
        self.confirming, self.problem = False, problem
        self._display()

    def _display(self):
        if self.reason:
            detail = f"{self.reason}\n\nこの画面を閉じて、開き直してください"
        elif self.confirming:
            detail = CONFIRM
        else:
            detail = self.problem or f"経過 {int(self.elapsed) // 60} 分 {int(self.elapsed) % 60:02d} 秒"
        self.title.setText(UNREADABLE if self.reason else WORKING)
        self.title.setStyleSheet(f"font-size: {24 if self.reason else 38}px; font-weight: bold; color: white;")
        self.detail.setText(detail)
        color = WARNING if self.reason or self.confirming or self.problem else QUIET
        self.detail.setStyleSheet(f"font-size: 14px; color: {color};")
        self.ask.setVisible(not self.reason and not self.confirming)
        for button in (self.accept, self.cancel):
            button.setVisible(not self.reason and self.confirming)

    def paintEvent(self, event):
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, 185))
