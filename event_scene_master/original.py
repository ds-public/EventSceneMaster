"""編集用原本の入出力。ファイルの確定と排他は上位の保存層が担当する。"""

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from .commands import SCENE_VERSION
from .validation import ContractError, DocumentKind, dump_document, load_document, validate_document


@dataclass
class CommandRow:
    """共通命令 ID、行ラベル、入れ子を含む命令固有のフィールド。"""

    command: str
    label: str | None = None
    fields: dict = field(default_factory=dict)

    @classmethod
    def from_data(cls, data: dict) -> "CommandRow":
        fields = deepcopy(data)
        return cls(fields.pop("command"), fields.pop("label", None), fields)

    def to_data(self) -> dict:
        data = deepcopy(self.fields)
        if "command" in data or "label" in data:
            raise ValueError("命令の拡張フィールドに command や label は指定できません。")
        data["command"] = self.command
        if self.label is not None:
            data["label"] = self.label
        return data


@dataclass
class SceneOriginal:
    """ファイル名や表示順とは独立した ID を持つ編集用スクリプト。"""

    script_id: str
    commands: list[CommandRow] = field(default_factory=list)
    declarations: dict = field(default_factory=dict)
    format_version: int | None = None

    @classmethod
    def from_json(cls, source: str | bytes) -> "SceneOriginal":
        data = load_document(source, DocumentKind.ORIGINAL)
        version = data.pop("formatVersion")
        script_id = data.pop("scriptId")
        commands = [CommandRow.from_data(row) for row in data.pop("commands")]
        return cls(script_id, commands, data, version)

    @classmethod
    def read(cls, path: Path) -> "SceneOriginal":
        return cls.from_json(path.read_bytes())

    def to_json(self) -> str:
        data = deepcopy(self.declarations)
        if data.keys() & {"formatVersion", "scriptId", "commands"}:
            raise ValueError("宣言に原本の予約フィールドは指定できません。")
        version = SCENE_VERSION if self.format_version is None else self.format_version
        data.update(formatVersion=version, scriptId=self.script_id,
                    commands=[row.to_data() for row in self.commands])
        try:
            return dump_document(data, DocumentKind.ORIGINAL)
        except ContractError as error:
            # 形式版を省略して旧命令を渡す既存の呼び出し元を維持する。
            if self.format_version is None and any(item.code == "unknown_command" for item in error.diagnostics):
                legacy = {**data, "formatVersion": 1}
                if not validate_document(legacy, DocumentKind.ORIGINAL):
                    return dump_document(legacy, DocumentKind.ORIGINAL)
            raise

    def write(self, path: Path) -> None:
        path.write_bytes(self.to_json().encode("utf-8"))
