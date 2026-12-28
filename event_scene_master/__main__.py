"""プロジェクト操作の JSON CLI。python -m event_scene_master で実行する。"""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import hud
from .assets import AssetError, relative_root
from .commands import describe
from .deploy import deploy, read_deployment
from .project_file import project_root
from .script import EFFECT_DEFAULTS, KINDS, MOTIONS, SHAPES, ContractError, read_json, variable_uses
from .software import version
from .storage import ProjectError, ProjectStore
from .text_conversion import TEXT_CONVERSIONS

# hud-set の項目
_HUD = {"x": "左端の位置。画面の左上が 0", "y": "上端の位置。下が正", "width": "幅", "height": "高さ", "font-size": "文字の大きさ（ピクセル）",
        "color": "ウィンドウの色。#AARRGGBB", "text-color": "文字の色。#AARRGGBB"}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ProjectError("invalid_arguments", message)


def _parse(argv):
    parser = _Parser(description="EventSceneMaster プロジェクト操作")
    parser.add_argument("--project", type=Path,
                        help="制作プロジェクトのフォルダか、その管理ファイル（*.esm.json）。editor だけは、省くと一覧から選ぶ")
    parser.add_argument("--session", default=os.environ.get("EVENT_SCENE_MASTER_SESSION"),
                        help="session-start で返された作業トークン")
    parser.add_argument("--version", action="version", version=f"EventSceneMaster {version()}", help="版を示す")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, description, *positional):
        command = commands.add_parser(name, help=description, description=description)
        for item in positional:
            command.add_argument(item)
        return command

    init = add("init", "プロジェクトを作る")
    init.add_argument("--width", type=int, required=True)
    init.add_argument("--height", type=int, required=True)
    init.add_argument("--text-conversion", choices=tuple(TEXT_CONVERSIONS), default="none")
    init.add_argument("--name", default="", help="プロジェクトの名前")
    init.add_argument("--memo", default="", help="プロジェクトの説明")
    project = add("project-set", "プロジェクトの名前と説明を変える")
    project.add_argument("--name")
    project.add_argument("--memo")
    start = add("session-start", "作業を始める")
    start.add_argument("--owner-pid", type=int, required=True, help="作業を統括する長寿命プロセスの PID")
    add("commit", "編集を確定する")
    add("session-end", "作業を終える。確定していない編集は捨てる")
    add("status", "作業中かどうかと、確定済みの版")
    add("commands", "命令の定義の一覧")
    add("inspect", "プロジェクトの全体の内容")
    add("validate", "問題の一覧")
    put = add("script-put", "スクリプトの追加と更新")
    put.add_argument("source", help="UTF-8 の JSON のパス。- は標準入力")
    add("script-remove", "スクリプトの削除", "script_id")
    selection = add("script-deploy", "デプロイの対象にするか", "script_id")
    selection.add_argument("selection", choices=("on", "off"))
    move = add("script-move", "一覧の中の移動", "script_id")
    move.add_argument("index", type=int, help="0 から数えた位置")
    event = add("event-set", "イベントの起点にするか", "script_id")
    event.add_argument("selection", choices=("on", "off"))
    roots = add("roots-set", "素材のルートフォルダ")
    roots.add_argument("--sprites", type=Path)
    roots.add_argument("--sounds", type=Path)
    resolution = add("resolution-set", "イベントの画面の解像度。位置の基準になる")
    resolution.add_argument("--width", type=int, required=True)
    resolution.add_argument("--height", type=int, required=True)
    add("asset-find", "ルートフォルダにある素材の候補")
    asset = add("asset-set", "素材の登録と更新", "asset_id")
    asset.add_argument("kind", choices=KINDS)
    asset.add_argument("path", help="ルートフォルダからの相対パス")
    add("asset-remove", "素材の登録の削除", "asset_id")
    effect = add("effect-set", "画面演出の登録と更新", "effect_id")
    effect.add_argument("--name", required=True)
    effect.add_argument("--memo", default="")
    effect.add_argument("--color", required=True, help="#AARRGGBB")
    effect.add_argument("--motion", choices=MOTIONS, required=True)
    effect.add_argument("--duration", type=float, required=True, help="秒数")
    effect.add_argument("--shape", choices=SHAPES, default=EFFECT_DEFAULTS["shape"], help="center と edges の形")
    effect.add_argument("--gradient", type=int, default=EFFECT_DEFAULTS["gradient"],
                        help="境目を少しずつ透明にする幅（仮想画面のピクセル）。uniform では使わない")
    add("effect-remove", "画面演出の削除", "effect_id")
    style = add("hud-set", "プレビューに示す、メッセージウィンドウか選択肢のスタイルを変える。指定した項目だけを変える", "kind")
    style.add_argument("style", type=int, choices=range(hud.STYLES), help="スタイルの番号。命令の style で選ぶ")
    for name, text in _HUD.items():
        style.add_argument(f"--{name}", type=str if "color" in name else int, help=text)
    style.add_argument("--default", action="store_true", help="解像度から決まる既定の形に戻す")
    variable = add("variable-set", "外部変数の定義の追加と更新", "name")
    variable.add_argument("value", help="既定値。マイナスで始まる値は、-- の後に書く")
    variable.add_argument("--read-only", choices=("on", "off"), help="イベントから書き換えられないようにするか")
    variable.add_argument("--memo", help="覚え書き")
    add("variable-remove", "外部変数の定義の削除", "name")
    export = add("deploy", "ゲーム用のファイルを出力する")
    export.add_argument("--output", type=Path, required=True, help="出力先のフォルダ。中に EventScenes を作る")
    check = add("deploy-validate", "出力を読み直して確かめる")
    check.add_argument("--output", type=Path, required=True)
    add("preview", "プレビューを開く")
    editor = add("editor", "編集画面を開く")
    editor.add_argument("--initialize", action="store_true", help="未初期化のフォルダを解像度の確認後に初期化する")
    args = parser.parse_args(argv)
    if args.project is None and args.command != "commands" and (args.command != "editor" or args.initialize):
        parser.error("--project を指定してください。")
    return args


def _run(args):
    if args.command == "commands":
        return describe()
    try:
        store = ProjectStore(project_root(args.project)) if args.project else None
    except ValueError as error:
        raise ProjectError("project_file_invalid", str(error)) from error
    token = args.session
    match args.command:
        case "init":
            return store.initialize(args.width, args.height, args.text_conversion, args.name, args.memo)
        case "project-set":
            return store.describe(token, **_given(args, "name", "memo"))
        case "session-start":
            return store.start(args.owner_pid)
        case "status":
            return store.status()
        case "inspect":
            found = store.inspect(token)
            uses = variable_uses(entry["script"] for entry in found["scripts"])
            return {**found, "hudStyles": hud.styles(found["shared"]), "workingVariables": [name for name in uses if name not in found["shared"]["variables"]]}
        case "validate":
            return store.validate(token)
        case "commit":
            return store.commit(token)
        case "session-end":
            return store.end(token)
        case "script-put":
            data = sys.stdin.buffer.read() if args.source == "-" else Path(args.source).read_bytes()
            return store.put_script(token, read_json(data))
        case "script-remove":
            return store.remove_script(token, args.script_id)
        case "script-deploy":
            return store.set_deploy(token, args.script_id, args.selection == "on")
        case "script-move":
            return store.move_script(token, args.script_id, args.index)
        case "event-set":
            return store.set_event(token, args.script_id, args.selection == "on")
        case "roots-set":
            return store.set_roots(token, **{
                name: relative_root(store.root, folder) for name, folder in _given(args, "sprites", "sounds").items()})
        case "resolution-set":
            return store.set_resolution(token, args.width, args.height)
        case "asset-find":
            return store.find_assets(token)
        case "asset-set":
            return store.set_asset(token, args.asset_id, args.kind, args.path)
        case "asset-remove":
            return store.remove_asset(token, args.asset_id)
        case "effect-set":
            return store.set_effect(token, args.effect_id, {
                key: getattr(args, key) for key in ("name", "memo", "color", "motion", "shape", "gradient", "duration")})
        case "hud-set":
            if args.kind not in hud.KINDS:
                raise ProjectError("invalid_arguments", "種類は message か choices で指定してください。")
            changes = None if args.default else {
                {"font_size": "fontSize", "text_color": "textColor"}.get(name, name): item
                for name, item in _given(args, *(name.replace("-", "_") for name in _HUD)).items()}
            return store.set_hud_style(token, args.kind, args.style, changes)
        case "effect-remove":
            return store.remove_effect(token, args.effect_id)
        case "variable-set":
            changes = {"memo": args.memo, "readOnly": None if args.read_only is None else args.read_only == "on"}
            return store.set_variable(token, args.name, args.value, **{key: item for key, item in changes.items() if item is not None})
        case "variable-remove":
            return store.remove_variable(token, args.name)
        case "deploy":
            return deploy(store, args.output, token=token)
        case "deploy-validate":
            found = read_deployment(args.output)
            return {"scripts": [script["scriptId"] for script in found["scripts"]],
                    "assets": sorted(found["shared"]["assets"]), "warnings": found["warnings"]}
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


def _given(args, *names):
    """指定された引数。1 つもなければエラー。"""
    values = {name: getattr(args, name) for name in names if getattr(args, name) is not None}
    if not values:
        raise ProjectError("invalid_arguments", " か ".join("--" + name for name in names) + " を指定してください。")
    return values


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
