"""試験で使う、行と素材とプロジェクトの組み立て。"""

import json
import os
from pathlib import Path
import struct
import wave

from event_scene_master.runtime import EventRuntime
from event_scene_master.script import new_shared
from event_scene_master.storage import ProjectStore


def row(command, **parameters):
    """from は予約語なので、from_ で渡す。"""
    return {"command": command, "parameters": {name.rstrip("_"): item for name, item in parameters.items()}}


def fixed(text):
    """固定値。"""
    return {"value": text}


def var(name):
    """変数の今の値。"""
    return {"variable": name}


def variable(value="", read_only=False, memo=""):
    """外部変数の定義。"""
    return {"value": value, "readOnly": read_only, "memo": memo}


def when(command, name, comparison="equal", value="1"):
    """条件を持つ行。"""
    return row(command, variable=name, comparison=comparison, value=fixed(value))


# 終わらない繰り返し
FOREVER, AGAIN = when("While", "常", value=""), row("EndWhile")
ALWAYS = row("SetVariable", variable="常")


def script(script_id, *rows):
    return {"type": "EventScript", "formatVersion": 6, "scriptId": script_id, "rows": list(rows)}


def shared(**changes):
    data = new_shared()
    data["assets"] = {"actor": {"kind": "sprite", "path": "Actor/Actor.json"}, "曲": {"kind": "bgm", "path": "曲.wav"},
                      "曲2": {"kind": "bgm", "path": "曲.wav"}, "音": {"kind": "se", "path": "音.wav"}}
    data["effects"] = {"dark": {"name": "暗転", "memo": "", "color": "#FF000000", "motion": "uniform", "duration": 1}}
    return {**data, **changes}


def runner(*scripts, data=None, duration=0.5, inputs=None):
    """(実行処理, 通知の一覧)"""
    events = []
    engine = EventRuntime(scripts, data or shared(), emit=events.append, duration=lambda asset, animation: duration, inputs=inputs)
    engine.start(scripts[0]["scriptId"], 384, 216)
    return engine, events


def wav(path, loop=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as sample:
        sample.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        sample.writeframes(struct.pack("<hh", 200, -200) * 22050)
    if loop:
        original = path.read_bytes()
        chunk = b"smpl" + struct.pack("<I15I", 60, 0, 0, 0, 60, 0, 0, 0, 1, 0, 0, 0, 4410, 8819, 0, 0)
        path.write_bytes(original[:4] + struct.pack("<I", len(original) + len(chunk) - 8) + original[8:] + chunk)


def sprite(folder, colors=(("Idle", "#F02020"), ("Blink", "#D0A020")), size=16, tint="#FFFFFFFF"):
    """1 枚の画像と、Blink のアニメーション（1 秒。0.25 秒で画像を変える）を持つ複合スプライト。"""
    from PySide6.QtGui import QColor, QImage
    (folder / "Elements").mkdir(parents=True)
    (folder / "Animations").mkdir()
    for name, color in colors:
        image = QImage(size, size, QImage.Format.Format_RGBA8888)
        image.fill(QColor(color))
        assert image.save(str(folder / "Elements" / f"{name}.png"))
    element = {"id": "main", "image": colors[0][0], "parentId": None, "size": {"width": size, "height": size}, "color": tint}
    path = folder / f"{folder.name}.json"
    path.write_text(json.dumps({"type": "CompositeSprite", "formatVersion": 2, "elements": [element]}), encoding="utf-8")
    (folder / "Animations/Blink.json").write_text(json.dumps({
        "type": "Animation", "formatVersion": 2, "durationFrames": 60,
        "tracks": [{"elementId": "main", "image": [{"frame": 15, "value": "Blink"}]}]}), encoding="utf-8")
    return path


def project(area, *scripts, width=384, height=216, effects=None):
    """素材のフォルダを隣に置いた、確定済みのプロジェクト。"""
    area = Path(area)
    if not (area / "Sprites").exists():
        sprite(area / "Sprites/Actor")
        wav(area / "Sounds/曲.wav", loop=True)
        wav(area / "Sounds/音.wav")
    store = ProjectStore(area / "ゲーム")
    store.initialize(width, height)
    token = store.start(os.getpid())["session"]
    store.set_roots(token, sprites="../Sprites", sounds="../Sounds")
    for name, item in shared()["assets"].items():
        store.set_asset(token, name, **item)
    for name, item in {**shared()["effects"], **(effects or {})}.items():
        store.set_effect(token, name, item)
    for item in scripts:
        store.put_script(token, item)
    store.commit(token)
    store.end(token)
    return store
