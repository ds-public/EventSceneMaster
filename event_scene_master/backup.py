"""未保存の編集のバックアップ。プロジェクトに 1 つだけ置き、上書きする。"""

from datetime import datetime
import json
import os
from pathlib import Path

from .script import check_script, check_shared


def _path(store) -> Path:
    return store.editor / "Backup.json"


def write_backup(store, revision, scripts, shared) -> None:
    """途中の状態を見せないよう、書き終えてから置き換える。"""
    path = _path(store)
    temporary = path.with_suffix(".tmp")
    value = {"formatVersion": 2, "savedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
             "revision": revision, "scripts": scripts, "shared": shared}
    with temporary.open("wb") as file:
        file.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def drop_backup(store) -> None:
    _path(store).unlink(missing_ok=True)


def read_backup(store, revision):
    """(日時, スクリプトの一覧, 共有データ)。ない、壊れている、または取った後に保存されている場合は None。

    保存するたびに版が変わるため、元にした版が今の版と違えば、保存の方が新しい。
    """
    try:
        value = json.loads(_path(store).read_bytes())
        if value["formatVersion"] != 2 or value["revision"] != revision:
            return None
        for entry in value["scripts"]:
            if (check_script(entry["script"])["scriptId"] != entry["scriptId"] or not isinstance(entry["fileId"], str)
                    or not isinstance(entry["deploy"], bool)):
                return None
        # 解像度を変えられるようになる前の控えには、解像度がない
        shared = {"resolution": store.inspect()["resolution"], **value["shared"]}
        return datetime.fromisoformat(value["savedAt"]), value["scripts"], check_shared(shared)
    except (OSError, ValueError, KeyError, TypeError):
        return None
