"""実行テスト用の JSON 命令と仮想時刻の組み立て。"""

from event_scene_master.runtime import EventRuntime


def command(command_id, **fields):
    return {"command": command_id, **fields}


def literal(value):
    return {"kind": "literal", "value": value}


def target(scope, name):
    return {"scope": scope, "name": name}


def reference(scope, name):
    return {"kind": "variable", **target(scope, name)}


def declaration(type_name, initial):
    return {"type": type_name, "initialValue": initial}


def script(script_id, *commands, **fields):
    return {"formatVersion": 1, "scriptId": script_id, "commands": list(commands), **fields}


def runner(*scripts, limits=None, media_duration=None, inputs=None):
    events = []
    settings = {"formatVersion": 1, "viewportPivot": {"x": 0.5, "y": 0}}
    if limits is not None:
        settings["executionLimits"] = limits
    assets = {"formatVersion": 1, "assets": {
        "actor": {"kind": "sprite", "path": "Sprites/actor.json"},
        "music": {"kind": "audio", "path": "Sounds/music.wav"},
    }}
    engine = EventRuntime(scripts, settings, assets, emit=events.append, media_duration=media_duration)
    engine.start(scripts[0]["scriptId"], 384, 216, inputs)
    return engine, events
