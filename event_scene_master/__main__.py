"""プロジェクト操作の JSON CLI。python -m event_scene_master で実行する。"""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sqlite3
import sys

from .assets import AssetError, PRODUCERS
from .deploy import SharedCandidate, deploy, read_deployment
from .original import SceneOriginal
from .project_file import project_root
from .storage import ProjectError, ProjectStore
from .validation import ContractError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ProjectError("invalid_arguments", message)


def _parse(argv):
    parser = _Parser(description="EventSceneMaster プロジェクト操作")
    parser.add_argument("--project", type=Path, help="制作プロジェクトのフォルダか、その管理ファイル（*.esm.json）。editor だけは、省くと一覧から選ぶ")
    parser.add_argument("--session", default=os.environ.get("EVENT_SCENE_MASTER_SESSION"),
                        help="session-start で返された作業トークン")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--width", type=int, required=True)
    init.add_argument("--height", type=int, required=True)
    init.add_argument("--text-conversion", choices=("none", "ja"), default="none")
    init.add_argument("--name", default="", help="プロジェクトの名前")
    init.add_argument("--memo", default="", help="プロジェクトの説明")
    describe = commands.add_parser("project-set", help="プロジェクトの名前と説明の変更")
    describe.add_argument("--name")
    describe.add_argument("--memo")
    start = commands.add_parser("session-start")
    start.add_argument("--owner-pid", type=int, required=True, help="作業を統括する長寿命プロセスの PID")
    for name in ("status", "inspect", "validate", "commit", "session-end", "preview"):
        commands.add_parser(name)
    editor = commands.add_parser("editor")
    editor.add_argument("--initialize", action="store_true",
                        help="未初期化のフォルダを解像度の確認後に初期化する")
    put = commands.add_parser("scene-put")
    put.add_argument("source", help="UTF-8 原本のパス。- は標準入力")
    put.add_argument("--name", help="一覧の表示名")
    remove = commands.add_parser("scene-remove")
    remove.add_argument("script_id")
    deploy = commands.add_parser("scene-deploy")
    deploy.add_argument("script_id")
    deploy.add_argument("selection", choices=("on", "off"))
    move = commands.add_parser("scene-move")
    move.add_argument("script_id")
    move.add_argument("index", type=int, help="0 始まりの一覧位置")
    asset = commands.add_parser("asset-import")
    asset.add_argument("asset_id")
    asset.add_argument("producer", choices=tuple(PRODUCERS))
    asset.add_argument("source", type=Path)
    asset.add_argument("--dependency", action="append", default=[], help="素材のフォルダからの相対パス")
    resolve = commands.add_parser("asset-resolve")
    resolve.add_argument("asset_id")
    compare = commands.add_parser("asset-compare")
    compare.add_argument("asset_id")
    compare.add_argument("candidate", type=Path)
    compare.add_argument("--dependency", action="append", default=[], help="候補のフォルダからの相対パス")
    export = commands.add_parser("deploy")
    export.add_argument("--output", type=Path, required=True, help="配布先のゲームルート")
    export.add_argument("--shared", action="append", nargs=2, default=[],
                        metavar=("ASSET_ID", "PATH"), help="照合する共有候補")
    export.add_argument("--shared-dependency", action="append", nargs=2, default=[],
                        metavar=("ASSET_ID", "RELATIVE_PATH"), help="共有候補の追加依存")
    verify_export = commands.add_parser("deploy-validate")
    verify_export.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.project is None and (args.command != "editor" or args.initialize):
        parser.error("--project を指定してください。")
    return args


def _run(args):
    try:
        store = ProjectStore(project_root(args.project)) if args.project else None
    except ValueError as error:
        raise ProjectError("project_file_invalid", str(error)) from error
    token = args.session
    match args.command:
        case "init":
            return store.initialize(args.width, args.height, args.text_conversion, args.name, args.memo)
        case "project-set":
            values = {key: getattr(args, key) for key in ("name", "memo") if getattr(args, key) is not None}
            if not values:
                raise ProjectError("invalid_arguments", "--name か --memo を指定してください。")
            return store.describe(token, **values)
        case "session-start":
            return store.start(args.owner_pid)
        case "status":
            return store.status()
        case "inspect":
            return store.inspect(token)
        case "validate":
            return store.validate(token)
        case "commit":
            return store.commit(token)
        case "session-end":
            return store.end(token)
        case "scene-put":
            data = sys.stdin.buffer.read() if args.source == "-" else Path(args.source).read_bytes()
            return store.put_scene(token, SceneOriginal.from_json(data), args.name)
        case "scene-remove":
            return store.remove_scene(token, args.script_id)
        case "scene-deploy":
            return store.set_deploy(token, args.script_id, args.selection == "on")
        case "scene-move":
            return store.move_scene(token, args.script_id, args.index)
        case "asset-import":
            return store.import_asset(token, args.asset_id, args.producer, args.source,
                                      tuple(args.dependency))
        case "asset-resolve":
            return store.resolve_asset(args.asset_id, token)
        case "asset-compare":
            return store.compare_asset(args.asset_id, args.candidate, tuple(args.dependency), token)
        case "deploy":
            candidates = dict(args.shared)
            if len(candidates) != len(args.shared):
                raise ProjectError("duplicate_shared_candidate", "同じ素材の共有候補を複数指定できません。")
            dependencies = {key: [] for key in candidates}
            for key, name in args.shared_dependency:
                if key not in dependencies:
                    raise ProjectError("unknown_shared_candidate", "追加依存の共有候補が指定されていません。")
                dependencies[key].append(name)
            return deploy(store, args.output, token=token, shared={
                key: SharedCandidate(Path(path), tuple(dependencies[key]))
                for key, path in candidates.items()
            })
        case "deploy-validate":
            deployment = read_deployment(args.output)
            return {"scenes": [script["scriptId"] for script in deployment.scripts],
                    "assets": sorted(deployment.assets["assets"]), "warnings": deployment.warnings}
        case "preview":
            try:
                from .preview import run_preview
            except ImportError as error:
                raise ProjectError("preview_unavailable", "PySide6 を読み込めません。setup.bat を実行してください。") from error
            return {"exitCode": run_preview(store, token)}
        case "editor":
            try:
                from .editor import run_editor
            except ImportError as error:
                raise ProjectError("editor_unavailable", "PySide6 を読み込めません。setup.bat を実行してください。") from error
            return {"exitCode": run_editor(store, initialize=args.initialize)}
    raise AssertionError(args.command)


def main(argv=None) -> int:
    """標準出力に JSON 結果を出し、処理結果に対応する終了コードを返す。"""
    try:
        payload = {"ok": True, "result": _run(_parse(argv))}
        code = 0
    except ContractError as error:
        payload = {"ok": False, "errors": [asdict(item) for item in error.diagnostics]}
        code = 2
    except (ProjectError, AssetError) as error:
        payload = {"ok": False, "errors": [{"code": error.code, "path": error.path,
                                             "message": str(error)}]}
        code = 2
    except (OSError, sqlite3.Error) as error:
        payload = {"ok": False, "errors": [{"code": "storage_error", "path": "",
                                             "message": str(error)}]}
        code = 1
    # Windows のコンソール設定に依存しない UTF-8 の機械可読出力。
    sys.stdout.buffer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
