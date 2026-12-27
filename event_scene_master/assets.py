"""素材のルートフォルダと、ID と相対パスの表から、素材のファイルを探す。

素材は複製しない。中身の読み込みは、プレビュー（preview_sprites.py と preview_audio.py）が行う。
"""

from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re

# 種別と、使うルートフォルダ
ROOTS = {"sprite": "sprites", "particle": "sprites", "se": "sounds", "bgm": "sounds", "jingle": "sounds"}
_SPRITE_TYPES = {"CompositeSprite": "sprite", "Particle": "particle"}
_SOUND_SUFFIXES = {".wav", ".ogg"}


class AssetError(ValueError):
    """素材を探すときに見つかった問題。"""

    def __init__(self, code: str, path: str | Path, message: str):
        super().__init__(message)
        self.code = code
        self.path = str(path)


def sha256_stream(stream) -> str:
    digest = sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def relative_name(value: str) -> str:
    """Windows を含め、安全に持ち運べる相対パスにそろえる。"""
    normalized = value.replace("\\", "/")
    parts = normalized.split("/")
    if (PureWindowsPath(normalized).anchor or any(
        not part or part in (".", "..") or part.endswith((" ", "."))
        or re.search(r'[\x00-\x1f:*?"<>|]', part)
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", part.split(".")[0])
        for part in parts
    )):
        raise AssetError("invalid_asset_path", value, "ルートフォルダの中の、安全な相対パスを指定してください。")
    return normalized


def local_path(root: Path, name: str) -> Path:
    path = root / relative_name(name)
    if not path.resolve().is_relative_to(root.resolve()):
        raise AssetError("invalid_asset_path", path, "ルートフォルダの外は参照できません。")
    return path


def local_file(root: Path, name: str) -> Path:
    path = local_path(root, name)
    if not path.is_file():
        raise AssetError("missing_asset_file", path, f"ファイルが見つかりません: {path}")
    return path


def relative_root(project: Path, folder: Path) -> str:
    """プロジェクトフォルダから見た、ルートフォルダの相対パス。"""
    try:
        return Path(os.path.relpath(folder.resolve(), project.resolve())).as_posix()
    except ValueError as error:
        raise AssetError("invalid_root", folder, "素材のルートフォルダは、プロジェクトと同じドライブに置いてください。") from error


class AssetLibrary:
    """プロジェクトの素材の表と、実際のファイルをつなぐ。"""

    def __init__(self, project: Path, shared: dict):
        self.project = project
        self.shared = shared
        self._animations = {}

    def root(self, name: str) -> Path:
        """ルートフォルダ（sprites か sounds）。"""
        value = self.shared["roots"].get(name, "")
        if not value:
            raise AssetError("root_missing", name, "素材のルートフォルダが決まっていません。「素材のフォルダ」で指定してください。")
        root = (self.project / value).resolve()
        if not root.is_dir():
            raise AssetError("root_missing", root, f"素材のルートフォルダがありません: {root}")
        return root

    def file(self, asset_id: str) -> Path:
        entry = self.shared["assets"].get(asset_id)
        if entry is None:
            raise AssetError("unknown_asset", asset_id, f"素材「{asset_id}」が登録されていません。")
        return local_file(self.root(ROOTS[entry["kind"]]), entry["path"])

    def problem(self, asset_id: str) -> str:
        """ファイルを使えない理由。使えれば空。"""
        try:
            self.file(asset_id)
        except (AssetError, OSError) as error:
            return str(error)
        return ""

    def animations(self, asset_id: str) -> list[str] | None:
        """アニメーション名の一覧。ファイルが見つからなければ None。"""
        if asset_id not in self._animations:
            try:
                folder = self.file(asset_id).parent / "Animations"
                found = sorted(path.stem for path in folder.glob("*.json"))
            except (AssetError, OSError):
                found = None
            self._animations[asset_id] = found
        return self._animations[asset_id]

    def find(self, name: str) -> list[dict]:
        """ルートフォルダの中にある候補。音声の種別は、登録するときに決めるため付けない。"""
        root = self.root(name)
        registered = {(ROOTS[item["kind"]], item["path"].replace("\\", "/")): key
                      for key, item in self.shared["assets"].items()}
        found = []
        for folder, folders, files in os.walk(root):
            # 制作ツールの管理用のフォルダは調べない
            folders[:] = sorted(item for item in folders if not item.startswith("."))
            for file in sorted(files):
                path = Path(folder) / file
                item = {"path": path.relative_to(root).as_posix()}
                if name == "sprites":
                    kind = _sprite_kind(path)
                    if kind is None:
                        continue
                    item["kind"] = kind
                elif path.suffix.lower() not in _SOUND_SUFFIXES:
                    continue
                item["assetId"] = registered.get((name, item["path"]))
                found.append(item)
        return found


def _sprite_kind(path: Path) -> str | None:
    if path.suffix.lower() != ".json":
        return None
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    return _SPRITE_TYPES.get(data.get("type")) if isinstance(data, dict) else None
