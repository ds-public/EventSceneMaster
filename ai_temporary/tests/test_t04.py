"""T04 変数、分岐、復帰スタック、実行時診断。"""

import unittest

from runtime_support import command, declaration, literal, reference, runner, script, target


def assign(scope, name, value):
    return command("SetVariable", target=target(scope, name), value=literal(value))


class T04(unittest.TestCase):
    def test_scopes_if_switch_for_while_and_break(self):
        condition = {"left": reference("local", "value"), "operator": "==", "right": literal(2)}
        branch = command("If", condition=condition, then=[assign("scene", "if", 1)],
                         **{"else": [assign("scene", "if", -1)]})
        default_switch = command("Switch", value=literal("missing"), cases=[],
                                 default=[assign("scene", "default", 1)])
        iterations = command("For", counter=target("local", "i"), start=literal(0), endExclusive=literal(3), commands=[
            command("SetVariable", target=target("scene", "last"), value=reference("local", "i")),
        ])
        engine, _ = runner(script("main", branch, assign("local", "value", 9), branch,
            command("Switch", value=literal("A"), cases=[{"match": "A", "commands": [assign("scene", "selected", 1)]},
                                                         {"match": "B", "commands": [assign("scene", "selected", 2)]}]),
            default_switch, iterations,
            command("For", counter=target("local", "i"), start=literal(2), endExclusive=literal(2),
                    commands=[assign("scene", "last", -1)]),
            command("While", condition={"left": reference("scene", "value"), "operator": "<", "right": literal(8)},
                    commands=[assign("scene", "value", 8)]),
            command("Loop", commands=[command("If", condition={"left": literal(True), "operator": "==", "right": literal(True)},
                                             then=[command("Break")]), assign("scene", "value", -1)]),
            localVariables={"i": declaration("int", 0), "value": declaration("int", 2)},
            sceneVariables={name: declaration("int", 0) for name in ("value", "if", "last", "default", "selected")},
        ))
        self.assertEqual(engine.advance(0).status, "completed")
        self.assertEqual(engine.scene_variables, {"value": 8, "if": -1, "last": 2, "default": 1, "selected": 1})

    def test_zero_step_from_variable_fails_at_runtime(self):
        engine, _ = runner(script("main", command("For", counter=target("local", "i"), start=literal(0),
            endExclusive=literal(3), step=reference("local", "i"), commands=[]),
            localVariables={"i": declaration("int", 0)}))
        result = engine.advance(1)
        self.assertEqual((result.error.code, result.error.path), ("invalid_loop", "/commands/0"))

    def test_named_call_results_and_jump_preserve_locals_and_restore_caller(self):
        declarations = {"first": {"type": "int"}, "second": {"type": "string"}}
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                engine, _ = runner(
                    script("A", command("Call", targetScriptId="B", arguments={"n": reference("local", "n"), "s": literal("ok")},
                                        results={"first": target("scene", "result"), "second": target("local", "result")}),
                           command("SetVariable", target=target("scene", "caller"), value=reference("local", "n")),
                           command("SetVariable", target=target("scene", "text"), value=reference("local", "result")),
                           sceneVariables={"result": declaration("int", 0), "caller": declaration("int", 0),
                                           "text": declaration("string", "")},
                           localVariables={"n": declaration("int", 5), "result": declaration("string", "")}),
                    script("B", assign("local", "n", 10),
                           command("SetOutput", name="first", value=reference("local", "n")),
                           command("Jump", targetScriptId="C"),
                           parameters={"n": {"type": "int"}, "s": {"type": "string"}}, returns=declarations),
                    script("C", command("SetOutput", name="second", value=reference("local", "s")),
                           *([command("Return")] if explicit else []), returns=declarations,
                           localVariables={"s": declaration("string", "new")}),
                )
                self.assertEqual(engine.advance(0).status, "completed")
                self.assertEqual(engine.scene_variables, {"result": 10, "caller": 5, "text": "ok"})

    def test_results_are_atomic_on_missing_output(self):
        engine, _ = runner(
            script("A", command("Call", targetScriptId="B", results={"x": target("scene", "x"), "y": target("scene", "y")}),
                   sceneVariables={name: declaration("int", 0) for name in ("x", "y")}),
            script("B", command("Return", outputs={"x": literal(8)}),
                   returns={name: {"type": "int"} for name in ("x", "y")}),
        )
        result = engine.advance(0)
        self.assertEqual(result.error.code, "missing_output")
        self.assertEqual(result.error.call_path, ("A", "B"))
        self.assertEqual(engine.scene_variables, {"x": 0, "y": 0})

    def test_wrong_return_type_and_duplicate_bindings_never_apply(self):
        for results, second_type in (
            ({"x": target("scene", "x"), "y": target("scene", "y")}, "string"),
            ({"x": target("scene", "x"), "y": target("scene", "x")}, "int"),
        ):
            with self.subTest(results=results):
                engine, events = runner(
                    script("A", command("Call", targetScriptId="B", results=results),
                           sceneVariables={name: declaration("int", 0) for name in ("x", "y")}),
                    script("B", returns={"x": {"type": "int"}, "y": {"type": second_type}}),
                )
                self.assertEqual(engine.result.status, "error")
                self.assertFalse(events)

    def test_empty_return_path_and_reachable_missing_script(self):
        for item, code in ((command("Return"), "empty_return"),
                           (command("Jump", targetScriptId="未配置"), "unknown_script")):
            with self.subTest(code=code):
                engine, _ = runner(script("A", command("If", condition={"left": literal(1), "operator": "==", "right": literal(1)}, then=[item])))
                result = engine.advance(7)
                self.assertEqual((result.error.code, result.error.script_id, result.error.path, result.error.call_path),
                                 (code, "A", "/commands/0/then/0", ("A",)))


if __name__ == "__main__":
    unittest.main()
