"""画面だけを起動する入口。esm-gui.bat から、コンソールのない pythonw で呼び出す。"""

from pathlib import Path
import sqlite3
import sys

from PySide6.QtWidgets import QMessageBox

from .editor import run_editor
from .project_file import project_root
from .storage import ProjectStore
from .theme import application


def main(arguments) -> int:
    """フォルダか管理ファイルを渡すと、選択画面を出さずに開く。"""
    # エラーの表示にも使うため、画面を開く前に用意する。
    app = application()
    try:
        if not arguments:
            return run_editor()
        given = Path(arguments[0])
        root = project_root(given)
        # 管理ファイルを選んだときは既存のプロジェクトなので、初期化しない。
        return run_editor(ProjectStore(root), initialize=root == given)
    except (OSError, ValueError, sqlite3.Error) as error:
        # コンソールがないため、画面で知らせる。
        QMessageBox.critical(None, "EventSceneMaster", f"プロジェクトを開けませんでした\n{error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
