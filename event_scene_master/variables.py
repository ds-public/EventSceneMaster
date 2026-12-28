"""変数の値の決まり。値はすべて文字列で持ち、計算と大小の比較のときだけ、10 進数として読む。

ゲームの再生ランタイムも、同じ結果になるように作る。決まりは documents/08-Variables.md に示す。
"""

from decimal import ROUND_DOWN, ROUND_HALF_UP, Context, Decimal, localcontext
import re

# 整数部と小数部の桁数の上限
INTEGERS, DECIMALS = 12, 6
_NUMBER = re.compile(rf"[+-]?[0-9]{{1,{INTEGERS}}}(\.[0-9]{{1,{DECIMALS}}})?")
# 文の中の {名前}。{{ は {、}} は } を表す。残りの { と } は、対応の合わないもの
_NAMES = re.compile(r"\{\{|\}\}|\{([^{}\r\n]*)\}|[{}]")
# 形式版 5 までの %名前% と %%。もとからある { と } も拾う
_OLD_NAMES = re.compile(r"%%|%([^%\r\n]+)%|[{}]")
_WIDE = str.maketrans("{}:", "｛｝：")
# 途中で丸めないための桁数
_PRECISION = 60
COMPARISONS = {"equal": "=", "notEqual": "≠", "greater": ">", "greaterOrEqual": "≧", "less": "<", "lessOrEqual": "≦"}
OPERATIONS = {"add": "+", "subtract": "−", "multiply": "×", "divide": "÷"}
# 数値でなければ使えない比較
ORDERED = {"greater", "greaterOrEqual", "less", "lessOrEqual"}
NOT_NUMBER = f"半角の数字で、整数 {INTEGERS} 桁、小数 {DECIMALS} 桁までの数値を指定してください"


class ValueProblem(ValueError):
    """計算か比較ができない値。"""


def valid_name(name):
    return isinstance(name, str) and bool(name.strip()) and not re.search(r"[{}:\r\n]", name)


def number(text):
    """数値とみなす文字列なら Decimal、それ以外は None。"""
    return Decimal(text) if isinstance(text, str) and _NUMBER.fullmatch(text) else None


def _need(text):
    found = number(text)
    if found is None:
        raise ValueProblem(f"「{text}」は、数値として扱えません")
    return found


def _written(value, truncate=False):
    """計算の結果を、決めた桁数に丸めて文字列にする。"""
    value = value.quantize(Decimal(1) if truncate else Decimal(1).scaleb(-DECIMALS), ROUND_DOWN if truncate else ROUND_HALF_UP)
    if abs(value) >= 10 ** INTEGERS:
        raise ValueProblem(f"計算の結果が、整数 {INTEGERS} 桁を超えました")
    text = f"{value:f}"
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text == "-0" else text


def calculate(operation, left, right, truncate=False):
    """left と right を計算した結果の文字列。truncate なら、小数を 0 に近いほうへ切り捨てる。"""
    first, second = _need(left), _need(right)
    with localcontext(Context(prec=_PRECISION)):
        match operation:
            case "add":
                found = first + second
            case "subtract":
                found = first - second
            case "multiply":
                found = first * second
            case _:
                if not second:
                    raise ValueProblem("0 では割れません")
                found = first / second
        return _written(found, truncate)


def compare(comparison, left, right):
    """両方が数値なら数値、そうでなければ文字列として比べる。大小は、数値でなければ比べられない。"""
    if comparison in ORDERED:
        left, right = _need(left), _need(right)
    elif None not in (pair := (number(left), number(right))):
        left, right = pair
    match comparison:
        case "equal":
            return left == right
        case "notEqual":
            return left != right
        case "greater":
            return left > right
        case "greaterOrEqual":
            return left >= right
        case "less":
            return left < right
        case _:
            return left <= right


def names_in(text):
    """文の中の {名前} で使う変数の名前。"""
    return [match[1] for match in _NAMES.finditer(text) if match[1] and valid_name(match[1])] if isinstance(text, str) else []


def text_problem(text):
    """文の中の { と } の、書き方の問題。なければ None。"""
    for match in _NAMES.finditer(text):
        if match[0] in ("{", "}"):
            return f"「{match[0]}」に対応するカッコがありません。文字として表示するときは「{match[0] * 2}」と書いてください"
        if match[1] is not None and not valid_name(match[1]):
            return f"「{match[0]}」の中に、変数の名前を書いてください。名前に「:」は使えません"
    return None


def fill(text, read):
    """{名前} を read(名前) に、{{ と }} を { と } に置き換える。入れた値の中は、もう一度置き換えない。"""
    return _NAMES.sub(lambda match: read(match[1]) if match[1] else match[0][0], text)


def rename_in(text, old, new):
    return _NAMES.sub(lambda match: f"{{{new}}}" if match[1] == old else match[0], text)


# --- 以前の記法 ---

def upgraded_name(name):
    """使えなくなった文字を、全角に直した名前。"""
    return name.translate(_WIDE)


def upgraded_text(text):
    """形式版 5 までの %名前% と %% を、今の記法に直す。"""
    def change(match):
        if match[1]:
            return f"{{{upgraded_name(match[1])}}}"
        return "%" if match[0] == "%%" else match[0] * 2
    return _OLD_NAMES.sub(change, text)
