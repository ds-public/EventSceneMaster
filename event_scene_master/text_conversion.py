"""命令、入力パラメータ、選択肢の、制作プロジェクトごとの名前。

表は制作プロジェクトの TextConversion フォルダに置き、管理ファイルの textConversion から参照する。
ツールが持つ既定の表は、コピー元としてだけ使う。
"""

from collections import Counter
from pathlib import Path

from .commands import COMMANDS
from .script import read_json, write_json

TEXT_CONVERSIONS = {"none": "無し", "ja": "日本語"}
FOLDER = "TextConversion"
VERSION = 2
SECTIONS = ("commands", "parameters", "options")


class Names:
    """個別名の表。名前がなければ、共通名を返す。"""

    def __init__(self, data=None):
        self.data = {section: dict((data or {}).get(section, {})) for section in SECTIONS}

    def command(self, name):
        return self.data["commands"].get(name, name)

    def parameter(self, name):
        return self.data["parameters"].get(name, name)

    def option(self, parameter, value):
        return self.data["options"].get(f"{parameter}.{value}", value)


def common_names():
    """名前を付けられるもの。{区分: 共通名の一覧}"""
    parameters, options = {}, {}
    for command in COMMANDS.values():
        for parameter in command.parameters:
            parameters[parameter.name] = None
            for option in parameter.options:
                options[f"{parameter.name}.{option}"] = None
    return {"commands": list(COMMANDS), "parameters": list(parameters), "options": list(options)}


def check_names(data):
    """表の内容を確かめて返す。知らない共通名は、後の版のものとして残す。"""
    if not isinstance(data, dict) or data.get("formatVersion") != VERSION:
        raise ValueError(f"名称変換の表は、形式版 {VERSION} が必要です。")
    for section in SECTIONS:
        names = data.get(section, {})
        if not isinstance(names, dict) or any(not isinstance(item, str) or not item.strip() for item in names.values()):
            raise ValueError("個別名は、空でない文字列で指定してください。")
    same = [name for name, count in Counter(data.get("commands", {}).values()).items() if count > 1]
    if same:
        raise ValueError("命令の個別名が重複しています: " + "、".join(same))
    return data


def default_names(selection):
    path = Path(__file__).resolve().parent / "default_text_conversion" / f"{selection}.json"
    return check_names(read_json(path.read_bytes()))


def _path(root, reference):
    path = (root / reference).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("名称変換の表は、プロジェクトフォルダの中に置いてください。")
    return path


def create_text_conversion(root, selection):
    """既定の表をプロジェクトにコピーし、管理ファイルに書く参照を返す。既にある表は変えない。"""
    if selection == "none":
        return ""
    reference = f"{FOLDER}/{selection}.json"
    if not (root / reference).exists():
        save_names(root, reference, Names(default_names(selection)))
    return reference


def load_names(root, reference):
    if not reference:
        return Names()
    return Names(check_names(read_json(_path(root, reference).read_bytes())))


def save_names(root, reference, names):
    """表を書く。reference が空なら ja.json とし、使った参照を返す。"""
    data = check_names({"formatVersion": VERSION, **names.data})
    reference = reference or f"{FOLDER}/ja.json"
    path = _path(root, reference)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(write_json(data).encode("utf-8"))
    temporary.replace(path)
    return reference
