"""作業セッションと、確定済みのスクリプトと共有データの保存。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from time import monotonic, sleep, time
from uuid import uuid4

from .assets import ROOTS, AssetLibrary
from . import hud, project_file, working
from .process_owner import process_identity
from .script import (
    Checker, ContractError, check_asset, check_effect, check_hud_style, check_resolution, check_script, check_shared, check_variable, fail, new_shared, read_json,
    references, write_json,
)
from .text_conversion import TEXT_CONVERSIONS, create_text_conversion

SHARED = "Shared.json"
# 管理ファイルに置く共有データ
_IN_PROJECT_FILE = "events", "roots"
# 版ごとの Shared.json に入れない共有データ。解像度は Project.sqlite3 に置く
_ELSEWHERE = (*_IN_PROJECT_FILE, "resolution")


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


def new_entry(script: dict) -> dict:
    """スクリプトの一覧に加える項目。"""
    return {"scriptId": script["scriptId"], "fileId": uuid4().hex, "deploy": True, "script": script}


def users(scripts: list[dict], kind: str, name: str) -> list[str]:
    """素材、画面演出、変数を使っているスクリプト。"""
    return [entry["scriptId"] for entry in scripts if any(item == name for _, item in references(entry["script"], kind))]


class ProjectStore:
    """SQLite の公開ポインターと変更しない原本版を管理する。"""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.editor = self.root / ".EventSceneMaster"
        self.database = self.editor / "Project.sqlite3"
        # 使用中の画面と作業セッション。開くだけで作品のデータが書き換わらないように分ける。
        self.live = self.editor / "Session.sqlite3"
        self.originals = self.editor / "Originals"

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
        # 始めた時刻。以前の版が作った session の表を変えずに済むよう、分けて持つ
        db.execute("CREATE TABLE IF NOT EXISTS live.session_start (token TEXT NOT NULL, started REAL NOT NULL)")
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
            return self._write_project(**changes)

    def initialize(self, width: int, height: int, text_conversion: str = "none",
                   name: str = "", memo: str = "") -> dict:
        """空のプロジェクトと初期設定を作成する。"""
        check_resolution({"width": width, "height": height})
        if text_conversion not in TEXT_CONVERSIONS:
            raise ProjectError("invalid_text_conversion", "名称変換を指定してください。")
        with self._transaction(create=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS project (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                width INTEGER NOT NULL, height INTEGER NOT NULL,
                revision TEXT, manifest TEXT NOT NULL)""")
            if db.execute("SELECT 1 FROM project").fetchone():
                raise ProjectError("project_exists", "プロジェクトは既に存在します。")
            self.originals.mkdir(parents=True, exist_ok=True)
            db.execute("INSERT INTO project (id, width, height, revision, manifest) "
                       "VALUES (1, ?, ?, NULL, '[]')", (width, height))
            self._write_project(name=name, memo=memo,
                                textConversion=create_text_conversion(self.root, text_conversion))
            return {"resolution": {"width": width, "height": height}, "revision": None}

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
                raise ProjectError("session_expired", "セッションが無効か、終わっています。人間が画面で強制解除した場合もあるため、"
                                   "続けてよいかを利用者に確かめてから、session-start をやり直してください。")
        elif session is not None:
            raise ProjectError("session_busy", "別の作業セッションが使用中です。")
        elif required:
            raise ProjectError("session_required", "作業セッションを開始してください。")

    def _project_values(self) -> dict:
        try:
            return project_file.read_project(self.root)
        except ValueError as error:
            raise ProjectError("project_file_invalid", str(error)) from error

    def _committed(self, db: sqlite3.Connection) -> dict:
        """確定済みの内容。{"scripts": [...], "shared": {...}}"""
        project = self._project(db)
        entries, revision = json.loads(project["manifest"]), project["revision"]
        folder = self.originals / (revision or "-")
        if not (folder / SHARED).is_file():
            # 以前の形式には共有データがない。場面も素材もなければ、空のプロジェクトとして使える。
            if entries or self._old_assets(db):
                raise ProjectError("legacy_project", "以前の形式のプロジェクトは開けません。新しいプロジェクトを作ってください。")
            shared = new_shared()
        else:
            shared = {**read_json((folder / SHARED).read_bytes()), **{key: new_shared()[key] for key in _IN_PROJECT_FILE}}
        shared["resolution"] = {"width": project["width"], "height": project["height"]}
        values = self._project_values()
        shared["events"] = values.get("events", [])
        shared["roots"] = {**shared["roots"], **values.get("roots", {})}
        for entry in entries:
            entry["script"] = check_script(read_json((folder / (entry["fileId"] + ".json")).read_bytes()))
        return {"scripts": entries, "shared": check_shared(shared)}

    @staticmethod
    def _old_assets(db: sqlite3.Connection) -> bool:
        if db.execute("SELECT 1 FROM main.sqlite_master WHERE type = 'table' AND name = 'asset_state'").fetchone() is None:
            return False
        row = db.execute("SELECT payload FROM asset_state").fetchone()
        return bool(row and json.loads(row["payload"])["manifest"]["assets"])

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
        draft = self._committed(db)
        db.execute("INSERT INTO live.session VALUES (1, ?, ?, ?, ?)",
                   (token, owner_pid, identity, _json(draft)))
        db.execute("DELETE FROM live.session_start")
        db.execute("INSERT INTO live.session_start VALUES (?, ?)", (token, time()))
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
            session = self._session(db)
            found = session and db.execute("SELECT started FROM live.session_start WHERE token = ?",
                                           (session["token"],)).fetchone()
            request = self._request(db)
            if request and request["editor"] != token:
                request = None
            return {"revision": revision, "active": session is not None,
                    "session": session["token"] if session else None,
                    "elapsed": max(0, time() - found["started"]) if found else 0,
                    "pending": request["token"] if request and request["state"] == "pending" else None,
                    "approved": bool(request and request["state"] == "approved")}

    def release_editor(self, token, session_token):
        """人間が、AI の作業を強制解除する。確定していない編集は捨てる。

        確認している間に終わっていたか、別の作業に変わっていたら、何もせずに False を返す。
        """
        with self._transaction() as db:
            self._require_editor(db, token)
            session = self._session(db)
            if session is None or session["token"] != session_token:
                return False
            db.execute("DELETE FROM live.session WHERE id = 1")
            working.unmark(self.root)
            return True

    def close_editor(self, token):
        with self._transaction() as db:
            self._require_editor(db, token)
            db.execute("DELETE FROM live.editor WHERE token = ?", (token,))

    def save_editor(self, token, expected_revision, scripts, shared):
        """GUI の編集を、手元が基準とした版に対して確定する。"""
        with self._transaction() as db:
            self._require_editor(db, token)
            self._authorize(self._session(db), None)
            request = self._request(db)
            if request and request["state"] in {"pending", "approved"}:
                raise ProjectError("session_busy", "CLI の作業開始要求を確認中です。")
            return self._save_editor(db, expected_revision, scripts, shared)

    def _save_editor(self, db, expected_revision, scripts, shared):
        if self._project(db)["revision"] != expected_revision:
            raise ProjectError("revision_conflict", "保存済みの版が変更されています。")
        return self._commit_state(db, scripts, shared)

    def answer_editor(self, token, request_id, decision, expected_revision=None, scripts=None, shared=None):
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
            result = self._save_editor(db, expected_revision, scripts, shared) if decision == "save" else None
            state = {"save": "approved", "discard": "approved", "cancel": "cancelled",
                     "save_failed": "save_failed"}[decision]
            db.execute("UPDATE live.editor_request SET state = ? WHERE token = ?", (state, request_id))
            return result

    def status(self) -> dict:
        """GUI が排他状態と公開版の変更を監視するための情報を返す。"""
        with self._transaction() as db:
            project = self._project(db)
            session = self._session(db)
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
            draft = json.loads(session["draft"]) if session else self._committed(db)
            return {
                "resolution": draft["shared"]["resolution"],
                "textConversion": self._project_values().get("textConversion", ""),
                "revision": project["revision"], "draft": session is not None, **draft,
            }

    # --- AI の編集 ---

    def _edit(self, token: str, action):
        """下書きを action(scripts, shared) で変える。"""
        with self._transaction() as db:
            self._project(db)
            session = self._session(db)
            self._authorize(session, token, required=True)
            draft = json.loads(session["draft"])
            check_shared(draft["shared"])
            result = action(draft["scripts"], draft["shared"])
            check_shared(draft["shared"])
            self._authorize(self._session(db), token, required=True)
            db.execute("UPDATE live.session SET draft = ? WHERE id = 1", (_json(draft),))
            return result

    @staticmethod
    def _find(scripts: list[dict], script_id: str) -> dict:
        for entry in scripts:
            if entry["scriptId"] == script_id:
                return entry
        raise ProjectError("unknown_script", f"スクリプト「{script_id}」がありません。", "/scriptId")

    def put_script(self, token: str, script: dict) -> dict:
        """スクリプトを ID で追加または更新する。デプロイの対象と順序は変えない。"""
        check_script(script)

        def update(scripts, shared):
            name = script["scriptId"]
            entry = next((item for item in scripts if item["scriptId"] == name), None)
            if entry is None:
                scripts.append(new_entry(script))
            else:
                entry["script"] = script
            problems = Checker((item["script"] for item in scripts), shared,
                               (library := AssetLibrary(self.root, shared)).animations, library.states,
                               library.behaviors).script(script)
            return {"scriptId": name, "problems": [vars(item) for item in problems]}
        return self._edit(token, update)

    def remove_script(self, token: str, script_id: str) -> dict:
        def remove(scripts, shared):
            scripts.remove(self._find(scripts, script_id))
            shared["events"] = [item for item in shared["events"] if item != script_id]
            return {"scriptId": script_id}
        return self._edit(token, remove)

    def set_deploy(self, token: str, script_id: str, selected: bool) -> dict:
        def select(scripts, shared):
            self._find(scripts, script_id)["deploy"] = selected
            return {"scriptId": script_id, "deploy": selected}
        return self._edit(token, select)

    def move_script(self, token: str, script_id: str, index: int) -> dict:
        def move(scripts, shared):
            if not 0 <= index < len(scripts):
                raise ProjectError("invalid_index", "移動先の一覧位置を指定してください。", "/index")
            entry = self._find(scripts, script_id)
            scripts.remove(entry)
            scripts.insert(index, entry)
            return {"scriptId": script_id, "index": index}
        return self._edit(token, move)

    def set_event(self, token: str, script_id: str, selected: bool) -> dict:
        def select(scripts, shared):
            self._find(scripts, script_id)
            events = [item for item in shared["events"] if item != script_id]
            shared["events"] = [*events, script_id] if selected else events
            return {"events": shared["events"]}
        return self._edit(token, select)

    def set_roots(self, token: str, **roots: str) -> dict:
        def update(scripts, shared):
            shared["roots"].update(roots)
            return {"roots": shared["roots"]}
        return self._edit(token, update)

    def set_resolution(self, token: str, width: int, height: int) -> dict:
        def update(scripts, shared):
            shared["resolution"] = check_resolution({"width": width, "height": height})
            return {"resolution": shared["resolution"]}
        return self._edit(token, update)

    def set_asset(self, token: str, asset_id: str, kind: str, path: str) -> dict:
        def update(scripts, shared):
            entry = check_asset(asset_id, {"kind": kind, "path": path.replace("\\", "/")})
            shared["assets"][asset_id] = entry
            AssetLibrary(self.root, shared).file(asset_id)
            return {"assetId": asset_id, **entry}
        return self._edit(token, update)

    def remove_asset(self, token: str, asset_id: str) -> dict:
        return self._remove_shared(token, "assets", "asset", asset_id)

    def set_effect(self, token: str, effect_id: str, effect: dict) -> dict:
        def update(scripts, shared):
            shared["effects"][effect_id] = check_effect(effect_id, effect)
            return {"effectId": effect_id, **effect}
        return self._edit(token, update)

    def set_hud_style(self, token: str, kind: str, index: int, changes: dict | None) -> dict:
        """HUD のスタイルの、渡した項目だけを変える。None なら既定に戻す。"""
        def update(scripts, shared):
            style = None if changes is None else check_hud_style(kind, index, {**hud.styles(shared)[kind][index], **changes})
            shared["hud"] = hud.replaced(shared["hud"], kind, index, style)
            return {"kind": kind, "style": index, "edited": style is not None, **hud.styles(shared)[kind][index]}
        return self._edit(token, update)

    def remove_effect(self, token: str, effect_id: str) -> dict:
        return self._remove_shared(token, "effects", "effect", effect_id)

    def _remove_shared(self, token, section, kind, name):
        def remove(scripts, shared):
            if name not in shared[section]:
                raise ProjectError(f"unknown_{kind}", f"「{name}」は登録されていません。")
            if used := users(scripts, kind, name):
                raise ProjectError(f"{kind}_in_use", "使用中です: " + "、".join(used))
            del shared[section][name]
            return {f"{kind}Id": name}
        return self._edit(token, remove)

    def set_variable(self, token: str, name: str, value: str, **changes) -> dict:
        """外部変数の定義の追加と更新。changes は readOnly と memo で、省いたものは変えない。"""
        def update(scripts, shared):
            entry = {"readOnly": False, "memo": "", **shared["variables"].get(name, {}), "value": value, **changes}
            shared["variables"][name] = check_variable(name, entry)
            return {"name": name, **entry}
        return self._edit(token, update)

    def remove_variable(self, token: str, name: str) -> dict:
        return self._remove_shared(token, "variables", "variable", name)

    def find_assets(self, token: str | None = None) -> dict:
        """素材のルートフォルダにある候補。"""
        library = AssetLibrary(self.root, self.inspect(token)["shared"])
        return {name: library.find(name) for name in dict.fromkeys(ROOTS.values()) if library.shared["roots"][name]}

    # --- 検証と確定 ---

    def validate(self, token: str | None = None) -> dict:
        """問題があれば ContractError とし、なければ警告を返す。"""
        snapshot = self.inspect(token)
        result = self.review(snapshot["scripts"], snapshot["shared"])
        if result["problems"]:
            raise ContractError(result["problems"])
        return {"warnings": result["warnings"]}

    def review(self, scripts: list[dict], shared: dict) -> dict:
        """デプロイを妨げる問題と、妨げない警告。"""
        library = AssetLibrary(self.root, shared)
        checker = Checker((entry["script"] for entry in scripts), shared, library.animations, library.states,
                          library.behaviors)
        selected = {entry["scriptId"] for entry in scripts if entry["deploy"]}
        warnings = [{"code": "unknown_event", "scriptId": name, "message": f"イベントの起点「{name}」がありません。"}
                    for name in shared["events"] if name not in checker.ids]
        warnings += [{"code": "excluded_event", "scriptId": name, "message": f"イベントの起点「{name}」は、デプロイの対象外です。"}
                     for name in shared["events"] if name in checker.ids - selected]
        warnings += [{"code": "excluded_reference", "scriptId": entry["scriptId"], "row": row, "targetScriptId": target,
                      "message": f"参照先「{target}」は、デプロイの対象外です。"}
                     for entry in scripts if entry["deploy"]
                     for row, target in references(entry["script"], "script") if target in checker.ids - selected]
        warnings += [{"code": "missing_asset_file", "assetId": name, "message": problem}
                     for name in shared["assets"] if (problem := library.problem(name))]
        return {"problems": checker.problems(), "warnings": warnings}

    def _write_revision(self, revision: str, scripts: list[dict], shared: dict) -> list[dict]:
        directory = self.originals / revision
        directory.mkdir(parents=True)
        for entry in scripts:
            _write_new(directory / (entry["fileId"] + ".json"), write_json(entry["script"]))
        _write_new(directory / SHARED, write_json({key: item for key, item in shared.items() if key not in _ELSEWHERE}))
        return [{key: entry[key] for key in ("scriptId", "fileId", "deploy")} for entry in scripts]

    def _publish(self, db: sqlite3.Connection, revision: str, manifest: list[dict]) -> None:
        db.execute("UPDATE project SET revision = ?, manifest = ? WHERE id = 1",
                   (revision, _json(manifest)))

    def commit(self, token: str) -> dict:
        """スクリプトと共有データをまとめて公開する。セッションは維持する。"""
        with self._transaction() as db:
            session = self._session(db)
            self._authorize(session, token, required=True)
            draft = json.loads(session["draft"])
            return self._commit_state(db, draft["scripts"], draft["shared"], token=token)

    def _commit_state(self, db, scripts, shared, token=None):
        check_shared(shared)
        names = set()
        for entry in scripts:
            name = check_script(entry["script"])["scriptId"]
            if name != entry["scriptId"] or name in names:
                fail("duplicate_script", "/scriptId", f"スクリプトの ID「{name}」が重複しているか、一覧と一致しません。")
            names.add(name)
        self._project_values()  # 壊れた管理ファイルは上書きしない
        result = self.review(scripts, shared)
        revision = uuid4().hex
        manifest = self._write_revision(revision, scripts, shared)
        self._authorize(self._session(db), token, required=token is not None)
        db.execute("UPDATE project SET width = :width, height = :height WHERE id = 1", shared["resolution"])
        self._publish(db, revision, manifest)
        # 書けなければ、保存全体を取り消す。
        self._write_project(**{key: shared[key] for key in _IN_PROJECT_FILE})
        return {"revision": revision, "problems": [vars(item) for item in result["problems"]],
                "warnings": result["warnings"]}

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
            session = self._session(db)
            if session is not None:
                if json.loads(session["draft"]) != self._committed(db):
                    return False
                db.execute("DELETE FROM live.session WHERE id = 1")
            return True
