"""スクリプト群と各種の設定を、ゲーム用のファイルとして出力し、読み直して確かめる。素材は含めない。"""

from copy import deepcopy
from pathlib import Path
import re

from .assets import local_file
from .commands import values
from .deploy_publish import Publisher
from .script import SCRIPT_VERSION, Checker, ContractError, check_script, check_shared, effect_values, fail, new_shared, read_json, references, write_json
from .storage import ProjectError, ProjectStore, _write_new

_SETTINGS = "EventSceneSettings.json"
_ASSETS = "EventSceneAssets.json"
_EFFECTS = "EventSceneEffects.json"
_VARIABLES = "EventSceneVariables.json"
_SCRIPTS = "EventSceneScripts"
VERSION = 3


def _file_name(script_id: str) -> str:
    """ID を、ファイル名に使える形にする。"""
    name = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", script_id).strip(" .")[:64].rstrip(" .") or "Script"
    reserved = re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", name.split(".")[0])
    return "_" + name if reserved else name


def _documents(snapshot: dict) -> dict[str, dict]:
    """{相対パス: 内容}。メモのような、編集だけに使う内容は除く。"""
    shared = snapshot["shared"]
    entries = [entry for entry in snapshot["scripts"] if entry["deploy"]]
    if len(entries) > 1000:
        raise ProjectError("too_many_scripts", "出力できるスクリプトは 1000 件までです。")
    ids = {entry["scriptId"] for entry in entries}
    documents = {
        _SETTINGS: {"formatVersion": VERSION, "resolution": shared["resolution"], **shared["settings"],
                    "events": [name for name in shared["events"] if name in ids]},
        _ASSETS: {"formatVersion": VERSION, "assets": shared["assets"]},
        _EFFECTS: {"formatVersion": VERSION, "effects": {
            name: {key: item for key, item in effect_values(effect).items() if key != "memo"} for name, effect in shared["effects"].items()}},
        _VARIABLES: {"formatVersion": VERSION, "variables": {
            name: {key: item for key, item in entry.items() if key != "memo"} for name, entry in shared["variables"].items()}},
    }
    for index, entry in enumerate(entries):
        script = deepcopy(entry["script"])
        for row in script["rows"]:
            row.pop("memo", None)
            row.pop("breaks", None)
            # ゲームが命令の既定値を知らなくても読めるように補う
            row["parameters"] = {name: item for name, item in values(row).items() if item is not None}
        name = _file_name(entry["scriptId"])
        documents[f"{_SCRIPTS}/{index:03}_{name}/{name}.json"] = script
    return documents


def _read(root: Path, name: str) -> dict:
    data = read_json(local_file(root, name).read_bytes())
    if not isinstance(data, dict) or data.get("formatVersion") != (SCRIPT_VERSION if name.startswith(_SCRIPTS) else VERSION):
        fail("unsupported_version", name, f"{name} の形式版に対応していません。")
    return data


def _load(root: Path) -> dict:
    """出力を読み、参照を確かめる。{"scripts", "shared", "warnings"}"""
    settings = _read(root, _SETTINGS)
    folder = root / _SCRIPTS
    if not folder.is_dir():
        raise ProjectError("invalid_deployment", "スクリプトのフォルダがありません。", str(folder))
    scripts = []
    for item in sorted(folder.iterdir()):
        match = re.fullmatch(r"[0-9]{3}_(.+)", item.name)
        if not match or not item.is_dir():
            raise ProjectError("invalid_deployment", "スクリプトのフォルダの名前が正しくありません。", str(item))
        scripts.append(check_script(_read(root, f"{_SCRIPTS}/{item.name}/{match[1]}.json")))
    shared = {**new_shared(), "resolution": settings.get("resolution"),
              "settings": {key: settings.get(key) for key in ("viewportPivot", "executionLimits")},
              "events": settings.get("events"), "assets": _read(root, _ASSETS).get("assets"),
              "effects": {name: {"memo": "", **effect} for name, effect in _read(root, _EFFECTS).get("effects", {}).items()},
              "variables": {name: {"memo": "", **entry} for name, entry in _read(root, _VARIABLES).get("variables", {}).items()}}
    checker = Checker(scripts, check_shared(shared))
    # 対象外にしたスクリプトへの移動と、そこで追加するインスタンスと変数は、出力を妨げない
    problems = [item for item in checker.problems() if item.code not in ("unknown_script", "unknown_instance", "unknown_variable")]
    if problems:
        raise ContractError(problems)
    warnings = [{"code": "excluded_reference", "scriptId": script["scriptId"], "row": row, "targetScriptId": target,
                 "message": f"参照先「{target}」は、デプロイに含まれていません。"}
                for script in scripts for row, target in references(script, "script") if target not in checker.ids]
    return {"scripts": scripts, "shared": shared, "warnings": warnings}


def read_deployment(output: Path) -> dict:
    """出力を読み直す。途中で止まった出力があれば、復旧してから読む。"""
    publisher = Publisher(output.resolve())
    if publisher.state.exists():
        with publisher.access():
            return _load(publisher.target)
    return _load(publisher.target)


def deploy(store: ProjectStore, output: Path, *, token: str | None = None) -> dict:
    """デプロイの対象にしたスクリプトと設定を、output の EventScenes に出力する。"""
    output = output.resolve()
    publisher = Publisher(output)
    if output.is_relative_to(store.root) or store.root.is_relative_to(output) or store.root.is_relative_to(publisher.state):
        raise ProjectError("invalid_output", "プロジェクトと重ならないフォルダを指定してください。", str(output))
    snapshot = store.inspect(token)
    review = store.review(snapshot["scripts"], snapshot["shared"])
    # 対象外のスクリプトは、作りかけでもよい
    selected = {entry["scriptId"] for entry in snapshot["scripts"] if entry["deploy"]}
    problems = [item for item in review["problems"] if item.script in selected]
    if problems:
        raise ContractError(problems)
    documents = _documents(snapshot)
    with publisher.access():
        stage = publisher.prepare()
        (stage / _SCRIPTS).mkdir()
        for name, data in documents.items():
            (stage / name).parent.mkdir(exist_ok=True)
            _write_new(stage / name, write_json(data))
        _load(stage)
        with store.publication_guard(token):
            publisher.publish()
    return {"output": str(output), "scripts": sorted(selected), "files": sorted(documents), "warnings": review["warnings"]}
