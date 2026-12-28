"""SpriteMaster のパーティクルを、同じ計算で再生する。

乱数、発生、運動の式は、SpriteMaster の「パーティクル仕様書」第 3 章に従う。各粒子の状態は、乱数の値、エミッター、
周期、番号、経過時間だけで決まるため、同じ乱数の値なら同じ動きになる。
"""

from bisect import bisect_left, bisect_right
from collections import namedtuple
from dataclasses import dataclass
from math import atan2, ceil, cos, degrees, exp, floor, hypot, radians, sin, sqrt
from time import time_ns

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QTransform

from .easing import ease
from .motion import sample
from .preview_sprites import DEFAULTS, CompositeSprite, SpriteAsset, snapped
from .runtime import PlaybackError
from .script import rgba

FPS = 60
MAX_PARTICLES = 10000
_MASK = 0xFFFFFFFF
# 乱数の用途番号。変えると、SpriteMaster と動きが変わる
(LIFETIME, PLACE_A, PLACE_B, DIRECTION, SPEED, ROTATION, SPIN, SCALE,
 COLOR, DRAG, RADIAL, TANGENTIAL, START) = range(13)

# 1 粒の描き方。color は RGBA の 0～1
Sprite = namedtuple("Sprite", "image size pivot transform color additive")


def _mix(value, word):
    value = ((value ^ word & _MASK) + 0x9E3779B9) & _MASK
    value ^= value >> 16
    value = value * 0x85EBCA6B & _MASK
    value ^= value >> 13
    value = value * 0xC2B2AE35 & _MASK
    return value ^ value >> 16


def stream(seed, emitter_id):
    """エミッターごとの乱数の元。"""
    code = 0x811C9DC5
    for byte in emitter_id.encode():
        code = (code ^ byte) * 0x01000193 & _MASK
    return _mix(seed, code)


def draw(base, cycle, index, channel):
    return _mix(_mix(_mix(base, cycle), index), channel)


def new_seed():
    now = time_ns()
    return _mix(now & _MASK, now >> 32) & 0x7FFFFFFF


def _over_life(keys, time, start):
    """寿命の割合 time での乗数。最初のキーより前は、時刻 0 に start のキーがあるものとする。"""
    index = bisect_right(keys, time, key=lambda key: key["time"])
    begin, values = (keys[index - 1]["time"], keys[index - 1]["value"]) if index else (0, start)
    if index == len(keys):
        return values
    key = keys[index]
    factor = ease(key.get("ease", "Linear"), (time - begin) / (key["time"] - begin))
    return [a + (b - a) * factor for a, b in zip(values, key["value"])]


def travel(position, velocity, gravity, drag, radial, tangential, ticks, state=None):
    """発生からの刻み数（1/60 秒）での位置と速度。state は前の結果で、続きから計算する。

    (位置, 速度, 次に渡す state) を返す。刻みの間は、前後の値を線形に補う。
    """
    delta = 1 / FPS
    whole, (gx, gy) = floor(ticks), gravity
    fade = exp(-drag * delta)

    def step(x, y, vx, vy):
        ax, ay = gx, gy
        if radial or tangential:
            distance = hypot(x, y)
            if distance >= 1e-6:
                ux, uy = x / distance, y / distance
                ax += radial * ux - tangential * uy
                ay += radial * uy + tangential * ux
        wx, wy = (vx + ax * delta) * fade, (vy + ay * delta) * fade
        return x + (vx + wx) * delta / 2, y + (vy + wy) * delta / 2, wx, wy

    if not (drag or radial or tangential):
        # 加速度が一定で減衰がなければ、刻みごとの計算と同じ値を直接求められる
        time = whole * delta
        now = (position[0] + velocity[0] * time + gx * time * time / 2,
               position[1] + velocity[1] * time + gy * time * time / 2, velocity[0] + gx * time, velocity[1] + gy * time)
    else:
        done, now = state if state is not None and state[0] <= whole else (0, (*position, *velocity))
        for _ in range(whole - done):
            now = step(*now)
        state = whole, now
    rest = ticks - whole
    x, y, vx, vy = (a + (b - a) * rest for a, b in zip(now, step(*now)))
    return (x, y), (vx, vy), state


class _Emitter:
    """1 つのエミッターの発生の予定と、生存中の粒子。"""

    def __init__(self, asset, data, span, loop, seed):
        self.data, self.span, self.loop = data, span, loop
        self.base = stream(seed, data["id"])
        emission = data["emission"]
        self.start, self.rate, self.bursts = emission["startTime"], emission["rate"], emission["bursts"]
        end = span if emission["endTime"] is None else emission["endTime"]
        self.steady = max(0, ceil(min((end - self.start) * self.rate, 1e15) - 1e-9))
        self.life = data["initial"]["lifetime"]["max"]
        self.last = max([self.start + (self.steady - 1) / self.rate if self.steady else 0, *(item["time"] for item in self.bursts)])
        self.element = {**DEFAULTS, **asset.nodes[data["elementId"]]}
        self.scales = [{**key, "value": [key["value"]]} for key in data["scaleOverLife"]]
        self.colors = [{**key, "value": rgba(key["value"])} for key in data["colorOverLife"]]
        self.motion = use = data["animation"]
        if use is not None:
            self.frames, tracks = asset.animations[use["name"]]
            self.track = {name: keys for name, keys in next(iter(tracks.values()), {}).items() if name != "elementId" and keys}
        self.alive = {}
        # 粒子を出すのをやめた時刻
        self.stopped = None

    def births(self, low, high):
        """low より後、high 以前に発生する粒子の (発生時刻, 周期, 番号)。"""
        high = high if self.stopped is None else min(high, self.stopped)
        if high < 0 or not self.steady and not self.bursts:
            return []
        cycles = range(max(0, floor((low - self.last) / self.span)), floor(high / self.span) + 1) if self.loop else (0,)
        found = []
        for cycle in cycles:
            base = cycle * self.span
            if self.steady:
                # 丸め誤差の分だけ広く候補を取り、発生時刻で選び直す
                first = max(0, floor(max((low - base - self.start) * self.rate, -1)) - 1)
                stop = min(self.steady, floor(min((high - base - self.start) * self.rate, 1e15)) + 2)
                self._limit(len(found) + stop - first)
                found += [(birth, cycle, index) for index in range(first, stop)
                          if low < (birth := base + (self.start + index / self.rate)) <= high]
            index = self.steady
            for burst in self.bursts:
                if low < base + burst["time"] <= high:
                    self._limit(len(found) + burst["count"])
                    found += [(base + burst["time"], cycle, index + number) for number in range(burst["count"])]
                index += burst["count"]
        return found

    @staticmethod
    def _limit(count):
        if count > MAX_PARTICLES:
            raise PlaybackError("too_many_particles", f"粒子が多すぎます（上限 {MAX_PARTICLES}）")

    def lifetime(self, cycle, index):
        span = self.data["initial"]["lifetime"]
        return span["min"] + (span["max"] - span["min"]) * draw(self.base, cycle, index, LIFETIME) / 2 ** 32

    def check(self):
        """粒子が多すぎれば、エラーにする。増えきるのは、一度に出す時刻か、出し終わる時刻。"""
        ends = {self.last, *(burst["time"] for burst in self.bursts)}
        base = ceil(self.life / self.span) * self.span if self.loop else 0
        for end in ends:
            self.births(base + end - self.life, base + end)

    def end(self):
        """最後の粒子が消える時刻。繰り返す間は None。"""
        if self.loop and self.stopped is None:
            return None
        last = self.last if self.stopped is None else self.stopped if self.loop else min(self.last, self.stopped)
        return max((birth + self.lifetime(cycle, index) for birth, cycle, index in self.births(last - self.life, last)), default=0)

    def sprites(self, now, origin=None, snap=True):
        """奥から順に、描く粒子。origin は、発生時刻から、画面に残す粒子の置き場所を返す関数。"""
        alive, result = {}, []
        for birth, cycle, index in sorted(self.births(now - self.life, now)):
            particle = self.alive.get((cycle, index)) or _Particle(self, birth, cycle, index)
            age = now - birth
            if 0 <= age < particle.life:
                alive[cycle, index] = particle
                sprite = particle.sprite(self, age, snap)
                if origin is not None and particle.outer is None:
                    particle.outer = origin(birth)
                if sprite is not None:
                    result.append(sprite if origin is None else sprite._replace(transform=sprite.transform * particle.outer))
        self.alive = alive
        return result


class _Particle:
    """乱数で決まる値と、運動の途中の状態。"""

    def __init__(self, emitter, birth, cycle, index):
        data, base = emitter.data, _mix(_mix(emitter.base, cycle), index)
        initial, forces = data["initial"], data["forces"]

        def pick(channel, span=None):
            unit = _mix(base, channel) / 2 ** 32
            return unit if span is None else span["min"] + (span["max"] - span["min"]) * unit

        self.life = emitter.lifetime(cycle, index)
        shape, first, second = data["shape"], pick(PLACE_A), pick(PLACE_B)
        x = y = 0.0
        if shape["type"] == "Circle":
            inner, outer = shape["innerRadius"] ** 2, shape["radius"] ** 2
            radius, angle = sqrt(inner + first * (outer - inner)), radians(360 * second)
            x, y = cos(angle) * radius, sin(angle) * radius
        elif shape["type"] == "Rectangle":
            x, y = (first - 0.5) * shape["width"], (second - 0.5) * shape["height"]
        unit = pick(DIRECTION)
        fan = initial["spread"] * (2 * unit - 1)
        if initial["directionMode"] == "Fixed":
            self.heading = initial["direction"] + fan
        else:
            self.heading = degrees(atan2(y, x)) + fan if x or y else 360 * unit
        speed = pick(SPEED, initial["speed"])
        self.place = x, y
        self.velocity = cos(radians(self.heading)) * speed, sin(radians(self.heading)) * speed
        self.forces = ((forces["gravity"]["x"], forces["gravity"]["y"]), pick(DRAG, forces["drag"]),
                       pick(RADIAL, forces["radialAcceleration"]), pick(TANGENTIAL, forces["tangentialAcceleration"]))
        self.rotation, self.spin = pick(ROTATION, initial["rotation"]), pick(SPIN, initial["angularVelocity"])
        self.scale, blend, self.start = pick(SCALE, initial["scale"]), pick(COLOR), pick(START)
        self.color = [a + (b - a) * blend for a, b in zip(rgba(initial["color"]["min"]), rgba(initial["color"]["max"]))]
        self.state = self.outer = None

    def sprite(self, emitter, age, snap):
        data, part = emitter.data, emitter.element
        (x, y), (vx, vy), self.state = travel(self.place, self.velocity, *self.forces, age * FPS, self.state)
        rotation = self.rotation + self.spin * age
        if data["orientation"] == "Velocity":
            rotation += degrees(atan2(vy, vx)) if vx or vy else self.heading
        time = age / self.life
        scale = self.scale * max(0, _over_life(emitter.scales, time, [1])[0])
        if emitter.motion is not None and emitter.track:
            frame = self._frame(emitter, age, time)
            part = {**part, **{name: sample(name, keys, part.get(name), frame) for name, keys in emitter.track.items()}}
        width, height = part["size"]["width"], part["size"]["height"]
        color = [max(0, min(255, value)) / 255 * first / 255 * tint / 255 for value, first, tint in
                 zip(_over_life(emitter.colors, time, [255] * 4), self.color, rgba(part["color"]))]
        if not part["visible"] or not (scale * part["scale"] and width and height and color[3]) or part["image"] is None:
            return None
        turn = QTransform().rotate(rotation).scale(scale, scale)
        dx, dy = turn.map(float(part["position"]["x"]), float(part["position"]["y"]))
        place = QTransform.fromTranslate(x + data["offset"]["x"] + dx, y + data["offset"]["y"] + dy)
        place = turn * (snapped(place) if snap else place)
        place.rotate(part["rotation"])
        place.scale(part["scale"] * (-1 if part["flipX"] else 1), part["scale"] * (-1 if part["flipY"] else 1))
        return Sprite(part["image"], (width, height), part["pivot"], place, color, data["blendMode"] == "Additive")

    def _frame(self, emitter, age, time):
        use, end = emitter.motion, emitter.frames
        frame = age * FPS * use["speed"]
        if use["mode"] == "FitLifetime":
            frame = time * end
        elif use["mode"] == "Loop" and end:
            frame = (frame + (self.start * end if use["randomStart"] else 0)) % end
        return min(frame, end)


@dataclass
class Playing:
    """1 回の再生。乱数の値を固定し、時刻ごとの粒子を返す。時刻は、進む順に渡すと速い。"""

    behavior: dict
    emitters: list
    loop: bool
    seed: int

    def finish(self):
        """ループしないときに、最後の粒子が消える秒数。"""
        return max(0, max((emitter.end() for emitter in self.emitters), default=0) - self.behavior["warmupTime"])

    @property
    def span(self):
        """ループなら 1 周期、1 回の再生なら最後の粒子が消えるまで。"""
        return self.behavior["duration"] if self.loop else self.finish()

    @property
    def additive(self):
        return any(emitter.data["blendMode"] == "Additive" for emitter in self.emitters)

    def sprites(self, time, origin=None, snap=True):
        """奥から順に、描く粒子。"""
        now = time + self.behavior["warmupTime"]
        return [sprite for emitter in self.emitters for sprite in emitter.sprites(now, origin, snap)]


class Emissions:
    """イベントシーンでの、1 つのインスタンスの再生。前の挙動の残りの粒子も描く。時刻は、イベントの時刻。"""

    def __init__(self, effect):
        self.effect = effect
        # [(実行処理の番号, 始めた時刻, 再生)]
        self.playing = []
        # インスタンスの置き場所の記録 [(時刻, 変換)]。画面に残す粒子（World）が使う
        self.trail = []

    def play(self, operation, behavior_id, now):
        self.stop(now)
        playing = self.effect.play(behavior_id)
        for emitter in playing.emitters:
            emitter.check()
        self.playing.append((operation, now, playing))

    def stop(self, now):
        """粒子を出すのをやめる。"""
        for _, started, playing in self.playing:
            for emitter in playing.emitters:
                if emitter.stopped is None:
                    emitter.stopped = now - started + playing.behavior["warmupTime"]

    def follow(self, now, pose):
        """時刻 now での、インスタンスの置き場所を記録する。"""
        self.trail.append((now, SpriteAsset.placed(pose)))
        longest = max((emitter.life for _, _, playing in self.playing for emitter in playing.emitters), default=0)
        # 生きている粒子が発生した時刻より前のものは、1 つだけ残す
        del self.trail[:max(0, bisect_left(self.trail, now - longest, key=lambda item: item[0]) - 1)]

    def finished(self, now):
        """すべての粒子が消えた再生を除き、その番号を返す。"""
        ended = [item for item in self.playing if not any(
            (end := emitter.end()) is None or now - item[1] + item[2].behavior["warmupTime"] < end for emitter in item[2].emitters)]
        self.playing = [item for item in self.playing if item not in ended]
        return [operation for operation, _, _ in ended]

    def _place(self, time):
        """時刻 time での置き場所。記録の間は、線形に補う。"""
        index = bisect_right(self.trail, time, key=lambda item: item[0])
        if index in (0, len(self.trail)):
            return self.trail[max(0, index - 1)][1]
        (begin, first), (end, second) = self.trail[index - 1:index + 1]
        rate = (time - begin) / (end - begin)
        return QTransform(*(a + (b - a) * rate for a, b in zip(*(
            (item.m11(), item.m12(), item.m21(), item.m22(), item.dx(), item.dy()) for item in (first, second)))))

    def groups(self, now):
        """奥から順に、(置き場所, 描く粒子)。置き場所が None の粒子は、画面の上の位置を持つ。"""
        for _, started, playing in self.playing:
            if playing.behavior["simulationSpace"] == "World":
                zero = started - playing.behavior["warmupTime"]
                yield None, playing.sprites(now - started, lambda birth, zero=zero: self._place(zero + birth), False)
            else:
                yield self.trail[-1][1], playing.sprites(now - started, snap=False)


class ParticleEffect(SpriteAsset):
    """パーティクルの定義、画像、アニメーションを読み、描く。"""

    TYPE, LABEL = "Particle", "パーティクル"

    def __init__(self, path):
        super().__init__(path)
        self.nodes = {item["id"]: item for item in self.elements}
        self.behaviors = {item["id"]: item for item in self.definition["behaviors"]}

    def motion(self):
        return Emissions(self)

    def behavior(self, name):
        if name not in self.behaviors:
            raise PlaybackError("unknown_behavior", f"挙動「{name}」がありません")
        return self.behaviors[name]

    def play(self, behavior_id, loop=None, seed=None):
        """loop と seed を省くと、保存された設定に従う。"""
        behavior = self.behavior(behavior_id)
        loop = behavior["loop"] if loop is None else loop
        if seed is None:
            seed = behavior["random"]["seed"] if behavior["random"]["mode"] == "Fixed" else new_seed()
        return Playing(behavior, [_Emitter(self, item, behavior["duration"], loop, seed) for item in behavior["emitters"]], loop, seed)

    def paint(self, painter, pose, motion, now=0):
        """イベントシーンでの、時刻 now の姿を描く。"""
        for outer, sprites in motion.groups(now):
            painter.save()
            if outer is not None:
                painter.setWorldTransform(outer, True)
            self.paint_sprites(painter, sprites, pose["alpha"])
            painter.restore()

    def paint_sprites(self, painter, sprites, opacity=1):
        for item in sprites:
            painter.save()
            painter.setWorldTransform(item.transform, True)
            red, green, blue, alpha = (round(value * 255) for value in (*item.color[:3], item.color[3] * opacity))
            if item.additive:
                # Qt の加算は、明るさを上限で切ってから不透明度を掛ける。先に色へ掛けておく
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            else:
                painter.setOpacity(item.color[3] * opacity)
                alpha = 255
            self.draw(painter, item.image, item.size, item.pivot, (red, green, blue, alpha))
            painter.restore()

    def area(self, playing):
        """1 回の再生で粒子が届く範囲。途中の時刻を抜き出して調べる。"""
        end = playing.span + (max((emitter.life for emitter in playing.emitters), default=0) if playing.loop else 0)
        found = QRectF()
        for step in range(41):
            for item in playing.sprites(end * step / 40):
                found |= item.transform.mapRect(self.solid(item.image, item.size, item.pivot))
        return found


def read_asset(kind, path):
    """種別に合う読み込み方で、スプライトの素材を読む。"""
    return (ParticleEffect if kind == "particle" else CompositeSprite)(path)
