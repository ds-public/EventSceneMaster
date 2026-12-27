"""イベント命令の定義。編集画面、検証、名称変換、CLI の説明は、すべてこの定義から作る。

命令を増やすときは、ここへ定義を加え、runtime.py に同じ名前の処理を加える。
"""

from dataclasses import asdict, dataclass
from types import MappingProxyType

from .easing import EASES

CATEGORIES = MappingProxyType({
    "flow": "流れ", "sprite": "スプライト", "sound": "音声", "screen": "画面", "talk": "会話",
})
# 項目ごとの値の範囲。(最小, 最大, 小数の桁数, 単位)。position だけは横と縦の 2 つを持つ。
TWEEN_PROPERTIES = MappingProxyType({
    "position": (-9999, 9999, 0, "px"), "scale": (0, 100, 3, ""),
    "rotation": (-36000, 36000, 1, "度"), "alpha": (0, 1, 3, ""),
})
TWEEN_DEFAULTS = MappingProxyType({"position": [0, 0], "scale": 1, "rotation": 0, "alpha": 1})


@dataclass(frozen=True)
class Parameter:
    """入力パラメータ。type は、値の検証と入力欄の種類を決める。"""

    name: str
    type: str
    default: object = ""
    required: bool = True
    minimum: float = 0
    maximum: float = 0
    decimals: int = 0
    unit: str = ""
    options: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    # 既定値のままでも、表の要約に出す
    always_shown: bool = False


@dataclass(frozen=True)
class Command:
    """命令。finishes が真なら、終わるまで次の行へ進まない。"""

    id: str
    category: str
    description: str
    parameters: tuple[Parameter, ...] = ()
    finishes: bool = False
    # 同じ対象が実行中のとき: none（起こらない）、stack（重ねる）、replace（置き換え）
    overlap: str = "none"
    # 「待機」が終わりを待つか
    awaited: bool = False

    def parameter(self, name):
        return next((item for item in self.parameters if item.name == name), None)


def _number(name, default, minimum, maximum, decimals=0, unit="", **options):
    return Parameter(name, "number", default, minimum=minimum, maximum=maximum, decimals=decimals, unit=unit, **options)


def _seconds(name, default, **options):
    return _number(name, default, 0, 600, 2, "秒", **options)


def _choice(name, options, default):
    return Parameter(name, "choice", default, options=tuple(options), always_shown=True)


def _asset(kind):
    return Parameter("asset", "asset", kinds=(kind,))


_INSTANCE = Parameter("instance", "instance")
_VOLUME = _number("volume", 1, 0, 1, 2)

COMMANDS = MappingProxyType({command.id: command for command in (
    Command("Wait", "flow", "指定した秒数だけ止まります。Tween などは続きます。",
            (_seconds("duration", 1, always_shown=True),), finishes=True),
    Command("WaitAll", "flow", "実行中の Tween、画面演出、1 回だけのアニメーションが終わるまで待ちます。", finishes=True),
    Command("Goto", "flow", "同じスクリプトの、ラベルを付けた行へ移ります。", (Parameter("label", "label"),)),
    Command("Jump", "flow", "別のスクリプトへ移ります。元の位置へは戻りません。", (Parameter("script", "script"),)),
    Command("Call", "flow", "別のスクリプトを実行し、終わると次の行へ戻ります。", (Parameter("script", "script"),)),
    Command("Return", "flow", "Call で呼ばれた位置へ戻ります。"),
    Command("AddSprite", "sprite", "複合スプライトに名前を付けて表示します。", (
        _asset("sprite"), Parameter("instance", "newInstance"),
        _number("x", 0, -9999, 9999, 0, "px"), _number("y", 0, -9999, 9999, 0, "px"),
        _number("scale", 1, 0, 100, 3), _number("rotation", 0, -36000, 36000, 1, "度"),
        _number("alpha", 1, 0, 1, 3), Parameter("flip", "bool", False),
        _number("priority", 0, -10000, 10000, 1))),
    Command("RemoveSprite", "sprite", "インスタンスを消します。再生中の動きも止まります。", (_INSTANCE,)),
    Command("PlayAnimation", "sprite", "アニメーションを再生します。違うアニメーションは同時に再生できます。",
            (_INSTANCE, Parameter("animation", "animation"), Parameter("loop", "bool", False)),
            overlap="replace", awaited=True),
    Command("Tween", "sprite", "位置などを、時間をかけて変えます。", (
        _INSTANCE, _choice("property", TWEEN_PROPERTIES, "position"),
        Parameter("from", "tweenValue", None, required=False), Parameter("to", "tweenValue", None),
        _seconds("duration", 0.5, always_shown=True), Parameter("ease", "choice", "Linear", options=EASES)),
        overlap="replace", awaited=True),
    Command("PlayBgm", "sound", "BGM を繰り返し再生します。前の BGM は止まります。",
            (_asset("bgm"), _VOLUME, _seconds("fadeIn", 0)), overlap="replace"),
    Command("StopBgm", "sound", "BGM を止めます。", (_seconds("fadeOut", 0),), overlap="replace"),
    Command("PlaySe", "sound", "SE を 1 回再生します。ほかの SE に重なります。",
            (_asset("se"), _VOLUME, _number("pitch", 1, 0.1, 4, 2), _number("pan", 0, -1, 1, 2)), overlap="stack"),
    Command("ScreenEffect", "screen", "登録した画面演出で、画面全体を隠すか見せます。",
            (Parameter("effect", "effect"), _choice("direction", ("hide", "show"), "hide")),
            overlap="replace", awaited=True),
    Command("ShowMessage", "talk", "メッセージを表示し、送られるまで待ちます。",
            (Parameter("speaker", "text", required=False), Parameter("text", "longText")), finishes=True),
    Command("ShowChoices", "talk", "問いかけと選択肢を表示し、選んだもののラベルへ移ります。",
            (Parameter("text", "longText", required=False), Parameter("choices", "choices", ())), finishes=True),
)})


def value(row, parameter):
    """行の入力値。省略されていれば既定値。"""
    found = row["parameters"].get(parameter.name, parameter.default)
    if parameter.type == "tweenValue" and found is None and parameter.required:
        return TWEEN_DEFAULTS.get(row["parameters"].get("property", "position"))
    return list(found) if isinstance(found, tuple) else found


def values(row):
    """知っている命令の、既定値を補った入力値。"""
    return {parameter.name: value(row, parameter) for parameter in COMMANDS[row["command"]].parameters}


def describe():
    """CLI で AI に示す命令の一覧。"""
    result = []
    for command in COMMANDS.values():
        item = asdict(command)
        item["parameters"] = []
        for parameter in command.parameters:
            shown = {"name": parameter.name, "type": parameter.type, "required": parameter.required,
                     "default": parameter.default}
            if parameter.type == "number":
                shown.update(minimum=parameter.minimum, maximum=parameter.maximum, decimals=parameter.decimals)
            for key in ("unit", "options", "kinds"):
                if getattr(parameter, key):
                    shown[key] = getattr(parameter, key)
            if parameter.type == "tweenValue":
                shown["ranges"] = {name: list(limit[:3]) for name, limit in TWEEN_PROPERTIES.items()}
            item["parameters"].append(shown)
        result.append(item)
    return {"commands": result}
