"""作業セッションと確定済み原本の保存。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from .assets import AssetError, discover_bundle, fingerprint, local_file
from .original import SceneOriginal
from .process_owner import process_identity
from . import project_file, working
from .project import asset_references, script_references, validate_project
from .text_conversion import TEXT_CONVERSIONS, create_text_conversion
from .validation import ContractError, Diagnostic, DocumentKind, dump_document, load_document


class ProjectError(ValueError):
    """プロジェクト操作で発生した機械判定可能なエラー。"""

    def __init__(self, code: str, message: str, path: str = ""):
        super().__init__(message)
        self.code = code
        self.path = path


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _write_new(path: Path, text: str) -> None:
    with path.open("xb") as file:
        file.write(text.encode("utf-8"))
        file.flush()
        os.fsync(file.fileno())


def _move_asset_bundle(source: Path, destination: Path, authorize) -> None:
    """Windows の一時的な共有競合に限り、同一ボリューム内の移動を再試行する。"""
    for attempt in range(6):
        authorize()
        try:
            source.rename(destination)
            return
        except PermissionError as error:
            if attempt == 5 or getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            sleep(.025 * (attempt + 1))


def script_folder(value: str) -> str:
    """一覧の階層を表す論理パスを検証する。"""
    if not isinstance(value, str):
        raise ProjectError("invalid_script_folder", "分類には文字列を指定してください。")
    value = value.strip()
    if not value:
        return ""
    parts = [part.strip() for part in value.split("/")]
    if any(part in {"", ".", ".."} or any(ord(ch) < 32 or ch == "\\" for ch in part) for part in parts):
        raise ProjectError("invalid_script_folder", "分類は「章/場面」の形式で指定してください。")
    return "/".join(parts)


class ProjectStore:
    """SQLite の公開ポインターと変更しない原本版を管理する。"""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.editor = self.root / ".EventSceneMaster"
        self.database = self.editor / "Project.sqlite3"
        # 使用中の画面と作業セッション。開くだけで作品のデータが書き換わらないように分ける。
        self.live = self.editor / "Session.sqlite3"
        self.originals = self.editor / "Originals"
        self.events = self.root / "EventScenes"
        self.assets_root = self.events / "EventSceneAssets"

    @contextmanager
    def _transaction(self, *, create: bool = False):
        if create:
            self.editor.mkdir(parents=True, exist_ok=True)
        mode = "rwc" if create else "rw"
        try:
            db = sqlite3.connect(f"{self.database.as_uri()}?mode={mode}", uri=True,
                                 timeout=10, isolation_level=None)
        except sqlite3.OperationalError as error:
            if not create and not self.database.exists():
                raise ProjectError("project_missing", "プロジェクトがありません。") from error
            raise
        try:
            db.row_factory = sqlite3.Row
            # 作品のデータと同じトランザクションで扱う。
            db.execute("ATTACH DATABASE ? AS live", (f"{self.live.as_uri()}?mode=rwc",))
            for name in ("main", "live"):
                db.execute(f"PRAGMA {name}.synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            self._prepare_live(db)
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _prepare_live(db: sqlite3.Connection) -> None:
        """使用中の情報の表を用意する。以前の版が作品のデータに作った同じ名前の表は使わない。"""
        db.execute("""CREATE TABLE IF NOT EXISTS live.session (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            token TEXT NOT NULL, owner_pid INTEGER NOT NULL,
            owner_identity TEXT NOT NULL, draft TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS live.editor (
            id INTEGER PRIMARY KEY CHECK (id = 1), token TEXT NOT NULL,
            pid INTEGER NOT NULL, identity TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS live.editor_request (
            id INTEGER PRIMARY KEY CHECK (id = 1), token TEXT NOT NULL, editor TEXT NOT NULL,
            owner_pid INTEGER NOT NULL, owner_identity TEXT NOT NULL,
            requester INTEGER NOT NULL, requester_identity TEXT NOT NULL, state TEXT NOT NULL)""")

    def _write_project(self, **changes) -> dict:
        try:
            return project_file.write_project(self.root, **changes)
        except ValueError as error:
            raise ProjectError("project_file_invalid", str(error)) from error

    def describe(self, token: str | None = None, **changes) -> dict:
        """プロジェクトの名前と説明（name、memo）を変える。"""
        with self._transaction() as db:
            self._project(db)
            self._authorize(self._session(db), token)
            self._adopt_text_conversion(db)
            return self._write_project(**changes)

    def _text_conversion(self, project: sqlite3.Row) -> str:
        """名称変換の表への参照。以前の版で選び、まだ移していないものは ja、使わなければ none。"""
        try:
            reference = project_file.read_project(self.root).get("textConversion")
        except ValueError:
            # 管理ファイルが壊れていても原本は読めるようにし、共通名で表示する。理由は、保存のときに示す。
            return "none"
        return reference or (project["text_conversion"] if "text_conversion" in project.keys() else "none")

    def _adopt_text_conversion(self, db: sqlite3.Connection) -> None:
        """以前の版がデータベースに保存した選択を、プロジェクト内の表と、管理ファイルの参照に移す。"""
        project = self._project(db)
        if "text_conversion" not in project.keys() or project["text_conversion"] == "none":
            return
        if self._text_conversion(project) == project["text_conversion"]:
            self._write_project(textConversion=create_text_conversion(self.root, project["text_conversion"]))
        db.execute("UPDATE project SET text_conversion = 'none'")

    def initialize(self, width: int, height: int, text_conversion: str = "none",
                   name: str = "", memo: str = "") -> dict:
        """空のプロジェクトと初期設定を作成する。"""
        if any(type(value) is not int or value <= 0 for value in (width, height)):
            raise ProjectError("invalid_resolution", "想定解像度は正の整数で指定してください。")
        if text_conversion not in TEXT_CONVERSIONS:
            raise ProjectError("invalid_text_conversion", "名称変換を指定してください。")
        with self._transaction(create=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                width INTEGER NOT NULL, height INTEGER NOT NULL,
                revision TEXT, manifest TEXT NOT NULL)""")
            if db.execute("SELECT 1 FROM project").fetchone():
                raise ProjectError("project_exists", "プロジェクトは既に存在します。")
            assets = self.assets_root
            for folder in (self.originals, assets / "Sprites", assets / "Sounds"):
                folder.mkdir(parents=True, exist_ok=True)
            self._initialize_contract(self.events / "EventSceneSettings.json", DocumentKind.SETTINGS,
                                      {"formatVersion": 1, "viewportPivot": {"x": 0.5, "y": 0}})
            self._initialize_contract(assets / "EventSceneAssets.json", DocumentKind.ASSETS,
                                      {"formatVersion": 1, "assets": {}})
            db.execute("INSERT INTO project (id, width, height, revision, manifest) "
                       "VALUES (1, ?, ?, NULL, '[]')", (width, height))
            self._committed_assets(db)
            self._write_project(name=name, memo=memo,
                                textConversion=create_text_conversion(self.root, text_conversion))
            return {"resolution": {"width": width, "height": height}, "revision": None}

    def _initialize_contract(self, path: Path, kind: DocumentKind, value: dict) -> None:
        try:
            _write_new(path, dump_document(value, kind))
        except FileExistsError:
            if load_document(path.read_bytes(), kind) != value:
                raise ProjectError("project_conflict", "既存の設定を上書きできません。", str(path))

    def _project(self, db: sqlite3.Connection) -> sqlite3.Row:
        if db.execute("SELECT 1 FROM main.sqlite_master WHERE type = 'table' AND name = 'project'").fetchone() is None:
            raise ProjectError("project_missing", "プロジェクトの初期化が完了していません。")
        row = db.execute("SELECT * FROM project WHERE id = 1").fetchone()
        if row is None:
            raise ProjectError("project_missing", "プロジェクトの初期化が完了していません。")
        return row

    def _session(self, db: sqlite3.Connection) -> sqlite3.Row | None:
        row = db.execute("SELECT * FROM live.session WHERE id = 1").fetchone()
        if row and process_identity(row["owner_pid"]) != row["owner_identity"]:
            db.execute("DELETE FROM live.session WHERE id = 1")
            return None
        return row

    def _authorize(self, session: sqlite3.Row | None, token: str | None,
                   *, required: bool = False) -> None:
        if token is not None:
            if session is None or session["token"] != token:
                raise ProjectError("session_expired", "セッションが無効または失効しています。")
        elif session is not None:
            raise ProjectError("session_busy", "別の作業セッションが使用中です。")
        elif required:
            raise ProjectError("session_required", "作業セッションを開始してください。")

    def _committed(self, project: sqlite3.Row) -> list[dict]:
        revision = project["revision"]
        scenes = json.loads(project["manifest"])
        for scene in scenes:
            path = self.originals / revision / (scene["fileId"] + ".json")
            scene["original"] = load_document(path.read_bytes(), DocumentKind.ORIGINAL)
        return scenes

    def _committed_assets(self, db: sqlite3.Connection) -> dict:
        db.execute("""CREATE TABLE IF NOT EXISTS asset_state (
            id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)""")
        row = db.execute("SELECT payload FROM asset_state WHERE id = 1").fetchone()
        if row is not None:
            return json.loads(row["payload"])
        # 工程 2 のプロジェクトは固定パスの一覧から初回のみ移行する。
        manifest = load_document((self.assets_root / "EventSceneAssets.json").read_bytes(),
                                 DocumentKind.ASSETS)
        state = {"manifest": manifest, "records": {}}
        db.execute("INSERT INTO asset_state VALUES (1, ?)", (_json(state),))
        return state

    def _draft(self, db: sqlite3.Connection, session: sqlite3.Row) -> dict:
        draft = json.loads(session["draft"])
        if isinstance(draft, list):
            return {"scenes": draft, "assets": self._committed_assets(db)}
        return draft

    def _sync_assets_manifest(self, state: dict) -> None:
        # 固定パスの一覧は SQLite の確定状態から再生成できる。
        path = self.assets_root / "EventSceneAssets.json"
        text = dump_document(state["manifest"], DocumentKind.ASSETS)
        if path.is_file() and path.read_bytes() == text.encode("utf-8"):
            return
        with TemporaryDirectory(dir=self.assets_root, prefix=".manifest-") as directory:
            temporary = Path(directory) / path.name
            _write_new(temporary, text)
            temporary.replace(path)

    def start(self, owner_pid: int) -> dict:
        """複数の CLI 呼び出しで使う権限を生存中の所有プロセスに発行する。"""
        request = None
        with self._transaction() as db:
            project = self._project(db)
            self._authorize(self._session(db), None)
            identity = process_identity(owner_pid)
            if identity is None:
                raise ProjectError("owner_missing", "セッションの所有プロセスが実行されていません。")
            editor = self._editor(db)
            if self._request(db) is not None:
                raise ProjectError("session_busy", "別の作業開始要求を確認中です。")
            if editor is None:
                return self._begin(db, project, owner_pid, identity)
            request = uuid4().hex
            requester = os.getpid()
            db.execute("INSERT INTO live.editor_request VALUES (1, ?, ?, ?, ?, ?, ?, 'pending')",
                       (request, editor["token"], owner_pid, identity, requester,
                        process_identity(requester)))
        return self._await_editor(request)

    def _begin(self, db, project, owner_pid, identity):
        token = uuid4().hex
        assets = self._committed_assets(db)
        self._sync_assets_manifest(assets)
        draft = {"scenes": self._committed(project), "assets": assets}
        db.execute("INSERT INTO live.session VALUES (1, ?, ?, ?, ?)",
                   (token, owner_pid, identity, _json(draft)))
        working.mark(self.root)
        return {"session": token, "ownerPid": owner_pid, "revision": project["revision"]}

    def _editor(self, db):
        row = db.execute("SELECT * FROM live.editor WHERE id = 1").fetchone()
        if row and process_identity(row["pid"]) != row["identity"]:
            db.execute("DELETE FROM live.editor WHERE id = 1")
            return None
        return row

    def _request(self, db):
        row = db.execute("SELECT * FROM live.editor_request WHERE id = 1").fetchone()
        if row and (process_identity(row["requester"]) != row["requester_identity"] or
                    process_identity(row["owner_pid"]) != row["owner_identity"]):
            db.execute("DELETE FROM live.editor_request WHERE id = 1")
            return None
        return row

    def _await_editor(self, token):
        deadline = monotonic() + 120
        try:
            while monotonic() < deadline:
                with self._transaction() as db:
                    project = self._project(db)
                    editor = self._editor(db)
                    request = self._request(db)
                    if request is None or request["token"] != token:
                        raise ProjectError("session_cancelled", "作業開始要求は失効しました。")
                    state = request["state"]
                    if state == "approved" and editor and editor["token"] == request["editor"]:
                        self._authorize(self._session(db), None)
                        db.execute("DELETE FROM live.editor_request WHERE id = 1")
                        return self._begin(db, project, request["owner_pid"], request["owner_identity"])
                    if state == "save_failed":
                        raise ProjectError("editor_save_failed", "GUI の保存に失敗したため作業を開始できません。")
                    if state == "cancelled" or not editor or editor["token"] != request["editor"]:
                        raise ProjectError("session_cancelled", "GUI で作業開始が取り消されました。")
                sleep(.05)
            raise ProjectError("editor_timeout", "GUI で作業開始が確認されませんでした。")
        finally:
            with self._transaction() as db:
                db.execute("DELETE FROM live.editor_request WHERE token = ?", (token,))

    def register_editor(self):
        """GUI を登録する。作業中でも監視を開始できる。"""
        with self._transaction() as db:
            self._project(db)
            if self._editor(db):
                raise ProjectError("editor_busy", "このプロジェクトには既に編集画面があります。")
            token = uuid4().hex
            pid = os.getpid()
            db.execute("INSERT INTO live.editor VALUES (1, ?, ?, ?)", (token, pid, process_identity(pid)))
            return token

    def _require_editor(self, db, token):
        editor = self._editor(db)
        if not editor or editor["token"] != token:
            raise ProjectError("editor_expired", "編集画面の登録が失効しました。")

    def editor_status(self, token):
        with self._transaction() as db:
            self._require_editor(db, token)
            revision = self._project(db)["revision"]
            active = self._session(db) is not None
            request = self._request(db)
            if request and request["editor"] != token:
                request = None
            return {"revision": revision, "active": active,
                    "pending": request["token"] if request and request["state"] == "pending" else None,
                    "approved": bool(request and request["state"] == "approved")}

    def close_editor(self, token):
        with self._transaction() as db:
            self._require_editor(db, token)
            db.execute("DELETE FROM live.editor WHERE token = ?", (token,))

    def _editor_scenes(self, project, scenes):
        prior = {item["scriptId"]: item["fileId"] for item in json.loads(project["manifest"])}
        result = []
        for scene in scenes:
            original = load_document(dump_document(scene["original"], DocumentKind.ORIGINAL),
                                     DocumentKind.ORIGINAL)
            script_id = original["scriptId"]
            result.append({"scriptId": script_id, "fileId": prior.get(script_id) or uuid4().hex,
                           "name": scene["name"], "folder": script_folder(scene.get("folder", "")),
                           "deploy": scene["deploy"], "original": original})
        return result

    def save_editor(self, token, expected_revision, scenes):
        """GUI の編集を、手元が基準とした版に対して確定する。"""
        with self._transaction() as db:
            self._require_editor(db, token)
            self._authorize(self._session(db), None)
            request = self._request(db)
            if request and request["state"] in {"pending", "approved"}:
                raise ProjectError("session_busy", "CLI の作業開始要求を確認中です。")
            return self._save_editor(db, expected_revision, scenes)

    def _save_editor(self, db, expected_revision, scenes):
        project = self._project(db)
        if project["revision"] != expected_revision:
            raise ProjectError("revision_conflict", "保存済みの版が変更されています。")
        return self._commit_state(db, self._editor_scenes(project, scenes), self._committed_assets(db))

    def answer_editor(self, token, request_id, decision, expected_revision=None, scenes=None):
        """保存と承認を同一トランザクションで処理する。"""
        if decision not in {"save", "discard", "cancel", "save_failed"}:
            raise ValueError("不明な回答です。")
        with self._transaction() as db:
            self._require_editor(db, token)
            request = self._request(db)
            if (not request or request["token"] != request_id or request["editor"] != token
                    or request["state"] != "pending"):
                raise ProjectError("request_expired", "作業開始要求は失効しました。")
            self._authorize(self._session(db), None)
            result = self._save_editor(db, expected_revision, scenes) if decision == "save" else None
            state = {"save": "approved", "discard": "approved", "cancel": "cancelled",
                     "save_failed": "save_failed"}[decision]
            db.execute("UPDATE live.editor_request SET state = ? WHERE token = ?", (state, request_id))
            return result

    def status(self) -> dict:
        """GUI が排他状態と公開版の変更を監視するための情報を返す。"""
        with self._transaction() as db:
            project = self._project(db)
            session = self._session(db)
            self._sync_assets_manifest(self._committed_assets(db))
            return {"active": session is not None, "revision": project["revision"]}

    @contextmanager
    def publication_guard(self, token: str | None):
        """配布の公開と、セッション変更が競合しないようにする。"""
        with self._transaction() as db:
            self._project(db)
            self._authorize(self._session(db), token)
            yield

    def inspect(self, token: str | None = None) -> dict:
        """公開済み情報、または所有セッションから編集中の情報を返す。"""
        with self._transaction() as db:
            project = self._project(db)
            session = self._session(db)
            self._authorize(session, token)
            assets = self._committed_assets(db)
            self._sync_assets_manifest(assets)
            draft = self._draft(db, session) if session else {"scenes": self._committed(project), "assets": assets}
            return {
                "resolution": {"width": project["width"], "height": project["height"]},
                "textConversion": self._text_conversion(project),
                "revision": project["revision"], "draft": session is not None,
                "scenes": draft["scenes"],
                "settings": load_document((self.events / "EventSceneSettings.json").read_bytes(),
                                          DocumentKind.SETTINGS),
                "assets": draft["assets"]["manifest"],
                "assetRecords": draft["assets"]["records"],
            }

    def _edit(self, token: str, action):
        with self._transaction() as db:
            self._project(db)
            session = self._session(db)
            self._authorize(session, token, required=True)
            draft = self._draft(db, session)
            scenes = draft["scenes"]
            result = action(scenes)
            for scene in scenes:
                scene["references"] = script_references(scene["original"])
            self._authorize(self._session(db), token, required=True)
            db.execute("UPDATE live.session SET draft = ? WHERE id = 1", (_json(draft),))
            return result

    def put_scene(self, token: str, original: SceneOriginal, name: str | None = None) -> dict:
        """原本を ID で追加または更新する。既存の選択状態と順序を保つ。"""
        if name is not None and not name.strip():
            raise ProjectError("invalid_name", "表示名を空にできません。")
        content = json.loads(original.to_json())

        def update(scenes):
            for scene in scenes:
                if scene["scriptId"] == original.script_id:
                    scene["original"] = content
                    if name is not None:
                        scene["name"] = name
                    break
            else:
                scenes.append({"scriptId": original.script_id, "fileId": uuid4().hex,
                               "name": name or original.script_id, "deploy": True, "original": content})
            return {"scriptId": original.script_id}

        return self._edit(token, update)

    def _find(self, scenes: list[dict], script_id: str) -> dict:
        for scene in scenes:
            if scene["scriptId"] == script_id:
                return scene
        raise ProjectError("unknown_script", "指定したシーンがありません。", "/scriptId")

    def remove_scene(self, token: str, script_id: str) -> dict:
        def remove(scenes):
            scenes.remove(self._find(scenes, script_id))
            return {"scriptId": script_id}
        return self._edit(token, remove)

    def set_deploy(self, token: str, script_id: str, selected: bool) -> dict:
        def select(scenes):
            self._find(scenes, script_id)["deploy"] = selected
            return {"scriptId": script_id, "deploy": selected}
        return self._edit(token, select)

    def move_scene(self, token: str, script_id: str, index: int) -> dict:
        def move(scenes):
            if not 0 <= index < len(scenes):
                raise ProjectError("invalid_index", "移動先の一覧位置を指定してください。", "/index")
            scene = self._find(scenes, script_id)
            scenes.remove(scene)
            scenes.insert(index, scene)
            return {"scriptId": script_id, "index": index}
        return self._edit(token, move)

    def import_asset(self, token: str, asset_id: str, producer: str, source: Path,
                     dependencies: tuple[str, ...] = ()) -> dict:
        """出力素材一式をコピーし、所有セッションの下書きに登録する。"""
        if not asset_id.strip():
            raise AssetError("invalid_asset_id", "/assetId", "素材識別名を空にできません。")
        with self._transaction() as db:
            self._project(db)
            session = self._session(db)
            self._authorize(session, token, required=True)
            draft = self._draft(db, session)
            result = self._import_asset_bundle(
                draft["assets"], asset_id, producer, source, dependencies,
                lambda: self._authorize(self._session(db), token, required=True),
            )
            db.execute("UPDATE live.session SET draft = ? WHERE id = 1", (_json(draft),))
            return result

    def _import_asset_bundle(self, state, asset_id, producer, source, dependencies, authorize):
        entries = state["manifest"]["assets"]
        if asset_id in entries:
            raise AssetError("duplicate_asset_id", "/assetId", "素材識別名は登録済みです。")
        bundle = discover_bundle(producer, source, dependencies)
        expected = bundle.fingerprint()
        category = "Sprites" if bundle.kind == "sprite" else "Sounds"
        base = self.assets_root / category
        if base.is_symlink() or base.is_junction() or self.assets_root.is_symlink() or self.assets_root.is_junction():
            raise AssetError("invalid_asset_path", base, "素材の保存先にリンクは使えません。")
        folder = uuid4().hex
        with TemporaryDirectory(dir=base, prefix=".import-") as directory:
            payload = Path(directory) / "bundle"
            payload.mkdir()
            for name, item in bundle.files():
                output = payload / name
                output.parent.mkdir(parents=True, exist_ok=True)
                with item.open("rb") as reader, output.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
                    writer.flush()
                    os.fsync(writer.fileno())
            copied = discover_bundle(producer, payload / bundle.source.name, dependencies)
            if copied.fingerprint() != expected:
                raise AssetError("asset_changed", source, "取り込み中に素材または依存ファイルが変化しました。")
            _move_asset_bundle(payload, base / folder, authorize)
        entry = {"kind": bundle.kind, "path": f"{category}/{folder}/{bundle.source.name}"}
        if bundle.dependencies:
            entry["dependencies"] = [f"{category}/{folder}/{name}" for name in bundle.dependencies]
        entries[asset_id] = entry
        state["records"][asset_id] = {"producer": producer, "fingerprint": expected}
        dump_document(state["manifest"], DocumentKind.ASSETS)
        return {"assetId": asset_id, **entry, **state["records"][asset_id]}

    def edit_editor_asset(self, token, expected_revision, asset_id, *, producer=None, source=None, scenes=()):
        """GUI から素材の登録を更新し、未保存のスクリプトはそのまま保持する。"""
        if not asset_id.strip():
            raise AssetError("invalid_asset_id", "/assetId", "素材識別名を空にできません。")
        with self._transaction() as db:
            self._require_editor(db, token)
            self._authorize(self._session(db), None)
            request = self._request(db)
            if request and request["state"] in {"pending", "approved"}:
                raise ProjectError("session_busy", "CLI の作業開始要求を確認中です。")
            project = self._project(db)
            if project["revision"] != expected_revision:
                raise ProjectError("revision_conflict", "保存済みの版が変更されています。")
            committed = self._committed(project)
            state = self._committed_assets(db)
            if source is not None:
                self._import_asset_bundle(state, asset_id, producer, source, (),
                                          lambda: self._authorize(self._session(db), None))
            else:
                uses = {scene["name"] for scene in (*committed, *scenes) if any(
                    ref["assetId"] == asset_id for ref in asset_references(scene["original"]))}
                if uses:
                    raise ProjectError("asset_in_use", "使用中の素材です: " + "、".join(sorted(uses)))
                entries = state["manifest"]["assets"]
                if asset_id not in entries:
                    raise ProjectError("unknown_asset", "登録済みの素材がありません。")
                del entries[asset_id]
                state["records"].pop(asset_id, None)
            result = self._commit_state(db, committed, state)
        self.status()
        return result

    def _asset_paths(self, entry: dict) -> tuple[Path, list[Path]]:
        main = local_file(self.assets_root, entry["path"])
        dependencies = [local_file(self.assets_root, name) for name in entry.get("dependencies", [])]
        return main, dependencies

    def resolve_asset(self, asset_id: str, token: str | None = None) -> dict:
        """識別名から作業プロジェクト内の主ファイルと依存ファイルを得る。"""
        snapshot = self.inspect(token)
        entry = snapshot["assets"]["assets"].get(asset_id)
        if entry is None:
            raise AssetError("unknown_asset", "/assetId", "素材識別名が登録されていません。")
        main, dependencies = self._asset_paths(entry)
        return {"assetId": asset_id, "kind": entry["kind"], "path": str(main),
                "dependencies": [str(path) for path in dependencies],
                **snapshot["assetRecords"].get(asset_id, {})}

    def compare_asset(self, asset_id: str, candidate: Path, dependencies: tuple[str, ...] = (),
                      token: str | None = None) -> dict:
        """編集用の素材と外部候補が、依存も含めて同一かを調べる。"""
        asset = self.resolve_asset(asset_id, token)
        result = {"assetId": asset_id, "candidate": str(candidate), "match": "unverified"}
        if "producer" not in asset or "fingerprint" not in asset:
            return {**result, "reason": "missing_fingerprint"}
        main = Path(asset["path"])
        local = [Path(path) for path in asset["dependencies"]]
        current = fingerprint(asset["kind"], [("", main), *(
            (path.relative_to(main.parent).as_posix(), path) for path in local
        )])
        if current != asset["fingerprint"]:
            return {**result, "reason": "working_asset_changed"}
        try:
            other = discover_bundle(asset["producer"], candidate, dependencies).fingerprint()
        except AssetError as error:
            return {**result, "reason": error.code, "path": error.path, "message": str(error)}
        except OSError as error:
            return {**result, "reason": "asset_io_error", "message": str(error)}
        return {**result, "match": "identical" if current == other else "different",
                "fingerprint": current, "candidateFingerprint": other}

    def validate(self, token: str | None = None) -> dict:
        snapshot = self.inspect(token)
        return self._validate_scenes(snapshot["scenes"], snapshot["assets"])

    def _validate_scenes(self, scenes: list[dict], assets: dict) -> dict:
        diagnostics = validate_project(scene["original"] for scene in scenes)
        for index, scene in enumerate(scenes):
            for reference in asset_references(scene["original"]):
                asset = assets["assets"].get(reference["assetId"])
                location = f"/{index}" + reference["path"]
                if asset is None:
                    diagnostics.append(Diagnostic("unknown_asset", location, "未登録の素材識別名です。"))
                elif asset["kind"] != reference["kind"]:
                    diagnostics.append(Diagnostic("asset_kind_mismatch", location, "命令と素材種別が一致しません。"))
        if diagnostics:
            raise ContractError(diagnostics)
        selected = {scene["scriptId"] for scene in scenes if scene["deploy"]}
        warnings = [
            {"code": "excluded_reference", "scriptId": scene["scriptId"], **reference,
             "message": "参照先がデプロイ対象に含まれていません。"}
            for scene in scenes if scene["deploy"]
            for reference in script_references(scene["original"])
            if reference["targetScriptId"] not in selected
        ]
        return {"warnings": warnings}

    def _write_revision(self, revision: str, scenes: list[dict]) -> list[dict]:
        directory = self.originals / revision
        directory.mkdir()
        manifest = []
        for scene in scenes:
            _write_new(directory / (scene["fileId"] + ".json"),
                       dump_document(scene["original"], DocumentKind.ORIGINAL))
            entry = {key: value for key, value in scene.items() if key != "original"}
            entry["references"] = script_references(scene["original"])
            manifest.append(entry)
        return manifest

    def _publish(self, db: sqlite3.Connection, revision: str, manifest: list[dict]) -> None:
        db.execute("UPDATE project SET revision = ?, manifest = ? WHERE id = 1",
                   (revision, _json(manifest)))

    def commit(self, token: str) -> dict:
        """原本と管理情報をまとめて公開する。セッションは維持する。"""
        with self._transaction() as db:
            self._project(db)
            session = self._session(db)
            self._authorize(session, token, required=True)
            draft = self._draft(db, session)
            result = self._commit_state(db, draft["scenes"], draft["assets"], token=token)
        # 公開後に投影を更新する。中断した場合は次の status/inspect/start で復旧する。
        self.status()
        return result

    def _commit_state(self, db, scenes, assets, token=None):
        result = self._validate_scenes(scenes, assets["manifest"])
        dump_document(assets["manifest"], DocumentKind.ASSETS)
        for entry in assets["manifest"]["assets"].values():
            self._asset_paths(entry)
        revision = uuid4().hex
        manifest = self._write_revision(revision, scenes)
        self._authorize(self._session(db), token, required=token is not None)
        self._publish(db, revision, manifest)
        db.execute("UPDATE asset_state SET payload = ? WHERE id = 1", (_json(assets),))
        # 書けなければ、保存全体を取り消す。
        self._adopt_text_conversion(db)
        self._write_project()
        return {"revision": revision, **result}

    def end(self, token: str) -> dict:
        """作業を終了し、未公開の下書きだけを破棄する。"""
        with self._transaction() as db:
            project = self._project(db)
            self._authorize(self._session(db), token, required=True)
            db.execute("DELETE FROM live.session WHERE id = 1")
            working.unmark(self.root)
            return {"revision": project["revision"]}

    def end_saved(self) -> bool:
        """トークンなしで作業を終了する。未公開の下書きがあれば、残したまま False を返す。

        AI の応答が終わったときに、終了を忘れたセッションを片付けるために使う。
        """
        with self._transaction() as db:
            project = self._project(db)
            session = self._session(db)
            if session is not None:
                saved = {"scenes": self._committed(project), "assets": self._committed_assets(db)}
                if self._draft(db, session) != saved:
                    return False
                db.execute("DELETE FROM live.session WHERE id = 1")
            return True
