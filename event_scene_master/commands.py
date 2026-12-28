"""イベント命令の定義。編集画面、検証、名称変換、CLI の説明は、すべてこの定義から作る。

命令を増やすときは、ここへ定義を加え、runtime.py に同じ名前の処理を加える。
"""

from dataclasses import dataclass, replace
from types import MappingProxyType

from .easing import EASES
from .variables import COMPARISONS, NOT_NUMBER, OPERATIONS, ORDERED, number

CATEGORIES = MappingProxyType({
    "flow": "待ち", "control": "制御", "variable": "変数", "sprite": "スプライト", "sound": "音声", "screen": "画面", "talk": "会話",
})
# 項目ごとの値の範囲。(最小, 最大, 小数の桁数, 単位)。position だけは横と縦の 2 つを持つ。
TWEEN_PROPERTIES = MappingProxyType({
    "position": (-9999, 9999, 0, "px"), "rotation": (-36000, 36000, 1, "度"),
    "scale": (0, 100, 3, ""), "alpha": (0, 1, 3, ""),
})
TWEEN_DEFAULTS = MappingProxyType({"position": [0, 0], "scale": 1, "rotation": 0, "alpha": 1})
# 命令の動き方。(名前, 説明)。表のアイコンと TIPS、CLI の説明に使う
TIMINGS = MappingProxyType({
    "parallel": ("続けて動く・「待機」で待つ",
                 "すぐ次の行へ進み、並行して動き続けます。「待機」（WaitAll）は、これが終わるまで待ちます。"),
    "background": ("続けて動く・「待機」で待たない",
                   "すぐ次の行へ進み、並行して動き続けます。「待機」（WaitAll）は、これが終わるのを待ちません。"),
    "instant": ("その場で終わる", "その場で実行して、すぐ次の行へ進みます。後のフレームに、動きは残りません。"),
    "blocking": ("終わるまで止まる", "時間、並行して動いているもの、プレイヤーの操作などを待ち、終わるまで次の行へ進みません。"),
    "control": ("進む先を決める", "次に実行する行を決めます。その場で終わり、動きは残りません。"),
})
# 選択肢の値を、表の要約で示す記号
SYMBOLS = MappingProxyType({**COMPARISONS, **OPERATIONS})
# なくした命令と、代わりの書き方
RETIRED = MappingProxyType({"Goto": "「Goto」は廃止しました。「もし」（If）、「繰り返す」（For）、「条件の間繰り返す」（While）で書き直してください"})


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
    # 負の値のときに、表の要約に添える説明
    negative: str = ""
    options: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    # 変数の値を変える項目
    writes: bool = False
    # この名前の項目が空なら、使わない項目
    needs: str = ""
    # 既定値のままでも、表の要約に出す
    always_shown: bool = False
    description: str = ""


@dataclass(frozen=True)
class Command:
    """命令。timing は動き方（TIMINGS）。parallel は、入力値によって background か instant に変わる（timing_of）。"""

    id: str
    category: str
    description: str
    parameters: tuple[Parameter, ...] = ()
    timing: str = "instant"
    # 同じ対象が実行中のとき: none（起こらない）、stack（重ねる）、replace（置き換え）
    overlap: str = "none"
    # 0 なら、その場で終わる秒数の項目
    length: str = ""
    # 真なら、終わらずに繰り返す項目
    endless: str = ""
    # どれか 1 つは値を決める項目
    any_of: tuple[str, ...] = ()
    # 範囲での役割: open（始まり）、middle（途中の分かれ目）、close（終わり）、inside（範囲の中だけで使う）
    block: str = ""
    # open では終わりの命令。ほかでは、使える範囲の始まりの命令
    partners: tuple[str, ...] = ()
    # 範囲の最後の分かれ目
    final: bool = False
    # 表の要約の並び。[(前に添える文字, 項目名)]
    phrase: tuple[tuple[str, str], ...] = ()
    # 項目どうしの関係を調べる。{項目名: 値} から [(項目名, 問題)] を返す
    check: object = None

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


def _shown(kind, label):
    """画面に置く命令の項目。"""
    return (
        _asset(kind, f"表示する{label}"),
        Parameter("instance", "newInstance", description="表示するものに付ける名前。後の行で、動かす対象や消す対象として選びます"),
        _number("x", 0, -9999, 9999, 0, "px", description="横の位置。右が正です"),
        _number("y", 0, -9999, 9999, 0, "px", description="縦の位置。上が正です"),
        _number("scale", 1, 0, 100, 3, description="拡大率。1 で元の大きさです"),
        _number("rotation", 0, -36000, 36000, 1, "度", description="回転する角度"),
        _number("alpha", 1, 0, 1, 3, description="不透明度。0 で見えなくなります"),
        Parameter("flip", "bool", False, description="左右を反対にして表示します"),
        _number("priority", 0, -10000, 10000, 1, description="重なる順。大きいほど手前に表示します"))


# 対象のインスタンス。kinds は、使える素材の種別で、空ならどれでもよい
_ANY_INSTANCE = Parameter("instance", "instance", description="対象のインスタンス。「スプライト追加」（AddSprite）か「パーティクル追加」（AddParticle）で付けた名前です")
_INSTANCE = replace(_ANY_INSTANCE, kinds=("sprite",), description="対象のインスタンス。「スプライト追加」（AddSprite）で付けた名前です")
_PARTICLE = replace(_ANY_INSTANCE, kinds=("particle",), description="対象のインスタンス。「パーティクル追加」（AddParticle）で付けた名前です")
# 続けて動く命令の項目。「待機」が終わりを待つかを、行ごとに決める
_AWAITED = Parameter("awaited", "bool", True, description="「待機」（WaitAll）で、これが終わるまで待ちます。外すと、終わる前でも先へ進みます")
_NOT_AWAITED = replace(_AWAITED, default=False)
_LAYER = _number("layer", 0, 0, 15, description="同時に再生するためのレイヤー。1 つに 1 つだけ再生し、同じ項目を動かすときは大きい番号を優先します")
# 変数か固定値の比較。右側は、固定値か変数を選べる
_COMPARED = "比べる値。固定値か、変数の今の値を使います"


def _operand(name, default, description, **options):
    return Parameter(name, "operand", MappingProxyType({"value": default}), always_shown=True, description=description, **options)


def _condition(required=True):
    needs = {} if required else {"needs": "variable"}
    return (
        Parameter("variable", "variable", required=required,
                  description="調べる変数" + ("" if required else "。空にすると、条件なしで、いつも実行します")),
        replace(_choice("comparison", COMPARISONS, "equal", "比べ方。大きいか小さいかは、数値だけを比べられます"), **needs),
        _operand("value", "", _COMPARED, **needs))


def _fixed(item):
    """固定値の文字列。変数なら None。"""
    return item.get("value")


def _check_condition(found):
    fixed = _fixed(found["value"])
    if found["variable"] and found["comparison"] in ORDERED and fixed is not None and number(fixed) is None:
        yield "value", NOT_NUMBER


def _check_numbers(found, *names):
    for name in names:
        if (fixed := _fixed(found[name])) is not None and number(fixed) is None:
            yield name, NOT_NUMBER


def _zero(item):
    return number(_fixed(item)) == 0


def _check_calculation(found):
    yield from _check_numbers(found, "value")
    if found["operation"] == "divide" and _zero(found["value"]):
        yield "value", "0 では割れません"


def _check_repeat(found):
    yield from _check_numbers(found, "from", "to", "step")
    if _zero(found["step"]):
        yield "step", "0 以外を指定してください"


_STYLE = _number("style", 0, 0, 3, description="{}のスタイルの番号。プレビューでの位置と見た目は「HUD の編集…」で決めます。ゲームでの形は、ゲームの側で決めます")


def _style(label, **options):
    return replace(_STYLE, description=_STYLE.description.format(label), **options)


_COMPARE = (("", "variable"), ("", "comparison"), ("", "value"))
_LOOPS = ("For", "While")
_VOLUME = _number("volume", 1, 0, 1, 2, description="音量。1 で素材のままの大きさです")

COMMANDS = MappingProxyType({command.id: command for command in (
    Command("Wait", "flow", "指定した秒数だけ止まります。Tween などは続きます。",
            (_seconds("duration", 1, "止まる時間", always_shown=True),), timing="blocking"),
    Command("WaitAll", "flow", "並行して動いているもののうち、「待機」で待つと決めたものが、すべて終わるまで待ちます。", timing="blocking"),
    Command("If", "control", "条件に合うときだけ、範囲の中を実行します。合わなければ、次の「そうでなく、もし」（ElseIf）、「そうでなければ」（Else）、「もしの終わり」（EndIf）へ移ります。",
            _condition(), timing="control", block="open", partners=("EndIf",), phrase=_COMPARE, check=_check_condition),
    Command("ElseIf", "control", "前の条件がどれも合わなかったときに、別の条件を調べます。いくつでも置けます。",
            _condition(), timing="control", block="middle", partners=("If",), phrase=_COMPARE, check=_check_condition),
    Command("Else", "control", "前の条件がどれも合わなかったときに実行します。", timing="control", block="middle", partners=("If",), final=True),
    Command("EndIf", "control", "「もし」（If）の範囲の終わりです。", timing="control", block="close", partners=("If",)),
    Command("For", "control", "変数の値を開始から終了まで変えながら、範囲の中を繰り返します。終了の値も含みます。", (
        Parameter("variable", "variable", writes=True, description="回ごとに値が変わる変数。なければ作ります"),
        _operand("from", "1", "最初の値"), _operand("to", "3", "最後の値。この値の回も実行します"),
        _operand("step", "1", "1 回ごとに足す値。減らすときは、マイナスにします")),
        timing="control", block="open", partners=("EndFor",), check=_check_repeat,
        phrase=(("", "variable"), ("=", "from"), ("から", "to"), ("増分", "step"))),
    Command("EndFor", "control", "「繰り返す」（For）の範囲の終わりです。変数に増分を足し、終了の値までなら、次の回へ戻ります。",
            timing="control", block="close", partners=("For",)),
    Command("While", "control", "条件に合う間、範囲の中を繰り返します。条件は、回ごとに、始める前に調べます。",
            _condition(), timing="control", block="open", partners=("EndWhile",), phrase=_COMPARE, check=_check_condition),
    Command("EndWhile", "control", "「条件の間繰り返す」（While）の範囲の終わりです。始まりへ戻り、条件を調べ直します。",
            timing="control", block="close", partners=("While",)),
    Command("Break", "control", "繰り返しをやめて、範囲の次へ進みます。条件を付けると、合うときだけやめます。",
            _condition(False), timing="control", block="inside", partners=_LOOPS, phrase=_COMPARE, check=_check_condition),
    Command("Continue", "control", "この回の残りを飛ばして、次の回へ進みます。条件を付けると、合うときだけ飛ばします。",
            _condition(False), timing="control", block="inside", partners=_LOOPS, phrase=_COMPARE, check=_check_condition),
    Command("Jump", "control", "別のスクリプトへ移ります。元の位置へは戻りません。", (Parameter("script", "script", description="移る先のスクリプト"),), timing="control"),
    Command("Call", "control", "別のスクリプトを実行し、終わると次の行へ戻ります。", (Parameter("script", "script", description="呼び出すスクリプト"),), timing="control"),
    Command("Return", "control", "「呼ぶ」（Call）で呼ばれた位置へ戻ります。呼ばれていなければ、イベントを終えます。", timing="control"),
    Command("SetVariable", "variable", "変数に値を入れます。変数がなければ作ります。",
            (Parameter("variable", "variable", writes=True, description="値を入れる変数。新しい名前を書くと、このイベントの間だけ使う変数になります"),
             _operand("value", "", "入れる値。固定値か、変数の今の値を使います")), phrase=(("", "variable"), ("←", "value"))),
    Command("CalculateVariable", "variable", "変数の今の値で計算し、結果を同じ変数に入れます。変数がなければ、0 として計算します。", (
        Parameter("variable", "variable", writes=True, description="計算して、結果を入れる変数。値は数値でなければなりません"),
        _choice("operation", OPERATIONS, "add", "計算の種類"),
        _operand("value", "1", "計算に使う値。数値の固定値か、変数の今の値を使います"),
        Parameter("truncate", "bool", False, description="結果の小数を、0 に近いほうへ切り捨てて、整数にします。外すと、小数 6 桁に四捨五入します")),
        phrase=(("", "variable"), ("←", "variable"), ("", "operation"), ("", "value")), check=_check_calculation),
    Command("AddSprite", "sprite", "複合スプライトに名前を付けて表示します。", _shown("sprite", "複合スプライト")),
    Command("RemoveSprite", "sprite", "インスタンスを消します。再生中の動きも止まり、残っている粒子も消えます。", (_ANY_INSTANCE,)),
    Command("PlayAnimation", "sprite", "アニメーションを再生します。レイヤーを分けると、同時に再生できます。",
            (_INSTANCE, Parameter("animation", "animation", description="再生するアニメーション。素材が持っているものから選びます"),
             Parameter("loop", "bool", False, description="繰り返し再生します。「待機」（WaitAll）では終わりを待ちません"),
             _LAYER, _number("blend", 0, -600, 600, 0, "フレーム", negative="遅らせてつなぐ",
                             description="今の姿からなめらかにつなぐ長さ。60 で 1 秒、0 ですぐに切り替えます。"
                                         "マイナスにすると、つなぎ終わってから再生を始めます"), _AWAITED),
            timing="parallel", endless="loop", overlap="replace"),
    Command("StopAnimation", "sprite", "レイヤーのアニメーションを止め、下のレイヤーか元の姿に戻します。",
            (_INSTANCE, _LAYER, _number("blend", 0, 0, 600, 0, "フレーム", description="元の姿になめらかに戻す長さ。60 で 1 秒、0 ですぐに戻します"),
             _AWAITED), timing="parallel", length="blend", overlap="replace"),
    Command("PlayState", "sprite", "SpriteMaster で作った切り替え方（アニメーションステート）で再生します。条件に応じて、次の動きへ自動で移ります。",
            (_INSTANCE, Parameter("group", "stateGroup", description="使うグループ。素材が持っているものから選びます"),
             Parameter("state", "state", required=False,
                       description="始めるステート。同じグループを再生中なら、このステートを含むレイヤーだけを移します"),
             _number("blend", 0, -600, 600, 0, "フレーム", negative="遅らせてつなぐ",
                     description="今の姿からなめらかにつなぐ長さ。60 で 1 秒、0 ですぐに切り替えます。"
                                 "マイナスにすると、つなぎ終わってから再生を始めます"),
             replace(_AWAITED, description="「待機」（WaitAll）で、動きが落ち着くまで待ちます。ループする動きに移れば、そこで落ち着いたとみなします")),
            timing="parallel", overlap="replace"),
    Command("SetParameter", "sprite", "「ステート再生」（PlayState）で再生中の、切り替えの条件に使うステート変数の値を変えます。「変数に代入」（SetVariable）で扱う変数とは別です。", (
        _INSTANCE, Parameter("parameter", "stateParameter", description="変えるステート変数。再生中のグループにあるものを選びます"),
        Parameter("value", "stateValue", True, always_shown=True, description="新しい値。種類が「1 回だけオン」のものは、「オン」にすると、切り替えに使われたときに自動でオフに戻ります"),
        replace(_AWAITED, description="「待機」（WaitAll）で、この変更による動きが落ち着くまで待ちます")),
        timing="parallel", overlap="replace"),
    Command("WaitEvent", "sprite", "「ステート再生」（PlayState）の動きが、アニメーションのイベントを通過するまで待ちます。",
            (_INSTANCE, Parameter("event", "animationEvent", description="待つイベント。アニメーションに付けた名前から選びます")), timing="blocking"),
    Command("Tween", "sprite", "位置、回転、拡大率、不透明度を、時間をかけて変えます。選んだ項目を、すべて同時に動かします。", (
        _ANY_INSTANCE,
        *(Parameter(name, "tween", None, required=False, description=text) for name, text in (
            ("position", "位置を動かします。右と上が正です"), ("rotation", "回転する角度を変えます"),
            ("scale", "拡大率を変えます。1 で元の大きさです"), ("alpha", "不透明度を変えます。0 で見えなくなります"))),
        _seconds("duration", 0.5, "変わり終わるまでの時間。選んだ項目に共通です", always_shown=True),
        Parameter("ease", "choice", "Linear", options=EASES,
                  description="変わり方の速さの変化。選んだ項目に共通です。In は始まり、Out は終わりが緩やかです"), _AWAITED),
        timing="parallel", length="duration", overlap="replace", any_of=tuple(TWEEN_PROPERTIES)),
    Command("AddParticle", "sprite", "パーティクルに名前を付けて置きます。「パーティクル再生」（PlayParticle）を実行するまで、何も出ません。",
            _shown("particle", "パーティクル")),
    Command("PlayParticle", "sprite", "パーティクルの挙動を始めます。前の挙動は粒子を出すのをやめ、出ている粒子は寿命まで残ります。",
            (_PARTICLE, Parameter("behavior", "behavior", description="始める挙動。素材が持っているものから選びます。繰り返すかは、素材の設定に従います"),
             replace(_AWAITED, description="「待機」（WaitAll）で、最後の粒子が消えるまで待ちます。繰り返す挙動は待ちません")),
            timing="parallel", overlap="replace"),
    Command("StopParticle", "sprite", "粒子を出すのをやめます。出ている粒子は寿命まで残ります。すぐに消すときは「スプライト消去」（RemoveSprite）を使います。",
            (_PARTICLE, replace(_NOT_AWAITED, description="「待機」（WaitAll）で、残っている粒子がすべて消えるまで待ちます")),
            timing="parallel", overlap="replace"),
    Command("PlayBgm", "sound", "BGM を繰り返し再生します。前の BGM は止まります。",
            (_asset("bgm", "再生する BGM"), _VOLUME, _seconds("fadeIn", 0, "音量が上がりきるまでの時間")),
            timing="background", overlap="replace"),
    Command("StopBgm", "sound", "BGM を止めます。", (_seconds("fadeOut", 0, "音が消えるまでの時間"), _NOT_AWAITED),
            timing="parallel", length="fadeOut", overlap="replace"),
    Command("PlaySe", "sound", "SE を 1 回再生します。ほかの SE に重なります。",
            (_asset("se", "再生する SE"), _VOLUME,
             _number("pitch", 1, 0.1, 4, 2, description="音の高さと速さ。1 で元のままです"),
             _number("pan", 0, -1, 1, 2, description="左右の位置。-1 で左、1 で右から聞こえます"), _NOT_AWAITED),
            timing="parallel", overlap="stack"),
    Command("ScreenEffect", "screen", "登録した画面演出で、画面全体を隠すか見せます。",
            (Parameter("effect", "effect", description="使う画面演出。「画面演出…」で作ったものから選びます"),
             _choice("direction", ("hide", "show"), "hide", "画面を隠すか、隠した画面を見せるか"), _AWAITED),
            timing="parallel", overlap="replace"),
    Command("ShowMessage", "talk", "メッセージを表示し、送られるまで待ちます。",
            (Parameter("speaker", "text", required=False, description="話している人の名前。空なら、名前の枠を出しません"),
             Parameter("text", "longText", description="表示する文。{名前} と書くと、変数の値に置き換わります"),
             _style("メッセージウィンドウ")), timing="blocking"),
    Command("ShowChoices", "talk", "問いかけと選択肢を表示し、選んだものの番号を変数に入れます。番号は、上から 1、2、3 です。",
            (Parameter("text", "longText", required=False, description="選択肢と一緒に表示する文。{名前} と書くと、変数の値に置き換わります"),
             Parameter("choices", "choices", (), description="選択肢の文。{名前} も使えます"),
             Parameter("result", "variable", writes=True, description="選んだ番号を入れる変数。後の行の「もし」（If）で分けます"),
             _style("選択肢"), _style("文を表示するメッセージウィンドウ", name="messageStyle", needs="text")), timing="blocking"),
)})


def value(row, parameter):
    """行の入力値。省略されていれば既定値。"""
    found = row["parameters"].get(parameter.name, parameter.default)
    return list(found) if isinstance(found, tuple) else dict(found) if isinstance(found, MappingProxyType) else found


def unused(row, parameter):
    """ほかの項目が空のため、使わない項目か。"""
    return bool(parameter.needs) and row["parameters"].get(parameter.needs, "") in (None, "")


def values(row):
    """知っている命令の、既定値を補った入力値。"""
    return {parameter.name: value(row, parameter) for parameter in COMMANDS[row["command"]].parameters}


def tween_text(name, item):
    """Tween の 1 項目の要約。開始値があれば「開始値 → 終了値」とする。"""
    if not isinstance(item, dict):
        return str(item)
    unit = TWEEN_PROPERTIES[name][3]
    texts = [", ".join(map(str, part)) if isinstance(part, list) else str(part)
             for part in (item.get("from"), item.get("to")) if part is not None]
    return " → ".join(texts) + (f" {unit}" if unit else "")


def can_be_awaited(row, repeats=False):
    """「待機」で待つかどうかを選べる行か。終わらないものと、その場で終わるものは選べない。

    repeats は、使う素材が終わらずに繰り返すか（Checker.repeats）。
    """
    command = COMMANDS[row["command"]]
    found = values(row)
    return (command.timing == "parallel" and not repeats and not (command.endless and found[command.endless])
            and not (command.length and found[command.length] == 0))


def timing_of(row, repeats=False):
    """行の動き方。TIMINGS のどれかを返す。知らない命令では空とする。repeats は can_be_awaited と同じ。"""
    command = COMMANDS.get(row["command"])
    if command is None or command.timing != "parallel":
        return command.timing if command else ""
    if command.length and values(row)[command.length] == 0:
        return "instant"
    return "parallel" if can_be_awaited(row, repeats) and values(row)["awaited"] else "background"


def describe():
    """CLI で AI に示す命令の一覧。"""
    result = []
    for command in COMMANDS.values():
        item = {key: found for key, found in vars(command).items() if key not in ("parameters", "check", "phrase")}
        item["parameters"] = []
        for parameter in command.parameters:
            shown = {"name": parameter.name, "type": parameter.type, "required": parameter.required,
                     "default": value({"parameters": {}}, parameter), "description": parameter.description}
            if parameter.type == "number":
                shown.update(minimum=parameter.minimum, maximum=parameter.maximum, decimals=parameter.decimals)
            if parameter.type == "operand":
                shown["value"] = '固定値は {"value": "10"}、変数は {"variable": "名前"}。固定値は、数値も文字列で書く'
            if parameter.type == "choices":
                shown["value"] = '[{"text": "選択肢の文"}]'
            for key in ("unit", "negative", "options", "kinds", "writes", "needs"):
                if getattr(parameter, key):
                    shown[key] = getattr(parameter, key)
            if parameter.type == "tween":
                shown.update(zip(("minimum", "maximum", "decimals", "unit"), TWEEN_PROPERTIES[parameter.name]))
                item_text = "[横, 縦]" if parameter.name == "position" else "数値"
                shown["value"] = f'{{"to": {item_text}, "from": {item_text}}}。動かさない項目は省く。from を省くと、実行したときの値から始める'
            item["parameters"].append(shown)
        result.append(item)
    timings = {name: f"{label}。{text}" for name, (label, text) in TIMINGS.items()}
    return {"timings": timings, "commands": result}
