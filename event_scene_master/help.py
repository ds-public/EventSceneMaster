"""ヘルプ。ソフトウェアの情報とライセンスを示し、付属のページを既定のブラウザで開く。"""

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QTabWidget, QVBoxLayout,
)

from .theme import ICON
from .tips import put, put_tabs

ICON_SIZE = 96


def open_page(path):
    """HTML を、OS の既定のブラウザで開く。開けたかどうかを返す。"""
    return path.is_file() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class AboutDialog(QDialog):
    """名称、版、制作者、ライセンスを示す。"""

    def __init__(self, parent, software):
        super().__init__(parent)
        self.setWindowTitle("このソフトウェアについて")
        icon, ratio = QLabel(), self.devicePixelRatioF()
        picture = QPixmap(str(ICON)).scaled(round(ICON_SIZE * ratio), round(ICON_SIZE * ratio), mode=Qt.TransformationMode.SmoothTransformation)
        picture.setDevicePixelRatio(ratio)
        icon.setPixmap(picture)
        information = QVBoxLayout(spacing=4)
        for text, style in ((software.name, "font-size: 26px; font-weight: bold;"), (f"Version {software.version}", "font-size: 14px;")):
            label = self._label(text)
            label.setStyleSheet(style)
            information.addWidget(label)
        information.addSpacing(10)
        information.addWidget(QFrame(frameShape=QFrame.Shape.HLine, frameShadow=QFrame.Shadow.Sunken))
        information.addSpacing(10)
        table = QGridLayout(horizontalSpacing=24, verticalSpacing=8)
        table.setColumnStretch(1, 1)
        for row, (title, text) in enumerate((("制作", software.author), ("ライセンス", software.license))):
            table.addWidget(self._label(title), row, 0)
            table.addWidget(self._label(text), row, 1)
        information.addLayout(table)
        information.addSpacing(14)
        rights = self._label(software.copyright)
        rights.setEnabled(False)
        information.addWidget(rights)
        information.addStretch()
        whole = QHBoxLayout(spacing=28)
        whole.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        whole.addLayout(information, 1)
        buttons = QDialogButtonBox()
        put(buttons.addButton("閉じる", QDialogButtonBox.ButtonRole.AcceptRole), "この画面を閉じます（Esc）").setDefault(True)
        self.license_button = put(buttons.addButton("ライセンス全文", QDialogButtonBox.ButtonRole.ActionRole), "日本語の参考訳と、英語の原文を示します")
        self.license_button.setAutoDefault(False)
        self.license_button.clicked.connect(lambda: LicenseDialog(self, software).exec())
        buttons.accepted.connect(self.accept)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 20)
        layout.setSpacing(24)
        layout.addLayout(whole)
        layout.addWidget(buttons)
        # 大きさを変えても表示する内容は増えないため、固定する
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

    @staticmethod
    def _label(text):
        # 情報のファイルの文字列を、書式として解釈させない
        return QLabel(text, textFormat=Qt.TextFormat.PlainText)


class LicenseDialog(QDialog):
    """ライセンス文を、言語ごとのタブで示す。"""

    def __init__(self, parent, software):
        super().__init__(parent)
        self.setWindowTitle(f"{software.license} ライセンス")
        self.resize(680, 520)
        self.tabs = QTabWidget()
        for label, path in software.license_files:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = f"ライセンス文を読み込めません。\n{path}"
            self.tabs.addTab(put(QPlainTextEdit(text, readOnly=True), "ライセンス文。効力を持つのは、英語の原文です"), label)
        put_tabs(self.tabs.tabBar(), [f"{label}のライセンス文" for label, _ in software.license_files])
        buttons = QDialogButtonBox()
        put(buttons.addButton("閉じる", QDialogButtonBox.ButtonRole.RejectRole), "この画面を閉じます（Esc）")
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)
