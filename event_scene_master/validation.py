"""文書の形式版ごとに構造と参照を検証する。"""

from dataclasses import dataclass
from decimal import Decimal, DecimalException
from enum import StrEnum
import json
import math
import re
from pathlib import PureWindowsPath

from .commands import COMMANDS, LEGACY_COMMANDS, POSE, SCENE_VERSION, Field


class DocumentKind(StrEnum):
    SETTINGS = "settings"
    ASSETS = "assets"
    TRANSLATOR = "translator"
    SCENE = "scene"
    ORIGINAL = "original"


@dataclass(frozen=True)
class Diagnostic:
    """path は RFC 6901 の JSON Pointer。空文字はルートを表す。"""

    code: str
    path: str
    message: str


class ContractError(ValueError):
    """読み書き前の検証で見つかった診断を保持する。"""

    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = tuple(diagnostics)
        super().__init__("\n".join(
            f"{item.code} {item.path or '/'}: {item.message}" for item in diagnostics
        ))


class _Pairs(list):
    """通常の配列と区別し、重複を失う前のキーを保持する。"""


def _path(parent: str, key: str | int) -> str:
    return f"{parent}/{str(key).replace('~', '~0').replace('/', '~1')}"


def _int(value: object) -> bool:
    return type(value) is int and -(2**31) <= value < 2**31


def _number(value: object) -> bool:
    if type(value) is int:
        return abs(value) <= 1.7976931348623157e308
    return type(value) is float and math.isfinite(value)


def _priority(value: int | float | Decimal) -> bool:
    return -10000 <= value <= 10000 and value == round(value, 1)


def _type(value: object) -> str | None:
    if type(value) is bool:
        return "bool"
    if _int(value):
        return "int"
    if type(value) is float and _number(value):
        return "float"
    if type(value) is str:
        return "string"
    return None


def _typed(value: object, name: str) -> bool:
    # JSON 自体は整数と実数の型を宣言しないため、宣言が float の値は数値として読む。
    return _number(value) if name == "float" else _type(value) == name


def _coordinate(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if value.endswith("px"):
        return re.fullmatch(r"[+-]?[0-9]{1,10}px", value) is not None and _int(int(value[:-2]))
    return re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value) is not None and math.isfinite(float(value))


def _relative_path(value: object) -> bool:
    if not isinstance(value, str) or not value.strip() or any(ord(ch) < 32 for ch in value):
        return False
    path = PureWindowsPath(value)
    return not path.anchor and not any(ch in value for ch in ':*?"<>|') and bool(path.name)


_TYPES = {"bool", "int", "float", "string"}
_DECLARATIONS = (
    "sceneVariables", "localVariables", "parameters", "returns", "gameInputs", "gameOutputs",
)
_ROOTS = {
    DocumentKind.SETTINGS: (
        Field("viewportPivot", "pivot"), Field("executionLimits", "limits", False),
    ),
    DocumentKind.ASSETS: (Field("assets", "assets"),),
    DocumentKind.TRANSLATOR: (Field("commands", "translations"),),
    DocumentKind.SCENE: (
        Field("scriptId", "id"), Field("commands", "commands"), Field("viewportPivot", "pivot", False),
        *(Field(name, name, False) for name in _DECLARATIONS),
    ),
}
_ROOTS[DocumentKind.ORIGINAL] = _ROOTS[DocumentKind.SCENE]


class _Validator:
    def __init__(self, kind: DocumentKind, document: dict):
        self.kind = kind
        self.document = document
        self.commands = LEGACY_COMMANDS if document.get("formatVersion") == 1 else COMMANDS
        self.diagnostics: list[Diagnostic] = []

    def error(self, code: str, path: str, message: str) -> None:
        self.diagnostics.append(Diagnostic(code, path, message))

    def fields(self, value: object, path: str, fields: tuple[Field, ...]) -> None:
        if not isinstance(value, dict):
            self.error("invalid_type", path, "オブジェクトを指定してください。")
            return
        rules = {field.name: field for field in fields}
        for field in fields:
            if field.required and field.name not in value:
                self.error("required", _path(path, field.name), "必須項目です。")
        for key, item in value.items():
            item_path = _path(path, key)
            if key in rules:
                self.check(rules[key].rule, item, item_path)
            else:
                self.error("unknown_field", item_path, "定義されていない項目です。")

    def array(self, value: object, path: str, rule: str) -> None:
        if not isinstance(value, list):
            self.error("invalid_type", path, "配列を指定してください。")
            return
        for index, item in enumerate(value):
            self.check(rule, item, _path(path, index))

    def mapping(self, value: object, path: str, rule: str) -> None:
        if not isinstance(value, dict):
            self.error("invalid_type", path, "名前付きオブジェクトを指定してください。")
            return
        for key, item in value.items():
            item_path = _path(path, key)
            if not key.strip():
                self.error("invalid_value", item_path, "名前を空にできません。")
            self.check(rule, item, item_path)

    def check(self, rule: str, value: object, path: str) -> None:
        if rule == "condition" and isinstance(value, dict) and "instanceExists" in value:
            self.fields(value, path, (Field("instanceExists", "value"),))
            self.match_type(value.get("instanceExists"), "string", _path(path, "instanceExists"))
        elif rule in _SCALARS:
            if not _SCALARS[rule](value):
                self.error("invalid_type", path, f"値が {rule} の規則に適合しません。")
        elif "|" in rule:
            if not isinstance(value, str) or value not in rule.split("|"):
                self.error("invalid_value", path, f"{rule} のいずれかを指定してください。")
        elif rule in _OBJECTS:
            self.fields(value, path, _OBJECTS[rule])
            if rule == "pose" and isinstance(value, dict):
                self.position(value, path)
                if not value:
                    self.error("invalid_value", path, "Tween のプロパティを指定してください。")
        elif rule in _ARRAYS:
            self.array(value, path, _ARRAYS[rule])
            if rule in {"cases", "choices"} and isinstance(value, list):
                self.unique(value, path, "match" if rule == "cases" else "id")
        elif rule in _MAPS:
            self.mapping(value, path, _MAPS[rule])
        elif rule in _DECLARATIONS:
            self.declarations(rule, value, path)
        elif rule == "translations":
            self.translations(value, path)
        elif rule == "command":
            self.command(value, path)
        elif rule == "value":
            self.expression(value, path)
        elif rule == "target":
            self.fields(value, path, _TARGET)
            if isinstance(value, dict):
                self.reference_type(value, path)
        else:
            raise AssertionError(f"未登録の検証規則: {rule}")

    def declarations(self, rule: str, value: object, path: str) -> None:
        if not isinstance(value, dict):
            self.error("invalid_type", path, "名前付き宣言を指定してください。")
            return
        variables = rule in {"sceneVariables", "localVariables"}
        inputs = rule in {"parameters", "gameInputs"}
        fields = (Field("type", "bool|int|float|string"),)
        if variables or inputs:
            key = "initialValue" if variables else "defaultValue"
            fields += (Field(key, "scalar", variables),)
        for name, declaration in value.items():
            location = _path(path, name)
            if not name.strip():
                self.error("invalid_value", location, "宣言名を空にできません。")
            self.fields(declaration, location, fields)
            if not isinstance(declaration, dict) or not (variables or inputs):
                continue
            type_name = declaration.get("type")
            if isinstance(type_name, str) and type_name in _TYPES and key in declaration:
                if not _typed(declaration[key], type_name):
                    self.error("type_mismatch", _path(location, key), f"{type_name} の値が必要です。")

    def translations(self, value: object, path: str) -> None:
        self.mapping(value, path, "id")
        if not isinstance(value, dict):
            return
        seen = set()
        for command, label in value.items():
            location = _path(path, command)
            if command not in COMMANDS and command not in LEGACY_COMMANDS:
                self.error("unknown_command", location, "未知の共通命令 ID です。")
            if isinstance(label, str):
                if label in seen:
                    self.error("duplicate_value", location, "表示名が重複しています。")
                seen.add(label)

    def unique(self, value: list, path: str, field: str) -> None:
        seen = set()
        for index, item in enumerate(value):
            if not isinstance(item, dict) or field not in item:
                continue
            key = item[field]
            kind = _type(key)
            if kind is not None:
                token = (kind, key)
                if token in seen:
                    self.error("duplicate_value", _path(_path(path, index), field), "値が重複しています。")
                seen.add(token)

    def reference_type(self, value: dict, path: str) -> str | None:
        scope, name = value.get("scope"), value.get("name")
        if scope not in ("scene", "local") or not isinstance(name, str):
            return None
        sections = ("sceneVariables",) if scope == "scene" else ("localVariables", "parameters")
        for section in sections:
            group = self.document.get(section)
            declaration = group.get(name) if isinstance(group, dict) else None
            if isinstance(declaration, dict) and isinstance(declaration.get("type"), str):
                return declaration["type"]
        # 共有変数は別スクリプトで宣言されている可能性があるため、単一文書では保留する。
        if scope == "local":
            self.error("unknown_variable", _path(path, "name"), "未宣言のローカル変数です。")
        return None

    def expression(self, value: object, path: str) -> None:
        if isinstance(value, dict) and value.get("kind") == "variable":
            self.fields(value, path, (Field("kind", "id"), *_TARGET))
            self.reference_type(value, path)
        else:
            self.fields(value, path, (Field("kind", "id"), Field("value", "scalar")))
            if isinstance(value, dict) and "kind" in value and value["kind"] != "literal":
                self.error("invalid_value", _path(path, "kind"), "literal または variable が必要です。")

    def match_type(self, value: object, expected: str, path: str) -> None:
        if not isinstance(value, dict):
            return
        if value.get("kind") == "literal" and "value" in value:
            if not _typed(value["value"], expected):
                self.error("type_mismatch", _path(path, "value"), f"{expected} の値が必要です。")
        if value.get("kind") == "variable":
            actual = self.reference_type(value, path)
            if actual is not None and actual != expected:
                self.error("type_mismatch", path, f"{expected} の変数が必要です。")

    def expression_type(self, value: object, path: str) -> str | None:
        if not isinstance(value, dict):
            return None
        if value.get("kind") == "variable":
            return self.reference_type(value, path)
        return _type(value.get("value"))

    def position(self, value: dict, path: str) -> None:
        for axis in ("x", "y"):
            if f"position_{axis}" in value and f"relative_position_{axis}" in value:
                self.error("conflict", _path(path, f"relative_position_{axis}"), "同じ軸に絶対位置と相対位置は指定できません。")

    def command(self, value: object, path: str) -> None:
        if not isinstance(value, dict):
            self.error("invalid_type", path, "命令オブジェクトを指定してください。")
            return
        command = value.get("command")
        if not isinstance(command, str) or command not in self.commands:
            code = "required" if "command" not in value else "unknown_command"
            self.error(code, _path(path, "command"), "登録済みの共通命令 ID が必要です。")
            return
        fields = (Field("command", "id"), *self.commands[command].fields)
        if self.kind is DocumentKind.ORIGINAL:
            fields += (Field("label", "string", False),)
        self.fields(value, path, fields)
        if command in {"AddSprite", "ShowSprite"}:
            self.position(value, path)
        elif command == "Tween":
            start, end = value.get("from"), value.get("to")
            if isinstance(start, dict) and isinstance(end, dict) and start.keys() != end.keys():
                self.error("conflict", _path(path, "to"), "開始値と終了値には同じプロパティを指定してください。")
        elif command in {"SetVariable", "ShowChoices"}:
            target = value.get("target")
            if isinstance(target, dict):
                expected = self.reference_type(target, _path(path, "target"))
                if command == "SetVariable" and expected in _TYPES:
                    self.match_type(value.get("value"), expected, _path(path, "value"))
                if command == "ShowChoices" and expected not in (None, "string"):
                    self.error("type_mismatch", _path(path, "target"), "選択 ID の格納先は文字列です。")
        elif command in {"If", "While"} and isinstance(value.get("condition"), dict):
            condition = value["condition"]
            location = _path(path, "condition")
            left = self.expression_type(condition.get("left"), _path(location, "left"))
            if left in _TYPES:
                self.match_type(condition.get("right"), left, _path(location, "right"))
                if left == "bool" and condition.get("operator") in ("<", "<=", ">", ">="):
                    self.error("invalid_value", _path(location, "operator"), "真偽値は等値比較だけが可能です。")
        elif command == "Switch" and isinstance(value.get("cases"), list):
            expected = self.expression_type(value.get("value"), _path(path, "value"))
            if expected in _TYPES:
                for index, case in enumerate(value["cases"]):
                    if isinstance(case, dict) and "match" in case and not _typed(case["match"], expected):
                        location = _path(_path(_path(path, "cases"), index), "match")
                        self.error("type_mismatch", location, f"{expected} のケース値が必要です。")
        elif command == "For":
            counter = value.get("counter")
            if isinstance(counter, dict):
                expected = self.reference_type(counter, _path(path, "counter"))
                if counter.get("scope") != "local" or expected not in (None, "int"):
                    self.error("type_mismatch", _path(path, "counter"), "整数のローカル変数を指定してください。")
            for name in ("start", "endExclusive", "step"):
                self.match_type(value.get(name), "int", _path(path, name))
            step = value.get("step")
            if isinstance(step, dict) and step.get("kind") == "literal":
                if _int(step.get("value")) and step["value"] <= 0:
                    self.error("invalid_value", _path(path, "step") + "/value", "増分は正の整数です。")
        elif command == "Call" and isinstance(value.get("results"), dict):
            seen = set()
            for name, target in value["results"].items():
                if isinstance(target, dict) and isinstance(target.get("name"), str) and isinstance(target.get("scope"), str):
                    token = (target["scope"], target["name"])
                    if token in seen:
                        self.error("conflict", _path(_path(path, "results"), name), "同じ変数に複数の戻り値を格納できません。")
                    seen.add(token)
        elif command in {"SetOutput", "SetGameOutput", "Return"}:
            section = "gameOutputs" if command == "SetGameOutput" else "returns"
            declared = self.document.get(section)
            declared = declared if isinstance(declared, dict) else {}
            if command == "Return":
                outputs = value.get("outputs")
                outputs = outputs if isinstance(outputs, dict) else {}
            else:
                name = value.get("name")
                outputs = {name: value.get("value")} if isinstance(name, str) else {}
            for name, expression in outputs.items():
                declaration = declared.get(name)
                location = _path(_path(path, "outputs"), name) if command == "Return" else _path(path, "value")
                if not isinstance(declaration, dict):
                    self.error("unknown_output", location, "宣言済みの出力名を指定してください。")
                elif isinstance(declaration.get("type"), str) and declaration["type"] in _TYPES:
                    self.match_type(expression, declaration["type"], location)


_TARGET = (Field("scope", "scene|local"), Field("name", "id"))
_OBJECTS = {
    "pivot": (Field("x", "unit"), Field("y", "unit")),
    "limits": tuple(Field(name, "positiveInt", False) for name in (
        "maxCommandsPerFrame", "maxCommandsWithoutWait", "maxCallDepth",
    )),
    "asset": (Field("kind", "sprite|audio"), Field("path", "path"),
              Field("dependencies", "paths", False)),
    "condition": (Field("left", "value"), Field("operator", "operator"), Field("right", "value")),
    "case": (Field("match", "scalar"), Field("commands", "commands")),
    "choice": (Field("id", "id"), Field("text", "string"), Field("commands", "commands", False)),
    "pose": POSE,
}
_SCALARS = {
    "id": lambda value: isinstance(value, str) and bool(value.strip()),
    "string": lambda value: isinstance(value, str),
    "scalar": lambda value: _type(value) is not None or _number(value),
    "bool": lambda value: type(value) is bool,
    "number": _number,
    "priority": lambda value: _number(value) and _priority(value),
    "unit": lambda value: _number(value) and 0 <= value <= 1,
    "pan": lambda value: _number(value) and -1 <= value <= 1,
    "duration": lambda value: _number(value) and value >= 0,
    "positive": lambda value: _number(value) and value > 0,
    "positiveInt": lambda value: _int(value) and value > 0,
    "operator": lambda value: value in ("==", "!=", "<", "<=", ">", ">="),
    "coordinate": _coordinate,
    "path": _relative_path,
    "color": lambda value: isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", value) is not None,
}
_ARRAYS = {"commands": "command", "paths": "path", "cases": "case", "choices": "choice"}
_MAPS = {"assets": "asset", "valueMap": "value", "targetMap": "target"}


def validate_document(document: object, kind: DocumentKind) -> list[Diagnostic]:
    """版と文書構造を検証し、位置付き診断を返す。"""
    if not isinstance(document, dict):
        return [Diagnostic("invalid_type", "", "ルートはオブジェクトでなければなりません。")]
    if "formatVersion" not in document:
        return [Diagnostic("required", "/formatVersion", "形式版を指定してください。")]
    versions = (1, SCENE_VERSION) if kind in (DocumentKind.ORIGINAL, DocumentKind.SCENE) else (1,)
    if type(document["formatVersion"]) is not int or document["formatVersion"] not in versions:
        supported = "、".join(str(version) for version in versions)
        return [Diagnostic("unsupported_version", "/formatVersion", f"対応する形式版は {supported} です。")]
    validator = _Validator(kind, document)
    validator.fields(document, "", (Field("formatVersion", "positiveInt"), *_ROOTS[kind]))
    return list(dict.fromkeys(validator.diagnostics))


def _materialize(node: object, path: str, diagnostics: list[Diagnostic]) -> object:
    if isinstance(node, _Pairs):
        result = {}
        is_sprite = ("command", "AddSprite") in node
        for key, value in node:
            location = _path(path, key)
            if key in result:
                diagnostics.append(Diagnostic("duplicate_key", location, "キーが重複しています。"))
            if is_sprite and key == "priority" and isinstance(value, Decimal) and not _priority(value):
                diagnostics.append(Diagnostic("invalid_type", location, "表示優先順位は -10000.0～10000.0 の 0.1 刻みです。"))
            result[key] = _materialize(value, location, diagnostics)
        return result
    if isinstance(node, list):
        return [_materialize(item, _path(path, index), diagnostics) for index, item in enumerate(node)]
    if isinstance(node, Decimal):
        node = float(node)
    if type(node) is float and not math.isfinite(node):
        diagnostics.append(Diagnostic("invalid_value", path, "有限の JSON 数値が必要です。"))
    return node


def load_document(source: str | bytes, kind: DocumentKind) -> dict:
    """UTF-8 JSON を読み、構造が不正なら ContractError を送出する。"""
    try:
        text = source.decode("utf-8") if isinstance(source, bytes) else source
        raw = json.loads(text, object_pairs_hook=_Pairs, parse_float=Decimal)
        diagnostics: list[Diagnostic] = []
        document = _materialize(raw, "", diagnostics)
        if not diagnostics:
            diagnostics = validate_document(document, kind)
    except json.JSONDecodeError as error:
        raise ContractError([
            Diagnostic("invalid_json", "", f"{error.lineno} 行 {error.colno} 列: {error.msg}"),
        ]) from error
    except (UnicodeDecodeError, ValueError, RecursionError, DecimalException) as error:
        raise ContractError([Diagnostic("invalid_json", "", str(error))]) from error
    if diagnostics:
        raise ContractError(diagnostics)
    return document


def dump_document(document: dict, kind: DocumentKind) -> str:
    """検証済み文書を UTF-8 で保存できる JSON 文字列に変換する。"""
    diagnostics = validate_document(document, kind)
    if diagnostics:
        raise ContractError(diagnostics)
    return json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
