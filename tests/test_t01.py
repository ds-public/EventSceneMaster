"""T01 データ契約と編集用原本の受け入れテスト。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from event_scene_master.commands import COMMANDS
from event_scene_master.original import SceneOriginal
from event_scene_master.project import validate_project
from event_scene_master.validation import ContractError, DocumentKind, dump_document, load_document, validate_document


def literal(value):
    return {"kind": "literal", "value": value}


def reference(scope, name):
    return {"kind": "variable", "scope": scope, "name": name}


def target(scope, name):
    return {"scope": scope, "name": name}


def declaration(type_name, value):
    return {"type": type_name, "initialValue": value}


def originals():
    caller = {
        "formatVersion": 1, "scriptId": "開始",
        "localVariables": {"回数": declaration("int", 2), "完了": declaration("bool", False)},
        "sceneVariables": {"表示数": declaration("int", 0)},
        "commands": [
            {"command": "ShowSprite", "label": "開始行", "instanceName": "人物",
             "assetId": "立ち絵", "position_x": "+120px", "alpha": 0},
            {"command": "If", "condition": {"left": reference("local", "回数"),
              "operator": ">=", "right": literal(1)}, "then": [
                {"command": "For", "counter": target("local", "回数"),
                 "start": literal(0), "endExclusive": literal(2), "commands": [
                   {"command": "Call", "label": "入れ子の呼び出し", "targetScriptId": "会話初期化",
                    "arguments": {"人数": reference("local", "回数"), "場面名": literal("広場")},
                    "results": {"準備完了": target("local", "完了"),
                                "表示人数": target("scene", "表示数")}},
                 ]},
            ]},
        ],
    }
    callee = {
        "formatVersion": 1, "scriptId": "会話初期化",
        "parameters": {"人数": {"type": "int"}, "場面名": {"type": "string"}},
        "returns": {"準備完了": {"type": "bool"}, "表示人数": {"type": "int"}},
        "commands": [{"command": "Return", "outputs": {
            "準備完了": literal(True), "表示人数": reference("local", "人数"),
        }}],
    }
    return caller, callee


class T01(unittest.TestCase):
    def assert_diagnostic(self, data, kind, code, path):
        source = data if isinstance(data, (str, bytes)) else json.dumps(data)
        with self.assertRaises(ContractError) as caught:
            load_document(source, kind)
        self.assertIn((code, path), [(item.code, item.path) for item in caught.exception.diagnostics])

    def test_distribution_documents_round_trip(self):
        samples = {
            DocumentKind.SETTINGS: {
                "formatVersion": 1, "viewportPivot": {"x": 0.5, "y": 0},
                "executionLimits": {"maxCallDepth": 64},
            },
            DocumentKind.ASSETS: {
                "formatVersion": 1,
                "assets": {"立ち絵": {"kind": "sprite", "path": "Sprites/立ち絵.json",
                                   "dependencies": ["Sprites/立ち絵.png"]},
                           "主題曲": {"kind": "audio", "path": "../Sounds/主題曲.wav"}},
            },
            DocumentKind.TRANSLATOR: {
                "formatVersion": 1, "commands": {key: key for key in COMMANDS},
            },
            DocumentKind.SCENE: originals()[1],
        }
        for kind, data in samples.items():
            with self.subTest(kind=kind):
                saved = dump_document(data, kind).encode("utf-8")
                self.assertEqual(load_document(saved, kind), data)

    def test_original_round_trip_keeps_order_labels_structure_and_typed_values(self):
        data, _ = originals()
        loaded = SceneOriginal.from_json(json.dumps(data))
        self.assertEqual(loaded.commands[0].label, "開始行")
        self.assertEqual(loaded.commands[0].fields["position_x"], "+120px")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "030_原本.json"
            loaded.write(path)
            reloaded = SceneOriginal.read(path)
            self.assertEqual(reloaded, loaded)
            self.assertEqual(json.loads(reloaded.to_json()), data)

    def test_reference_survives_renaming_and_reordering(self):
        caller, callee = (SceneOriginal.from_json(json.dumps(data)) for data in originals())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            before = root / "001_会話.json"
            after = root / "015_名称変更済み.json"
            callee.write(before)
            before.rename(after)
            reread = SceneOriginal.read(after)
            self.assertEqual(reread.script_id, "会話初期化")
            self.assertEqual(validate_project(json.loads(item.to_json()) for item in (reread, caller)), [])

    def test_sprite_priority_contract(self):
        row = {"command": "AddSprite", "assetId": "sprite", "instanceName": "layer"}
        document = {"formatVersion": 2, "scriptId": "A", "commands": [row]}
        self.assertEqual(validate_document(document, DocumentKind.SCENE), [])
        for value in (-10000.0, 10000.0, -0.1, 0, 3.1):
            with self.subTest(value=value):
                row["priority"] = value
                self.assertEqual(validate_document(document, DocumentKind.SCENE), [])
        for value in (-10000.1, 10000.1, 0.15, "5.0", True):
            with self.subTest(value=value):
                row["priority"] = value
                self.assert_diagnostic(document, DocumentKind.SCENE, "invalid_type", "/commands/0/priority")
        for number in ("0.10000000000000001", "1e-999"):
            source = ('{"formatVersion":2,"scriptId":"A","commands":['
                      '{"command":"AddSprite","assetId":"sprite","instanceName":"layer","priority":' + number + '}]}')
            with self.assertRaises(ContractError) as error:
                load_document(source, DocumentKind.SCENE)
            self.assertEqual(error.exception.diagnostics[0].path, "/commands/0/priority")
        row.clear()
        row.update(command="ShowBackground", assetId="sprite")
        self.assert_diagnostic(document, DocumentKind.SCENE, "unknown_command", "/commands/0/command")

    def test_invalid_version_unknown_command_and_required_field(self):
        for version in (3, True, 1.0, "1"):
            with self.subTest(version=version):
                self.assert_diagnostic({"formatVersion": version}, DocumentKind.SCENE,
                                       "unsupported_version", "/formatVersion")
        self.assert_diagnostic(
            {"formatVersion": 1, "scriptId": "A", "commands": [{"command": "Unknown"}]},
            DocumentKind.SCENE, "unknown_command", "/commands/0/command",
        )
        self.assert_diagnostic(
            {"formatVersion": 1, "scriptId": "A", "commands": [
                {"command": "If", "condition": {"left": literal(1), "operator": "==", "right": literal(1)},
                 "then": [{"command": "Wait"}]},
            ]},
            DocumentKind.SCENE, "required", "/commands/0/then/0/duration",
        )

    def test_duplicate_keys_at_root_and_nested_paths(self):
        self.assert_diagnostic(
            '{"formatVersion":1,"formatVersion":1}', DocumentKind.SETTINGS,
            "duplicate_key", "/formatVersion",
        )
        self.assert_diagnostic(
            '{"formatVersion":1,"assets":{"a/b~c":{"path":"one","path":"two"}}}',
            DocumentKind.ASSETS, "duplicate_key", "/assets/a~1b~0c/path",
        )

    def test_declared_type_and_assignment_mismatches(self):
        data, _ = originals()
        data["localVariables"]["回数"]["initialValue"] = True
        self.assert_diagnostic(data, DocumentKind.ORIGINAL, "type_mismatch",
                               "/localVariables/回数/initialValue")
        data, _ = originals()
        data["commands"].append({"command": "SetVariable", "target": target("local", "回数"),
                                 "value": literal(1.25)})
        self.assert_diagnostic(data, DocumentKind.ORIGINAL, "type_mismatch", "/commands/2/value/value")

    def test_call_signature_mismatch_and_missing_target(self):
        caller, callee = originals()
        command = caller["commands"][1]["then"][0]["commands"][0]
        command["arguments"]["人数"] = literal("二")
        del command["arguments"]["場面名"]
        command["results"]["準備完了"] = target("local", "回数")
        diagnostics = validate_project([caller, callee])
        base = "/0/commands/1/then/0/commands/0"
        codes = {(item.code, item.path) for item in diagnostics}
        self.assertIn(("type_mismatch", base + "/arguments/人数/value"), codes)
        self.assertIn(("required", base + "/arguments/場面名"), codes)
        self.assertIn(("type_mismatch", base + "/results/準備完了"), codes)
        self.assertIn("unknown_script", [item.code for item in validate_project([caller])])

    def test_invalid_coordinates_limits_and_non_finite_numbers(self):
        caller, _ = originals()
        caller["commands"][0]["position_x"] = "0.5px"
        self.assert_diagnostic(caller, DocumentKind.ORIGINAL, "invalid_type", "/commands/0/position_x")
        self.assert_diagnostic(
            '{"formatVersion":1,"viewportPivot":{"x":1e999,"y":0}}',
            DocumentKind.SETTINGS, "invalid_value", "/viewportPivot/x",
        )
        self.assert_diagnostic(
            {"formatVersion": 1, "viewportPivot": {"x": 0.5, "y": 0},
             "executionLimits": {"maxCallDepth": 0}},
            DocumentKind.SETTINGS, "invalid_type", "/executionLimits/maxCallDepth",
        )

    def test_invalid_json_and_absolute_asset_path(self):
        self.assert_diagnostic(b"\xff", DocumentKind.SCENE, "invalid_json", "")
        self.assert_diagnostic("{", DocumentKind.SCENE, "invalid_json", "")
        data = {"formatVersion": 1, "assets": {"A": {"kind": "audio", "path": "C:/A.wav"}}}
        self.assert_diagnostic(data, DocumentKind.ASSETS, "invalid_type", "/assets/A/path")

    def test_duplicate_scene_id_and_results_destination(self):
        caller, callee = originals()
        duplicate = deepcopy(callee)
        self.assertIn("duplicate_script", [item.code for item in validate_project([callee, duplicate])])
        call = caller["commands"][1]["then"][0]["commands"][0]
        call["results"]["表示人数"] = call["results"]["準備完了"]
        self.assert_diagnostic(caller, DocumentKind.ORIGINAL, "conflict",
                               "/commands/1/then/0/commands/0/results/表示人数")


if __name__ == "__main__":
    unittest.main()
