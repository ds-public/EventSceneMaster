"""ID によるスクリプト参照とプロジェクト全体の型契約。"""

from collections.abc import Iterable, Iterator

from .validation import (
    Diagnostic, DocumentKind, _Validator, _path, validate_document,
)


def _walk(value: object, path: str = "") -> Iterator[tuple[str, dict]]:
    for index, command in enumerate(value):
        location = _path(path, index)
        yield location, command
        for field in ("commands", "then", "else", "default"):
            if field in command:
                yield from _walk(command[field], _path(location, field))
        for field in ("cases", "choices"):
            for branch_index, branch in enumerate(command.get(field, ())):
                branch_path = _path(_path(location, field), branch_index)
                yield from _walk(branch.get("commands", []), _path(branch_path, "commands"))


def script_references(script: dict) -> list[dict[str, str]]:
    """検証済み原本から Call・Jump の参照と命令位置を抽出する。"""
    return [
        {"command": command["command"], "targetScriptId": command["targetScriptId"],
         "path": path}
        for path, command in _walk(script["commands"], "/commands")
        if command["command"] in {"Call", "Jump"}
    ]


def asset_references(script: dict) -> list[dict[str, str]]:
    """検証済み原本から素材 ID と期待される種別を抽出する。"""
    kinds = {"AddSprite": "sprite", "ShowSprite": "sprite", "ShowBackground": "sprite", "PlayAudio": "audio"}
    return [
        {"assetId": command["assetId"], "kind": kinds[command["command"]],
         "path": _path(path, "assetId")}
        for path, command in _walk(script["commands"], "/commands")
        if command["command"] in kinds
    ]


def validate_project(
    scripts: Iterable[dict], kind: DocumentKind = DocumentKind.ORIGINAL,
) -> list[Diagnostic]:
    """原本または配布スクリプトの集合をシーン ID で検証する。

    診断位置の先頭は入力順のインデックス。ファイル名と連番は使用しない。
    """
    if kind not in (DocumentKind.ORIGINAL, DocumentKind.SCENE):
        raise ValueError("プロジェクト検証にはスクリプトの種類を指定してください。")
    scripts = tuple(scripts)
    diagnostics = []
    indexed: dict[str, dict] = {}
    shared: dict = {}
    valid = []
    for index, script in enumerate(scripts):
        base = _path("", index)
        issues = validate_document(script, kind)
        diagnostics.extend(Diagnostic(item.code, base + item.path, item.message) for item in issues)
        if issues:
            continue
        script_id = script["scriptId"]
        if script_id in indexed:
            diagnostics.append(Diagnostic("duplicate_script", base + "/scriptId", "シーン ID が重複しています。"))
            continue
        indexed[script_id] = script
        valid.append((base, script))
        for name, declaration in script.get("sceneVariables", {}).items():
            previous = shared.setdefault(name, declaration)
            if previous != declaration:
                diagnostics.append(Diagnostic(
                    "conflict", _path(base + "/sceneVariables", name), "共有変数の宣言が一致しません。",
                ))
    for base, script in valid:
        validator = _Validator(kind, {**script, "sceneVariables": shared})
        validator.array(script["commands"], base + "/commands", "command")
        for path, command in _walk(script["commands"], base + "/commands"):
            for location, binding in _bindings(command, path):
                if binding.get("scope") == "scene" and binding.get("name") not in shared:
                    validator.error("unknown_variable", location + "/name", "未宣言のイベントシーン変数です。")
            if command["command"] in {"Call", "Jump"}:
                target = indexed.get(command["targetScriptId"])
                if target is None:
                    validator.error("unknown_script", path + "/targetScriptId", "参照先のシーンがありません。")
                elif command["command"] == "Call":
                    _validate_call(validator, path, command, target)
        diagnostics.extend(validator.diagnostics)
    return list(dict.fromkeys(diagnostics))


def _bindings(value: object, path: str):
    if isinstance(value, dict):
        if isinstance(value.get("scope"), str) and isinstance(value.get("name"), str):
            yield path, value
        for key, item in value.items():
            # 子命令は _walk が個別に検証する。
            if not isinstance(value.get("command"), str) or key not in {"commands", "then", "else", "default", "cases"}:
                yield from _bindings(item, _path(path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _bindings(item, _path(path, index))


def _validate_call(validator: _Validator, path: str, command: dict, target: dict) -> None:
    inputs = command.get("arguments", {})
    parameters = target.get("parameters", {})
    for name, parameter in parameters.items():
        if name not in inputs and "defaultValue" not in parameter:
            validator.error("required", _path(path + "/arguments", name), "必須の呼び出し引数です。")
    for name, argument in inputs.items():
        location = _path(path + "/arguments", name)
        if name not in parameters:
            validator.error("unknown_argument", location, "呼び出し先にない引数です。")
        else:
            validator.match_type(argument, parameters[name]["type"], location)

    outputs = target.get("returns", {})
    for name, result in command.get("results", {}).items():
        location = _path(path + "/results", name)
        if name not in outputs:
            validator.error("unknown_output", location, "呼び出し先にない出力です。")
            continue
        actual = validator.reference_type(result, location)
        if actual is not None and actual != outputs[name]["type"]:
            validator.error("type_mismatch", location, "出力と格納先の型が一致しません。")
