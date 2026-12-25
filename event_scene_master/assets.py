"""制作ツールの出力から、再生に必要な素材一式を特定する。"""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
import struct
import wave


PRODUCERS = {"SpriteMaster": "sprite", "RetroSoundMaster": "audio", "RetroMusicMaster": "audio"}


class AssetError(ValueError):
    """取り込み・照合で見つかった素材の問題。"""

    def __init__(self, code: str, path: str | Path, message: str):
        super().__init__(message)
        self.code = code
        self.path = str(path)


@dataclass(frozen=True)
class Bundle:
    """主ファイルと依存元からの相対パスを保持する。"""

    producer: str
    source: Path
    dependencies: tuple[str, ...]

    @property
    def kind(self) -> str:
        return PRODUCERS[self.producer]

    def files(self):
        yield self.source.name, local_file(self.source.parent, self.source.name)
        for name in self.dependencies:
            yield name, local_file(self.source.parent, name)

    def fingerprint(self) -> str:
        """主ファイルと相対依存名・内容のすべてをハッシュする。"""
        files = (("", local_file(self.source.parent, self.source.name)), *(
            (name, local_file(self.source.parent, name)) for name in self.dependencies
        ))
        return fingerprint(self.kind, files)


def fingerprint(kind: str, files) -> str:
    hashes = []
    for name, path in files:
        with path.open("rb") as stream:
            hashes.append((name, sha256_stream(stream)))
    payload = json.dumps([kind, sorted(hashes)], ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + sha256(payload.encode("utf-8")).hexdigest()


def sha256_stream(stream) -> str:
    digest = sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def relative_name(value: str) -> str:
    """Windows を含め、安全に持ち運べる素材内の相対パスにそろえる。"""
    normalized = value.replace("\\", "/")
    parts = normalized.split("/")
    if (PureWindowsPath(normalized).anchor or any(
        not part or part in (".", "..") or part.endswith((" ", "."))
        or re.search(r'[\x00-\x1f:*?"<>|]', part)
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", part.split(".")[0])
        for part in parts
    )):
        raise AssetError("invalid_asset_path", value, "素材内の安全な相対パスを指定してください。")
    return normalized


def local_file(root: Path, name: str) -> Path:
    path = local_path(root, name)
    if not path.is_file():
        raise AssetError("missing_asset_file", path, "素材本体または依存ファイルがありません。")
    return path


def local_path(root: Path, name: str) -> Path:
    path = root
    for item in relative_name(name).split("/"):
        path = path / item
        if path.is_symlink() or path.is_junction():
            raise AssetError("invalid_asset_path", path, "素材のリンクは参照できません。")
    if not path.resolve().is_relative_to(root.resolve()):
        raise AssetError("invalid_asset_path", path, "素材のルート外は参照できません。")
    return path


def _object(path: Path, category: str, version: int) -> dict:
    def pairs(values):
        result = dict(values)
        if len(result) != len(values):
            raise ValueError("キーが重複しています。")
        return result

    def reject_constant(value):
        raise ValueError(f"不正な JSON 数値です: {value}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs,
                          parse_constant=reject_constant)
    except (ValueError, RecursionError) as error:
        raise AssetError("invalid_asset_format", path, f"素材 JSON を読み取れません: {error}") from error
    if (not isinstance(data, dict) or data.get("type") != category or
            type(data.get("formatVersion")) is not int or data["formatVersion"] != version):
        raise AssetError("unsupported_asset_format", path, f"{category} の形式版 {version} が必要です。")
    return data


def _objects(value: object, path: Path, field: str):
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise AssetError("invalid_asset_format", path, f"{field} はオブジェクトの配列で指定してください。")
    return value


def _image_name(value: object, path: Path) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise AssetError("invalid_asset_path", path, "画像名はパスや拡張子を含まない名前で指定してください。")
    return value


def _png_dimensions(path: Path) -> tuple[int, int]:
    with path.open("rb") as stream:
        header = stream.read(24)
    if len(header) == 24 and header.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        width, height = struct.unpack(">II", header[16:])
        if width and height:
            return width, height
    raise AssetError("invalid_asset_format", path, "PNG のヘッダーまたは寸法が不正です。")


def _sprite_dependencies(source: Path) -> set[str]:
    data = _object(source, "CompositeSprite", 2)
    images = set()
    for element in _objects(data.get("elements"), source, "elements"):
        if "image" not in element:
            raise AssetError("invalid_asset_format", source, "要素に image がありません。")
        if element["image"] is not None:
            images.add(_image_name(element["image"], source))

    dependencies = set()
    animations = local_path(source.parent, "Animations")
    if animations.exists() and not animations.is_dir():
        raise AssetError("invalid_asset_path", animations, "Animations はフォルダである必要があります。")
    for animation in sorted(animations.glob("*")):
        if animation.suffix.lower() != ".json":
            continue
        name = f"Animations/{animation.name}"
        animation = local_file(source.parent, name)
        dependencies.add(name)
        for track in _objects(_object(animation, "Animation", 2).get("tracks"), animation, "tracks"):
            for key in _objects(track.get("image", []), animation, "image"):
                if "value" not in key:
                    raise AssetError("invalid_asset_format", animation, "画像切り替えキーに value がありません。")
                if key["value"] is not None:
                    images.add(_image_name(key["value"], animation))

    if "atlas_image" not in data and "atlas_rects" not in data:
        for image in sorted(images):
            name = f"Elements/{image}.png"
            _png_dimensions(local_file(source.parent, name))
            dependencies.add(name)
        return dependencies

    image_name = _image_name(data.get("atlas_image"), source) + ".png"
    rect_name = _image_name(data.get("atlas_rects"), source) + ".json"
    width, height = _png_dimensions(local_file(source.parent, image_name))
    rects = local_file(source.parent, rect_name)
    names = set()
    for rect in _objects(_object(rects, "SpriteAtlas", 1).get("rects"), rects, "rects"):
        name = _image_name(rect.get("image"), rects)
        x, y, w, h = (rect.get(key) for key in ("x", "y", "width", "height"))
        if (name in names or any(type(value) is not int or value <= 0 for value in (x, y, w, h))
                or x + w >= width or y + h >= height):
            raise AssetError("invalid_asset_format", rects, "アトラス矩形が重複しているか範囲外です。")
        names.add(name)
    if images - names:
        raise AssetError("missing_asset_file", rects, "アトラスの参照画像が不足しています: " + ", ".join(sorted(images - names)))
    return dependencies | {image_name, rect_name}


def _check_audio(source: Path) -> None:
    suffix = source.suffix.lower()
    if suffix == ".wav":
        try:
            with source.open("rb") as stream, wave.open(stream, "rb") as audio:
                frames = audio.getnframes()
                if frames > 0:
                    audio.setpos(frames - 1)
                    if len(audio.readframes(1)) == audio.getnchannels() * audio.getsampwidth():
                        return
        except (wave.Error, EOFError, ValueError):
            pass
    elif suffix == ".ogg":
        with source.open("rb") as stream:
            header = stream.read(27)
            if len(header) == 27 and header.startswith(b"OggS\x00") and header[5] & 2:
                segments = stream.read(header[26])
                if len(segments) == header[26] and segments and segments[0] >= 30:
                    packet = stream.read(sum(segments))
                    if len(packet) == sum(segments) and packet.startswith(b"\x01vorbis"):
                        return
    raise AssetError("unsupported_asset_format", source, "レンダリング済み PCM WAV または Ogg Vorbis を指定してください。")


def discover_bundle(producer: str, source: Path, extra: tuple[str, ...] = ()) -> Bundle:
    """制作プロジェクトへ遡らず、指定した出力だけから依存を解決する。"""
    if producer not in PRODUCERS:
        raise AssetError("unknown_producer", producer, "対応する制作ツールを指定してください。")
    source = local_file(source.parent.resolve(), source.name)
    if producer == "SpriteMaster":
        if source.suffix.lower() != ".json":
            raise AssetError("unsupported_asset_format", source, "複合スプライト JSON を指定してください。")
        dependencies = _sprite_dependencies(source)
    else:
        _check_audio(source)
        dependencies = set()
    dependencies.update(relative_name(item) for item in extra)
    names = {source.name.casefold()}
    for name in sorted(dependencies):
        if name.casefold() in names:
            raise AssetError("asset_path_conflict", name, "素材内でパスが衝突しています。")
        names.add(name.casefold())
        local_file(source.parent, name)
    return Bundle(producer, source, tuple(sorted(dependencies)))
