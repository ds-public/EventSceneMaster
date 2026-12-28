"""複合スプライトのアニメーションの重ね方とつなぎ方。時刻だけから値を決めるため、どの順に調べても同じ結果になる。

決まりは documents/07-AnimationPlayback.md に示す。ゲームの再生ランタイムも、同じ決まりで作る。
"""

from bisect import bisect_right
from dataclasses import dataclass

from .easing import ease
from .script import rgba

FPS = 60
LAYERS = 16
# つなぐ途中で次を始めることを繰り返したときに、さかのぼる数
CHAIN = 8
# つなぐ間に補間する項目。ほかは一度に切り替える
BLENDED = {"position", "rotation", "scale", "color"}
_CONTINUOUS = BLENDED | {"size"}


def _key_value(prop, key):
    if prop in {"position", "size"}:
        return {axis: key[axis] for axis in ("x", "y") if axis in key} if prop == "position" else {
            axis: key[axis] for axis in ("width", "height")}
    return key["value"]


def _between(prop, start, end, rate):
    if prop == "color":
        channels = [round(max(0, min(255, a + (b - a) * rate))) for a, b in zip(rgba(start), rgba(end))]
        return f"#{channels[3]:02X}{channels[0]:02X}{channels[1]:02X}{channels[2]:02X}"
    if isinstance(start, dict):
        values = {axis: value + (end.get(axis, value) - value) * rate for axis, value in start.items()}
        return {axis: max(0, value) for axis, value in values.items()} if prop == "size" else values
    return max(0, start + (end - start) * rate)


def sample(prop, keys, initial, frame):
    """1 つの項目のキーから、frame での値を求める。"""
    index = bisect_right(keys, frame, key=lambda key: key["frame"])
    prior = keys[index - 1] if index else None
    start = _key_value(prop, prior) if prior is not None else initial
    time = prior["frame"] if prior is not None else 0
    if index == len(keys) or prop not in _CONTINUOUS or frame == time:
        return start
    key = keys[index]
    end = _key_value(prop, key)
    factor = ease(key.get("ease", "Step" if prop == "size" else "Linear"),
                  (frame - time) / (key["frame"] - time))
    if prop == "rotation":
        delta = end - start
        direction = key.get("direction", 0)
        if direction:
            delta = direction * (360 * (abs(delta) // 360) + (delta * direction) % 360)
        elif 180 < abs(delta) < 360:
            delta -= 360 if delta > 0 else -360
        return start + delta * factor
    return _between(prop, start, end, factor)


def blend(prop, start, end, rate):
    """つなぐ途中の値。回転は、何周していても近いほうへ回す。"""
    if prop == "rotation":
        return start + ((end - start + 180) % 360 - 180) * rate
    return _between(prop, start, end, rate)


def span(blend_frames, duration):
    """再生を指示してから、遅れ、つなぎ、アニメーションのすべてが終わるまでの秒数。"""
    seconds = abs(blend_frames) / FPS
    return seconds + duration if blend_frames < 0 else max(seconds, duration)


@dataclass
class Clip:
    """1 つのレイヤーでの再生。animation が None なら、レイヤーを空に戻す途中を表す。

    blend が正なら、始めながら previous からつなぐ。負なら、その分だけ始まりを遅らせ、その間につなぐ。
    """

    animation: str | None
    started: float
    loop: bool = False
    blend: int = 0
    previous: "Clip | None" = None

    @property
    def delay(self):
        return max(0, -self.blend) / FPS

    def rate(self, now):
        """つなぎの進み具合。0 から 1。"""
        # 秒をフレームに直すときの端数で、終わりの判定がずれないようにする
        return min(1, max(0, round((now - self.started) * FPS, 6) / abs(self.blend))) if self.blend else 1


class Motions:
    """1 つの複合スプライトで再生しているアニメーション。animations は {ID: (尺のフレーム数, {要素の ID: トラック})}。"""

    def __init__(self, animations):
        self.animations = animations
        self.layers = {}

    def play(self, layer, animation, loop, blend, now):
        """レイヤーで再生を始める。ほかのレイヤーで同じものを再生していれば、こちらへ移す。"""
        other = next((key for key, clip in self.layers.items() if clip.animation == animation and key != layer), None)
        moved = self.layers.pop(other, None)
        previous = self.layers.get(layer) or moved
        self.layers[layer] = Clip(animation, now, loop, blend, self._kept(previous, now) if blend else None)

    def stop(self, layer, blend, now):
        """レイヤーを空にし、下のレイヤーか基本姿勢の値へ戻す。"""
        previous = self.layers.pop(layer, None)
        if previous is not None and blend:
            self.layers[layer] = Clip(None, now, False, blend, self._kept(previous, now))

    @staticmethod
    def _kept(clip, now):
        """つなぎ終えたものと、さかのぼる数を超えたものを除く。"""
        item, count = clip, 1
        while item is not None:
            if item.rate(now) == 1 or count == CHAIN:
                item.previous = None
            # 遅らせている間の前のものは、指示した時刻で止まっている
            now = item.started if item.blend < 0 else now
            item, count = item.previous, count + 1
        return clip

    def finish(self):
        """すべてが終わる時刻。繰り返すものがあれば None。"""
        ends = [0]
        for clip in self.layers.values():
            if clip.loop and self.animations[clip.animation][0]:
                return None
            ends.append(clip.started + span(clip.blend, self.animations[clip.animation][0] / FPS if clip.animation else 0))
        return max(ends)

    def frame(self, clip, now):
        """アニメーションの中のフレーム。"""
        length = self.animations[clip.animation][0]
        found = max(0, round((now - clip.started - clip.delay) * FPS, 6))
        return found % length if clip.loop and length else min(found, length)

    def pose(self, element, base, now):
        """要素の、すべてのレイヤーを重ねた値。番号の大きいレイヤーを優先する。"""
        found = dict(base)
        for _, clip in sorted(self.layers.items()):
            fields, item, time = {}, clip, now
            while item is not None:
                fields.update(dict.fromkeys(self._tracks(item, element)))
                before = item.previous if item.rate(time) < 1 else None
                item, time = before, item.started if item.blend < 0 else time
            found.update({field: self._value(clip, element, field, base.get(field), found.get(field), now) for field in fields})
        return found

    def _tracks(self, clip, element):
        tracks = self.animations[clip.animation][1].get(element, {}) if clip.animation else {}
        return {field: keys for field, keys in tracks.items() if field != "elementId" and keys}

    def _value(self, clip, element, field, initial, lower, now):
        """lower は、下のレイヤーまでの値。アニメーションが動かさない項目は、これを使う。"""
        if clip is None:
            return lower
        keys = self._tracks(clip, element).get(field)
        own = sample(field, keys, initial, self.frame(clip, now)) if keys else lower
        rate = clip.rate(now)
        if rate == 1 or field not in BLENDED and clip.blend > 0:
            return own
        # 遅らせる場合は、前のものを、指示した時刻で止めておく
        before = self._value(clip.previous, element, field, initial, lower, clip.started if clip.blend < 0 else now)
        return blend(field, before, own, rate) if field in BLENDED else before
