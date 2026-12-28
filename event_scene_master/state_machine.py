"""アニメーションステート群の切り替え。SpriteMaster の Animation.json を読み、遷移と通知の時刻を決める。

決まりは、SpriteMaster の「アニメーションステート群仕様書」（documents/15-AnimationStates.md）の第 4 節に従う。
姿勢の計算は motion.py が行う。ここでは、いつ、どのレイヤーで何を再生するかだけを扱う。時刻の単位はフレームとする。
"""

from dataclasses import dataclass, field
import json
import math
from operator import eq, ge, gt, le, lt, ne

FILE = "Animation.json"
ANY = "*"
COMPARE = {"Equal": eq, "NotEqual": ne, "Greater": gt, "GreaterOrEqual": ge, "Less": lt, "LessOrEqual": le}
# 同じ時刻に、1 つのレイヤーで遷移できる回数
REPEAT = 16


class StateError(ValueError):
    """グループ、ステート、パラメータの指定の誤り。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass
class StateData:
    """1 つの素材の切り替え方。lengths は {アニメーション: 尺}、events は {アニメーション: イベントの一覧}。"""

    groups: list = field(default_factory=list)
    lengths: dict = field(default_factory=dict)
    events: dict = field(default_factory=dict)


def read_groups(folder):
    """複合スプライトのフォルダにある、グループの一覧。ファイルがなければ空。"""
    path = folder / FILE
    # 「Animation」という名前の素材では、定義ファイルと同じ名前になる
    if folder.name.casefold() == "animation" or not path.is_file():
        return []
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get("type") != "AnimationStates" or data.get("formatVersion") != 1:
        raise ValueError(f"アニメーションステート群（形式版 1）ではありません: {path}")
    return data["groups"]


def fits(kind, value):
    """パラメータの種類に合う値か。"""
    if kind == "Number":
        return type(value) in (int, float) and math.isfinite(value)
    return type(value) is bool


def _tidy(value):
    """足し算の端数で、イベントや終わりの判定がずれないようにする。"""
    value = round(value, 6)
    return int(value) if value == int(value) else value


@dataclass(frozen=True)
class Motion:
    """レイヤーで始めた再生。animation が None なら、下のレイヤーか元の姿に戻す。"""

    frame: float
    layer: int
    state: str
    animation: str | None
    loop: bool
    blend: int


@dataclass(frozen=True)
class Notice:
    """通過したイベント。"""

    frame: float
    layer: int
    state: str
    name: str
    value: str


class _Layer:
    """1 つのレイヤーの、今のステート。"""

    def __init__(self, data):
        self.data, self.states = data, {item["id"]: item for item in data["states"]}
        self.state = self.passed = None
        # つなぎ終わる時刻、0 フレーム目の時刻、尺
        self.joined = self.origin = self.length = 0
        self.repeated = 0

    @property
    def loop(self):
        return bool(self.state.get("loop"))

    def at(self, now):
        """今の位置と、終わりの時機か。ループの切れ目は、前の周の終わりとして返す。"""
        found = _tidy(now - self.origin)
        if self.loop and self.length and found > 0:
            rest = _tidy(found % self.length)
            return (self.length, True) if rest in (0, self.length) else (rest, False)
        return found, found >= self.length


class Machine:
    """グループの 1 回の再生。log には、Motion と Notice を起きた順に加える。"""

    def __init__(self, data, group, state=None, blend=0):
        self.data = data
        self.group = next((item for item in data.groups if item["id"] == group), None)
        if self.group is None:
            raise StateError("unknown_state_group", f"グループ「{group}」がありません")
        self.kinds = {item["id"]: item for item in self.group.get("parameters", [])}
        self.values = {name: item.get("default", 0 if item["type"] == "Number" else False) for name, item in self.kinds.items()}
        self.now, self.log, self._limits, self._stopped = 0, [], {}, False
        self.layers = [_Layer(item) for item in self.group.get("layers", []) if item["states"]]
        if state:
            self._home(state)
        for layer in self.layers:
            self._enter(layer, state if state in layer.states else layer.data["initial"], blend)
        for layer in self.layers:
            self._notify(layer)

    # --- 操作 ---

    def play(self, state, blend=0):
        """条件と時機を調べずに、ステートへ移る。ほかのレイヤーは変えない。"""
        layer = self._home(state)
        self._enter(layer, state, blend)
        self._notify(layer)

    def set(self, name, value=True):
        """パラメータを変える。遷移は、次の更新の始めに調べる。"""
        if name not in self.kinds:
            raise StateError("unknown_state_parameter", f"トリガー「{name}」が、グループ「{self.group['id']}」にありません")
        kind = self.kinds[name]
        if not fits(kind["type"], value):
            raise StateError("invalid_state_value", f"トリガー「{name}」に使えない値です: {value}")
        self.values[name] = value
        self._limits.pop(name, None)
        if kind["type"] == "Trigger" and value and "holdFrames" in kind:
            self._limits[name] = _tidy(self.now + kind["holdFrames"])

    def update(self, now):
        """時刻 now まで進める。進める幅を変えても、結果は変わらない。"""
        end = _tidy(now)
        self._settle()
        while self.now < end:
            self.now = min([end, *(time for time in self._times() if time > self.now)])
            for layer in self.layers:
                layer.repeated = 0
            for name in [name for name, limit in self._limits.items() if limit <= self.now]:
                self.values[name] = False
                del self._limits[name]
            for layer in self.layers:
                self._notify(layer)
            self._settle()

    @property
    def settled(self):
        """すべてのレイヤーが、パラメータを変えない限り同じ動きを続けるか。"""
        for layer in self.layers:
            if self.now < layer.joined:
                return False
            if layer.state["animation"] is not None and not layer.loop:
                if not layer.at(self.now)[1]:
                    return False
            elif any(self._met(item) and self._comes(layer, item) for item in self._leaving(layer)):
                return False
        return True

    def repeats(self, name):
        """落ち着いた後も、イベントを通過し続けるか。"""
        return any(layer.loop and layer.length and any(item["name"] == name for item in self._events(layer)) for layer in self.layers)

    # --- 計算 ---

    def _home(self, state):
        found = next((layer for layer in self.layers if state in layer.states), None)
        if found is None:
            raise StateError("unknown_state", f"ステート「{state}」が、グループ「{self.group['id']}」にありません")
        return found

    def _events(self, layer):
        return self.data.events.get(layer.state["animation"], ())

    def _marker(self, layer, transition):
        """イベントから移れるようになるフレーム。同じ名前が複数あれば、最初のものを使う。"""
        frame = min((item["frame"] for item in self._events(layer) if item["name"] == transition["marker"]), default=None)
        return None if frame is None else max(0, min(layer.length, frame + transition.get("offset", 0)))

    def _leaving(self, layer):
        """今のステートから使う遷移。「どのステートからでも」を先に調べる。"""
        name = layer.state["id"]
        found = [item for item in layer.data["transitions"] if item["from"] == name or item["from"] == ANY and item["to"] != name]
        return sorted(found, key=lambda item: item["from"] != ANY)

    def _enter(self, layer, name, blend):
        layer.state = layer.states[name]
        animation = layer.state["animation"]
        if animation is None:
            blend = max(0, blend)
        elif animation not in self.data.lengths:
            raise StateError("unknown_animation", f"ステート「{name}」のアニメーション「{animation}」がありません")
        layer.length = self.data.lengths.get(animation, 0)
        layer.joined, layer.origin = _tidy(self.now + abs(blend)), _tidy(self.now + max(0, -blend))
        layer.passed = None
        self.log.append(Motion(self.now, layer.data["layer"], name, animation, layer.loop, blend))

    def _notify(self, layer):
        if layer.passed == self.now:
            return
        layer.passed = self.now
        at, end = layer.at(self.now)
        items = self._events(layer)
        found = [item for item in items if item["frame"] == at]
        if layer.loop and layer.length and end:
            found += [item for item in items if item["frame"] == 0]
        for item in found:
            for signal in layer.state.get("signals", []):
                if signal["marker"] == item["name"]:
                    self.set(signal["parameter"])
            self.log.append(Notice(self.now, layer.data["layer"], layer.state["id"], item["name"], item.get("value", "")))

    def _met(self, transition):
        for item in transition.get("conditions", []):
            value = self.values[item["parameter"]]
            if not (COMPARE[item["compare"]](value, item["value"]) if "compare" in item else value == item.get("value", True)):
                return False
        return True

    def _comes(self, layer, transition):
        """今のステートを続ければ、遷移の時機が来るか。"""
        return transition["when"] != "Marker" or self._marker(layer, transition) is not None

    def _open(self, layer, transition):
        if transition["when"] == "Immediate":
            return True
        if layer.state["animation"] is None:
            return transition["when"] == "End"
        at, end = layer.at(self.now)
        if transition["when"] == "End":
            return end
        frame = self._marker(layer, transition)
        return frame is not None and at >= frame

    def _settle(self):
        """今の時刻で使える遷移を、なくなるまで行う。どのレイヤーも、同じパラメータの値で調べる。"""
        while True:
            chosen = []
            for layer in self.layers:
                found = next((item for item in self._leaving(layer) if self._open(layer, item) and self._met(item)), None)
                if found is not None:
                    if layer.repeated >= REPEAT:
                        raise StateError("endless_transition", f"グループ「{self.group['id']}」のレイヤー {layer.data['layer']} で、"
                                                               "同じ時刻の遷移が終わりません。条件を見直してください")
                    chosen.append((layer, found))
            if not chosen:
                return
            for _, found in chosen:
                for item in found.get("conditions", []):
                    if self.kinds[item["parameter"]]["type"] == "Trigger":
                        self.values[item["parameter"]] = False
                        self._limits.pop(item["parameter"], None)
            for layer, found in chosen:
                self._enter(layer, found["to"], found.get("blend", 0))
                layer.repeated += 1
            for layer, _ in chosen:
                self._notify(layer)

    def _times(self):
        """次に何かが起きる時刻の候補。"""
        yield from self._limits.values()
        for layer in self.layers:
            yield layer.joined
            if layer.state["animation"] is None:
                continue
            frames = {0, layer.length, *(item["frame"] for item in self._events(layer))}
            frames |= {self._marker(layer, item) for item in self._leaving(layer) if item["when"] == "Marker"} - {None}
            lap = max(0, int((self.now - layer.origin) // layer.length)) if layer.loop and layer.length else 0
            for start in (lap, lap + 1) if layer.loop else (0,):
                yield from (_tidy(layer.origin + start * layer.length + frame) for frame in frames)
