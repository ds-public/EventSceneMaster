"""未保存の編集のバックアップ。プロジェクトに 1 つだけ置き、上書きする。"""

from datetime import datetime
import json
import os
from pathlib import Path


def _path(store) -> Path:
    return store.editor / "Backup.json"


def write_backup(store, revision, scenes) -> None:
    """途中の状態を見せないよう、書き終えてから置き換える。"""
    path = _path(store)
    temporary = path.with_suffix(".tmp")
    value = {"formatVersion": 1, "savedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
             "revision": revision, "scenes": scenes}
    with temporary.open("wb") as file:
        file.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def drop_backup(store) -> None:
    _path(store).unlink(missing_ok=True)


def read_backup(store, revision):
    """(日時, シーンの一覧)。ない、壊れている、または取った後に保存されている場合は None。

    保存するたびに版が変わるため、元にした版が今の版と違えば、保存の方が新しい。
    """
    try:
        value = json.loads(_path(store).read_bytes())
        if value["formatVersion"] != 1 or value["revision"] != revision:
            return None
        for scene in value["scenes"]:
            if not (isinstance(scene["scriptId"], str) and isinstance(scene["name"], str)
                    and isinstance(scene["deploy"], bool) and isinstance(scene["original"]["commands"], list)):
                return None
        return datetime.fromisoformat(value["savedAt"]), value["scenes"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
