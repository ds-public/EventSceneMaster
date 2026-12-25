"""選択済みシーンを配布用データに変換し、再読込を検証する。"""

from copy import deepcopy
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import shutil

from .assets import AssetError, discover_bundle, fingerprint, local_file
from .commands import COMMANDS, LEGACY_COMMANDS
from .deploy_publish import Publisher
from .project import asset_references, script_references, validate_project
from .runtime import EventRuntime
from .storage import ProjectError, ProjectStore, _write_new
from .validation import ContractError, Diagnostic, DocumentKind, dump_document, load_document


_ASSET_DIR = "EventSceneAssets"
_ASSET_FILE = "EventSceneAssets.json"
_SETTINGS = "EventSceneSettings.json"
_TRANSLATOR = "EventSystemTranslator.json"
_SCRIPTS = "EventSceneScripts"


@dataclass(frozen=True)
class SharedCandidate:
    """アセット ID に対して提示する外部の候補と追加依存。"""

    path: Path
    dependencies: tuple[str, ...] = ()


def _read(root: Path, name: str, kind: DocumentKind) -> dict:
    return load_document(local_file(root, name).read_bytes(), kind)


def _save(root: Path, name: str, data: dict, kind: DocumentKind) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_new(path, dump_document(data, kind))


def compile_scene(original: dict) -> dict:
    """編集用原本をランタイム用のシーン文書に変換する。"""
    def convert_commands(commands):
        for command in commands:
            command.pop("label", None)
            for name in ("commands", "then", "else", "default"):
                convert_commands(command.get(name, ()))
            for name in ("cases", "choices"):
                for branch in command.get(name, ()):
                    convert_commands(branch.get("commands", ()))

    script = deepcopy(original)
    convert_commands(script["commands"])
    return script


def _references(scripts: list[dict], assets: dict) -> tuple[set[str], list[dict]]:
    ids = {script["scriptId"] for script in scripts}
    needed = set()
    diagnostics = []
    warnings = []
    for index, script in enumerate(scripts):
        for item in script_references(script):
            if item["targetScriptId"] not in ids:
                warnings.append({"code": "excluded_reference", "scriptId": script["scriptId"], **item,
                                 "message": "Call・Jump の参照先が配布ファイルに含まれていません。"})
        for ref in asset_references(script):
            asset_id = ref["assetId"]
            needed.add(asset_id)
            entry = assets.get(asset_id)
            if entry is None or entry["kind"] != ref["kind"]:
                diagnostics.append(Diagnostic("unknown_asset" if entry is None else "asset_kind_mismatch",
                                              f"/{index}" + ref["path"], f"素材を解決できません: {asset_id}"))
    if diagnostics:
        raise ContractError(diagnostics)
    return needed, warnings


def _check_scripts(scripts: list[dict], kind: DocumentKind):
    diagnostics = [item for item in validate_project(scripts, kind) if item.code != "unknown_script"]
    if diagnostics:
        raise ContractError(diagnostics)


@dataclass
class Deployment:
    """配布ファイルから再読込した実行データ。"""

    settings: dict
    assets: dict
    translator: dict
    scripts: list[dict]
    warnings: list[dict]
    _locations: dict

    def resolve_asset(self, asset_id: str) -> dict:
        return deepcopy(self._locations[asset_id])

    def runtime(self, **ports) -> EventRuntime:
        return EventRuntime(self.scripts, self.settings, self.assets, document_kind=DocumentKind.SCENE,
                            resolve_asset=self.resolve_asset, **ports)


def _asset_location(name: str, physical: Path, logical: Path) -> Path:
    # 検証中のローカルファイルは仮フォルダから、共有ファイルは最終配置先を基準に読む。
    parts = name.replace("\\", "/").split("/")
    destination = Path(os.path.abspath(logical / _ASSET_DIR / Path(*parts)))
    if destination.is_relative_to(logical):
        return local_file(physical, destination.relative_to(logical).as_posix())
    if not destination.is_file():
        raise AssetError("missing_asset_file", destination, "配布先から素材を解決できません。")
    return destination.resolve()


def _load(physical: Path, logical: Path) -> Deployment:
    settings = _read(physical, _SETTINGS, DocumentKind.SETTINGS)
    assets = _read(physical, f"{_ASSET_DIR}/{_ASSET_FILE}", DocumentKind.ASSETS)
    translator = _read(physical, _TRANSLATOR, DocumentKind.TRANSLATOR)
    scripts = []
    script_dir = physical / _SCRIPTS
    if script_dir.is_symlink() or script_dir.is_junction() or not script_dir.is_dir():
        raise ProjectError("invalid_deployment", "配布スクリプトのフォルダを確認できません。", str(script_dir))
    numbers = set()
    for scene_dir in sorted(script_dir.iterdir()):
        match = re.fullmatch(r"([0-9]{3})_(.+)", scene_dir.name)
        if (not match or match[1] in numbers or not scene_dir.is_dir()
                or scene_dir.is_symlink() or scene_dir.is_junction()):
            raise ProjectError("invalid_deployment", "配布シーンのフォルダ名または連番が不正です。", str(scene_dir))
        numbers.add(match[1])
        name = match[2] + ".json"
        scripts.append(_read(physical, f"{_SCRIPTS}/{scene_dir.name}/{name}", DocumentKind.SCENE))
    _check_scripts(scripts, DocumentKind.SCENE)
    _, warnings = _references(scripts, assets["assets"])
    locations = {}
    for asset_id, entry in assets["assets"].items():
        locations[asset_id] = {
            "path": str(_asset_location(entry["path"], physical, logical)),
            "dependencies": [str(_asset_location(name, physical, logical))
                             for name in entry.get("dependencies", [])],
        }
    return Deployment(settings, assets, translator, scripts, warnings, locations)


def read_deployment(output: Path) -> Deployment:
    """出力ルートを再読込する。自ツールの中断があれば復旧してから検証する。"""
    publisher = Publisher(output.resolve())
    if publisher.state.exists() or publisher.state.is_symlink() or publisher.state.is_junction():
        with publisher.access():
            return _load(publisher.target, publisher.target)
    return _load(publisher.target, publisher.target)


def _shared_paths(candidate, record, entry, local_files, basis, work_root, publisher):
    if not record:
        return None, "missing_fingerprint"
    current = fingerprint(entry["kind"], local_files)
    if current != record["fingerprint"]:
        return None, "working_asset_changed"
    try:
        bundle = discover_bundle(record["producer"], candidate.path, candidate.dependencies)
        if bundle.fingerprint() != current:
            return None, "different"
        paths = [path for _, path in bundle.files()]
        if any(path.is_relative_to(root) for path in paths
               for root in (work_root, publisher.target, publisher.state)):
            return None, "shared_inside_managed_tree"
        return [Path(os.path.relpath(path, basis)).as_posix() for path in paths], None
    except AssetError as error:
        return None, error.code
    except (OSError, ValueError):
        return None, "unresolvable_candidate"


def _copy_asset(store, publisher, stage, entry, record, candidate):
    paths = [entry["path"], *entry.get("dependencies", [])]
    sources = [local_file(store.assets_root, path) for path in paths]
    relative = ["", *(path.relative_to(sources[0].parent).as_posix() for path in sources[1:])]
    local_files = list(zip(relative, sources))
    reason = None
    shared = None
    if candidate is not None:
        shared, reason = _shared_paths(candidate, record, entry, local_files,
                                       publisher.target / _ASSET_DIR, store.root, publisher)
    if shared is None:
        copies = []
        for name, src in zip(paths, sources):
            destination = stage / _ASSET_DIR / Path(*PurePosixPath(name.replace("\\", "/")).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                with src.open("rb") as reader, destination.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
                    writer.flush()
                    os.fsync(writer.fileno())
            copies.append(destination)
        if record and fingerprint(entry["kind"], zip(relative, copies)) != record["fingerprint"]:
            raise AssetError("asset_changed", sources[0], "確定済み素材の内容が取り込み時と一致しません。")
    out = shared if shared is not None else paths
    result = {"kind": entry["kind"], "path": out[0]}
    if len(out) > 1:
        result["dependencies"] = out[1:]
    return result, reason, shared is not None


def deploy(store: ProjectStore, output: Path, *, token: str | None = None,
           shared: dict[str, SharedCandidate] | None = None) -> dict:
    """選択済みのスナップショットを別ルートへ配布する。"""
    output = output.resolve()
    if output.is_relative_to(store.root) or store.root.is_relative_to(output):
        raise ProjectError("invalid_output", "作業用プロジェクトと重ならない出力先を指定してください。", str(output))
    publisher = Publisher(output)
    if store.root.is_relative_to(publisher.state):
        raise ProjectError("invalid_output", "配布管理フォルダが作業用プロジェクトと重なります。", str(output))
    snapshot = store.inspect(token)
    originals = [item["original"] for item in snapshot["scenes"]]
    _check_scripts(originals, DocumentKind.ORIGINAL)
    selected = [item for item in snapshot["scenes"] if item["deploy"]]
    if len(selected) > 1000:
        raise ProjectError("too_many_scenes", "３桁連番で配布できるシーンは 1000 件までです。")
    scripts = [compile_scene(item["original"]) for item in selected]
    if scripts:
        # 対象外の原本だけに宣言されていた共有変数も、実行開始時の値を維持する。
        declarations = {name: declaration for script in originals
                        for name, declaration in script.get("sceneVariables", {}).items()}
        if declarations:
            scripts[0]["sceneVariables"] = deepcopy(declarations)
    _check_scripts(scripts, DocumentKind.SCENE)
    entries = snapshot["assets"]["assets"]
    needed, warnings = _references(scripts, entries)
    candidates = shared or {}
    for asset_id in sorted(candidates.keys() - needed):
        warnings.append({"code": "unused_shared_candidate", "assetId": asset_id,
                         "message": "指定した共有候補の素材は配布対象のシーンで使われていません。"})
    versions = {script["formatVersion"] for script in scripts}
    definitions = dict(LEGACY_COMMANDS) if 1 in versions else {}
    if versions != {1}:
        definitions.update(COMMANDS)
    translator = {"formatVersion": 1, "commands": {key: key for key in definitions}}
    with publisher.access():
        stage = publisher.prepare()
        shared_ids = []
        asset_manifest = {"formatVersion": 1, "assets": {}}
        for asset_id in sorted(needed):
            entry, reason, is_shared = _copy_asset(store, publisher, stage, entries[asset_id],
                                                   snapshot["assetRecords"].get(asset_id), candidates.get(asset_id))
            asset_manifest["assets"][asset_id] = entry
            if is_shared:
                shared_ids.append(asset_id)
            if reason:
                warnings.append({"code": "shared_asset_fallback", "assetId": asset_id, "reason": reason,
                                 "message": "共有候補の同一性を確認できないため、作業用素材を同梱しました。"})
        _save(stage, _SETTINGS, snapshot["settings"], DocumentKind.SETTINGS)
        _save(stage, _TRANSLATOR, translator, DocumentKind.TRANSLATOR)
        _save(stage, f"{_ASSET_DIR}/{_ASSET_FILE}", asset_manifest, DocumentKind.ASSETS)
        (stage / _SCRIPTS).mkdir()
        for index, (item, script) in enumerate(zip(selected, scripts)):
            name = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", item["name"]).strip(" .")[:64].rstrip(" .") or "Scene"
            if re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", name.split(".")[0]):
                name = "_" + name
            _save(stage, f"{_SCRIPTS}/{index:03}_{name}/{name}.json", script, DocumentKind.SCENE)
        loaded = _load(stage, publisher.target)
        if (loaded.scripts != scripts or loaded.assets != asset_manifest
                or loaded.settings != snapshot["settings"] or loaded.translator != translator):
            raise ProjectError("deployment_round_trip", "配布ファイルの再読込結果が変換前と一致しません。")
        with store.publication_guard(token):
            for asset_id in shared_ids:
                location = loaded.resolve_asset(asset_id)
                main = Path(location["path"])
                dependencies = [Path(name) for name in location["dependencies"]]
                files = [("", main), *((name.relative_to(main.parent).as_posix(), name) for name in dependencies)]
                digest = fingerprint(asset_manifest["assets"][asset_id]["kind"], files)
                if digest != snapshot["assetRecords"][asset_id]["fingerprint"]:
                    raise AssetError("shared_asset_changed", main, "照合後に外部の共有素材が変更されました。")
            publisher.publish()
    return {"output": str(output), "scenes": [script["scriptId"] for script in scripts],
            "assets": sorted(needed), "sharedAssets": shared_ids, "warnings": warnings}
