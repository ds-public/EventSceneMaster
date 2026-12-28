"""素材のルートフォルダと、ID と相対パスの表から、素材のファイルを探す。

素材は複製しない。中身の読み込みは、プレビュー（preview_sprites.py と preview_audio.py）が行う。
"""

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re

from .state_machine import read_groups

# 種別と、使うルートフォルダ
ROOTS = {"sprite": "sprites", "particle": "sprites", "se": "sounds", "bgm": "sounds", "jingle": "sounds"}
_SPRITE_TYPES = {"CompositeSprite": "sprite", "Particle": "particle"}
_SOUND_SUFFIXES = {".wav", ".ogg"}
# 音声ファイルには名前と説明が入らないため、同じ名前の制作データから読む。
# RetroMusicMaster の曲のフォルダには音色の .rsm.json もあるため、曲を先に探す
_SOUND_SOURCES = ".rmm.json", ".rsm.json"
# 説明のうち、TIPS に示す行数
_MEMO_LINES = 15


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


def described(data) -> dict:
    """制作ツールで付けた名前と説明。任意の項目で、以前のデータにはない。"""
    data = data if isinstance(data, dict) else {}
    return {key: value if isinstance(value := data.get(key), str) else "" for key in ("name", "memo")}


def shortened(memo: str) -> str:
    """TIPS に示せる長さにした説明。"""
    lines = memo.splitlines()
    return "\n".join([*lines[:_MEMO_LINES], *["…"] * (len(lines) > _MEMO_LINES)])


def titles(items: dict) -> dict:
    """ID と、画面に示す名前の対応。名前の順に並べ、名前がなければ ID を示し、重なるときは ID を添える。"""
    names = {key: item["name"].strip() or key for key, item in items.items()}
    count = Counter(names.values())
    names = {key: name if count[name] == 1 else f"{name}（{key}）" for key, name in names.items()}
    return dict(sorted(names.items(), key=lambda item: (item[1].casefold(), item[0])))


def identity(key: str, item: dict) -> str:
    """名前で示した項目に添える、ID と説明。"""
    memo = shortened(item["memo"])
    return f"ID: {key}\n{memo}" if memo else f"ID: {key}"


class AssetLibrary:
    """プロジェクトの素材の表と、実際のファイルをつなぐ。"""

    def __init__(self, project: Path, shared: dict):
        self.project = project
        self.shared = shared
        self._animations = {}
        self._states = {}
        self._behaviors = {}
        self._about = {}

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

    def animations(self, asset_id: str) -> dict | None:
        """アニメーションの {ID: 名前と説明}。ファイルが見つからなければ None。"""
        if asset_id not in self._animations:
            try:
                folder = self.file(asset_id).parent / "Animations"
                found = {path.stem: described(_read(path)) for path in sorted(folder.glob("*.json"))}
            except (AssetError, OSError):
                found = None
            self._animations[asset_id] = found
        return self._animations[asset_id]

    def states(self, asset_id: str) -> dict | None:
        """アニメーションの切り替え方の {"groups": グループの一覧, "events": イベント名の一覧}。読めなければ None。"""
        if asset_id not in self._states:
            try:
                folder = self.file(asset_id).parent
                motions = [_read(path) for path in sorted((folder / "Animations").glob("*.json"))]
                events = [item["name"] for data in motions if data for item in data.get("events", [])]
                found = {"groups": read_groups(folder), "events": list(dict.fromkeys(events))}
            except (AssetError, OSError, ValueError, KeyError, TypeError, AttributeError):
                found = None
            self._states[asset_id] = found
        return self._states[asset_id]

    def behaviors(self, asset_id: str) -> dict | None:
        """パーティクルの挙動の {ID: 名前、説明、繰り返すか}。読めなければ None。"""
        if asset_id not in self._behaviors:
            try:
                data = _read(self.file(asset_id))
                found = {item["id"]: {**described(item), "loop": item.get("loop") is True} for item in data.get("behaviors", [])}
            except (AssetError, OSError, KeyError, TypeError, AttributeError):
                found = None
            self._behaviors[asset_id] = found
        return self._behaviors[asset_id]

    def about(self, asset_id: str) -> dict:
        """制作ツールで付けた名前と説明。ファイルが見つからなければ空。"""
        if asset_id not in self._about:
            try:
                path = self.file(asset_id)
                data = _read(path) if path.suffix.lower() == ".json" else _sound_source(path)
            except (AssetError, OSError):
                data = None
            self._about[asset_id] = described(data)
        return self._about[asset_id]

    def find(self, name: str) -> list[dict]:
        """ルートフォルダの中にある候補。

        name と memo は、SpriteMaster で付けた名前と説明。重なることがあるため、表示と識別名の初めの値に使い、
        素材の識別には使わない。
        音声の種別は、登録するときに決めるため付けない。
        """
        root = self.root(name)
        registered = {}
        for key, item in sorted(self.shared["assets"].items()):
            registered.setdefault((ROOTS[item["kind"]], item["path"].replace("\\", "/")), []).append(key)
        found = []
        for folder, folders, files in os.walk(root):
            # 制作ツールの管理用のフォルダは調べない
            folders[:] = sorted(item for item in folders if not item.startswith("."))
            for file in sorted(files):
                path = Path(folder) / file
                item = {"path": path.relative_to(root).as_posix()}
                if name == "sprites":
                    sprite = _sprite(path)
                    if sprite is None:
                        continue
                    item |= sprite
                elif path.suffix.lower() not in _SOUND_SUFFIXES:
                    continue
                item["assetIds"] = registered.get((name, item["path"]), [])
                found.append(item)
        return found


def _sprite(path: Path) -> dict | None:
    """種別、名前、説明。複合スプライトでもパーティクルでもなければ None。"""
    if path.suffix.lower() != ".json":
        return None
    data = _read(path)
    if not isinstance(data, dict) or data.get("type") not in _SPRITE_TYPES:
        return None
    return {"kind": _SPRITE_TYPES[data["type"]], **described(data)}


def _sound_source(path: Path):
    """音声と同じ名前の、制作データの中身。なければ None。"""
    # RetroMusicMaster の見本は、曲のフォルダの中の output に音声を置く
    folders = [path.parent, *[path.parent.parent] * (path.parent.name.lower() == "output")]
    for folder in folders:
        for suffix in _SOUND_SOURCES:
            if (source := folder / f"{path.stem}{suffix}").is_file():
                return _read(source)
    return None


def _read(path: Path):
    """JSON の中身。読めなければ None。"""
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
