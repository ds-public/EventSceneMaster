"""イベントスクリプトを外部クロックで進行させる実行基盤。"""

from copy import deepcopy
from dataclasses import dataclass, field
import math
import operator
import re

from .assets import AssetError
from .project import validate_project
from .timeline import PlaybackError, Timeline
from .validation import Diagnostic, DocumentKind, _int, _number, _typed, validate_document


@dataclass(frozen=True)
class RuntimeIssue:
    code: str
    script_id: str
    path: str
    call_path: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class RuntimeResult:
    status: str
    outputs: dict = field(default_factory=dict)
    displays: dict | None = None
    error: RuntimeIssue | None = None


@dataclass
class _Block:
    commands: list
    path: str
    index: int = 0
    loop: dict | None = None


@dataclass
class _Frame:
    script_id: str
    blocks: list[_Block]
    pivot: dict
    local: dict
    local_types: dict
    output_types: dict
    bindings: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)


_OPERATORS = {"==": operator.eq, "!=": operator.ne, "<": operator.lt,
              "<=": operator.le, ">": operator.gt, ">=": operator.ge}
_TEXT = re.compile(r"%%|%([^%\r\n]+)%")
_DEFAULT_LIMITS = {"maxCommandsPerFrame": 256, "maxCommandsWithoutWait": 100000, "maxCallDepth": 64}


class EventRuntime:
    """開始・フレーム時刻・入力を受け取り、演出イベントと終了結果を返す。"""

    def __init__(self, scripts, settings, assets, *, emit=None, media_duration=None,
                 resolve_asset=None, document_kind=DocumentKind.ORIGINAL):
        self.scripts = deepcopy(list(scripts))
        self.settings = deepcopy(settings)
        self.assets = deepcopy(assets)
        self._sink = emit if emit is not None else lambda event: None
        self._media_duration = media_duration if media_duration is not None else lambda asset, animation: None
        self._resolve_asset = resolve_asset
        self._document_kind = document_kind
        self.timeline = Timeline(self._emit)
        self.result: RuntimeResult | None = None
        self.frame: _Frame | None = None
        self.stack: list[_Frame] = []
        self.scene_variables: dict = {}
        self.message: str | None = None
        self.choices: list | None = None
        self._choice_target: dict | None = None
        self._blocked: tuple[str, dict | None] | None = None
        self._steps = 0
        self._path = ""
        self._keep = False
        self._game_outputs = {}
        self._entry = ""

    @classmethod
    def from_project(cls, store, token=None, **ports):
        """工程 2 のスナップショットと工程 3 の素材解決を接続する。"""
        return cls.from_snapshot(store, store.inspect(token), **ports)

    @classmethod
    def from_snapshot(cls, store, snapshot, **ports):
        """保存済みの素材を用いて、GUI の未保存原本からも再生できる。"""
        from .assets import local_file

        def asset(asset_id):
            entry = snapshot["assets"]["assets"][asset_id]
            return {"path": str(local_file(store.assets_root, entry["path"])),
                    "dependencies": [str(local_file(store.assets_root, name))
                                     for name in entry.get("dependencies", [])]}

        return cls((scene["original"] for scene in snapshot["scenes"]),
                   snapshot["settings"], snapshot["assets"], resolve_asset=asset, **ports)

    def _emit(self, event_type, **data):
        self._sink({"type": event_type, "time": self.timeline.now, **deepcopy(data)})

    def start(self, script_id: str, width: int, height: int, inputs=None):
        """入力と契約を検証して開始する。開始フレームは advance で実行する。"""
        if self.frame is not None or self.result is not None:
            raise RuntimeError("実行済みのインスタンスは再利用できません。")
        self._entry = script_id
        for document, kind in ((self.settings, DocumentKind.SETTINGS), (self.assets, DocumentKind.ASSETS)):
            diagnostics = validate_document(document, kind)
            if diagnostics:
                return self._invalid(diagnostics[0])
        diagnostics = validate_project(self.scripts, self._document_kind)
        if diagnostics:
            # 移動先不足は、配布時に許容した参照切れとして到達時に報告する。
            hard = [item for item in diagnostics if item.code != "unknown_script"]
            if hard:
                issue = hard[0]
                index, _, path = issue.path.lstrip("/").partition("/")
                source = self.scripts[int(index)] if index.isdecimal() else {}
                script = source.get("scriptId", script_id) if isinstance(source, dict) else script_id
                return self._invalid(issue, script, "/" + path if path else "")
        self._scripts = {script["scriptId"]: script for script in self.scripts}
        self._limits = {**_DEFAULT_LIMITS, **self.settings.get("executionLimits", {})}
        try:
            if any(type(value) is not int or value <= 0 for value in (width, height)):
                raise PlaybackError("invalid_viewport", "ビューポートには正の整数の寸法が必要です。")
            self._size = {"x": width, "y": height}
            script = self._script(script_id)
            self._input = self._arguments(script.get("gameInputs", {}), inputs if inputs is not None else {})
            self._game_types = {name: item["type"] for name, item in script.get("gameOutputs", {}).items()}
            self._scene_types = {}
            for item in self.scripts:
                for name, declaration in item.get("sceneVariables", {}).items():
                    self.scene_variables.setdefault(name, self._check_value(
                        declaration["initialValue"], declaration["type"], name,
                    ))
                    self._scene_types[name] = declaration["type"]
            for name, value in self._input.items():
                if name in self._scene_types:
                    self._put({"scope": "scene", "name": name}, value,
                              source_type=script["gameInputs"][name]["type"])
            parameters = self._arguments(script.get("parameters", {}), {})
            self.frame = self._new_frame(script, self.settings["viewportPivot"], parameters)
        except PlaybackError as error:
            return self._invalid(Diagnostic(error.code, "", str(error)))
        return self.result

    def _invalid(self, issue, script_id=None, path=None):
        script_id = script_id if script_id is not None else self._entry
        self.result = RuntimeResult("error", error=RuntimeIssue(
            issue.code, script_id, issue.path if path is None else path, (script_id,), issue.message,
        ))
        return self.result

    def _script(self, script_id):
        if script_id not in self._scripts:
            raise PlaybackError("unknown_script", f"参照先のシーンがありません: {script_id}")
        return self._scripts[script_id]

    def _check_value(self, value, expected, name, source_type=None):
        if (source_type is not None and source_type != expected) or not _typed(value, expected):
            raise PlaybackError("type_mismatch", f"{name} は {expected} 型で指定してください。")
        return float(value) if expected == "float" else value

    def _arguments(self, declarations, values):
        if not isinstance(values, dict):
            raise PlaybackError("invalid_arguments", "名前付きの入力を指定してください。")
        if values.keys() - declarations.keys():
            raise PlaybackError("unknown_argument", "宣言されていない入力があります。")
        result = {}
        for name, declaration in declarations.items():
            if name not in values and "defaultValue" not in declaration:
                raise PlaybackError("missing_argument", f"必須入力がありません: {name}")
            value = values[name] if name in values else declaration["defaultValue"]
            result[name] = self._check_value(value, declaration["type"], name)
        return result

    def _new_frame(self, script, pivot, inputs, bindings=None):
        frame = _Frame(script["scriptId"], [_Block(script["commands"], "/commands")],
                       dict(script.get("viewportPivot", pivot)), {}, {},
                       {name: item["type"] for name, item in script.get("returns", {}).items()},
                       bindings or {})
        self._declare_locals(frame, script)
        for name, value in inputs.items():
            frame.local_types[name] = script["parameters"][name]["type"]
            frame.local[name] = value
        return frame

    def _declare_locals(self, frame, script):
        for name, item in script.get("localVariables", {}).items():
            if name in frame.local_types and frame.local_types[name] != item["type"]:
                raise PlaybackError("type_mismatch", f"遷移先のローカル変数の型が一致しません: {name}")
            frame.local_types[name] = item["type"]
            frame.local.setdefault(name, self._check_value(item["initialValue"], item["type"], name))

    def _slot(self, target, frame=None):
        if target["scope"] == "scene":
            values, types = self.scene_variables, self._scene_types
        else:
            frame = frame or self.frame
            values, types = frame.local, frame.local_types
        name = target["name"]
        if name not in types:
            raise PlaybackError("unknown_variable", f"未宣言の変数です: {name}")
        return values, name, types[name]

    def _value(self, expression):
        if expression["kind"] == "literal":
            return expression["value"]
        values, name, _ = self._slot(expression)
        return values[name]

    def _value_type(self, expression):
        return self._slot(expression)[2] if expression["kind"] == "variable" else None

    def _put(self, target, value, source_type=None):
        values, name, expected = self._slot(target)
        values[name] = self._check_value(value, expected, name, source_type)

    def _condition(self, condition):
        if "instanceExists" in condition:
            name = self._value(condition["instanceExists"])
            if not isinstance(name, str):
                raise PlaybackError("type_mismatch", "存在確認のインスタンス名は文字列で指定してください。")
            return name in self.timeline.sprites
        return _OPERATORS[condition["operator"]](self._value(condition["left"]), self._value(condition["right"]))

    def advance(self, now: float):
        """単調な秒時刻で１フレーム実行する。実時間の sleep は行わない。"""
        if not _number(now) or now < self.timeline.now:
            raise ValueError("時刻は有限で単調非減少の秒数を指定してください。")
        if self.result is not None:
            return self.result
        if self.frame is None:
            raise RuntimeError("先に start を実行してください。")
        if self._blocked is not None and now > self.timeline.now:
            self._steps = 0
        try:
            self.timeline.sample(now)
            for _ in range(self._limits["maxCommandsPerFrame"]):
                if self.result is not None or not self._resume():
                    break
                if not self.frame.blocks and not self.stack and self.message is not None:
                    self._blocked = ("input", None)
                    break
                self._step()
        except (PlaybackError, AssetError) as error:
            self._fail(error)
        return self.result

    def _step(self):
        while self.frame.blocks:
            block = self.frame.blocks[-1]
            if block.loop is not None:
                self._path = block.path
                self._count()
                self._iterate(block)
                return
            if block.index < len(block.commands):
                self._path = f"{block.path}/{block.index}"
                command = block.commands[block.index]
                block.index += 1
                self._count()
                self._execute(command)
                return
            self.frame.blocks.pop()
        self._path = "/commands"
        if self.stack:
            self._count()
            self._return({})
        elif self.message is not None:
            self._blocked = ("input", None)
        else:
            self._finish("completed")

    def _count(self):
        self._steps += 1
        if self._steps > self._limits["maxCommandsWithoutWait"]:
            raise PlaybackError("execution_limit", "待機なしの連続実行上限を超えました。")

    def _push(self, commands, suffix):
        if commands:
            self.frame.blocks.append(_Block(commands, f"{self._path}/{suffix}"))

    def _iterate(self, block):
        loop = block.loop
        command = loop["command"]
        active = True
        if command["command"] == "For":
            active = loop["next"] < loop["end"]
            if active:
                self._put(command["counter"], loop["next"])
                loop["next"] += loop["step"]
        elif command["command"] == "While":
            active = self._condition(command["condition"])
        if active:
            self._push(command["commands"], "commands")
        else:
            self.frame.blocks.pop()

    def _loop(self, command):
        loop = {"command": command}
        if command["command"] == "For":
            values = {key: self._value(command[key]) for key in ("start", "endExclusive")}
            step = self._value(command.get("step", {"kind": "literal", "value": 1}))
            if not all(_int(value) for value in (*values.values(), step)) or step <= 0:
                raise PlaybackError("invalid_loop", "for の開始値・上限・増分は整数で、増分は正でなければなりません。")
            loop.update(next=values["start"], end=values["endExclusive"], step=step)
        self.frame.blocks.append(_Block([], self._path, loop=loop))

    def _break(self):
        for index in range(len(self.frame.blocks) - 1, -1, -1):
            if self.frame.blocks[index].loop is not None:
                del self.frame.blocks[index:]
                return
        raise PlaybackError("invalid_break", "繰り返しの外で Break を実行できません。")

    def _call(self, command):
        if len(self.stack) >= self._limits["maxCallDepth"]:
            raise PlaybackError("call_depth", "呼び出し深さの上限を超えました。")
        target = self._script(command["targetScriptId"])
        values = {name: self._value(value) for name, value in command.get("arguments", {}).items()}
        inputs = self._arguments(target.get("parameters", {}), values)
        child = self._new_frame(target, self.frame.pivot, inputs, command.get("results", {}))
        self.stack.append(self.frame)
        self.frame = child

    def _jump(self, command):
        script = self._script(command["targetScriptId"])
        self._declare_locals(self.frame, script)
        self.frame.script_id = script["scriptId"]
        self.frame.blocks = [_Block(script["commands"], "/commands")]
        self.frame.pivot = dict(script.get("viewportPivot", self.frame.pivot))

    def _output(self, name, expression, declarations, outputs):
        if name not in declarations:
            raise PlaybackError("unknown_output", f"宣言されていない出力です: {name}")
        outputs[name] = self._check_value(self._value(expression), declarations[name], name,
                                          self._value_type(expression))

    def _return(self, explicit):
        if not self.stack:
            raise PlaybackError("empty_return", "復帰先がありません。")
        caller = self.stack[-1]
        outputs = dict(self.frame.outputs)
        for name, expression in explicit.items():
            self._output(name, expression, self.frame.output_types, outputs)
        writes = []
        used = set()
        for name, target in self.frame.bindings.items():
            if name not in outputs:
                raise PlaybackError("missing_output", f"受け取りを指定した出力が未設定です: {name}")
            values, key, expected = self._slot(target, caller)
            slot = (id(values), key)
            if slot in used:
                raise PlaybackError("output_conflict", "戻り値の格納先が重複しています。")
            used.add(slot)
            writes.append((values, key, self._check_value(outputs[name], expected, name,
                                                         self.frame.output_types.get(name))))
        for values, key, output in writes:
            values[key] = output
        self.frame = self.stack.pop()

    def _resume(self):
        if self._blocked is None:
            return True
        kind, command = self._blocked
        if kind == "input" or (kind == "wait" and self.timeline.waiting()):
            return False
        if kind in {"message", "choices"}:
            if self.message is not None or self.choices is not None:
                return False
            if kind == "message" and command.get("waitForRunning", True) and self.timeline.waiting():
                return False
            self._blocked = None
            self._show_input(kind, command)
            return self._blocked is None
        self._blocked = None
        return True

    def _show_input(self, kind, command):
        if kind == "message":
            def replace(match):
                if match[0] == "%%":
                    return "%"
                name = match[1]
                if name not in self._input:
                    raise PlaybackError("unknown_input", f"未宣言のメッセージ入力です: {name}")
                return str(self._input[name])
            self.message = _TEXT.sub(replace, command["text"])
            self._emit("message_shown", text=self.message)
            if command.get("waitForRunning", True):
                self._blocked = ("input", None)
        else:
            self.choices = deepcopy(command["choices"])
            self._choice_target = command["target"]
            self._blocked = ("input", None)
            self._emit("choices_shown", choices=self.choices)

    def acknowledge(self) -> bool:
        """表示中のメッセージを送り、次のフレームで命令列を再開する。"""
        if self.message is None or self.result is not None:
            return False
        self.message = None
        self._emit("message_cleared")
        self._input_received()
        return True

    def choose(self, selection: str) -> bool:
        """表示中の選択肢を ID で確定する。"""
        match = next(((index, item) for index, item in enumerate(self.choices or ())
                      if item["id"] == selection), None)
        if match is None:
            return False
        index, item = match
        self._put(self._choice_target, selection, source_type="string")
        self._push(item.get("commands", []), f"choices/{index}/commands")
        self.choices = None
        self._choice_target = None
        self._emit("choices_cleared")
        self._input_received()
        return True

    def _input_received(self):
        self._steps = 0
        if self._blocked and self._blocked[0] == "input":
            self._blocked = None

    def _asset(self, asset_id, kind):
        entry = self.assets["assets"].get(asset_id)
        if entry is None or entry["kind"] != kind:
            raise PlaybackError("unknown_asset", f"指定した種別の素材がありません: {asset_id}")
        return {**entry, **(self._resolve_asset(asset_id) if self._resolve_asset else {}), "assetId": asset_id}

    def _coordinate(self, value, axis):
        parsed = float(value[:-2]) if value.endswith("px") else float(value) * self._size[axis]
        if not math.isfinite(parsed):
            raise PlaybackError("invalid_coordinate", "配置座標が範囲外です。")
        return parsed

    def _pose(self, command, base):
        pose = {key: command[key] for key in ("rotation", "scale", "alpha", "color", "blendColor", "blendFactor") if key in command}
        for axis in ("x", "y"):
            absolute, relative = f"position_{axis}", f"relative_position_{axis}"
            if absolute in command:
                pose[axis] = self.frame.pivot[axis] * self._size[axis] + self._coordinate(command[absolute], axis)
            elif relative in command:
                pose[axis] = base[axis] + self._coordinate(command[relative], axis)
            if axis in pose and not math.isfinite(pose[axis]):
                raise PlaybackError("invalid_coordinate", "配置座標が範囲外です。")
        return pose

    def _add_sprite(self, command):
        name = command["instanceName"]
        if name in self.timeline.sprites:
            raise PlaybackError("duplicate_instance", f"インスタンス名が重複しています: {name}")
        asset = self._asset(command["assetId"], "sprite")
        base = {axis: self.frame.pivot[axis] * self._size[axis] for axis in ("x", "y")}
        pose = {**base, "rotation": 0, "scale": 1, "alpha": 1, "blendFactor": 0,
                "priority": command.get("priority", 0.0),
                **self._pose(command, base)}
        self.timeline.sprites[name] = {"assetId": command["assetId"], **pose}
        self._emit("sprite_shown", instanceName=name, pose=pose, asset=asset)

    def _tween(self, command):
        name = command["instanceName"]
        base = self.timeline.sprite(name)
        start = self._pose(command["from"], base)
        end = self._pose(command["to"], base)
        for operation in self.timeline.operations.values():
            if operation.kind == "tween" and operation.target == name and start.keys() & operation.data["from"].keys():
                raise PlaybackError("tween_conflict", "同じプロパティの Tween が実行中です。")
        self.timeline.start("tween", command, target=name, duration=command["duration"],
                            waitable=command.get("waitable", True), data={"from": start, "to": end})

    def _media(self, command):
        if command["command"] == "PlayAudio":
            asset = self._asset(command["assetId"], "audio")
            duration = None if command.get("loop", False) else self._duration(asset, None)
            if duration is not None:
                duration /= command.get("pitch", 1)
            self.timeline.start("audio", command, target=command["assetId"], duration=duration,
                                data={"volume": 1, "pitch": 1, "pan": 0, "loop": False, **command, "asset": asset})
        else:
            name = command["instanceName"]
            asset = self._asset(self.timeline.sprite(name)["assetId"], "sprite")
            mode = command.get("mode", "oneShot")
            duration = self._duration(asset, command["animationId"]) if mode == "oneShot" else None
            self.timeline.start("animation", command, target=name, duration=duration,
                                waitable=mode == "oneShot", data={**command, "mode": mode, "asset": asset})

    def _duration(self, asset, animation):
        duration = self._media_duration(asset, animation)
        if duration is not None and (not _number(duration) or duration < 0):
            raise PlaybackError("invalid_duration", "素材の再生時間は非負の有限値で指定してください。")
        return duration

    def media_finished(self, operation_id: str) -> None:
        """ホストの完了通知で再生を終了する。タイマーを持たない再生にも使う。"""
        operation = self.timeline.operations.get(operation_id)
        if operation and operation.kind in {"audio", "animation"}:
            self.timeline.stop(operation_id, "completed")

    def _execute(self, command):
        match command["command"]:
            case "SetVariable":
                value = command["value"]
                self._put(command["target"], self._value(value), self._value_type(value))
            case "If":
                branch = "then" if self._condition(command["condition"]) else "else"
                self._push(command.get(branch, []), branch)
            case "Switch":
                value = self._value(command["value"])
                for index, case in enumerate(command["cases"]):
                    if value == case["match"]:
                        self._push(case["commands"], f"cases/{index}/commands")
                        break
                else:
                    self._push(command.get("default", []), "default")
            case "For" | "While" | "Loop":
                self._loop(command)
            case "Break":
                self._break()
            case "Call":
                self._call(command)
            case "Jump":
                self._jump(command)
            case "Return":
                self._return(command.get("outputs", {}))
            case "SetOutput":
                self._output(command["name"], command["value"], self.frame.output_types, self.frame.outputs)
            case "SetGameOutput":
                self._output(command["name"], command["value"], self._game_types, self._game_outputs)
            case "AddSprite" | "ShowSprite":
                self._add_sprite(command)
            case "RemoveSprite":
                self.timeline.remove(command["instanceName"])
            case "ClearAllSprites" | "ClearSprites":
                for name in tuple(self.timeline.sprites):
                    if name is not None:
                        self.timeline.remove(name)
                if command["command"] == "ClearAllSprites":
                    self.timeline.clear_legacy_background()
            case "ShowBackground":
                asset = self._asset(command["assetId"], "sprite")
                self.timeline.stop_matching(lambda item: item.kind == "animation" and item.target is None)
                self.timeline.sprites[None] = {"assetId": command["assetId"]}
                self._emit("background_changed", assetId=command["assetId"], asset=asset)
                if "animationId" in command:
                    mode = command.get("mode", "loop")
                    duration = self._duration(asset, command["animationId"]) if mode == "oneShot" else None
                    self.timeline.start("animation", command, duration=duration,
                                        waitable=mode == "oneShot", data={**command, "mode": mode, "asset": asset})
            case "ClearBackground":
                self.timeline.clear_legacy_background()
            case "Tween":
                self._tween(command)
            case "Fade":
                self.timeline.stop_matching(lambda operation: operation.kind == "fade")
                self.timeline.start("fade", command, duration=command["duration"], waitable=True,
                                    data={"mode": command["mode"], "color": command["color"]})
            case "Wait":
                self.timeline.start("wait", command, duration=command["duration"], waitable=True)
            case "WaitAll":
                if self.timeline.waiting():
                    self._blocked = ("wait", None)
            case "ShowMessage" | "ShowChoices":
                kind = "message" if command["command"] == "ShowMessage" else "choices"
                self._blocked = (kind, command)
                self._resume()
            case "PlayAudio" | "PlaySpriteAnimation":
                self._media(command)
            case "Stop":
                kind, target = command["kind"], command["targetId"]
                if kind == "operation":
                    self.timeline.stop(target)
                else:
                    kinds = {"audio"} if kind == "audio" else {"tween", "animation"}
                    self.timeline.stop_matching(lambda item: item.kind in kinds and item.target == target)
            case "KeepDisplays":
                self._keep = True

    def cancel(self):
        """進行中のイベントをキャンセルする。"""
        if self.result is None and self.frame is not None:
            self._finish("cancelled")
        return self.result

    def _fail(self, error):
        current = self.frame.script_id if self.frame else self._entry
        chain = tuple(frame.script_id for frame in self.stack) + (current,)
        self._finish("error", RuntimeIssue(error.code, current, self._path, chain, str(error)))

    def _finish(self, status, error=None):
        if self.message is not None:
            self._emit("message_cleared")
        if self.choices is not None:
            self._emit("choices_cleared")
        self.message = self.choices = self._choice_target = self._blocked = None
        normal = status == "completed"
        displays = self.timeline.finish(normal and self._keep)
        self.result = RuntimeResult(status, dict(self._game_outputs) if normal else {}, displays, error)
        self.frame = None
        self.stack.clear()
