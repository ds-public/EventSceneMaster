"""スクリプトの形式、内容の検証、参照の操作、名称変換。"""

import json
import unittest

from event_scene_master.commands import COMMANDS, TIMINGS, describe, timing_of
from event_scene_master.runtime import EventRuntime
from event_scene_master.script import (
    Blocks, Checker, ContractError, check_script, check_shared, moved_breakpoints, new_shared, read_json, rename, rgba, script_role, variable_uses,
    write_json,
)
from event_scene_master.text_conversion import Names, check_names, common_names, default_names
from runtime_support import fixed, row, script, shared, var, variable, when


class Script(unittest.TestCase):
    def codes(self, *rows, data=None, others=(), animations=lambda asset: {"Idle": {"name": "", "memo": ""}}):
        target = script("A", *rows)
        return [(item.code, item.row, item.parameter) for item in
                Checker([target, *others], data or shared(), animations).script(target)]

    def test_round_trip_keeps_everything(self):
        source = script("A", {**row("ShowMessage", text="文"), "label": "ラベル", "memo": "メモ", "breaks": ["before", "after"]}, row("Future", unknown=[1]))
        self.assertEqual(check_script(read_json(write_json(source))), source)

    def test_broken_forms_are_refused(self):
        good = script("A")
        for wrong in ({**good, "formatVersion": 2}, {**good, "type": "x"}, {**good, "scriptId": " "}, {**good, "rows": {}},
                      {**good, "extra": 1}, script("A", {"command": "Wait"}), script("A", {**row("Wait"), "note": ""}),
                      script("A", {**row("Wait"), "memo": 1}), script("A", {**row("Wait"), "breaks": ["x"]}),
                      script("A", {**row("Wait"), "breaks": ["after", "after"]}), script("A", {**row("Wait"), "breaks": [[]]}), []):
            with self.subTest(wrong), self.assertRaises(ContractError):
                check_script(wrong)
        for text in ('{"a": 1, "a": 2}', '{"a": {"b": 1, "b": 2}}', "NaN", "{", b"\xff"):
            with self.subTest(text), self.assertRaises(ContractError):
                read_json(text)

    def test_problems_name_the_row_and_the_parameter(self):
        self.assertEqual(self.codes(
            row("AddSprite", asset="actor", instance="a"), row("AddSprite", asset="曲", instance="b"),
            row("AddSprite", asset="none", instance="c"), row("Tween", instance="a", position={"to": [0, 0]}, ease="Fast"),
            row("Tween", instance="a", scale={"to": 1}, alpha={"to": 2}), row("Tween", instance="a", position={"to": 5}),
            row("PlayAnimation", instance="a", animation="Run"), row("RemoveSprite", instance="z"),
            row("Wait", duration=-1), row("Wait", duration=1.005), row("Wait", duration=True), row("Wait", wrong=1),
            row("Future"), row("ShowMessage"), row("ShowChoices", choices=[]), row("Return"), row("Jump", script="x"),
            row("ScreenEffect", effect="x")),
            [("asset_kind_mismatch", 1, "asset"), ("unknown_asset", 2, "asset"), ("invalid_value", 3, "ease"),
             ("invalid_value", 4, "alpha"), ("invalid_value", 5, "position"), ("unknown_animation", 6, "animation"),
             ("unknown_instance", 7, "instance"), ("invalid_value", 8, "duration"), ("invalid_value", 9, "duration"),
             ("invalid_value", 10, "duration"), ("unknown_parameter", 11, "wrong"), ("unknown_command", 12, ""),
             ("required", 13, "text"), ("required", 14, "choices"), ("required", 14, "result"),
             ("unknown_script", 16, "script"), ("unknown_effect", 17, "effect")])

    def test_tween_needs_an_item_and_an_end(self):
        self.assertEqual(self.codes(row("AddSprite", asset="actor", instance="a"), row("Tween", instance="a"), row("Tween", instance="a", alpha={"from": 1}),
                                    row("Tween", instance="a", alpha={"to": 1, "x": 1}), row("Tween", instance="a", alpha={"to": 1, "from": 0}, rotation={"to": 5})),
                         [("required", 1, ""), ("invalid_value", 2, "alpha"), ("invalid_value", 3, "alpha")])

    def test_breakpoints_follow_the_played_rows(self):
        """再生を始めた後に、行を加え、消し、値を変えても、印は同じ行に付く。"""
        played = script("A", row("Wait"), row("WaitAll"), row("ShowMessage", text="文"), row("Return"))
        now = script("A", row("StopBgm"), {**row("Wait"), "breaks": ["after"]}, {**row("ShowMessage", text="直した"), "breaks": ["before"]},
                     {**row("Return"), "breaks": ["before", "after"]})
        self.assertEqual(moved_breakpoints(played, now), {("A", 0, "after"), ("A", 3, "before"), ("A", 3, "after")}, "対応の決まらない行は除く")
        now = script("A", {**row("Wait", duration=5), "breaks": ["after"]}, {**row("StopBgm"), "breaks": ["before"]}, *played["rows"][1:])
        self.assertEqual(moved_breakpoints(played, played), set())
        self.assertEqual({index for _, index, _ in moved_breakpoints(played, script("A", {**row("Wait", duration=5), "breaks": ["after"]}, *played["rows"][1:]))}, {0})

    def test_old_tweens_are_converted(self):
        """形式版 3 では、1 行で 1 項目だけを動かした。"""
        old = {**script("A", row("Tween", instance="a", property="alpha", from_=0, to=1, duration=2), row("Tween", instance="a", to=[1, 2]),
                        row("Tween", instance="a", property="scale"), row("Tween", property="spin", to=1), row("Wait")), "formatVersion": 3}
        found = check_script(old)
        self.assertEqual([item["parameters"] for item in found["rows"]], [
            {"instance": "a", "alpha": {"to": 1, "from": 0}, "duration": 2}, {"instance": "a", "position": {"to": [1, 2]}},
            {"instance": "a", "scale": {"to": 1}}, {"property": "spin", "to": 1}, {}])
        self.assertEqual(found["formatVersion"], 6)

    def test_old_labels_stay_as_problems(self):
        """形式版 4 のラベルと Goto は、消さずに問題として示す。"""
        old = {**script("A", {**row("Wait"), "label": ""}, {**row("Wait"), "label": "先"}, row("Goto", label="先"),
                        row("ShowChoices", choices=[{"text": "はい", "label": "先"}], result="答え")), "formatVersion": 4}
        found = check_script(old)
        self.assertEqual((found["formatVersion"], "label" in found["rows"][0], found["rows"][1]["label"]), (6, False, "先"))
        problems = Checker([found], shared()).script(found)
        self.assertEqual([(item.code, item.row) for item in problems], [("old_label", 1), ("unknown_command", 2), ("old_label", 3)])
        self.assertTrue(all("「先」" in item.message for item in problems))

    def test_blocks(self):
        condition, calm = when("If", "x"), row("SetVariable", variable="x", value=fixed("1"))
        repeat, end = row("For", variable="i"), row("EndFor")
        cases = (
            ([calm, condition, when("ElseIf", "x"), row("Else"), row("EndIf")], [], [0, 0, 0, 0, 0]),
            ([calm, condition, row("WaitAll"), row("Else"), row("WaitAll"), row("EndIf"), row("WaitAll")], [], [0, 0, 1, 0, 1, 0, 0]),
            ([repeat, row("Break"), when("Continue", "i"), end], [], [0, 1, 1, 0]),
            ([calm, condition, repeat, end, row("EndIf")], [("block_nested", 2)], [0, 0, 1, 1, 0]),
            ([calm, condition, row("WaitAll")], [("block_not_closed", 1)], [0, 0, 1]),
            ([calm, condition, repeat, row("EndIf")], [("block_not_closed", 2), ("block_nested", 2)], None),
            ([row("EndIf"), end, row("Else"), row("Break")], [("block_outside", 0), ("block_outside", 1), ("block_outside", 2), ("block_outside", 3)], [0] * 4),
            ([calm, condition, row("Else"), when("ElseIf", "x"), row("Else"), row("EndIf")], [("block_order", 3), ("block_order", 4)], None),
            ([calm, condition, row("Break"), row("EndIf")], [("block_outside", 2)], None),
            ([repeat, row("EndIf"), end], [("block_outside", 1)], [0, 1, 0]))
        for rows, expected, depths in cases:
            with self.subTest([item["command"] for item in rows]):
                self.assertEqual(sorted(item[:2] for item in self.codes(*rows)), sorted(expected))
                if depths is not None:
                    self.assertEqual(Blocks(rows).depths, depths)

    def test_variable_problems(self):
        data = shared(variables={"名": variable("アキラ", True), "金": variable("10")})
        make = row("SetVariable", variable="作", value=fixed("あ"))
        self.assertEqual(self.codes(
            make, row("SetVariable", variable="名", value=var("作")), row("SetVariable", variable="金", value=var("無い")),
            row("ShowMessage", text="{名} {作} {無い} 100% {{名}}"), row("CalculateVariable", variable="金", operation="divide", value=fixed("0.0")),
            row("CalculateVariable", variable="金", value=fixed("１")), when("If", "金", "less", "a"), row("Else"), row("EndIf"),
            row("For", variable="i", step=fixed("0"), from_=fixed("x")), row("Break", comparison="?"), row("EndFor"), row("SetVariable", variable="a:b"),
            row("SetVariable", variable="金", value="5"), row("SetVariable", variable="金", value=var("")), when("If", "金", "equal", "a"), row("EndIf"), data=data),
            [("read_only_variable", 1, "variable"), ("unknown_variable", 2, "value"), ("unknown_variable", 3, "text"), ("invalid_value", 4, "value"),
             ("invalid_value", 5, "value"), ("invalid_value", 6, "value"), ("invalid_value", 9, "from"), ("invalid_value", 9, "step"),
             ("invalid_value", 12, "variable"), ("invalid_value", 13, "value"), ("required", 14, "value")])
        # ほかのスクリプトで入れた値も読める
        self.assertEqual(self.codes(row("ShowMessage", text="{作}"), others=[script("B", make)]), [])

    def test_broken_braces_are_problems(self):
        data = shared(variables={"名": variable()})
        for text, broken in (("{{名}} 50%から80% ｛名｝ {{{名}}}", False), ("{名", True), ("名}", True), ("{名}}", True), ("{}", True), ("{ }", True), ("{名:N0}", True)):
            with self.subTest(text):
                expected = [("invalid_value", 0, "text")] if broken else []
                self.assertEqual(self.codes(row("ShowMessage", text=text), data=data), expected)
                self.assertEqual(self.codes(row("ShowChoices", choices=[{"text": text}], result="答"), data=data), [("invalid_value", 0, "choices")] if broken else [])

    def test_old_notation_is_converted(self):
        """形式版 5 までの %名前% と、使えなくなった文字を含む名前を直す。"""
        old = {**script("A", row("SetVariable", variable="a:b", value=var("{c}")), row("SetVariable", variable="x", value=fixed("%x% {x}")),
                        row("ShowMessage", speaker="%x%", text="%a:b% 100%% {x} 50%"), row("ShowChoices", choices=[{"text": "%x%"}], result="a:b"),
                        row("Future", text="%x%")), "formatVersion": 5}
        found = check_script(old)
        self.assertEqual((found["formatVersion"], [item["parameters"] for item in found["rows"]]), (6, [
            {"variable": "a：b", "value": var("｛c｝")}, {"variable": "x", "value": fixed("%x% {x}")}, {"speaker": "{x}", "text": "{a：b} 100% {{x}} 50%"},
            {"choices": [{"text": "{x}"}], "result": "a：b"}, {"text": "%x%"}]))
        self.assertEqual(check_script(read_json(write_json(found))), found, "もう一度は直さない")
        self.assertEqual(list(check_shared(shared(variables={"a:b": variable(), "c": variable()}))["variables"]), ["a：b", "c"])

    def test_old_values_become_variables(self):
        data = new_shared()
        del data["variables"]
        self.assertEqual(check_shared({**data, "previewValues": {"名": "値"}})["variables"], {"名": variable("値")})

    def test_instances_may_come_from_another_script(self):
        other = script("B", row("AddSprite", asset="actor", instance="a"))
        self.assertEqual(self.codes(row("PlayAnimation", instance="a", animation="Idle"), others=[other]), [])
        # 素材のファイルが読めない間は、アニメーションを調べない
        self.assertEqual(self.codes(row("PlayAnimation", instance="a", animation="Run"), others=[other],
                                    animations=lambda asset: None), [])

    def test_rename_changes_only_references(self):
        target = script("A", row("ShowMessage", speaker="{x}", text="x {x} {{x}} {xx}"), row("SetVariable", variable="x", value=fixed("x")),
                        row("CalculateVariable", variable="z", value=var("x")), row("ShowChoices", choices=[{"text": "{x}x"}], result="x"))
        self.assertEqual(list(variable_uses([target])), ["x", "xx", "z"])
        self.assertEqual({key: [index for _, index in places] for key, places in variable_uses([target])["x"].items()}, {"writes": [1, 3], "reads": [0, 0, 2, 3]})
        rename(target, "variable", "x", "y")
        self.assertEqual([item["parameters"] for item in target["rows"]], [
            {"speaker": "{y}", "text": "x {y} {{x}} {xx}"}, {"variable": "y", "value": fixed("x")}, {"variable": "z", "value": var("y")},
            {"choices": [{"text": "{y}x"}], "result": "y"}])

    def test_roles(self):
        scripts = [script("A", row("Jump", script="B"), row("Call", script="C")), script("B", row("Jump", script="C")),
                   script("C"), script("D")]
        self.assertEqual([script_role(name, scripts, ["A"]) for name in "ABCD"], ["event", "middle", "sub", "unused"])

    def test_shared_values_are_checked(self):
        check_shared(shared())
        effect = shared()["effects"]["dark"]
        for changes in ({"assets": {"a": {"kind": "sprite", "path": "../a.json"}}}, {"assets": {"a": {"kind": "x", "path": "a"}}},
                        {"assets": {"a": {"kind": "se", "path": "C:/a.wav"}}}, {"effects": {"a": {**effect, "color": "red"}}},
                        {"effects": {"a": {**effect, "motion": "spin"}}}, {"effects": {"a": {**effect, "shape": "star"}}},
                        {"effects": {"a": {**effect, "gradient": -1}}}, {"effects": {"a": {**effect, "gradient": 1.5}}}, {"events": ["a", "a"]}, {"roots": {"sprites": "C:/x", "sounds": ""}},
                        {"variables": {" ": variable()}}, {"variables": {"a:b": variable(), "a：b": variable()}}, {"variables": {"a": "1"}}, {"variables": {"a": {**variable(), "value": 1}}}):
            with self.subTest(changes), self.assertRaises(ContractError):
                check_shared({**new_shared(), **changes})

    def test_color_is_argb(self):
        self.assertEqual(rgba("#80FF0001"), (255, 0, 1, 128))
        self.assertEqual(rgba("#FF0001"), (255, 0, 1, 255))

    def test_every_command_has_a_definition_a_process_and_a_name(self):
        json.dumps(describe())
        names = default_names("ja")
        for command in COMMANDS.values():
            self.assertTrue(callable(getattr(EventRuntime, command.id)))
            for parameter in command.parameters:
                self.assertTrue(hasattr(Checker, "_" + parameter.type), parameter)
                self.assertTrue(parameter.description, (command.id, parameter.name))
        common = common_names()
        self.assertEqual(set(common["commands"]), set(names["commands"]))
        self.assertEqual(set(common["parameters"]), set(names["parameters"]))
        self.assertLessEqual(set(names["options"]), set(common["options"]))

    def test_timing_follows_the_values(self):
        cases = {
            "parallel": (("Tween", {}), ("PlayAnimation", {}), ("ScreenEffect", {}), ("PlaySe", {"awaited": True}),
                         ("StopBgm", {"fadeOut": 1, "awaited": True})),
            "background": (("Tween", {"awaited": False}), ("PlayAnimation", {"loop": True}), ("PlayBgm", {}), ("PlaySe", {}),
                           ("StopBgm", {"fadeOut": 1})),
            "instant": (("Tween", {"duration": 0}), ("StopBgm", {"awaited": True}), ("AddSprite", {}), ("SetVariable", {}), ("CalculateVariable", {})),
            "control": (("If", {}), ("EndWhile", {}), ("Break", {}), ("Jump", {}), ("Call", {}), ("Return", {})),
            "blocking": (("Wait", {}), ("WaitAll", {}), ("ShowMessage", {}), ("ShowChoices", {})),
            "": (("Future", {}),)}
        for kind, rows in cases.items():
            for name, parameters in rows:
                with self.subTest(name, **parameters):
                    self.assertEqual(timing_of({"command": name, "parameters": parameters}), kind)
        self.assertEqual(timing_of({"command": "PlayParticle", "parameters": {}}, True), "background")
        for command in COMMANDS.values():
            self.assertIn(command.timing, TIMINGS)
            self.assertEqual(command.parameter("awaited") is not None, command.timing == "parallel", command.id)

    def test_names(self):
        names = Names({"commands": {"Wait": "待つ"}, "options": {"direction.hide": "隠す"}})
        self.assertEqual((names.command("Wait"), names.command("Tween"), names.option("direction", "hide"),
                          names.option("direction", "show")), ("待つ", "Tween", "隠す", "show"))
        for wrong in ({"commands": {"Wait": "同じ", "Tween": "同じ"}}, {"commands": {"Wait": " "}}):
            with self.subTest(wrong), self.assertRaises(ValueError):
                check_names({"formatVersion": 2, **wrong})


if __name__ == "__main__":
    unittest.main()
