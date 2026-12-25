"""SpriteMaster Elements/Atlas の姿勢評価と Qt 描画。"""

from bisect import bisect_right
import json
from math import cos, pi, sqrt
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter, QTransform

from .assets import local_file
from .timeline import PlaybackError


_CONTINUOUS = {"position", "rotation", "scale", "color", "size"}
_TRANSFORMS = {"position": {"x": 0, "y": 0}, "anchor": {"x": 0.5, "y": 0.5},
               "pivot": {"x": 0.5, "y": 0.5}, "size": {"width": 0, "height": 0},
               "scale": 1, "rotation": 0, "visible": True, "priority": 0,
               "flipX": False, "flipY": False, "color": "#FFFFFFFF"}


def _curve(name, x):
    if x in (0, 1):
        return x
    if name in ("Quad", "Cubic", "Quart", "Quint"):
        return x ** (("Quad", "Cubic", "Quart", "Quint").index(name) + 2)
    if name == "Sine":
        return 1 - cos(pi * x / 2)
    if name == "Expo":
        return 2 ** (10 * x - 10)
    if name == "Circ":
        return 1 - sqrt(max(0, 1 - x * x))
    if name == "Back":
        return 2.70158 * x ** 3 - 1.70158 * x * x
    if name == "Elastic":
        return 2 ** (10 * x - 10) * cos(20 * pi * (1 - x) / 3)
    if name == "Bounce":
        opposite = 1 - x
        for cutoff, center, height in ((4 / 11, 0, 0), (8 / 11, 6 / 11, .75),
                                       (10 / 11, 9 / 11, .9375), (1, 21 / 22, .984375)):
            if opposite < cutoff:
                return 1 - (121 / 16 * (opposite - center) ** 2 + height)
    raise PlaybackError("invalid_animation", f"未対応の補間です: {name}")


def ease(name, progress):
    if progress <= 0 or progress >= 1:
        return float(progress >= 1)
    if name == "Linear":
        return progress
    if name == "Step":
        return 0.0
    if name.startswith("InOut"):
        if progress < .5:
            return _curve(name[5:], progress * 2) / 2
        return 1 - _curve(name[5:], (1 - progress) * 2) / 2
    if name.startswith("Out"):
        return 1 - _curve(name[3:], 1 - progress)
    return _curve(name[2:], progress)


def _argb(value):
    raw = bytes.fromhex(value[1:])
    return (*raw[1:], raw[0]) if len(raw) == 4 else (*raw, 255)


def rgba(value):
    raw = bytes.fromhex(value[1:])
    return tuple(raw if len(raw) == 4 else (*raw, 255))


def _key_value(prop, key):
    if prop in {"position", "size"}:
        return {axis: key[axis] for axis in ("x", "y") if axis in key} if prop == "position" else {
            axis: key[axis] for axis in ("width", "height")}
    return key["value"]


def _sample(prop, keys, initial, frame):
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
        channels = [round(max(0, min(255, a + (b - a) * factor))) for a, b in zip(_argb(start), _argb(end))]
        return f"#{channels[3]:02X}{channels[0]:02X}{channels[1]:02X}{channels[2]:02X}"
    if isinstance(start, dict):
        values = {axis: value + (end[axis] - value) * factor for axis, value in start.items()}
        return {axis: max(0, value) for axis, value in values.items()} if prop == "size" else values
    return max(0, start + (end - start) * factor)


class CompositeSprite:
    """作業プロジェクトの複合スプライトとアニメーションを保持する。"""

    def __init__(self, asset):
        path = Path(asset["path"])
        self.definition = json.loads(path.read_bytes())
        self.elements = self.definition["elements"]
        self.images = {}
        self.animations = {}
        self._tints = {}
        for name in asset.get("dependencies", []):
            dependency = Path(name)
            parent = dependency.relative_to(path.parent).parent.as_posix()
            if parent == "Elements" and dependency.suffix.lower() == ".png":
                self.images[dependency.stem] = self._image(dependency)
            elif parent == "Animations" and dependency.suffix.lower() == ".json":
                data = json.loads(dependency.read_bytes())
                tracks = {track["elementId"]: track for track in data["tracks"]}
                extent = max([0, *(key["frame"] for key in data.get("events", [])),
                              *(key["frame"] for track in tracks.values() for field, keys in track.items()
                                if field != "elementId" for key in keys)])
                self.animations[dependency.stem] = (data.get("durationFrames", extent), tracks)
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

    def duration(self, name):
        if name not in self.animations:
            raise PlaybackError("unknown_animation", f"アニメーションがありません: {name}")
        return self.animations[name][0] / 60

    def _tinted(self, name, tint, blend, factor):
        image = self.images[name]
        if tint == (255, 255, 255, 255) and not factor:
            return image
        key = name, tint, blend, factor
        if key not in self._tints:
            if len(self._tints) >= 32:
                self._tints.clear()
            result = image.copy()
            pixels = result.bits()
            # RGBA8888 は各行が 4 バイト境界にそろう。
            for channel in range(4):
                if channel == 3:
                    lut = bytes(round(value * tint[channel] / 255) for value in range(256))
                else:
                    lut = bytes(round(value * tint[channel] / 255 * (1 - factor) + blend[channel] * factor)
                                for value in range(256))
                pixels[channel::4] = bytes(pixels[channel::4]).translate(lut)
            self._tints[key] = result
        return self._tints[key]

    def _elements_at(self, animations):
        layers = []
        for name, frame in animations:
            duration, tracks = self.animations[name]
            layers.append((tracks, min(frame, duration)))
        result = []
        for item in self.elements:
            base = {**_TRANSFORMS, **item}
            pose = dict(base)
            for tracks, frame in layers:
                for field, keys in tracks.get(item["id"], {}).items():
                    if field != "elementId" and keys:
                        pose[field] = _sample(field, keys, base.get(field), frame)
            result.append(pose)
        return result

    def paint(self, painter, pose, animations=(), background_size=None):
        elements = self._elements_at(animations)
        roots = [item for item in elements if item.get("parentId") is None]
        if not roots:
            return
        primary = roots[0]
        default_x = default_y = 0
        scale = pose.get("scale", 1)
        if background_size is not None:
            width, height = background_size
            default_x, default_y = width / 2, height / 2
            size = primary["size"]
            if size["width"] and size["height"]:
                pivot = primary["pivot"]
                scale *= max(width / size["width"], height / size["height"])
                default_x += (pivot["x"] - .5) * size["width"] * scale
                default_y += (pivot["y"] - .5) * size["height"] * scale
        outer = QTransform()
        outer.translate(pose.get("x", default_x), pose.get("y", default_y))
        outer.rotate(pose.get("rotation", 0))
        outer.scale(scale, scale)
        # 基本姿勢の基準ルートを原点に合わせ、アニメーションのルート移動は維持する。
        base = next(item for item in self.elements if item["id"] == primary["id"])
        origin = base.get("position", _TRANSFORMS["position"])
        outer.translate(-origin["x"], -origin["y"])
        children = {}
        for item in elements:
            children.setdefault(item.get("parentId"), []).append(item)
        for branch in children.values():
            branch.sort(key=lambda item: item["priority"])

        instance_tint = rgba(pose.get("color", "#FFFFFFFF"))
        blend = rgba(pose.get("blendColor", "#000000FF"))
        opacity = pose.get("alpha", 1)
        factor = pose.get("blendFactor", 0)
        additive = self.definition.get("blendMode") == "Additive"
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
            if additive:
                destination.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            destination.setOpacity(1 if group else opacity)
            # 奥側の子、親、手前側の子の順。深い階層でも Python の再帰を消費しない。
            tasks = [(item, None, outer, False) for item in reversed(children.get(None, []))]
            while tasks:
                item, parent, transform, draw = tasks.pop()
                if not item["visible"] or not item["scale"]:
                    continue
                if not draw:
                    matrix = QTransform(transform)
                    offset = item["position"]
                    x, y = offset["x"], offset["y"]
                    if parent is not None:
                        x += (item["anchor"]["x"] - parent["pivot"]["x"]) * parent["size"]["width"]
                        y += (item["anchor"]["y"] - parent["pivot"]["y"]) * parent["size"]["height"]
                    matrix.translate(x, y)
                    matrix.rotate(item["rotation"])
                    matrix.scale(item["scale"] * (-1 if item["flipX"] else 1),
                                 item["scale"] * (-1 if item["flipY"] else 1))
                    branch = children.get(item["id"], [])
                    tasks.extend((child, item, matrix, False) for child in reversed(branch) if child["priority"] >= 0)
                    tasks.append((item, parent, matrix, True))
                    tasks.extend((child, item, matrix, False) for child in reversed(branch) if child["priority"] < 0)
                elif item.get("image") is not None:
                    width, height = item["size"]["width"], item["size"]["height"]
                    pivot = item["pivot"]
                    tint = tuple(round(a * b / 255) for a, b in zip(_argb(item["color"]), instance_tint))
                    destination.save()
                    destination.setWorldTransform(transform, True)
                    destination.scale(1, -1)
                    destination.drawImage(QRectF(-width * pivot["x"], -height * (1 - pivot["y"]), width, height),
                                          self._tinted(item["image"], tint, blend, factor))
                    destination.restore()
        finally:
            destination.restore()
            if group:
                destination.end()
        if layer is not None:
            painter.save()
            painter.resetTransform()
            painter.setOpacity(opacity)
            if additive:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            painter.drawImage(0, 0, layer)
            painter.restore()
