"""SpriteMaster Elements/Atlas の姿勢評価と Qt 描画。"""

from bisect import bisect_right
import json
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QBitmap, QImage, QPainter, QRegion, QTransform

from .assets import local_file
from .easing import ease
from .runtime import PlaybackError
from .script import rgba


_CONTINUOUS = {"position", "rotation", "scale", "color", "size"}
_TRANSFORMS = {"position": {"x": 0, "y": 0}, "anchor": {"x": 0.5, "y": 0.5},
               "pivot": {"x": 0.5, "y": 0.5}, "size": {"width": 0, "height": 0},
               "scale": 1, "rotation": 0, "visible": True, "priority": 0,
               "flipX": False, "flipY": False, "color": "#FFFFFFFF"}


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
        channels = [round(max(0, min(255, a + (b - a) * factor))) for a, b in zip(rgba(start), rgba(end))]
        return f"#{channels[3]:02X}{channels[0]:02X}{channels[1]:02X}{channels[2]:02X}"
    if isinstance(start, dict):
        values = {axis: value + (end[axis] - value) * factor for axis, value in start.items()}
        return {axis: max(0, value) for axis, value in values.items()} if prop == "size" else values
    return max(0, start + (end - start) * factor)


class CompositeSprite:
    """複合スプライトの定義、画像、アニメーションを読み、描く。"""

    def __init__(self, path):
        path = Path(path)
        self.definition = json.loads(path.read_bytes())
        if self.definition.get("type") != "CompositeSprite" or self.definition.get("formatVersion") != 2:
            raise PlaybackError("unsupported_asset", f"複合スプライト（形式版 2）ではありません: {path}")
        self.elements = self.definition["elements"]
        self.images = {}
        self.animations = {}
        self._tints = {}
        images = {item["image"] for item in self.elements if item.get("image")}
        for source in sorted((path.parent / "Animations").glob("*.json")):
            data = json.loads(source.read_bytes())
            tracks = {track["elementId"]: track for track in data["tracks"]}
            extent = max([0, *(key["frame"] for key in data.get("events", [])),
                          *(key["frame"] for track in tracks.values() for field, keys in track.items()
                            if field != "elementId" for key in keys)])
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

    def duration(self, name):
        if name not in self.animations:
            raise PlaybackError("unknown_animation", f"アニメーション「{name}」がありません")
        return self.animations[name][0] / 60

    def _tinted(self, name, tint):
        image = self.images[name]
        if tint == (255, 255, 255, 255):
            return image
        key = name, tint
        if key not in self._tints:
            if len(self._tints) >= 32:
                self._tints.clear()
            result = image.copy()
            pixels = result.bits()
            # RGBA8888 は各行が 4 バイト境界にそろう。
            for channel in range(4):
                lut = bytes(round(value * tint[channel] / 255) for value in range(256))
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

    def paint(self, painter, pose, animations=()):
        """position（既定は原点）に描く。animations は (名前, フレーム) を、弱い順に並べる。"""
        elements = self._elements_at(animations)
        roots = [item for item in elements if item.get("parentId") is None]
        if not roots:
            return
        primary = roots[0]
        scale = pose.get("scale", 1)
        outer = QTransform()
        outer.translate(*pose.get("position", (0, 0)))
        outer.rotate(pose.get("rotation", 0))
        outer.scale(-scale if pose.get("flip") else scale, scale)
        # 基本姿勢の基準ルートを原点に合わせ、アニメーションのルート移動は維持する。
        base = next(item for item in self.elements if item["id"] == primary["id"])
        origin = base.get("position", _TRANSFORMS["position"])
        outer.translate(-origin["x"], -origin["y"])
        children = {}
        for item in elements:
            children.setdefault(item.get("parentId"), []).append(item)
        for branch in children.values():
            branch.sort(key=lambda item: item["priority"])

        opacity = pose.get("alpha", 1)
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
                    destination.save()
                    destination.setWorldTransform(transform, True)
                    destination.scale(1, -1)
                    destination.drawImage(QRectF(-width * pivot["x"], -height * (1 - pivot["y"]), width, height),
                                          self._tinted(item["image"], rgba(item["color"])))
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

    def thumbnail(self, side):
        """何もない部分を除き、side に収めた画像。"""
        image = QImage(1024, 1024, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.translate(512, 512)
        painter.scale(1, -1)
        self.paint(painter, {})
        painter.end()
        area = QRegion(QBitmap.fromImage(image.createAlphaMask())).boundingRect()
        if area.isEmpty():
            return image.copy(0, 0, 1, 1)
        found = image.copy(area)
        scale = min(side / area.width(), side / area.height())
        # 小さなドット絵は、整数倍に拡大する
        scale = int(scale) if scale >= 1 else scale
        return found.scaled(max(1, round(area.width() * scale)), max(1, round(area.height() * scale)))
