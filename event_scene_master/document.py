"""編集中の内容と、元に戻す・やり直し。画面を使わない。

状態の中身は書き換えず、変えた部分だけを作り直す。そのため、履歴は前の状態への参照だけで済む。
"""

from copy import deepcopy
from typing import NamedTuple

from .hud import replaced
from .script import BREAKS, check_asset, check_effect, check_shared, check_variable, fail, new_script, new_shared, references, rename
from .storage import new_entry, users

HISTORY = 200


class State(NamedTuple):
    scripts: tuple
    shared: dict


class Document:
    def __init__(self, scripts=(), shared=None):
        self.state = self.saved = State(tuple(scripts), shared or new_shared())
        self._undo, self._redo = [], []
        self._key = None

    # --- 状態 ---

    @property
    def scripts(self):
        return self.state.scripts

    @property
    def shared(self):
        return self.state.shared

    @property
    def dirty(self):
        return self.state is not self.saved

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def mark_saved(self):
        self.saved, self._key = self.state, None

    def undo(self):
        return self._travel(self._undo, self._redo)

    def redo(self):
        return self._travel(self._redo, self._undo)

    def _travel(self, source, target):
        if not source:
            return False
        target.append(self.state)
        self.state, self._key = source.pop(), None
        return True

    def _set(self, scripts=None, shared=None, key=None):
        """新しい状態にする。key が直前と同じなら、続けて入力した変更として 1 回で戻せるようにする。"""
        if key is None or key != self._key:
            self._undo = [*self._undo[-HISTORY + 1:], self.state]
        self._redo, self._key = [], key
        self.state = State(self.scripts if scripts is None else tuple(scripts), self.shared if shared is None else shared)

    # --- スクリプト ---

    def entry(self, script_id):
        return next((item for item in self.scripts if item["scriptId"] == script_id), None)

    def rows(self, script_id):
        entry = self.entry(script_id)
        return entry["script"]["rows"] if entry else []

    def _replaced(self, script_id, **changes):
        return [{**item, **changes} if item["scriptId"] == script_id else item for item in self.scripts]

    def add_script(self, script_id):
        self._new_id(script_id, [item["scriptId"] for item in self.scripts], "スクリプト")
        self._set([*self.scripts, new_entry(new_script(script_id))])

    def remove_script(self, script_id):
        self._set([item for item in self.scripts if item["scriptId"] != script_id],
                  {**self.shared, "events": [item for item in self.shared["events"] if item != script_id]})

    def configure_script(self, script_id, new_id, event):
        """ID と、イベントの起点にするかを変える。参照元も変える。"""
        events = [item for item in self.shared["events"] if item not in (script_id, new_id)]
        if event:
            position = self.shared["events"].index(script_id) if script_id in self.shared["events"] else len(events)
            events.insert(position, new_id)
        scripts = self.scripts
        if new_id != script_id:
            self._new_id(new_id, [item["scriptId"] for item in self.scripts], "スクリプト")
            scripts = self._renamed("script", script_id, new_id)
            scripts = [{**item, "scriptId": new_id, "script": {**item["script"], "scriptId": new_id}}
                       if item["scriptId"] == script_id else item for item in scripts]
        self._set(scripts, {**self.shared, "events": events})

    def set_deploy(self, script_id, selected):
        self._set(self._replaced(script_id, deploy=selected))

    @staticmethod
    def _new_id(name, names, kind):
        if not name.strip() or name != name.strip():
            fail("invalid_id", "", f"{kind}の{'名前' if kind == '変数' else ' ID '}を、前後に空白を付けずに入力してください。")
        if name in names:
            fail("duplicate_id", "", f"同じ{'名前' if kind == '変数' else ' ID '}の{kind}があります: {name}")

    def _renamed(self, kind, old, new):
        scripts = []
        for item in self.scripts:
            if old in {value for _, value in references(item["script"], kind)}:
                item = {**item, "script": deepcopy(item["script"])}
                rename(item["script"], kind, old, new)
            scripts.append(item)
        return scripts

    # --- 行 ---

    def set_rows(self, script_id, rows, key=None):
        entry = self.entry(script_id)
        self._set(self._replaced(script_id, script={**entry["script"], "rows": list(rows)}), key=key)

    def set_row(self, script_id, index, row, key=None):
        rows = list(self.rows(script_id))
        rows[index] = row
        self.set_rows(script_id, rows, key)

    def set_parameters(self, script_id, index, changes, key=None):
        """入力値を変える。None は、省略した状態に戻す。"""
        row = self.rows(script_id)[index]
        values = {**row["parameters"], **changes}
        self.set_row(script_id, index, {**row, "parameters": {name: item for name, item in values.items() if item is not None}}, key)

    def count_breaks(self):
        """プロジェクト全体の、ブレークポイントの数。"""
        return sum(len(row.get("breaks", ())) for entry in self.scripts for row in entry["script"]["rows"])

    def set_break(self, script_id, index, side, on):
        """行の直前（before）か直後（after）に、ブレークポイントを付けるか、外す。"""
        row = self.rows(script_id)[index]
        marks = [item for item in BREAKS if (on if item == side else item in row.get("breaks", ()))]
        rest = {key: item for key, item in row.items() if key != "breaks"}
        self.set_row(script_id, index, {**rest, "breaks": marks} if marks else rest)

    def clear_breaks(self):
        """すべてのスクリプトのブレークポイントを、まとめて外す。"""
        self._set([{**entry, "script": {**entry["script"], "rows": [{key: item for key, item in row.items() if key != "breaks"}
                                                                    for row in entry["script"]["rows"]]}}
                   if any("breaks" in row for row in entry["script"]["rows"]) else entry for entry in self.scripts])

    def insert_rows(self, script_id, index, rows):
        current = list(self.rows(script_id))
        self.set_rows(script_id, [*current[:index], *deepcopy(list(rows)), *current[index:]])

    def remove_rows(self, script_id, indexes):
        self.set_rows(script_id, [row for index, row in enumerate(self.rows(script_id)) if index not in set(indexes)])

    def move_rows(self, script_id, indexes, offset):
        """選んだ行を 1 つずつ動かす。動かした後の番号を返す。"""
        rows, chosen = list(self.rows(script_id)), sorted(indexes)
        if not chosen or not 0 <= chosen[0] + offset or chosen[-1] + offset >= len(rows):
            return chosen
        for index in chosen if offset < 0 else reversed(chosen):
            rows[index], rows[index + offset] = rows[index + offset], rows[index]
        self.set_rows(script_id, rows)
        return [index + offset for index in chosen]

    def drop_rows(self, script_id, indexes, target):
        """選んだ行をまとめて、target の行の前へ移す。移した後の番号を返す。"""
        rows, chosen = self.rows(script_id), sorted(set(indexes))
        rest = [index for index in range(len(rows)) if index not in chosen]
        place = sum(index < target for index in rest)
        order = [*rest[:place], *chosen, *rest[place:]]
        if order == list(range(len(rows))):
            return chosen
        self.set_rows(script_id, [rows[index] for index in order])
        return list(range(place, place + len(chosen)))

    # --- 共有データ ---

    def set_shared(self, name, value, key=None):
        shared = {**self.shared, name: value}
        check_shared(shared)
        if value != self.shared[name]:
            self._set(shared=shared, key=key)

    def set_asset(self, asset_id, entry, old=None):
        """素材を登録する。old を渡すと、その素材を変え、ID の参照も変える。"""
        check_asset(asset_id, entry)
        self._set_item("assets", "asset", "素材", asset_id, entry, old)

    def set_effect(self, effect_id, entry, old=None, key=None):
        check_effect(effect_id, entry)
        self._set_item("effects", "effect", "演出", effect_id, entry, old, key)

    def set_hud_style(self, kind, index, style, key=None):
        """HUD のスタイルを変える。None なら、解像度から決まる既定の形に戻す。"""
        self.set_shared("hud", replaced(self.shared["hud"], kind, index, style), key)

    def _set_item(self, section, kind, label, name, entry, old, key=None):
        if name != old:
            self._new_id(name, self.shared[section], label)
        items = dict(self.shared[section])
        if old is None:
            items[name] = entry
        else:
            items = {name if item == old else item: entry if item == old else value for item, value in items.items()}
        scripts = self._renamed(kind, old, name) if old not in (None, name) else None
        self._set(scripts, {**self.shared, section: items}, key)

    def set_variable(self, name, entry, old=None, key=None):
        """外部変数を定義する。old を渡すと、その変数を変え、使っている行と文の中の名前も変える。"""
        check_variable(name, entry)
        self._set_item("variables", "variable", "変数", name, entry, old, key)

    def remove_variable(self, name):
        self._remove_item("variables", "variable", name)

    def remove_label(self, script_id, index):
        """以前の形式のラベルを消す。"""
        self.set_row(script_id, index, {key: item for key, item in self.rows(script_id)[index].items() if key != "label"})

    def remove_asset(self, asset_id):
        self._remove_item("assets", "asset", asset_id)

    def remove_effect(self, effect_id):
        self._remove_item("effects", "effect", effect_id)

    def _remove_item(self, section, kind, name):
        if used := users(self.scripts, kind, name):
            fail(f"{kind}_in_use", "", f"「{name}」は使用中です: " + "、".join(used))
        self._set(shared={**self.shared, section: {key: item for key, item in self.shared[section].items() if key != name}})
