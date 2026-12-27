"""GUI の命令名と引数名を変換する。

変換表は制作プロジェクトごとに TextConversion フォルダへ置き、管理ファイルの textConversion から参照する。
ツールが持つ既定の表は、プロジェクトを作るときのコピー元としてだけ使う。
"""

import json
from pathlib import Path

from .assets import local_file

TEXT_CONVERSIONS = {"none": "無し", "ja": "日本語"}
FOLDER = "TextConversion"


def _default(selection) -> Path:
    return Path(__file__).resolve().parent / "default_text_conversion" / f"{selection}.json"


def create_text_conversion(root: Path, selection: str) -> str:
    """既定の表をプロジェクトにコピーし、管理ファイルに書く参照を返す。既にある表は変えない。"""
    if selection == "none":
        return ""
    data = _default(selection).read_bytes()
    path = root / FOLDER / f"{selection}.json"
    path.parent.mkdir(exist_ok=True)
    try:
        with path.open("xb") as file:
            file.write(data)
    except FileExistsError:
        pass
    return f"{FOLDER}/{path.name}"


def load_text_conversion(root: Path, reference: str):
    """共通 ID をキーとする表示名の組を読み込む。reference はプロジェクトフォルダからの相対パス。"""
    if reference == "none":
        return {}, {}
    # 以前の版で作り、まだ保存し直していないプロジェクトには、表がない。
    path = _default(reference) if reference in TEXT_CONVERSIONS else local_file(root, reference)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} に名称変換のオブジェクトが必要です。")
    commands, arguments = data.get("commands"), data.get("arguments")
    for names in (commands, arguments):
        if not isinstance(names, dict) or any(not isinstance(label, str) or not label.strip()
                                              for label in names.values()):
            raise ValueError(f"{path.name} の命令名と引数名は空でない文字列で指定してください。")
    return commands, arguments
