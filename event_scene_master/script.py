"""スクリプトと共有データの形式、内容の検証、参照の操作。

形式の誤りは ContractError とし、読み込みも保存もしない。内容の問題は problems で一覧にし、保存は妨げない。
"""

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import json
import math
from pathlib import PureWindowsPath
import re

from . import hud
from .commands import COMMANDS, RETIRED, TWEEN_DEFAULTS, TWEEN_PROPERTIES, unused, value, values
from .state_machine import fits
from .variables import names_in, rename_in, text_problem, upgraded_name, upgraded_text, valid_name

# 読める形式版。以前のものは、読むときに今の形式へ直す
SCRIPT_VERSION, OLD_VERSIONS = 6, (5, 4, 3)
KINDS = ("sprite", "particle", "se", "bgm", "jingle")
MOTIONS = ("uniform", "center", "edges", "left", "right", "top", "bottom")
SHAPES = ("rectangle", "circle", "ellipse")
# 画面演出の、後から加えた項目の既定値。以前のデータにはない
EFFECT_DEFAULTS = {"shape": "rectangle", "gradient": 0}
# 仮想画面の幅と高さ（ピクセル）の既定と上限
DEFAULT_RESOLUTION, MAX_RESOLUTION = (640, 360), 8192
LIMITS = {"maxRowsPerFrame": 256, "maxRowsWithoutWait": 100000, "maxCallDepth": 64}
# label は、版 4 までのもの。残っていれば、行の問題として示す
_ROW_KEYS = {"command", "parameters", "label", "memo", "breaks"}
# プレビューを一時停止させる印。行の直前と直後。プロジェクト全体で付けられる数の上限
BREAKS, MAX_BREAKS = {"before": "直前", "after": "直後"}, 64


@dataclass(frozen=True)
class Diagnostic:
    """問題の種類、位置、説明。row は 0 から数え、行の問題でなければ None。"""

    code: str
    path: str
    message: str
    script: str = ""
    row: int | None = None
    parameter: str = ""


class ContractError(ValueError):
    def __init__(self, diagnostics):
        self.diagnostics = list(diagnostics)
        super().__init__("\n".join(item.message for item in self.diagnostics))


def fail(code, path, message):
    raise ContractError([Diagnostic(code, path, message)])


def number(item):
    return type(item) in (int, float) and math.isfinite(item)


def color(item):
    return isinstance(item, str) and re.fullmatch(r"#(?:[0-9A-Fa-f]{2})?[0-9A-Fa-f]{6}", item) is not None


def rgba(text):
    """#AARRGGBB か #RRGGBB を (赤, 緑, 青, 不透明度) にする。"""
    raw = bytes.fromhex(text[1:])
    return (*raw[1:], raw[0]) if len(raw) == 4 else (*raw, 255)


def asset_path(item):
    """ルートフォルダからの相対パスか。ルートの外は指せない。"""
    if not isinstance(item, str) or not item.strip() or PureWindowsPath(item).anchor:
        return False
    return not re.search(r'[\x00-\x1f:*?"<>|]', item) and ".." not in item.replace("\\", "/").split("/")


def read_json(source):
    """重複したキーと有限でない数値を許さずに読む。"""
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("キーが重複しています。")
        return result

    def constant(text):
        raise ValueError(f"有限の数値が必要です: {text}")

    try:
        text = source.decode("utf-8") if isinstance(source, bytes) else source
        return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as error:
        fail("invalid_json", "", f"JSON を読めません: {error}")


def write_json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent="\t") + "\n"


# --- 形式 ---

def check_script(data):
    """スクリプトの構造を確かめて返す。命令と項目の内容は problems で調べる。以前の形式は、その場で今の形式に直す。"""
    if not isinstance(data, dict):
        fail("invalid_type", "", "スクリプトはオブジェクトで指定してください。")
    if data.get("type") != "EventScript" or type(data.get("formatVersion")) is not int \
            or data["formatVersion"] not in (SCRIPT_VERSION, *OLD_VERSIONS):
        fail("unsupported_version", "/formatVersion",
             f"type は EventScript、formatVersion は {SCRIPT_VERSION} が必要です。以前の形式のスクリプトは読めません。")
    if data.keys() - {"type", "formatVersion", "scriptId", "rows"}:
        fail("unknown_field", "", "スクリプトに使えない項目があります: "
             + "、".join(sorted(data.keys() - {"type", "formatVersion", "scriptId", "rows"})))
    name = data.get("scriptId")
    if not isinstance(name, str) or not name.strip():
        fail("invalid_value", "/scriptId", "スクリプトの ID が必要です。")
    if not isinstance(data.get("rows"), list):
        fail("invalid_type", "/rows", "rows は配列で指定してください。")
    for index, row in enumerate(data["rows"]):
        check_row(row, f"/rows/{index}")
        if not row.get("label"):
            row.pop("label", None)
    if data["formatVersion"] != SCRIPT_VERSION:
        for row in data["rows"] if data["formatVersion"] == 3 else ():
            _upgrade_tween(row)
        for row in data["rows"]:
            _upgrade_names(row)
        data["formatVersion"] = SCRIPT_VERSION
    return data


def _upgrade_tween(row):
    """形式版 3 の Tween（1 行で 1 項目）を、項目ごとに値を持つ形にする。"""
    parameters = row["parameters"]
    name = parameters.get("property", "position")
    if row["command"] != "Tween" or not isinstance(name, str) or name not in TWEEN_PROPERTIES:
        return
    start, end = parameters.get("from"), parameters.get("to")
    item = {"to": TWEEN_DEFAULTS[name] if end is None else end, **({} if start is None else {"from": start})}
    rest = {key: item for key, item in parameters.items() if key not in ("property", "from", "to", "instance")}
    row["parameters"] = {**{key: parameters[key] for key in ("instance",) if key in parameters}, name: item, **rest}


def _upgrade_names(row):
    """形式版 5 までの、文の中の %名前% と、今は使えない文字を含む変数の名前を直す。"""
    for parameter, item in list(_given(row)):
        if parameter.type in ("text", "longText") and isinstance(item, str):
            item = upgraded_text(item)
        elif parameter.type == "choices" and isinstance(item, list):
            item = [{**part, "text": upgraded_text(part["text"])} if isinstance(part, dict) and isinstance(part.get("text"), str) else part
                    for part in item]
        elif parameter.type == "variable" and isinstance(item, str):
            item = upgraded_name(item)
        elif parameter.type == "operand" and isinstance(item, dict) and isinstance(item.get("variable"), str):
            item = {**item, "variable": upgraded_name(item["variable"])}
        row["parameters"][parameter.name] = item


def check_row(row, path=""):
    if not isinstance(row, dict) or not isinstance(row.get("command"), str) or not isinstance(row.get("parameters"), dict):
        fail("invalid_type", path, "行には command（文字列）と parameters（オブジェクト）が必要です。")
    if row.keys() - _ROW_KEYS:
        fail("unknown_field", path, "行に使えない項目があります: " + "、".join(sorted(row.keys() - _ROW_KEYS)))
    if any(not isinstance(row.get(key, ""), str) for key in ("label", "memo")):
        fail("invalid_type", path, "label と memo は文字列で指定してください。")
    marks = row.get("breaks", [])
    if not isinstance(marks, list) or any(marks.count(side) != 1 or side not in BREAKS for side in marks if isinstance(side, str)) \
            or not all(isinstance(side, str) for side in marks):
        fail("invalid_value", path, "breaks（ブレークポイント）は、before と after の配列で指定してください。")
    return row


def new_script(script_id):
    return {"type": "EventScript", "formatVersion": SCRIPT_VERSION, "scriptId": script_id, "rows": []}


def check_resolution(value):
    """仮想画面の広さ。{"width", "height"}"""
    if not isinstance(value, dict) or value.keys() != {"width", "height"} or not all(
            type(item) is int and 1 <= item <= MAX_RESOLUTION for item in value.values()):
        fail("invalid_resolution", "/resolution", f"解像度の幅と高さは、1 から {MAX_RESOLUTION} までの整数で指定してください。")
    return value


def new_shared():
    return {"formatVersion": 1, "resolution": dict(zip(("width", "height"), DEFAULT_RESOLUTION)), "settings": {"viewportPivot": {"x": 0.5, "y": 0}, "executionLimits": dict(LIMITS)},
            "assets": {}, "effects": {}, "variables": {}, "events": [], "roots": {"sprites": "", "sounds": ""}, "hud": hud.new_hud()}


def check_shared(data):
    """共有データの形式と値を確かめて返す。以前の外部の値と、今は使えない文字を含む変数の名前は、その場で直す。

    HUD がない以前のデータには、編集していない HUD を加える。
    """
    if isinstance(data, dict):
        data.setdefault("hud", hud.new_hud())
    if isinstance(data, dict) and "variables" not in data and isinstance(data.get("previewValues"), dict):
        data["variables"] = {name: {"value": item, "readOnly": False, "memo": ""} for name, item in data.pop("previewValues").items()}
    if isinstance(data, dict) and isinstance(data.get("variables"), dict):
        names = {name: upgraded_name(name) for name in data["variables"]}
        if len(set(names.values())) != len(names):
            fail("invalid_variable", "/variables", "変数の名前の {、}、: を全角に直すと、同じ名前になるものがあります。")
        data["variables"] = {names[name]: item for name, item in data["variables"].items()}
    if not isinstance(data, dict) or data.keys() != new_shared().keys() or data["formatVersion"] != 1:
        fail("invalid_shared", "", "共有データの形式が正しくありません。")
    check_resolution(data["resolution"])
    settings, pivot = data["settings"], None
    if isinstance(settings, dict) and settings.keys() == {"viewportPivot", "executionLimits"}:
        pivot, limits = settings["viewportPivot"], settings["executionLimits"]
        if not isinstance(limits, dict) or limits.keys() != LIMITS.keys() or any(
                type(item) is not int or item < 1 for item in limits.values()):
            fail("invalid_shared", "/settings/executionLimits", "実行の上限は正の整数で指定してください。")
    if not isinstance(pivot, dict) or pivot.keys() != {"x", "y"} or not all(
            number(item) and 0 <= item <= 1 for item in pivot.values()):
        fail("invalid_shared", "/settings/viewportPivot", "座標の原点は 0 から 1 で指定してください。")
    for key in ("assets", "effects", "variables", "roots"):
        if not isinstance(data[key], dict):
            fail("invalid_shared", "/" + key, f"{key} はオブジェクトで指定してください。")
    for name, item in data["assets"].items():
        check_asset(name, item)
    for name, item in data["effects"].items():
        check_effect(name, item)
    for name, item in data["variables"].items():
        check_variable(name, item)
    check_hud(data["hud"])
    if data["roots"].keys() != {"sprites", "sounds"} or not all(isinstance(item, str) for item in data["roots"].values()):
        fail("invalid_shared", "/roots", "素材のルートフォルダには sprites と sounds を指定してください。")
    if any(PureWindowsPath(item).anchor for item in data["roots"].values()):
        fail("invalid_shared", "/roots", "素材のルートフォルダは、プロジェクトフォルダからの相対パスで指定してください。")
    events = data["events"]
    if not isinstance(events, list) or not all(isinstance(item, str) for item in events) or len(set(events)) != len(events):
        fail("invalid_shared", "/events", "イベントの起点は、重複しない ID の配列で指定してください。")
    return data


def check_hud(data):
    if not isinstance(data, dict) or data.keys() != set(hud.KINDS) or not all(
            isinstance(items, list) and len(items) == hud.STYLES for items in data.values()):
        fail("invalid_hud", "/hud", f"HUD には、message と choices のスタイルが {hud.STYLES} つずつ必要です。")
    for kind, items in data.items():
        for index, item in enumerate(items):
            if item is not None:
                check_hud_style(kind, index, item)
    return data


def check_hud_style(kind, index, item):
    path, whole = f"/hud/{kind}/{index}", lambda name, low, high: type(item[name]) is int and low <= item[name] <= high
    if not isinstance(item, dict) or item.keys() != set(hud.KEYS):
        fail("invalid_hud", path, "HUD のスタイルには、次の項目が必要です: " + "、".join(hud.KEYS))
    if not all(whole(name, -MAX_RESOLUTION, MAX_RESOLUTION) for name in ("x", "y")) \
            or not all(whole(name, hud.MINIMUM_SIZE, MAX_RESOLUTION) for name in ("width", "height")):
        fail("invalid_hud", path, f"HUD の位置と大きさは、整数で指定してください。大きさは {hud.MINIMUM_SIZE} から {MAX_RESOLUTION} までです。")
    if not whole("fontSize", 1, hud.MAXIMUM_FONT) or not color(item["color"]) or not color(item["textColor"]):
        fail("invalid_hud", path, f"HUD の文字の大きさ（1 から {hud.MAXIMUM_FONT} までの整数）と色（#AARRGGBB）を確かめてください。")
    return item


def check_asset(name, item):
    if not isinstance(name, str) or not name.strip():
        fail("invalid_asset", "/assets", "素材の識別名（ID）を入力してください。")
    if not isinstance(item, dict) or item.keys() != {"kind", "path"} or item["kind"] not in KINDS:
        fail("invalid_asset", f"/assets/{name}", f"素材「{name}」の種別を指定してください。")
    if not asset_path(item["path"]):
        fail("invalid_asset", f"/assets/{name}/path", f"素材「{name}」は、ルートフォルダの中の相対パスで指定してください。")
    return item


def check_variable(name, item):
    if not valid_name(name):
        fail("invalid_variable", "/variables", "変数の名前は、空にせず、{、}、: と改行を含めないでください。")
    if not isinstance(item, dict) or item.keys() != {"value", "readOnly", "memo"} or type(item["readOnly"]) is not bool \
            or not isinstance(item["value"], str) or not isinstance(item["memo"], str):
        fail("invalid_variable", f"/variables/{name}", f"変数「{name}」には、value と memo（文字列）、readOnly（真偽値）が必要です。")
    return item


def check_effect(name, item):
    if not isinstance(name, str) or not name.strip():
        fail("invalid_effect", "/effects", "演出の ID を入力してください。")
    if not isinstance(item, dict) or item.keys() - EFFECT_DEFAULTS.keys() != {"name", "memo", "color", "motion", "duration"} or not (
            isinstance(item["name"], str) and item["name"].strip() and isinstance(item["memo"], str)):
        fail("invalid_effect", f"/effects/{name}", f"演出「{name}」の名前を入力してください。")
    if not color(item["color"]) or item["motion"] not in MOTIONS or not number(item["duration"]) or not 0 <= item["duration"] <= 600:
        fail("invalid_effect", f"/effects/{name}", f"演出「{name}」の色、動き、秒数（0～600）を確かめてください。")
    found = effect_values(item)
    if found["shape"] not in SHAPES or type(found["gradient"]) is not int or not 0 <= found["gradient"] <= MAX_RESOLUTION:
        fail("invalid_effect", f"/effects/{name}", f"演出「{name}」の形と、グラデーションの幅（0～{MAX_RESOLUTION} の整数）を確かめてください。")
    return item


def effect_values(item):
    """省かれた項目を、既定値で補った画面演出。"""
    return {**EFFECT_DEFAULTS, **item}


# --- 内容 ---

def _rounded(item, decimals):
    return abs(item - round(item, decimals)) < 1e-9


def _in_range(item, minimum, maximum, decimals):
    return number(item) and minimum <= item <= maximum and _rounded(item, decimals)


def added_instance(row):
    """行が追加するインスタンスの名前。追加する命令でなければ None。"""
    for parameter in getattr(COMMANDS.get(row["command"]), "parameters", ()):
        if parameter.type == "newInstance" and isinstance(name := row["parameters"].get(parameter.name), str):
            return name
    return None


class Checker:
    """すべてのスクリプトを見渡して、行の問題を調べる。

    animations は、素材の ID からアニメーションの {ID: 名前と説明} を返す関数。読めない素材では None を返す。
    states は、素材の ID から、切り替え方のグループとイベント名の一覧を返す関数。読めない素材では None を返す。
    behaviors は、素材の ID から、パーティクルの挙動の {ID: 名前、説明、繰り返すか} を返す関数。読めない素材では None を返す。
    """

    def __init__(self, scripts, shared, animations=lambda asset: None, states=lambda asset: None,
                 behaviors=lambda asset: None):
        self.scripts = list(scripts)
        self.shared = shared
        self.animations = animations
        self.states = states
        self.behaviors = behaviors
        self.ids = {script["scriptId"] for script in self.scripts}
        self.sources = {}
        for script in self.scripts:
            for row in script["rows"]:
                if (name := added_instance(row)) is not None:
                    self.sources.setdefault(name, set()).add(row["parameters"].get("asset", ""))
        # 使える変数。外部変数と、どこかで値を入れるもの
        self.variables = set(shared["variables"]) | {name for name, uses in variable_uses(self.scripts).items() if uses["writes"]}

    def _merged(self, name, read):
        """インスタンスに使われる素材ごとの {ID: 名前と説明} を合わせたもの。1 つも読めなければ None。"""
        sources = self.sources.get(name, ()) if isinstance(name, str) else ()
        found = [item for asset in sources if isinstance(asset, str) and (item := read(asset)) is not None]
        return {name: about for item in found for name, about in item.items()} if found else None

    def suits(self, name, kinds):
        """インスタンスを、種別 kinds の素材に限る命令で使えるか。素材が分からなければ真。"""
        found = {self.shared["assets"][asset]["kind"] for asset in self.sources.get(name, ())
                 if isinstance(asset, str) and asset in self.shared["assets"]}
        return not kinds or not found or bool(found & set(kinds))

    def candidates(self, kind, row):
        """素材から決まる型の候補 {値: 名前と説明など}。素材を 1 つも読めなければ None。"""
        name = row["parameters"].get("instance", "")
        if kind == "animation":
            return self._merged(name, self.animations)
        if kind == "behavior":
            return self._merged(name, self.behaviors)
        sources = self.sources.get(name, ()) if isinstance(name, str) else ()
        found = [item for asset in sources if isinstance(asset, str) and (item := self.states(asset)) is not None]
        if not found:
            return None
        if kind == "animationEvent":
            items = [{"id": event} for item in found for event in item["events"]]
        else:
            items = [group for item in found for group in item["groups"]]
            if kind == "state":
                items = [state for group in items if group["id"] == row["parameters"].get("group")
                         for layer in group["layers"] for state in layer["states"]]
            elif kind == "stateParameter":
                items = [parameter for group in items for parameter in group["parameters"]]
        result = {}
        for item in items:
            result.setdefault(item["id"], {"name": "", "memo": "", **item})
        return result

    def repeats(self, row):
        """行で始める挙動が、終わらずに繰り返すか。同じ名前のインスタンスの素材が複数あれば、すべてが繰り返すときだけ真。"""
        name = row["parameters"].get("instance")
        for parameter in getattr(COMMANDS.get(row["command"]), "parameters", ()):
            if parameter.type == "behavior" and isinstance(name, str):
                item = value(row, parameter)
                found = [items[item] for asset in self.sources.get(name, ()) if isinstance(asset, str) and isinstance(item, str)
                         and item in (items := self.behaviors(asset) or {})]
                return bool(found) and all(about.get("loop") for about in found)
        return False

    def problems(self):
        return [item for script in self.scripts for item in self.script(script)]

    def script(self, script):
        found, blocks = [], Blocks(script["rows"])
        for index, row in enumerate(script["rows"]):
            for code, parameter, message in (*blocks.problems.get(index, ()), *self.row(row)):
                path = f"/rows/{index}" + (f"/parameters/{parameter}" if parameter else "")
                found.append(Diagnostic(code, path, message, script["scriptId"], index, parameter))
        return found

    def row(self, row):
        if row.get("label"):
            yield "old_label", "", f"行のラベルは廃止しました（「{row['label']}」）。流れを直してから、ラベルを消してください"
        command = COMMANDS.get(row["command"])
        if command is None:
            target = row["parameters"].get("label")
            yield "unknown_command", "", RETIRED[row["command"]] + (f"（移る先のラベル「{target}」）" if target else "") \
                if row["command"] in RETIRED else f"知らない命令です: {row['command']}"
            return
        for name in row["parameters"]:
            if command.parameter(name) is None:
                yield "unknown_parameter", name, f"知らない項目です: {name}"
        if command.any_of and all(row["parameters"].get(name) is None for name in command.any_of):
            yield "required", "", "変える項目を、1 つ以上選んでください"
        clean = True
        for parameter in command.parameters:
            if unused(row, parameter):
                continue
            item = value(row, parameter)
            blank = item is None or item == "" or item == []
            if blank:
                if parameter.required:
                    clean = False
                    yield "required", parameter.name, "値が決まっていません"
                continue
            check = getattr(self, "_" + parameter.type)
            if (problem := check(item, parameter, row)):
                clean = False
                yield (*problem[:1], parameter.name, problem[1])
        if command.check and clean:
            for name, message in command.check(values(row)):
                yield "invalid_value", name, message

    @staticmethod
    def _invalid(text):
        return "invalid_value", text

    def _bool(self, item, parameter, row):
        return None if type(item) is bool else self._invalid("真偽値で指定してください")

    def _number(self, item, parameter, row):
        if not _in_range(item, parameter.minimum, parameter.maximum, parameter.decimals):
            return self._invalid(f"{parameter.minimum:g}～{parameter.maximum:g}（小数 {parameter.decimals} 桁まで）で指定してください")
        return None

    def _choice(self, item, parameter, row):
        return None if item in parameter.options else self._invalid(f"使えない値です: {item}")

    def _text(self, item, parameter, row):
        if not isinstance(item, str):
            return self._invalid("文字列で指定してください")
        if problem := text_problem(item):
            return self._invalid(problem)
        return next((problem for name in names_in(item) if (problem := self._known(name))), None)

    _longText = _text

    def _newInstance(self, item, parameter, row):
        return None if isinstance(item, str) and item.strip() == item else self._invalid("前後に空白のない文字列で指定してください")

    def _asset(self, item, parameter, row):
        asset = self.shared["assets"].get(item) if isinstance(item, str) else None
        if asset is None:
            return "unknown_asset", f"素材「{item}」が登録されていません"
        return None if asset["kind"] in parameter.kinds else ("asset_kind_mismatch", f"素材「{item}」の種別が違います")

    def _effect(self, item, parameter, row):
        return None if isinstance(item, str) and item in self.shared["effects"] else ("unknown_effect", f"演出「{item}」がありません")

    def _script(self, item, parameter, row):
        return None if isinstance(item, str) and item in self.ids else ("unknown_script", f"スクリプト「{item}」がありません")

    def _instance(self, item, parameter, row):
        if not isinstance(item, str) or item not in self.sources:
            return "unknown_instance", f"インスタンス「{item}」を追加する行がありません"
        return None if self.suits(item, parameter.kinds) else (
            "instance_kind_mismatch", f"インスタンス「{item}」の素材には、この命令を使えません")

    def _animation(self, item, parameter, row):
        return self._candidate(item, "animation", row, "unknown_animation", "アニメーション")

    def _behavior(self, item, parameter, row):
        return self._candidate(item, "behavior", row, "unknown_behavior", "挙動")

    def _candidate(self, item, kind, row, code, label):
        names = self.candidates(kind, row)
        if not isinstance(item, str) or names is not None and item not in names:
            return code, f"{label}「{item}」が素材にありません"
        return None

    def _stateGroup(self, item, parameter, row):
        return self._candidate(item, "stateGroup", row, "unknown_state_group", "グループ")

    def _state(self, item, parameter, row):
        return self._candidate(item, "state", row, "unknown_state", "選んだグループのステート")

    def _stateParameter(self, item, parameter, row):
        return self._candidate(item, "stateParameter", row, "unknown_state_parameter", "ステート変数")

    def _animationEvent(self, item, parameter, row):
        return self._candidate(item, "animationEvent", row, "unknown_animation_event", "イベント")

    def _stateValue(self, item, parameter, row):
        name = row["parameters"].get("parameter")
        found = (self.candidates("stateParameter", row) or {}).get(name) if isinstance(name, str) else None
        kinds = [found["type"]] if found else ["Bool", "Number"]
        if not any(fits(kind, item) for kind in kinds):
            return self._invalid("数値で指定してください" if kinds == ["Number"] else "真偽値で指定してください")
        return None

    def _tween(self, item, parameter, row):
        low, high, decimals, _ = TWEEN_PROPERTIES[parameter.name]
        pair = parameter.name == "position"
        if not isinstance(item, dict) or "to" not in item or item.keys() - {"from", "to"}:
            return self._invalid("to（終了値）と、必要なら from（開始値）で指定してください")
        for part in item.values():
            parts = part if pair else [part]
            if not isinstance(parts, list) or len(parts) != (2 if pair else 1) or not all(
                    _in_range(one, low, high, decimals) for one in parts):
                return self._invalid(("横と縦の組を、" if pair else "") + f"{low:g}～{high:g}（小数 {decimals} 桁まで）で指定してください")
        return None

    def _choices(self, item, parameter, row):
        if not isinstance(item, list) or not all(isinstance(part, dict) and "text" in part and not part.keys() - {"text", "label"} for part in item):
            return self._invalid("text を持つ組の配列で指定してください")
        for part in item:
            if not isinstance(part["text"], str) or not part["text"].strip():
                return self._invalid("選択肢の文が空です")
            if part.get("label"):
                return "old_label", f"選択肢のラベルは廃止しました（「{part['text']}」→「{part['label']}」）。結果を入れる変数を決め、「もし」（If）で分けてください"
            if problem := self._text(part["text"], parameter, row):
                return problem
        return None

    def _variable(self, item, parameter, row):
        if not valid_name(item):
            return self._invalid("変数の名前には、{、}、: と改行を使えません")
        if parameter.writes:
            found = self.shared["variables"].get(item)
            return ("read_only_variable", f"変数「{item}」は、イベントから書き換えられません") if found and found["readOnly"] else None
        return self._known(item)

    def _known(self, name):
        return None if name in self.variables else ("unknown_variable", f"変数「{name}」は、定義も代入もされていません")

    def _operand(self, item, parameter, row):
        if not isinstance(item, dict) or len(item) != 1 or not item.keys() <= {"value", "variable"} or not isinstance(next(iter(item.values())), str):
            return self._invalid('{"value": "固定値"} か {"variable": "変数の名前"} で指定してください')
        if "variable" not in item:
            return None
        return self._known(item["variable"]) if item["variable"] else ("required", "変数を選んでください")


# --- 範囲 ---

@dataclass
class Block:
    """If などの範囲。start と end は、始まりと終わりの行。branches は、途中の分かれ目の行。"""

    start: int
    end: int | None = None
    branches: list = field(default_factory=list)


class Blocks:
    """1 つのスクリプトの範囲。

    owners は {行: Block}（始まり、分かれ目、終わりと、中の行）、depths は行ごとの字下げの段、problems は {行: [(種類, 項目, 説明)]}。
    """

    def __init__(self, rows):
        self.owners, self.depths, self.problems = {}, [], {}
        opened = []

        def kind(block):
            return COMMANDS[rows[block.start]["command"]]
        for index, row in enumerate(rows):
            command = COMMANDS.get(row["command"])
            role = command.block if command else ""
            if role == "close" and (place := next((number for number in reversed(range(len(opened)))
                                                   if kind(opened[number]).id in command.partners), None)) is not None:
                # 間に、閉じていない範囲があれば、ここまでとする
                del opened[place + 1:]
                block = opened.pop()
                block.end = index
                self.owners[index] = block
                self.depths.append(len(opened))
                continue
            inside = bool(opened) and any(kind(block).id in command.partners for block in opened) if role in ("middle", "inside") else True
            if role == "close" or not inside:
                self._add(index, "block_outside", f"対応する {'、'.join(command.partners)} がありません" if role != "inside" else
                          "「繰り返す」（For）か「条件の間繰り返す」（While）の中だけで使えます")
            if opened:
                self.owners[index] = opened[-1]
            self.depths.append(len(opened) - (role == "middle" and inside))
            if role == "middle" and inside:
                block = opened[-1]
                if any(COMMANDS[rows[place]["command"]].final for place in block.branches):
                    self._add(index, "block_order", "「そうでなければ」（Else）の後には置けません")
                block.branches.append(index)
            elif role == "open":
                if opened:
                    self._add(index, "block_nested", "範囲の中に、別の範囲は置けません。中の処理を別のスクリプトに分け、「呼ぶ」（Call）で実行してください")
                opened.append(Block(index))
                self.owners[index] = opened[-1]
        for index in dict.fromkeys(block.start for block in self.owners.values() if block.end is None):
            self._add(index, "block_not_closed", f"範囲の終わり（{COMMANDS[rows[index]['command']].partners[0]}）がありません")

    def _add(self, index, code, message):
        self.problems.setdefault(index, []).append((code, "", message))

    def around(self, index):
        """index の行を含む範囲（始まりと終わりの行も含む）。なければ None。"""
        return self.owners.get(index)

    def splits(self, index):
        """index の行の前に加えると、範囲の中に入るか。"""
        return any(block.start < index and (block.end is None or index <= block.end) for block in self.owners.values())


# --- ブレークポイント ---

def breakpoints(scripts):
    """ブレークポイントの集合 {(スクリプトの ID, 行, before か after)}。"""
    return {(script["scriptId"], index, side) for script in scripts for index, row in enumerate(script["rows"]) for side in row.get("breaks", ())}


def matched_rows(rows, played):
    """{編集中の行: 再生を始めたときの行}。印の違いは無視し、値を変えただけの行は同じ行とみなす。"""
    def keys(items):
        return [json.dumps({key: item for key, item in row.items() if key != "breaks"}, sort_keys=True) for row in items]
    places = {}
    for kind, first, last, begin, end in SequenceMatcher(None, keys(rows), keys(played), False).get_opcodes():
        if last - first == end - begin and kind in ("equal", "replace"):
            places.update(zip(range(first, last), range(begin, end)))
    return places


def moved_breakpoints(played, script):
    """編集中の script の印を、再生を始めたときの played の行に合わせて返す。後から加えた行の印は除く。"""
    marks = breakpoints([script])
    if not marks or script["rows"] is played["rows"]:
        return marks
    places = matched_rows(script["rows"], played["rows"])
    return {(name, places[index], side) for name, index, side in marks if index in places}


# --- 参照 ---

def _mentions(parameter, item):
    """入力値が指すもの [(種類, 名前)]。種類は、入力パラメータの型。文の中の {名前} も含む。"""
    if parameter.type in ("text", "longText"):
        return [("variable", name) for name in names_in(item)]
    if parameter.type == "choices":
        return [("variable", name) for part in item if isinstance(part, dict) for name in names_in(part.get("text"))] if isinstance(item, list) else []
    if parameter.type == "operand":
        name = item.get("variable") if isinstance(item, dict) else None
        return [("variable", name)] if isinstance(name, str) and name else []
    return [(parameter.type, item)] if isinstance(item, str) and item else []


def _given(row):
    """知っている命令の、書かれている (項目の定義, 値)。"""
    for parameter in getattr(COMMANDS.get(row["command"]), "parameters", ()):
        if parameter.name in row["parameters"]:
            yield parameter, row["parameters"][parameter.name]


def references(script, kind):
    """(行, 参照先)。kind は、入力パラメータの型（script、asset、effect、variable など）。"""
    for index, row in enumerate(script["rows"]):
        for parameter, item in _given(row):
            for found, name in _mentions(parameter, item):
                if found == kind:
                    yield index, name


def rename(script, kind, old, new):
    """kind の参照のうち、old を new に変える。"""
    for row in script["rows"]:
        for parameter, item in list(_given(row)):
            if (kind, old) not in _mentions(parameter, item):
                continue
            if parameter.type in ("text", "longText"):
                item = rename_in(item, old, new)
            elif parameter.type == "choices":
                item = [{**part, "text": rename_in(part["text"], old, new)} if isinstance(part, dict) and isinstance(part.get("text"), str) else part
                        for part in item]
            else:
                item = {"variable": new} if parameter.type == "operand" else new
            row["parameters"][parameter.name] = item


def variable_uses(scripts):
    """{変数の名前: {"writes": [(スクリプトの ID, 行)], "reads": [...]}}。初めて出てくる順に並べる。"""
    found = {}
    for script in scripts:
        for index, row in enumerate(script["rows"]):
            for parameter, item in _given(row):
                for kind, name in _mentions(parameter, item):
                    if kind == "variable":
                        uses = found.setdefault(name, {"writes": [], "reads": []})
                        uses["writes" if parameter.writes else "reads"].append((script["scriptId"], index))
    return found


def without_choice_labels(row):
    """選択肢に残っている、以前の形式のラベルを除いた行。"""
    parameters = dict(row["parameters"])
    for parameter, item in _given(row):
        if parameter.type == "choices" and isinstance(item, list):
            parameters[parameter.name] = [{key: found for key, found in part.items() if key != "label"} if isinstance(part, dict) else part for part in item]
    return {**row, "parameters": parameters}


def first_script(scripts, events):
    """最初に選ぶスクリプトの ID。イベントの起点を優先する。"""
    names = [script["scriptId"] for script in scripts]
    return next((name for name in names if name in events), names[0] if names else None)


def script_role(script_id, scripts, events):
    """一覧での分類。event（起点）、sub（サブルーチン）、middle（途中）、unused。"""
    if script_id in events:
        return "event"
    used = {row["command"] for script in scripts for row in script["rows"]
            if row["command"] in ("Jump", "Call") and row["parameters"].get("script") == script_id}
    return "sub" if "Call" in used else "middle" if used else "unused"
