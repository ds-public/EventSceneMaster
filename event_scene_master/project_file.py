"""プロジェクトの管理ファイル。名前、説明、名称変換の表、素材のルート、イベントの起点を、フォルダの直下に置く。

なくてもプロジェクトは使える。次に保存したときに作る。
手順の参考: SpriteMaster sprite_master/adapters/workspace.py
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from .assets import relative_name

SUFFIX = ".esm.json"
HEAD = {"type": "EventSceneProject", "formatVersion": 1}
NAME_LENGTH, MEMO_LENGTH = 100, 1000
KEYS = "name", "memo", "textConversion", "roots", "events", "savedAt"
_TEXTS = "name", "memo", "textConversion", "savedAt"


def project_file(root: Path) -> Path:
    """使う管理ファイル。フォルダの名前を変えても使えるよう、1 つだけなら、フォルダと名前が違っていてもよい。"""
    found = [path for path in root.glob("*" + SUFFIX) if path.is_file()]
    own = root / (root.name + SUFFIX)
    same = [path for path in found if path.name.casefold() == own.name.casefold()]
    if same or len(found) == 1:
        return (same or found)[0]
    if found:
        raise ValueError(f"プロジェクトの管理ファイルが複数あります。{own.name} だけを残してください。")
    return own


def project_root(path: Path) -> Path:
    """指定がプロジェクトの管理ファイルなら、そのフォルダを返す。ほかはフォルダの指定とみなす。"""
    if not path.name.casefold().endswith(SUFFIX) or path.is_dir():
        return path
    path = path.absolute()
    if not path.is_file():
        raise ValueError(f"プロジェクトの管理ファイルがありません。{path}")
    if (used := project_file(path.parent)).name.casefold() != path.name.casefold():
        raise ValueError(f"このフォルダでは {used.name} を使います。")
    return path.parent


def check(value) -> dict:
    if not isinstance(value, dict) or any(value.get(key) != item for key, item in HEAD.items()):
        raise ValueError("プロジェクトの管理ファイルではないか、対応していない版です。")
    values = {key: item for key, item in value.items() if key not in HEAD}
    roots, events = values.get("roots", {}), values.get("events", [])
    if (not values.keys() <= set(KEYS) or not all(isinstance(values.get(key, ""), str) for key in _TEXTS)
            or not isinstance(roots, dict) or not roots.keys() <= {"sprites", "sounds"}
            or not isinstance(events, list) or not all(isinstance(item, str) for item in (*roots.values(), *events))):
        raise ValueError("プロジェクトの管理ファイルの項目が正しくありません。")
    if len(values.get("name", "")) > NAME_LENGTH or len(values.get("memo", "")) > MEMO_LENGTH:
        raise ValueError(f"プロジェクト名は {NAME_LENGTH} 文字、説明は {MEMO_LENGTH} 文字以内にしてください。")
    if "textConversion" in values:
        relative_name(values["textConversion"])
    if "savedAt" in values:
        datetime.strptime(values["savedAt"], "%Y-%m-%dT%H:%M:%SZ")
    return values


def read_project(root: Path) -> dict:
    """KEYS の項目のうち、あるもの。管理ファイルがなければ空。"""
    path = project_file(root)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    try:
        return check(json.loads(raw.decode("utf-8")))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{path.name} を読めません。{error}") from error


def saved_at(root: Path, other: Path) -> datetime:
    """最後に保存した日時。記録がなければ、other の更新日時。"""
    text = read_project(root).get("savedAt")
    found = (datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if text else
             datetime.fromtimestamp(other.stat().st_mtime, timezone.utc))
    return found.astimezone()


def write_project(root: Path, **changes) -> dict:
    """今の内容に changes を加え、保存した日時とともに書く。"""
    path = project_file(root)
    values = {**read_project(root), **changes, "savedAt": f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}
    values = {key: values[key] for key in KEYS if values.get(key)}
    check({**HEAD, **values})
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as file:
            file.write((json.dumps({**HEAD, **values}, ensure_ascii=False, indent="\t") + "\n").encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return values
