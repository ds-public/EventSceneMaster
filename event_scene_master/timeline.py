"""仮想時刻に沿った演出状態と並行処理の管理。"""

from copy import deepcopy
from dataclasses import dataclass


class PlaybackError(ValueError):
    """スクリプトの実行を停止させる診断。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Operation:
    id: str
    kind: str
    target: str | None
    start: float
    duration: float | None
    waitable: bool
    data: dict


def _interpolate(start, end, progress):
    if isinstance(start, str):
        def channels(color):
            raw = bytes.fromhex(color[1:])
            return raw if len(raw) == 4 else raw + b"\xff"
        return "#" + bytes(round(a + (b - a) * progress)
                           for a, b in zip(channels(start), channels(end))).hex().upper()
    return start * (1 - progress) + end * progress


class Timeline:
    """表示状態、入力表示、タイマーを持つ。描画と音声はイベントで接続する。"""

    def __init__(self, emit):
        self.now = 0.0
        # None は形式版 1 の背景にだけ使う内部キー。
        self.sprites: dict[str | None, dict] = {}
        self.fade: dict | None = None
        self.operations: dict[str, Operation] = {}
        self.emit = emit
        self._serial = 0

    def start(self, kind, command, *, duration=None, waitable=False, target=None, data=None):
        operation_id = command.get("operationId")
        if operation_id is None:
            while operation_id is None or operation_id in self.operations:
                self._serial += 1
                operation_id = f"@{self._serial}"
        elif operation_id in self.operations:
            raise PlaybackError("operation_conflict", "実行中の処理 ID が重複しています。")
        operation = Operation(operation_id, kind, target, self.now, duration, waitable, data or {})
        self.operations[operation_id] = operation
        self.emit("operation_started", operationId=operation.id, kind=kind,
                  target=target, data=operation.data)
        self._sample(operation)
        return operation.id

    def sample(self, now):
        self.now = now
        for operation in tuple(self.operations.values()):
            self._sample(operation)

    def _sample(self, operation):
        if operation.duration is None:
            return
        complete = self.now >= operation.start + operation.duration
        progress = 1.0 if complete else (self.now - operation.start) / operation.duration
        if operation.kind == "tween":
            start, end = operation.data["from"], operation.data["to"]
            pose = {key: _interpolate(start[key], end[key], progress) for key in start}
            self.sprites[operation.target].update(pose)
            self.emit("sprite_updated", instanceName=operation.target, pose=pose)
        elif operation.kind == "fade":
            mode = operation.data["mode"]
            self.fade = {**operation.data, "progress": progress,
                         "opacity": 1 - progress if mode == "in" else progress}
            if complete and mode == "in":
                self.fade = None
            self.emit("fade_changed", fade=self.fade)
        if complete:
            self.stop(operation.id, "completed")

    def stop(self, operation_id, reason="stopped"):
        operation = self.operations.pop(operation_id, None)
        if operation is not None:
            self.emit("operation_ended", operationId=operation.id, kind=operation.kind,
                      target=operation.target, reason=reason)

    def stop_matching(self, predicate):
        for operation in tuple(self.operations.values()):
            if predicate(operation):
                self.stop(operation.id)

    def waiting(self):
        return any(operation.waitable for operation in self.operations.values())

    def remove(self, name):
        self.sprite(name)
        self.stop_matching(lambda operation: operation.kind in {"tween", "animation"} and operation.target == name)
        del self.sprites[name]
        self.emit("sprite_removed", instanceName=name)

    def sprite(self, name):
        if name not in self.sprites:
            raise PlaybackError("unknown_instance", f"スプライトがありません: {name}")
        return self.sprites[name]

    def clear_legacy_background(self):
        self.stop_matching(lambda operation: operation.kind == "animation" and operation.target is None)
        if self.sprites.pop(None, None) is not None:
            self.emit("background_changed", assetId=None)

    def finish(self, keep):
        self.stop_matching(lambda operation: True)
        self.fade = None
        self.emit("fade_changed", fade=None)
        if keep:
            legacy = self.sprites.pop(None, None)
            retained = {"sprites": deepcopy(self.sprites)}
            if legacy is not None:
                retained["background"] = legacy["assetId"]
            self.sprites.clear()
            self.emit("displays_transferred", **retained)
            return retained
        self.clear_legacy_background()
        for name in tuple(self.sprites):
            self.remove(name)
        return None
