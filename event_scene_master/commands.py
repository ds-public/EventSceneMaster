"""GUI・CLI・JSON 検証から参照する共通命令定義。"""

from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class Field:
    """命令の入力欄。rule は JSON 検証で使用する規則名。"""

    name: str
    rule: str
    required: bool = True
    default_json: str | None = None


@dataclass(frozen=True)
class Command:
    """共通命令 ID と入力欄の定義。"""

    id: str
    fields: tuple[Field, ...]


def _command(command_id: str, *fields: Field) -> Command:
    return Command(command_id, fields)


_POSITION = tuple(
    Field(name, "coordinate", False)
    for name in ("position_x", "position_y", "relative_position_x", "relative_position_y")
)
POSE = (
    *_POSITION,
    Field("rotation", "number", False),
    Field("scale", "number", False),
    Field("alpha", "unit", False),
    Field("color", "color", False),
    Field("blendColor", "color", False),
    Field("blendFactor", "unit", False),
)
_INITIAL_POSE = tuple(
    Field(field.name, field.rule, False, {
        "rotation": "0", "scale": "1", "alpha": "1", "blendFactor": "0",
    }.get(field.name))
    for field in POSE
)
_OPERATION_ID = Field("operationId", "id", False)
_COMMANDS = (
    _command("AddSprite", Field("assetId", "id"),
             Field("instanceName", "id"), Field("priority", "priority", False, "0.0"), *_INITIAL_POSE),
    _command("Tween", Field("instanceName", "id"),
             Field("duration", "duration"), Field("from", "pose"), Field("to", "pose"),
             Field("waitable", "bool", False, "true"), _OPERATION_ID),
    _command("Wait", Field("duration", "duration"), _OPERATION_ID),
    _command("WaitAll"),
    _command("ShowMessage", Field("text", "string"),
             Field("waitForRunning", "bool", False, "true")),
    _command("SetVariable", Field("target", "target"), Field("value", "value")),
    _command("If", Field("condition", "condition"),
             Field("then", "commands"), Field("else", "commands", False, "[]")),
    _command("Switch", Field("value", "value"),
             Field("cases", "cases"), Field("default", "commands", False, "[]")),
    _command("For", Field("counter", "target"),
             Field("start", "value"), Field("endExclusive", "value"),
             Field("step", "value", False, '{"kind":"literal","value":1}'),
             Field("commands", "commands")),
    _command("While", Field("condition", "condition"),
             Field("commands", "commands")),
    _command("Loop", Field("commands", "commands")),
    _command("Break"),
    _command("Jump", Field("targetScriptId", "id")),
    _command("Call", Field("targetScriptId", "id"),
             Field("arguments", "valueMap", False, "{}"),
             Field("results", "targetMap", False, "{}")),
    _command("Return", Field("outputs", "valueMap", False)),
    _command("SetOutput", Field("name", "id"), Field("value", "value")),
    _command("SetGameOutput", Field("name", "id"), Field("value", "value")),
    _command("RemoveSprite", Field("instanceName", "id")),
    _command("ClearAllSprites"),
    _command("KeepDisplays"),
    _command("PlaySpriteAnimation",
             Field("instanceName", "id"), Field("animationId", "id"),
             Field("mode", "oneShot|loop|random", False, '"oneShot"'), _OPERATION_ID),
    _command("PlayAudio", Field("kind", "bgm|se|jingle"),
             Field("assetId", "id"), Field("volume", "duration", False, "1"),
             Field("pitch", "positive", False, "1"), Field("loop", "bool", False, "false"),
             Field("pan", "pan", False, "0"), _OPERATION_ID),
    _command("Fade", Field("mode", "in|out|dissolve"),
             Field("duration", "duration"), Field("color", "color"), _OPERATION_ID),
    _command("ShowChoices", Field("choices", "choices"),
             Field("target", "target")),
    _command("Stop", Field("kind", "instance|audio|operation"),
             Field("targetId", "id")),
)
SCENE_VERSION = 2
COMMANDS = MappingProxyType({command.id: command for command in _COMMANDS})
LEGACY_COMMANDS = MappingProxyType({
    **{key: command for key, command in COMMANDS.items() if key not in {"AddSprite", "ClearAllSprites"}},
    "ShowSprite": _command("ShowSprite", Field("assetId", "id"),
                           Field("instanceName", "id"), *_INITIAL_POSE),
    "ShowBackground": _command("ShowBackground", Field("assetId", "id"),
                               Field("animationId", "id", False),
                               Field("mode", "oneShot|loop|random", False, '"loop"'), _OPERATION_ID),
    "ClearBackground": _command("ClearBackground"),
    "ClearSprites": _command("ClearSprites"),
})
