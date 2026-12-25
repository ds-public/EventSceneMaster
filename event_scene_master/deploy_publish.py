"""配布フォルダを中断から復旧できる手順で切り替える。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile

from .assets import sha256_stream
from .storage import ProjectError


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _tree(path: Path) -> dict | None:
    """所有の確認にファイルの内容と空ディレクトリを含める。"""
    if _linked(path):
        raise ProjectError("output_conflict", "配布先にリンクは使用できません。", str(path))
    if not path.exists():
        return None
    if not path.is_dir():
        raise ProjectError("output_conflict", "配布フォルダと同名のファイルがあります。", str(path))
    result = {}
    pending = [path]
    while pending:
        for item in pending.pop().iterdir():
            name = item.relative_to(path).as_posix()
            if _linked(item):
                raise ProjectError("output_conflict", "配布フォルダ内にリンクがあります。", str(item))
            if item.is_dir():
                result[name + "/"] = None
                pending.append(item)
            else:
                with item.open("rb") as stream:
                    result[name] = sha256_stream(stream)
    return result


def _record(path: Path, data: dict | None) -> None:
    if data is None:
        path.unlink(missing_ok=True)
        return
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read(path: Path):
    if _linked(path):
        raise ProjectError("output_conflict", "配布管理ファイルにリンクは使用できません。", str(path))
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_bytes())
    except ValueError as error:
        raise ProjectError("invalid_publish_state", "配布管理ファイルを読み込めません。", str(path)) from error
    if not isinstance(value, dict):
        raise ProjectError("invalid_publish_state", "配布管理ファイルが不正です。", str(path))
    return value


@contextmanager
def _exclusive(path: Path):
    if _linked(path):
        raise ProjectError("output_conflict", "ロックにリンクは使用できません。", str(path))
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise ProjectError("deploy_busy", "同じ出力先で配布処理が進行中です。", str(path)) from error
            try:
                yield
            finally:
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ProjectError("deploy_busy", "同じ出力先で配布処理が進行中です。", str(path)) from error
            yield


class Publisher:
    """出力先の EventScenes だけを所有・切り替えする。"""

    def __init__(self, output: Path):
        self.output = output
        self.target = output / "EventScenes"
        self.state = output.parent / f".{output.name}.eventscene-deploy"
        self.stage = self.state / "stage"
        self.backup = self.state / "backup"
        self.journal = self.state / "pending.json"
        self.managed = self.state / "managed.json"
        self.owner = self.state / "owner.json"

    @contextmanager
    def access(self):
        if _linked(self.state):
            raise ProjectError("output_conflict", "配布管理先にリンクは使用できません。", str(self.state))
        self.state.mkdir(parents=True, exist_ok=True)
        with _exclusive(self.state / "lock"):
            expected = {"formatVersion": 1, "output": str(self.output)}
            owner = _read(self.owner)
            if owner is None and {item.name for item in self.state.iterdir()} == {"lock"}:
                _record(self.owner, expected)
            elif owner != expected:
                raise ProjectError("output_conflict", "出力先の所有記録を確認できません。", str(self.state))
            self.recover()
            yield self

    def _clean(self, path: Path):
        # 再帰削除は配布管理先の固定名に限り、解決済みの親も確認する。
        if (path not in (self.stage, self.backup) or _linked(path)
                or path.resolve().parent != self.state.resolve()):
            raise ProjectError("output_conflict", "配布の一時フォルダを確認できません。", str(path))
        if path.exists():
            shutil.rmtree(path)

    def recover(self):
        pending = _read(self.journal)
        if pending is None:
            if self.backup.exists() or _linked(self.backup):
                raise ProjectError("invalid_publish_state", "復旧記録のないバックアップがあります。", str(self.backup))
            self._clean(self.stage)
            return
        if set(pending) != {"old", "new"} or not isinstance(pending["new"], dict):
            raise ProjectError("invalid_publish_state", "配布の復旧記録が不正です。", str(self.journal))
        old, new = pending["old"], pending["new"]
        current, backup = _tree(self.target), _tree(self.backup)
        if backup is not None and backup != old:
            cleanup_interrupted = (current == new and _read(self.managed) == new
                                   and isinstance(old, dict) and backup.items() <= old.items())
            if not cleanup_interrupted:
                raise ProjectError("output_conflict", "復旧用の配布フォルダが変更されています。", str(self.backup))
        if current == new:
            _record(self.managed, new)
        elif current == old:
            _record(self.managed, old)
        elif current is None and backup == old:
            self.backup.rename(self.target)
            _record(self.managed, old)
        else:
            raise ProjectError("output_conflict", "中断後の配布先が変更されているため復旧できません。", str(self.target))
        self._clean(self.stage)
        self._clean(self.backup)
        self.journal.unlink()

    def prepare(self):
        self.check_current()
        self.stage.mkdir()
        return self.stage

    def check_current(self):
        current = _tree(self.target)
        recorded = _read(self.managed)
        if current is not None and current != recorded:
            raise ProjectError("output_conflict", "配布先は未管理か、配布後に変更されています。", str(self.target))
        return current

    def publish(self):
        current = self.check_current()
        staged = _tree(self.stage)
        if staged is None:
            raise ProjectError("invalid_publish_state", "検証済みの出力がありません。", str(self.stage))
        self.output.mkdir(exist_ok=True)
        _record(self.journal, {"old": current, "new": staged})
        try:
            if current is not None:
                self.target.rename(self.backup)
            self.stage.rename(self.target)
        except OSError:
            self.recover()
            raise
        self.recover()
