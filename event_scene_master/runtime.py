"""イベントスクリプトを、外部から渡す時刻で進める実行処理。描画と音声は emit の通知で接続する。

命令の処理は _Commands に、命令の ID と同じ名前で置く。定義は commands.py にある。
"""

from copy import deepcopy
from dataclasses import dataclass, field, replace

from .commands import COMMANDS, values
from .easing import ease
from .motion import FPS, span
from .script import Blocks, Checker, effect_values
from .state_machine import Machine, Motion, StateData, StateError
from .variables import ValueProblem, calculate, compare, fill


class PlaybackError(ValueError):
    """実行を止める問題。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RuntimeIssue:
    """問題が起きた場所。row は 0 から数える。calls は Call の経路。"""

    code: str
    message: str
    script: str
    row: int | None
    command: str
    calls: tuple[str, ...]


@dataclass(frozen=True)
class RuntimeResult:
    """status は completed、cancelled、error。variables は、終わったときの外部変数の値。"""

    status: str
    error: RuntimeIssue | None = None
    variables: dict = field(default_factory=dict, compare=False)


@dataclass
class Operation:
    """時間のかかる処理。channel が同じものは同時に 1 つだけとし、None なら重ねる。"""

    id: int
    kind: str
    channel: tuple | None
    start: float
    duration: float | None
    awaited: bool
    data: dict = field(default_factory=dict)
    # ステートの再生だけが使う。notices は、この更新で通過したイベントの (時刻, 名前)
    machine: Machine | None = None
    notices: list = field(default_factory=list)


class _Commands:
    """命令ごとの処理。引数は、既定値を補った入力値。"""

    def Wait(self, duration):
        until = self.now + duration
        self.block(lambda: self.now < until)

    def WaitAll(self):
        self.block(lambda: any(item.awaited for item in self.operations.values()))

    def If(self, **condition):
        if not self.holds(**condition):
            # 次の分かれ目か、範囲の終わりへ移る
            block, here = self.block_, self.current[1]
            self.index = next((place for place in block.branches if place > here), block.end)
            self._seeking = True

    ElseIf = If

    def Else(self):
        pass

    def EndIf(self):
        pass

    def For(self, variable, step, **ends):
        first, last, step = (self.read(item) for item in (ends["from"], ends["to"], step))
        # 数値でない値は、ここで見つける
        first, last, step = (calculate("add", item, "0") for item in (first, last, step))
        if step == "0":
            raise PlaybackError("invalid_value", "増分が 0 のため、繰り返しが終わりません")
        self.loop = variable, last, step
        self.assign(variable, first)
        self._repeat(self.block_.start + 1, self.block_.end + 1)

    def _repeat(self, again, over):
        """変数が範囲の中なら again の行、外なら over の行へ移る。"""
        variable, last, step = self.loop
        inside = compare("greaterOrEqual" if step.startswith("-") else "lessOrEqual", self.read({"variable": variable}), last)
        self.index = again if inside else over

    def EndFor(self):
        variable, _, step = self.loop
        self.assign(variable, calculate("add", self.read({"variable": variable}), step))
        self._repeat(self.block_.start + 1, self.block_.end + 1)

    def While(self, **condition):
        if not self.holds(**condition):
            self.index = self.block_.end + 1

    def EndWhile(self):
        self.index = self.block_.start

    def Break(self, variable, **condition):
        if not variable or self.holds(variable, **condition):
            self.index = self.block_.end + 1

    def Continue(self, variable, **condition):
        if not variable or self.holds(variable, **condition):
            self.index = self.block_.end

    def SetVariable(self, variable, value):
        self.assign(variable, self.read(value))

    def CalculateVariable(self, variable, operation, value, truncate):
        now = self.read({"variable": variable}) if variable in self.externals or variable in self.working else "0"
        self.assign(variable, calculate(operation, now, self.read(value), truncate))

    def Jump(self, script):
        self.enter(script)

    def Call(self, script):
        if len(self.stack) >= self.limits["maxCallDepth"]:
            raise PlaybackError("call_depth", "Call の深さが上限を超えました")
        self.find(script)
        self.stack.append((self.script, self.index, self.loop))
        self.enter(script)

    def Return(self):
        # 末尾に達したときと同じく、呼び出し元がなければイベントを終える
        self.index = len(self.script["rows"])

    def AddSprite(self, **values):
        self.show(**values)

    AddParticle = AddSprite

    def show(self, asset, instance, x, y, scale, rotation, alpha, flip, priority):
        if instance in self.sprites:
            raise PlaybackError("duplicate_instance", f"インスタンス「{instance}」は、すでに表示しています")
        pose = {"position": [x, y], "scale": scale, "rotation": rotation, "alpha": alpha, "flip": flip, "priority": priority}
        self.emit("sprite_shown", instance=instance, asset=asset, pose=self.placed(pose))
        self.sprites[instance] = {"asset": asset, "layers": set(), **pose}

    def RemoveSprite(self, instance):
        self.sprite(instance)
        self.stop_where(lambda item: item.data.get("instance") == instance)
        del self.sprites[instance]
        self.emit("sprite_removed", instance=instance)

    def PlayAnimation(self, instance, animation, loop, layer, blend, awaited):
        duration = self.duration(self.sprite(instance)["asset"], animation)
        self.leave_states(instance)
        # 同じアニメーションは 1 つだけとし、別のレイヤーのものは、こちらへ移す
        self.stop_where(lambda item: item.kind == "animation" and item.data["instance"] == instance and item.data["animation"] == animation)
        self.begin("animation", ("animation", instance, layer), None if loop else span(blend, duration), awaited=awaited and not loop,
                   instance=instance, animation=animation, loop=loop, layer=layer, blend=blend, length=duration)
        self.sprites[instance]["layers"].add(layer)

    def StopAnimation(self, instance, layer, blend, awaited):
        self.sprite(instance)
        self.leave_states(instance)
        self.begin("animation", ("animation", instance, layer), span(blend, 0), awaited=awaited,
                   instance=instance, animation=None, loop=False, layer=layer, blend=blend, length=0)

    def PlayState(self, instance, group, state, blend, awaited):
        sprite, channel = self.sprite(instance), ("states", instance)
        item = next((item for item in self.operations.values() if item.channel == channel), None)
        if item is not None and state and item.data["group"] == group:
            item.machine.play(state, blend)
        else:
            machine = Machine(self.states(sprite["asset"]), group, state, blend)
            # 個別に再生していたものは、同じレイヤーなら入れ替え、ほかは元の姿に戻す
            self.stop_where(lambda item: item.kind == "animation" and item.data["instance"] == instance)
            rest = sprite["layers"] - {layer.data["layer"] for layer in machine.layers}
            item = self.begin("states", channel, None, machine=machine, instance=instance, group=group)
            machine.log += [Motion(0, layer, "", None, False, abs(blend)) for layer in sorted(rest)]
            sprite["layers"] = {layer.data["layer"] for layer in machine.layers}
        item.data["awaited"] = awaited

    def SetParameter(self, instance, parameter, value, awaited):
        item = self.playing(instance)
        item.machine.set(parameter, value)
        item.data["awaited"] = awaited

    def WaitEvent(self, instance, event):
        self.playing(instance)
        self.block(lambda: not self.passed(instance, event))

    def Tween(self, instance, duration, ease, awaited, **items):
        sprite = self.sprite(instance)
        for name, item in items.items():
            if item is None:
                continue
            channel = ("tween", instance, name)
            # 前の動きを今の位置で止めてから、続きを始める
            self.stop_channel(channel)
            self.begin("tween", channel, duration, awaited=awaited, instance=instance, property=name, ease=ease,
                       start=deepcopy(item.get("from", sprite[name])), end=deepcopy(item["to"]))

    def PlayParticle(self, instance, behavior, awaited):
        # 終わる時期は、描く側だけが知っているため、media_finished で終わる
        loops = self.loops(self.sprite(instance)["asset"], behavior)
        self.begin("particle", ("particle", instance), None, awaited=awaited and not loops, instance=instance, behavior=behavior)

    def StopParticle(self, instance, awaited):
        self.sprite(instance)
        for item in self.operations.values():
            if item.channel == ("particle", instance):
                item.awaited = awaited
                self.emit("particle_stopped", instance=instance)

    def PlayBgm(self, asset, volume, fadeIn):
        self.begin("bgm", ("bgm",), None, asset=asset, volume=volume, loop=True, gain=(0 if fadeIn else 1),
                   fade=(self.now, fadeIn, 0, 1) if fadeIn else None)

    def StopBgm(self, fadeOut, awaited):
        for item in list(self.operations.values()):
            if item.channel == ("bgm",):
                if fadeOut:
                    item.data["fade"] = (self.now, fadeOut, item.data["gain"], 0)
                    item.awaited = awaited
                else:
                    self.stop(item)

    def PlaySe(self, asset, volume, pitch, pan, awaited):
        # 長さは再生する側だけが知っているため、media_finished で終わる
        self.begin("se", None, None, awaited=awaited, asset=asset, volume=volume, pitch=pitch, pan=pan, loop=False, gain=1, fade=None)

    def ScreenEffect(self, effect, direction, awaited):
        found = effect_values(self.shared["effects"][effect])
        self.begin("screen", ("screen",), found["duration"], awaited=awaited, direction=direction,
                   **{name: found[name] for name in ("color", "motion", "shape", "gradient")})

    def ShowMessage(self, speaker, text, style):
        self.prompt = {"speaker": self.fill(speaker), "text": self.fill(text), "choices": None, "messageStyle": style, "choiceStyle": 0}
        self.emit("prompt", prompt=self.prompt)
        self.block(lambda: self.prompt is not None)

    def ShowChoices(self, text, choices, result, style, messageStyle):
        self._answer = result
        self.prompt = {"speaker": "", "text": self.fill(text),
                       "choices": [{"text": self.fill(item["text"])} for item in choices], "messageStyle": messageStyle, "choiceStyle": style}
        self.emit("prompt", prompt=self.prompt)
        self.block(lambda: self.prompt is not None)


class EventRuntime(_Commands):
    """1 つのイベントの実行状態。start の後、advance に単調に増える時刻を渡して進める。

    duration(素材の ID, アニメーション名) は、アニメーションの秒数を返す。
    states(素材の ID) は、アニメーションの切り替え方（StateData）を返す。
    loops(素材の ID, 挙動の ID) は、パーティクルの挙動が繰り返すかを返す。
    inputs は、ゲームから渡す外部変数の名前と値。渡さなかったものは、定義の既定値とする。
    externals と working は、外部変数と作業変数の今の値で、いつでも読める。
    breaks は、止まる場所の集合 {(スクリプトの ID, 行, before か after)}。止まると broken に場所が入り、resume まで進まない。
    """

    def __init__(self, scripts, shared, *, emit=lambda event: None, duration=lambda asset, animation: 0.0,
                 states=lambda asset: StateData(), loops=lambda asset, behavior: False, inputs=None):
        self.scripts = {script["scriptId"]: script for script in deepcopy(list(scripts))}
        self.shared = deepcopy(shared)
        self.limits = self.shared["settings"]["executionLimits"]
        self._inputs = dict(inputs or {})
        self.externals = {name: item["value"] for name, item in self.shared["variables"].items()}
        self.working = {}
        # 変数を最後に変えた場所 {名前: (スクリプトの ID, 行)}
        self.places = {}
        self._blocks = {name: Blocks(script["rows"]) for name, script in self.scripts.items()}
        # 実行中の For の (変数, 終了, 増分) と、合わない条件の続きを探しているか
        self.loop, self._seeking = None, False
        self._answer = ""
        self.duration = duration
        self.states = states
        self.loops = loops
        self._sink = emit
        self._checker = Checker(self.scripts.values(), self.shared)
        self.now = 0.0
        self.script = None
        self.index = 0
        self.stack = []
        self.sprites = {}
        self.operations = {}
        self.screen = None
        self.prompt = None
        self.result = None
        self._blocked = None
        # スクリプトが達した時刻。通知を待った後は、更新の時刻でなく、通過したちょうどの時刻とする
        self._reached = 0.0
        self._passed_at = None
        self._steps = 0
        self._serial = 0
        # 最後に始めた行（スクリプトの ID、行、命令）
        self.current = None
        self._size = (0, 0)
        self.breaks = set()
        self.broken = None
        # 終わったばかりの行（スクリプトの ID、行）と、次の行の直前で止まり終えたか
        self._ended = None
        self._stopped = False

    def emit(self, event, /, **data):
        self._sink({"type": event, "time": self.now, **deepcopy(data)})

    # --- 外からの操作 ---

    def start(self, script_id, width, height):
        self._size = width, height
        try:
            for name, item in self._inputs.items():
                if name not in self.externals:
                    raise PlaybackError("unknown_variable", f"外部変数「{name}」は、定義されていません")
                if not isinstance(item, str):
                    raise PlaybackError("invalid_value", f"外部変数「{name}」の値は、文字列で渡してください")
            self.externals.update(self._inputs)
            self.enter(script_id)
        except (PlaybackError, StateError) as error:
            self._fail(error)
        return self.result

    def advance(self, now):
        """時刻を進めて、止まる行に達するか、1 フレームの上限まで実行する。"""
        if self.result is not None or self.broken is not None:
            return self.result
        if now < self.now:
            raise ValueError("時刻は戻せません。")
        self.now = now
        if self._blocked is None:
            self._reached = now
        try:
            for item in list(self.operations.values()):
                item.notices.clear()
            for item in list(self.operations.values()):
                self._sample(item)
        except (PlaybackError, StateError) as error:
            self._fail(error)
            return self.result
        return self._run()

    def resume(self):
        """breaks で止まった場所から、同じ時刻のまま続ける。止まらなかった場合と、進み方は変わらない。"""
        if self.broken is not None:
            self.broken = None
            self._run()
        return self.result

    def _run(self):
        """止まる行に達するか、1 フレームの上限まで実行する。"""
        try:
            for _ in range(self.limits["maxRowsPerFrame"]):
                if self._blocked is not None:
                    # 続けて実行した行での、パラメータの変更を反映する
                    for item in self.operations.values():
                        self.follow(item)
                    if self._blocked():
                        self._steps = 0
                        break
                    self._blocked = None
                    self._reached = self.now if self._passed_at is None else self._passed_at
                self._leave_branch()
                if self._break():
                    break
                self._step()
                if self.result is not None:
                    break
        except (PlaybackError, StateError) as error:
            self._fail(error)
        return self.result

    def acknowledge(self):
        """メッセージを送る。選択肢の表示中は何もしない。"""
        if self.prompt is None or self.prompt["choices"] is not None:
            return False
        self._answered()
        return True

    def choose(self, index):
        """選択肢を 0 から数えた番号で選ぶ。"""
        choices = self.prompt["choices"] if self.prompt else None
        if not choices or not 0 <= index < len(choices):
            return False
        self._answered()
        self.assign(self._answer, str(index + 1))
        return True

    def change(self, name, value):
        """今の値を、外から変える。プレビューで、一時停止中に試すために使う。"""
        (self.externals if name in self.externals else self.working)[name] = value

    @property
    def calls(self):
        """Call の呼び出し元。外側から順に並べる。"""
        return tuple(script["scriptId"] for script, *_ in self.stack)

    @property
    def bgm(self):
        """再生中の BGM の data。なければ None。"""
        return next((item.data for item in self.operations.values() if item.channel == ("bgm",)), None)

    def media_finished(self, operation_id):
        """音声の再生が終わったこと、最後の粒子が消えたことを受け取る。"""
        if operation_id in self.operations:
            self.stop(self.operations[operation_id])

    def cancel(self):
        if self.result is None:
            self._finish(RuntimeResult("cancelled"))
        return self.result

    # --- 命令の処理から使うもの ---

    def block(self, still):
        """still() が真の間、次の行へ進まない。"""
        self._blocked, self._passed_at = still, None

    def find(self, script_id):
        if script_id not in self.scripts:
            raise PlaybackError("unknown_script", f"スクリプト「{script_id}」がありません")
        return self.scripts[script_id]

    def enter(self, script_id):
        self.script, self.index, self.loop = self.find(script_id), 0, None

    @property
    def block_(self):
        """今の行の範囲。"""
        return self._blocks[self.script["scriptId"]].around(self.current[1])

    def read(self, item):
        """固定値か、変数の今の値。"""
        if "variable" not in item:
            return item["value"]
        name = item["variable"]
        for values in (self.externals, self.working):
            if name in values:
                return values[name]
        raise PlaybackError("unknown_variable", f"変数「{name}」には、まだ値を入れていません")

    def assign(self, name, value):
        self.change(name, value)
        self.places[name] = self.current[:2]

    def holds(self, variable, comparison, value):
        return compare(comparison, self.read({"variable": variable}), self.read(value))

    def sprite(self, name):
        if name not in self.sprites:
            raise PlaybackError("unknown_instance", f"インスタンス「{name}」は表示していません")
        return self.sprites[name]

    def playing(self, instance):
        """ステートの再生。"""
        self.sprite(instance)
        for item in self.operations.values():
            if item.channel == ("states", instance):
                return item
        raise PlaybackError("not_playing_states", f"インスタンス「{instance}」は、「ステート再生」（PlayState）で再生していません")

    def leave_states(self, instance):
        """切り替えをやめる。レイヤーごとの今の動きは続ける。"""
        for item in self.operations.values():
            if item.channel == ("states", instance):
                self.follow(item)
        self.stop_where(lambda item: item.channel == ("states", instance))

    def follow(self, item):
        """ステートの再生を今の時刻まで進め、始めた動きと通過したイベントを伝える。"""
        machine = item.machine
        if machine is None:
            return
        # 遷移は、続けて実行した行での変更を合わせて調べる。そのため、命令の処理からではなく、待つ行に達したときに呼ぶ
        machine.update((self.now - item.start) * FPS)
        for entry in machine.log:
            at, place = item.start + entry.frame / FPS, {"instance": item.data["instance"], "layer": entry.layer}
            if isinstance(entry, Motion):
                self.emit("motion", **place, animation=entry.animation, loop=entry.loop, blend=entry.blend, at=at)
            else:
                item.notices.append((at, entry.name))
                self.emit("notified", **place, name=entry.name, value=entry.value, at=at)
        machine.log.clear()
        item.awaited = item.data.get("awaited", False) and not machine.settled

    def passed(self, instance, name):
        """スクリプトが達した時刻から後に、イベントを通過したか。続けて待つときに同じものを使わないよう、使った所までを除く。"""
        item = self.playing(instance)
        for index, (at, found) in enumerate(item.notices):
            if found == name and at > self._reached - 1e-6:
                del item.notices[:index + 1]
                self._passed_at = at
                return True
        if item.machine.settled and not item.machine.repeats(name):
            raise PlaybackError("event_not_coming", f"動きが落ち着いたため、イベント「{name}」を通過しません")
        return False

    def fill(self, text):
        """文の {名前} を、変数の値に置き換える。"""
        return fill(text, lambda name: self.read({"variable": name}))

    def placed(self, pose):
        """位置を、画面の左下からのピクセルに直す。"""
        if "position" not in pose:
            return pose
        pivot = self.shared["settings"]["viewportPivot"]
        x, y = pose["position"]
        return {**pose, "position": [x + pivot["x"] * self._size[0], y + pivot["y"] * self._size[1]]}

    def begin(self, kind, channel, duration, *, awaited=False, machine=None, **data):
        if channel is not None:
            self.stop_channel(channel)
        self._serial += 1
        item = Operation(self._serial, kind, channel, self.now, duration, awaited, data, machine)
        self.operations[item.id] = item
        self.emit("started", id=item.id, kind=kind, data=data)
        if machine is None:
            self._sample(item)
        return item

    def stop(self, item):
        if self.operations.pop(item.id, None) is not None:
            self.emit("ended", id=item.id, kind=item.kind)

    def stop_where(self, matches):
        for item in list(self.operations.values()):
            if matches(item):
                self.stop(item)

    def stop_channel(self, channel):
        self.stop_where(lambda item: item.channel == channel)

    # --- 進行 ---

    def _sample(self, item):
        data = item.data
        elapsed = self.now - item.start
        finished = item.duration is not None and elapsed >= item.duration
        progress = 1.0 if finished or not item.duration else elapsed / item.duration
        if item.kind == "states":
            self.follow(item)
        elif item.kind == "tween":
            rate = ease(data["ease"], progress)

            def between(start, end):
                return start * (1 - rate) + end * rate
            start, end, name = data["start"], data["end"], data["property"]
            moved = [between(*pair) for pair in zip(start, end)] if name == "position" else between(start, end)
            # 行き過ぎる緩急でも、範囲の外の値にしない
            moved = max(0, moved) if name == "scale" else min(1, max(0, moved)) if name == "alpha" else moved
            self.sprites[data["instance"]][name] = moved
            self.emit("sprite_updated", instance=data["instance"], pose=self.placed({name: moved}))
        elif item.kind == "screen":
            self.screen = {**{name: data[name] for name in ("color", "motion", "shape", "gradient", "direction")}, "progress": progress}
            if finished and data["direction"] == "show":
                self.screen = None
            self.emit("screen", screen=self.screen)
        elif item.kind == "bgm" and data["fade"]:
            begun, length, low, high = data["fade"]
            rate = min(1, (self.now - begun) / length)
            data["gain"] = low + (high - low) * rate
            self.emit("volume", id=item.id, gain=data["gain"])
            if rate == 1:
                data["fade"] = None
                finished = high == 0
        if finished:
            self.stop(item)

    def _leave_branch(self):
        """条件に合った部分を終え、次の分かれ目に達したら、範囲の終わりへ移る。"""
        rows = self.script["rows"]
        if not self._seeking and self.index < len(rows) and getattr(COMMANDS.get(rows[self.index]["command"]), "block", "") == "middle":
            block = self._blocks[self.script["scriptId"]].around(self.index)
            if block is not None and self.index in block.branches and block.end is not None:
                self.index = block.end

    def _break(self):
        """次の行を始める前に、止まる場所かを調べる。前の行の直後と次の行の直前が重なれば、1 回だけ止まる。"""
        ended, self._ended = self._ended, None
        places = [(*ended, "after")] if ended else []
        if not self._stopped and self.index < len(self.script["rows"]):
            places.append((self.script["scriptId"], self.index, "before"))
        self.broken = next((place for place in places if place in self.breaks), None)
        self._stopped = self.broken is not None
        if self._stopped:
            self._steps = 0
        return self._stopped

    def _step(self):
        self._stopped = False
        self._steps += 1
        if self._steps > self.limits["maxRowsWithoutWait"]:
            raise PlaybackError("execution_limit", "止まらずに実行した行が上限を超えました。終わらない繰り返しがないか確かめてください")
        rows = self.script["rows"]
        if self.index >= len(rows):
            if self.stack:
                self.script, self.index, self.loop = self.stack.pop()
                # Call は、呼んだ先から戻ったときに終わる
                self._ended = self.script["scriptId"], self.index - 1
            else:
                self._finish(RuntimeResult("completed"))
            return
        row = rows[self.index]
        self.current = self.script["scriptId"], self.index, row["command"]
        problems = self._blocks[self.script["scriptId"]].problems.get(self.index, ())
        for code, _, message in (*problems, *self._checker.row(row)):
            raise PlaybackError(code, message)
        given = values(row)
        for parameter in COMMANDS[row["command"]].parameters:
            # 同じ名前を、場面によって別の種別の素材に使うことがあるため、今の素材でも確かめる
            if parameter.type == "instance" and parameter.kinds:
                name = given[parameter.name]
                if self.shared["assets"][self.sprite(name)["asset"]]["kind"] not in parameter.kinds:
                    raise PlaybackError("instance_kind_mismatch", f"インスタンス「{name}」の素材には、この命令を使えません")
        self.index += 1
        self._seeking = False
        depth = len(self.stack)
        try:
            getattr(self, row["command"])(**given)
        except ValueProblem as error:
            raise PlaybackError("invalid_value", str(error)) from error
        if len(self.stack) == depth:
            self._ended = self.current[:2]

    def _answered(self):
        self.prompt = None
        self._steps = 0
        self.emit("prompt", prompt=None)

    def _fail(self, error):
        script, row, command = self.current or ("", None, "")
        self._finish(RuntimeResult("error", RuntimeIssue(error.code, str(error), script, row, command, self.calls)))

    def _finish(self, result):
        """音声、処理、表示をすべて片付ける。"""
        self.result = replace(result, variables=dict(self.externals))
        self.stop_where(lambda item: True)
        for name in list(self.sprites):
            del self.sprites[name]
            self.emit("sprite_removed", instance=name)
        self.screen = self.prompt = self._blocked = self.broken = None
        self.emit("screen", screen=None)
        self.emit("prompt", prompt=None)


assert all(callable(getattr(_Commands, name, None)) for name in COMMANDS), "処理のない命令があります"
