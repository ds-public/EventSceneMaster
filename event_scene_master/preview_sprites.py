"""SpriteMaster の素材（Elements と Atlas）の読み込みと、複合スプライトの姿勢の計算と描画。"""

from bisect import bisect_right
import json
from math import floor
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QBitmap, QImage, QPainter, QRegion, QTransform

from .assets import described, local_file
from .easing import ease
from .runtime import PlaybackError
from .script import rgba


_CONTINUOUS = {"position", "rotation", "scale", "color", "size"}
DEFAULTS = {"position": {"x": 0, "y": 0}, "anchor": {"x": 0.5, "y": 0.5},
            "pivot": {"x": 0.5, "y": 0.5}, "size": {"width": 0, "height": 0},
            "scale": 1, "rotation": 0, "visible": True, "priority": 0,
            "flipX": False, "flipY": False, "color": "#FFFFFFFF"}


def _key_value(prop, key):
    if prop in {"position", "size"}:
        return {axis: key[axis] for axis in ("x", "y") if axis in key} if prop == "position" else {
            axis: key[axis] for axis in ("width", "height")}
    return key["value"]


def sample(prop, keys, initial, frame):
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
    if prop == "color":
        channels = [round(max(0, min(255, a + (b - a) * factor))) for a, b in zip(rgba(start), rgba(end))]
        return f"#{channels[3]:02X}{channels[0]:02X}{channels[1]:02X}{channels[2]:02X}"
    if isinstance(start, dict):
        values = {axis: value + (end[axis] - value) * factor for axis, value in start.items()}
        return {axis: max(0, value) for axis, value in values.items()} if prop == "size" else values
    return max(0, start + (end - start) * factor)


def snapped(transform):
    """SpriteMaster の PixelSnap と同じく、位置だけを整数のピクセルに揃える。"""
    return QTransform(transform.m11(), transform.m12(), transform.m21(), transform.m22(),
                      floor(transform.dx() + 0.5), floor(transform.dy() + 0.5))


class SpriteAsset:
    """複合スプライトとパーティクルに共通の、定義、画像、アニメーションの読み込み。"""

    TYPE, LABEL = "", ""

    def __init__(self, path):
        path = Path(path)
        self.definition = json.loads(path.read_bytes())
        if self.definition.get("type") != self.TYPE or self.definition.get("formatVersion") != 2:
            raise PlaybackError("unsupported_asset", f"{self.LABEL}（形式版 2）ではありません: {path}")
        self.elements = self.definition["elements"]
        self.images = {}
        self.animations = {}
        self.about = {}
        self._tints = {}
        self._solid = {}
        images = {item["image"] for item in self.elements if item.get("image")}
        for source in sorted((path.parent / "Animations").glob("*.json")):
            data = json.loads(source.read_bytes())
            tracks = {track["elementId"]: track for track in data["tracks"]}
            extent = max([0, *(key["frame"] for key in data.get("events", [])),
                          *(key["frame"] for track in tracks.values() for field, keys in track.items()
                            if field != "elementId" for key in keys)])
            self.about[source.stem] = described(data)
            self.animations[source.stem] = (data.get("durationFrames", extent), tracks)
            images |= {key["value"] for track in tracks.values() for key in track.get("image", []) if key["value"]}
        if "atlas_image" not in self.definition:
            for name in images:
                self.images[name] = self._image(local_file(path.parent, f"Elements/{name}.png"))
        if "atlas_image" in self.definition:
            atlas = self._image(local_file(path.parent, self.definition["atlas_image"] + ".png"))
            rects = json.loads(local_file(path.parent, self.definition["atlas_rects"] + ".json").read_bytes())
            for entry in rects["rects"]:
                self.images[entry["image"]] = atlas.copy(entry["x"], entry["y"], entry["width"], entry["height"])

    @staticmethod
    def _image(path):
        image = QImage(str(path))
        if image.isNull():
            raise PlaybackError("invalid_image", f"PNG を開けません: {path}")
        return image.convertToFormat(QImage.Format.Format_RGBA8888)

    def _tinted(self, name, tint):
        image = self.images[name]
        if tint == (255, 255, 255, 255):
            return image
        key = name, tint
        if key not in self._tints:
            if len(self._tints) >= 256:
                self._tints.clear()
            result = image.copy()
            pixels = result.bits()
            # RGBA8888 は各行が 4 バイト境界にそろう。
            for channel in range(4):
                lut = bytes(round(value * tint[channel] / 255) for value in range(256))
                pixels[channel::4] = bytes(pixels[channel::4]).translate(lut)
            self._tints[key] = result
        return self._tints[key]

    def draw(self, painter, name, size, pivot, tint):
        """上が正の座標で、基準点を原点に置いて描く。"""
        (width, height), image = size, self._tinted(name, tint)
        painter.scale(1, -1)
        painter.drawImage(QRectF(-width * pivot["x"], -height * (1 - pivot["y"]), width, height), image)

    def solid(self, name, size, pivot):
        """draw で描く範囲のうち、透明な縁を除いた部分。"""
        if name not in self._solid:
            image = self.images[name]
            area = QRegion(QBitmap.fromImage(image.createAlphaMask())).boundingRect()
            self._solid[name] = (area.x() / image.width(), area.y() / image.height(),
                                 area.width() / image.width(), area.height() / image.height())
        (left, top, wide, high), (width, height) = self._solid[name], size
        return QRectF((left - pivot["x"]) * width, (1 - pivot["y"] - top - high) * height, wide * width, high * height)


class CompositeSprite(SpriteAsset):
    """複合スプライトの姿勢を計算し、描く。"""

    TYPE, LABEL = "CompositeSprite", "複合スプライト"

    def duration(self, name):
        if name not in self.animations:
            raise PlaybackError("unknown_animation", f"アニメーション「{name}」がありません")
        return self.animations[name][0] / 60

    @property
    def additive(self):
        return self.definition.get("blendMode") == "Additive"

    def _elements_at(self, animations):
        layers = []
        for name, frame in animations:
            duration, tracks = self.animations[name]
            layers.append((tracks, min(frame, duration)))
        result = []
        for item in self.elements:
            base = {**DEFAULTS, **item}
            pose = dict(base)
            for tracks, frame in layers:
                for field, keys in tracks.get(item["id"], {}).items():
                    if field != "elementId" and keys:
                        pose[field] = sample(field, keys, base.get(field), frame)
            result.append(pose)
        return result

    def _origin(self):
        """最初のルートの、基本姿勢の位置。"""
        root = next((item for item in self.elements if item.get("parentId") is None), {})
        origin = root.get("position", DEFAULTS["position"])
        return origin["x"], origin["y"]

    def _outer(self, pose):
        """基本姿勢の基準ルートを position に合わせる変換。アニメーションのルートの移動は残る。"""
        x, y = self._origin()
        scale = pose.get("scale", 1)
        outer = QTransform()
        outer.translate(*pose.get("position", (0, 0)))
        outer.rotate(pose.get("rotation", 0))
        outer.scale(-scale if pose.get("flip") else scale, scale)
        outer.translate(-x, -y)
        return outer

    @staticmethod
    def _placed(elements, outer):
        """画像のある要素の (要素, 変換) を、奥から順に返す。"""
        children = {}
        for item in elements:
            children.setdefault(item.get("parentId"), []).append(item)
        for branch in children.values():
            branch.sort(key=lambda item: item["priority"])
        # 奥側の子、親、手前側の子の順。深い階層でも Python の再帰を消費しない。
        tasks = [(item, None, outer, False) for item in reversed(children.get(None, []))]
        while tasks:
            item, parent, transform, ready = tasks.pop()
            if not item["visible"] or not item["scale"]:
                continue
            if ready:
                if item.get("image") is not None:
                    yield item, transform
                continue
            matrix = QTransform(transform)
            x, y = item["position"]["x"], item["position"]["y"]
            if parent is not None:
                x += (item["anchor"]["x"] - parent["pivot"]["x"]) * parent["size"]["width"]
                y += (item["anchor"]["y"] - parent["pivot"]["y"]) * parent["size"]["height"]
            matrix.translate(x, y)
            matrix.rotate(item["rotation"])
            matrix.scale(item["scale"] * (-1 if item["flipX"] else 1), item["scale"] * (-1 if item["flipY"] else 1))
            branch = children.get(item["id"], [])
            tasks.extend((child, item, matrix, False) for child in reversed(branch) if child["priority"] >= 0)
            tasks.append((item, parent, matrix, True))
            tasks.extend((child, item, matrix, False) for child in reversed(branch) if child["priority"] < 0)

    def paint(self, painter, pose, animations=(), snap=False):
        """position（既定は原点）に描く。animations は (名前, フレーム) を、弱い順に並べる。

        snap は、SpriteMaster のプレビューと同じく、要素の位置を整数のピクセルに揃えるか。
        """
        opacity = pose.get("alpha", 1)
        group = self.definition.get("useGroupOpacity", False) and opacity != 1
        layer = None
        destination = painter
        if group:
            layer = QImage(painter.device().size(), QImage.Format.Format_ARGB32_Premultiplied)
            layer.fill(0)
            destination = QPainter(layer)
            destination.setWorldTransform(painter.worldTransform())
        destination.save()
        try:
            if self.additive:
                destination.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            destination.setOpacity(1 if group else opacity)
            for item, transform in self._placed(self._elements_at(animations), self._outer(pose)):
                destination.save()
                destination.setWorldTransform(snapped(transform) if snap else transform, True)
                self.draw(destination, item["image"], (item["size"]["width"], item["size"]["height"]), item["pivot"],
                          rgba(item["color"]))
                destination.restore()
        finally:
            destination.restore()
            if group:
                destination.end()
        if layer is not None:
            painter.save()
            painter.resetTransform()
            painter.setOpacity(opacity)
            if self.additive:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            painter.drawImage(0, 0, layer)
            painter.restore()

    def paint_still(self, painter, animations=()):
        """SpriteMaster のプレビューと同じ位置に描く。"""
        self.paint(painter, {"position": self._origin()}, animations, snap=True)

    def area(self):
        """基本姿勢とすべてのアニメーションで、絵が届く範囲。途中の時刻を抜き出して調べる。"""
        found = QRectF()
        moments = [()]
        for name, (duration, _) in self.animations.items():
            count = max(1, min(40, round(duration / 3)))
            moments += [((name, duration * step / count),) for step in range(count + 1)]
        for animations in moments:
            for item, transform in self._placed(self._elements_at(animations), QTransform()):
                size = item["size"]["width"], item["size"]["height"]
                found |= snapped(transform).mapRect(self.solid(item["image"], size, item["pivot"]))
        return found
