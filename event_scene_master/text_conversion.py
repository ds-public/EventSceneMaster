"""GUI の命令名と引数名を変換する。"""

import json
from pathlib import Path


TEXT_CONVERSIONS = {"none": "無し", "ja": "日本語"}


def load_text_conversion(selection):
    """共通 ID をキーとする表示名の組を読み込む。"""
    if selection == "none":
        return {}, {}
    if selection not in TEXT_CONVERSIONS:
        raise ValueError("未対応の名称変換です。")
    path = Path(__file__).resolve().parent.parent / "TextConversion" / f"{selection}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} に名称変換のオブジェクトが必要です。")
    commands, arguments = data.get("commands"), data.get("arguments")
    for names in (commands, arguments):
        if not isinstance(names, dict) or any(not isinstance(label, str) or not label.strip()
                                              for label in names.values()):
            raise ValueError(f"{path.name} の命令名と引数名は空でない文字列で指定してください。")
    return commands, arguments
