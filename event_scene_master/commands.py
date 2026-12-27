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
    """入力パラメータ。type は、値の検証と入力欄の種類を決める。description は、画面と CLI で示す。"""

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
    description: str = ""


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


def _seconds(name, default, description, **options):
    return _number(name, default, 0, 600, 2, "秒", description=description, **options)


def _choice(name, options, default, description):
    return Parameter(name, "choice", default, options=tuple(options), always_shown=True, description=description)


def _asset(kind, description):
    return Parameter("asset", "asset", kinds=(kind,), description=description)


_INSTANCE = Parameter("instance", "instance", description="対象のインスタンス。「スプライト追加」（AddSprite）で付けた名前です")
_VOLUME = _number("volume", 1, 0, 1, 2, description="音量。1 で素材のままの大きさです")

COMMANDS = MappingProxyType({command.id: command for command in (
    Command("Wait", "flow", "指定した秒数だけ止まります。Tween などは続きます。",
            (_seconds("duration", 1, "止まる時間", always_shown=True),), finishes=True),
    Command("WaitAll", "flow", "実行中の Tween、画面演出、1 回だけのアニメーションが終わるまで待ちます。", finishes=True),
    Command("Goto", "flow", "同じスクリプトの、ラベルを付けた行へ移ります。", (Parameter("label", "label", description="移る先の行に付けたラベル"),)),
    Command("Jump", "flow", "別のスクリプトへ移ります。元の位置へは戻りません。", (Parameter("script", "script", description="移る先のスクリプト"),)),
    Command("Call", "flow", "別のスクリプトを実行し、終わると次の行へ戻ります。", (Parameter("script", "script", description="呼び出すスクリプト"),)),
    Command("Return", "flow", "Call で呼ばれた位置へ戻ります。"),
    Command("AddSprite", "sprite", "複合スプライトに名前を付けて表示します。", (
        _asset("sprite", "表示する複合スプライト"),
        Parameter("instance", "newInstance", description="表示するものに付ける名前。後の行で、動かす対象や消す対象として選びます"),
        _number("x", 0, -9999, 9999, 0, "px", description="横の位置。右が正です"),
        _number("y", 0, -9999, 9999, 0, "px", description="縦の位置。上が正です"),
        _number("scale", 1, 0, 100, 3, description="拡大率。1 で元の大きさです"),
        _number("rotation", 0, -36000, 36000, 1, "度", description="回転する角度"),
        _number("alpha", 1, 0, 1, 3, description="不透明度。0 で見えなくなります"),
        Parameter("flip", "bool", False, description="左右を反対にして表示します"),
        _number("priority", 0, -10000, 10000, 1, description="重なる順。大きいほど手前に表示します"))),
    Command("RemoveSprite", "sprite", "インスタンスを消します。再生中の動きも止まります。", (_INSTANCE,)),
    Command("PlayAnimation", "sprite", "アニメーションを再生します。違うアニメーションは同時に再生できます。",
            (_INSTANCE, Parameter("animation", "animation", description="再生するアニメーション。素材が持っているものから選びます"),
             Parameter("loop", "bool", False, description="繰り返し再生します。「待機」（WaitAll）では終わりを待ちません")),
            overlap="replace", awaited=True),
    Command("Tween", "sprite", "位置などを、時間をかけて変えます。", (
        _INSTANCE, _choice("property", TWEEN_PROPERTIES, "position", "変える項目。選び直すと、開始値と終了値は初期値に戻ります"),
        Parameter("from", "tweenValue", None, required=False, description="変わり始めの値"),
        Parameter("to", "tweenValue", None, description="変わり終わりの値"),
        _seconds("duration", 0.5, "変わり終わるまでの時間", always_shown=True),
        Parameter("ease", "choice", "Linear", options=EASES, description="変わり方の速さの変化。In は始まり、Out は終わりが緩やかです")),
        overlap="replace", awaited=True),
    Command("PlayBgm", "sound", "BGM を繰り返し再生します。前の BGM は止まります。",
            (_asset("bgm", "再生する BGM"), _VOLUME, _seconds("fadeIn", 0, "音量が上がりきるまでの時間")), overlap="replace"),
    Command("StopBgm", "sound", "BGM を止めます。", (_seconds("fadeOut", 0, "音が消えるまでの時間"),), overlap="replace"),
    Command("PlaySe", "sound", "SE を 1 回再生します。ほかの SE に重なります。",
            (_asset("se", "再生する SE"), _VOLUME,
             _number("pitch", 1, 0.1, 4, 2, description="音の高さと速さ。1 で元のままです"),
             _number("pan", 0, -1, 1, 2, description="左右の位置。-1 で左、1 で右から聞こえます")), overlap="stack"),
    Command("ScreenEffect", "screen", "登録した画面演出で、画面全体を隠すか見せます。",
            (Parameter("effect", "effect", description="使う画面演出。「画面演出…」で作ったものから選びます"),
             _choice("direction", ("hide", "show"), "hide", "画面を隠すか、隠した画面を見せるか")),
            overlap="replace", awaited=True),
    Command("ShowMessage", "talk", "メッセージを表示し、送られるまで待ちます。",
            (Parameter("speaker", "text", required=False, description="話している人の名前。空なら、名前の枠を出しません"),
             Parameter("text", "longText", description="表示する文。%名前% と書くと、外部の値に置き換わります")), finishes=True),
    Command("ShowChoices", "talk", "問いかけと選択肢を表示し、選んだもののラベルへ移ります。",
            (Parameter("text", "longText", required=False, description="選択肢と一緒に表示する文。%名前% と書くと、外部の値に置き換わります"),
             Parameter("choices", "choices", (), description="選択肢の文と、選んだときに移るラベル")), finishes=True),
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
                     "default": parameter.default, "description": parameter.description}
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
