"""命令の実行。並列の決まり、流れ、上限、片付け。"""

import unittest

from runtime_support import AGAIN, ALWAYS, FOREVER, fixed, row, runner, script, shared, var, variable, when

LOG_I = row("ShowMessage", text="{i}")
ADD = row("AddSprite", asset="actor", instance="a")


def last(events, kind):
    return next(event for event in reversed(events) if event["type"] == kind)


def log(text):
    return row("ShowMessage", text=str(text))


class Runtime(unittest.TestCase):
    def test_tweens_run_together_and_wait_all_waits(self):
        engine, _ = runner(script("A", ADD, row("Tween", instance="a", position={"to": [100, 0]}, duration=1),
                                  row("Tween", instance="a", alpha={"from": 0, "to": 1}, duration=2),
                                  row("WaitAll"), row("ShowMessage", text="終")))
        engine.advance(0)
        engine.advance(1)
        self.assertEqual((engine.sprites["a"]["position"], engine.sprites["a"]["alpha"]), ([100, 0], .5))
        self.assertIsNone(engine.prompt)
        engine.advance(2)
        self.assertEqual(engine.prompt["text"], "終")

    def test_one_tween_moves_every_item_at_once(self):
        """選んだ項目は同時に動く。ほかの行と同じ項目だけが置き換わる。"""
        engine, _ = runner(script("A", ADD, row("Tween", instance="a", position={"to": [100, 40]}, rotation={"to": 90}, scale={"to": 3},
                                                alpha={"from": 0, "to": 1}, duration=1),
                                  row("Tween", instance="a", rotation={"to": 0}, duration=2), row("WaitAll"), row("ShowMessage", text="終")))
        engine.advance(0)
        self.assertEqual(len(engine.operations), 4)
        engine.advance(.5)
        pose = engine.sprites["a"]
        self.assertEqual((pose["position"], pose["rotation"], pose["scale"], pose["alpha"]), ([50, 20], 0, 2, .5))
        engine.advance(1.5)
        self.assertEqual(len(engine.operations), 1)
        engine.advance(2)
        self.assertEqual(engine.prompt["text"], "終")

    def broken(self, engine, now=0):
        """止まった場所を、終わりまで順に集める。"""
        places = []
        engine.advance(now)
        while engine.broken is not None:
            places.append(engine.broken)
            engine.advance(now + 5)
            self.assertEqual(engine.broken, places[-1], "続けるまで進まない")
            self.assertEqual(engine.now, now)
            engine.resume()
        return places

    def test_breakpoints(self):
        rows = script("A", row("Call", script="B"), row("StopBgm"), row("WaitAll"), row("WaitAll"), row("Wait", duration=1), row("Return")), \
            script("B", ADD, row("Return"))
        cases = (({("A", 0, "before"), ("A", 0, "after")}, [("A", 0, "before"), ("A", 0, "after")]),
                 # Call の直後は、呼んだ先から戻ったとき。直後と次の直前が重なれば 1 回だけ
                 ({("B", 0, "after"), ("B", 1, "before"), ("B", 1, "after"), ("A", 0, "after"), ("A", 1, "before")},
                  [("B", 0, "after"), ("B", 1, "after"), ("A", 0, "after")]),
                 ({("A", 1, "after"), ("A", 2, "before"), ("A", 4, "after")}, [("A", 1, "after")]))
        for breaks, expected in cases:
            with self.subTest(expected):
                engine, _ = runner(*rows)
                engine.breaks = breaks
                self.assertEqual(self.broken(engine), expected)
                if ("A", 4, "after") in breaks:
                    engine.advance(.9)
                    self.assertIsNone(engine.broken)
                    self.assertEqual(self.broken(engine, 1), [("A", 4, "after")])
                else:
                    engine.advance(1)
                self.assertEqual(engine.result.status, "completed")

    def test_breakpoint_in_a_loop_never_reaches_the_limit(self):
        engine, _ = runner(script("A", ALWAYS, FOREVER, AGAIN), data=shared(settings={
            "viewportPivot": {"x": 0, "y": 0}, "executionLimits": {"maxRowsPerFrame": 256, "maxRowsWithoutWait": 5, "maxCallDepth": 4}}))
        engine.breaks = {("A", 1, "before")}
        engine.advance(0)
        for _ in range(20):
            self.assertEqual(engine.broken, ("A", 1, "before"))
            engine.resume()
        engine.cancel()
        self.assertIsNone(engine.broken)

    def test_same_property_is_replaced_from_the_current_value(self):
        engine, _ = runner(script("A", ADD, row("Tween", instance="a", position={"to": [100, 0]}, duration=1), row("Wait", duration=.5),
                                  row("Tween", instance="a", position={"to": [0, 0]}, duration=1), row("WaitAll")))
        for now in (0, .5):
            engine.advance(now)
        self.assertEqual(len(engine.operations), 1)
        engine.advance(1)
        self.assertEqual(engine.sprites["a"]["position"], [25, 0])

    def test_overshooting_ease_stays_in_range(self):
        engine, _ = runner(script("A", ADD, row("Tween", instance="a", alpha={"from": 0, "to": 1}, duration=1, ease="OutBack"),
                                  row("WaitAll")))
        for now in (0, .3, .6, .9):
            engine.advance(now)
            self.assertTrue(0 <= engine.sprites["a"]["alpha"] <= 1)

    def test_animations(self):
        """レイヤーが違えば重ね、同じものは 1 つだけにする。ループは待たない。"""
        engine, _ = runner(script("A", ADD, row("PlayAnimation", instance="a", animation="Idle", loop=True),
                                  row("PlayAnimation", instance="a", animation="Blink", layer=1), row("PlayAnimation", instance="a", animation="Blink", layer=2),
                                  row("WaitAll"), row("ShowMessage", text="終")))
        engine.advance(0)
        self.assertEqual(sorted(item.data["animation"] for item in engine.operations.values()), ["Blink", "Idle"])
        self.assertIsNone(engine.prompt)
        engine.advance(.5)
        self.assertEqual([item.data["animation"] for item in engine.operations.values()], ["Idle"])
        self.assertIsNotNone(engine.prompt)

    def test_blend_and_delay_are_awaited(self):
        """素材の尺は 0.5 秒。つなぎと遅れが終わるまで待つ。"""
        for command, blend, end in (("PlayAnimation", 12, .5), ("PlayAnimation", 60, 1), ("PlayAnimation", -30, 1), ("StopAnimation", 30, .5)):
            extra = {"animation": "Idle"} if command == "PlayAnimation" else {}
            engine, _ = runner(script("A", ADD, row("PlayAnimation", instance="a", animation="Walk", loop=True),
                                      row(command, instance="a", blend=blend, **extra), row("WaitAll"), row("ShowMessage", text="終")))
            with self.subTest(command, blend=blend):
                engine.advance(0)
                self.assertEqual(len(engine.operations), 1, "同じレイヤーは入れ替える")
                engine.advance(end - .01)
                self.assertIsNone(engine.prompt)
                engine.advance(end)
                self.assertIsNotNone(engine.prompt)

    def test_bgm_is_replaced_at_once_and_sounds_overlap(self):
        engine, events = runner(script("A", row("PlayBgm", asset="曲", fadeIn=1), row("PlayBgm", asset="曲2"),
                                       row("PlaySe", asset="音"), row("PlaySe", asset="音"), row("WaitAll"), row("ShowMessage", text="終")))
        engine.advance(0)
        self.assertEqual([item.data["asset"] for item in engine.operations.values()], ["曲2", "音", "音"])
        self.assertIsNotNone(engine.prompt, "音声は待たない")
        first = next(event["id"] for event in events if event["type"] == "started")
        self.assertIn(("ended", first), [(event["type"], event.get("id")) for event in events])

    def test_rows_choose_whether_wait_all_waits(self):
        """「待機」で待つと決めたものだけを待つ。音は、再生する側から終わりを受け取る。"""
        engine, events = runner(script("A", ADD, row("Tween", instance="a", position={"to": [100, 0]}, duration=9, awaited=False),
                                       row("PlayAnimation", instance="a", animation="Idle", loop=True, awaited=True),
                                       row("PlaySe", asset="音", awaited=True), row("WaitAll"), row("ShowMessage", text="終")))
        engine.advance(0)
        engine.advance(5)
        self.assertIsNone(engine.prompt)
        engine.media_finished(next(event["id"] for event in events if event["type"] == "started" and event["kind"] == "se"))
        engine.advance(5.1)
        self.assertIsNotNone(engine.prompt)
        self.assertEqual({item.kind for item in engine.operations.values()}, {"tween", "animation"})

    def test_fade_out_can_be_awaited(self):
        for awaited in (True, False):
            engine, _ = runner(script("A", row("PlayBgm", asset="曲"), row("StopBgm", fadeOut=1, awaited=awaited), row("WaitAll"),
                                      row("ShowMessage", text="終")))
            engine.advance(0)
            with self.subTest(awaited):
                self.assertEqual(engine.prompt is None, awaited)
                engine.advance(1)
                self.assertIsNotNone(engine.prompt)

    def test_bgm_fades(self):
        engine, events = runner(script("A", row("PlayBgm", asset="曲", fadeIn=2), row("Wait", duration=1), row("StopBgm", fadeOut=1),
                                       row("ShowMessage", text="終")))
        for now in (0, 1):
            engine.advance(now)
        self.assertEqual(last(events, "volume")["gain"], .5)
        engine.advance(1.5)
        self.assertEqual(last(events, "volume")["gain"], .25)
        engine.advance(2)
        self.assertFalse(engine.operations)

    def test_screen_stays_hidden_until_shown(self):
        engine, _ = runner(script("A", row("ScreenEffect", effect="dark", direction="hide"), row("WaitAll"),
                                  row("ShowMessage", text="隠れた"), row("ScreenEffect", effect="dark", direction="show"), row("WaitAll"),
                                  row("ShowMessage", text="見えた")))
        engine.advance(0)
        engine.advance(.5)
        self.assertEqual((engine.screen["progress"], engine.prompt), (.5, None))
        engine.advance(1)
        self.assertEqual((engine.screen["progress"], engine.prompt["text"]), (1, "隠れた"))
        engine.acknowledge()
        engine.advance(2)
        self.assertEqual((engine.screen["direction"], engine.screen["progress"]), ("show", 0))
        engine.advance(3)
        self.assertEqual((engine.screen, engine.prompt["text"]), (None, "見えた"))

    def test_message_does_not_wait_for_tweens(self):
        engine, _ = runner(script("A", ADD, row("Tween", instance="a", position={"to": [100, 0]}, duration=1), row("ShowMessage", text="文", speaker="人")))
        engine.advance(0)
        self.assertEqual((engine.prompt["speaker"], engine.prompt["text"]), ("人", "文"))
        engine.advance(.5)
        self.assertEqual(engine.sprites["a"]["position"], [50, 0])

    def test_choices_put_the_number_in_the_variable(self):
        ask = row("ShowChoices", text="？", choices=[{"text": "{名}"}, {"text": "もう一度"}], result="答")
        engine, _ = runner(script("A", row("SetVariable", variable="答"), when("While", "答", "notEqual"), ask, AGAIN, row("ShowMessage", text="100% {{}}")),
                           data=shared(variables={"名": variable()}), inputs={"名": "7"})
        engine.advance(0)
        self.assertEqual(engine.prompt["choices"][0]["text"], "7")
        self.assertFalse(engine.acknowledge() or engine.choose(5))
        engine.choose(1)
        self.assertEqual((engine.working, engine.places["答"]), ({"答": "2"}, ("A", 2)))
        engine.advance(1)
        self.assertEqual(engine.prompt["text"], "？")
        engine.choose(0)
        engine.advance(2)
        self.assertEqual(engine.prompt["text"], "100% {}")

    def trace(self, *rows, others=(), **variables):
        """(終わり方, 表示した文をつないだもの, 実行処理)"""
        engine, _ = runner(script("A", *rows), *others, data=shared(variables={name: variable(value) for name, value in variables.items()}))
        shown = ""
        while engine.advance(0) is None:
            shown += engine.prompt["text"]
            engine.acknowledge()
        return engine.result.error.code if engine.result.error else engine.result.status, shown, engine

    def test_if_takes_one_branch(self):
        rows = [when("If", "x"), log(1), when("ElseIf", "x", value="2"), log(2), when("ElseIf", "x", "greater", "1"), log(3), row("Else"), log(4), row("EndIf"), log(9)]
        for value, expected in (("1", "19"), ("1.0", "19"), ("2", "29"), ("5", "39"), ("0", "49")):
            with self.subTest(value):
                self.assertEqual(self.trace(*rows, x=value)[:2], ("completed", expected))
        self.assertEqual(self.trace(*rows, x="あ")[0], "invalid_value")
        # 中が空の部分、Else のない If
        self.assertEqual(self.trace(when("If", "x"), when("ElseIf", "x"), log(1), row("Else"), log(2), row("EndIf"), log(3), x="1")[1], "3")
        self.assertEqual(self.trace(when("If", "x"), log(1), row("EndIf"), log(2), x="0")[1], "2")

    def test_for(self):
        def loop(first, last, step="1", *inside, **variables):
            status, trace, engine = self.trace(row("For", variable="i", from_=fixed(first), to=fixed(last), step=fixed(step)), LOG_I, *inside, row("EndFor"), **variables)
            return status, trace, engine.working.get("i")
        for given, expected in ((("1", "3"), ("completed", "123", "4")), (("3", "1", "-1"), ("completed", "321", "0")), (("5", "1"), ("completed", "", "5")),
                                (("0", "1", "0.5"), ("completed", "00.51", "1.5")), (("2", "2"), ("completed", "2", "3")),
                                (("1", "9", "1", when("Break", "i", value="2")), ("completed", "12", "2")),
                                (("1", "3", "1", row("Break")), ("completed", "1", "1")),
                                (("1", "3", "1", when("Continue", "i", value="2"), log("x")), ("completed", "1x23x", "4")),
                                (("1", "6", "1", row("CalculateVariable", variable="i", value=fixed("2"))), ("completed", "14", "7"))):
            with self.subTest(given[:3]):
                self.assertEqual(loop(*given), expected)
        # 増分は、始めるときに 1 回だけ読む
        status, trace, engine = self.trace(row("For", variable="i", to=var("終"), step=var("増")), LOG_I, row("SetVariable", variable="増", value=fixed("9")),
                                           row("SetVariable", variable="終", value=fixed("9")), row("EndFor"), 終="2", 増="1")
        self.assertEqual((status, trace), ("completed", "12"))
        self.assertEqual(self.trace(row("For", variable="i", step=var("増")), row("EndFor"), 増="0")[0], "invalid_value")
        self.assertEqual(self.trace(row("For", variable="i", to=var("増")), row("EndFor"), 増="x")[0], "invalid_value")

    def test_loops_across_scripts(self):
        """Call した先の範囲は別に数え、Jump は今の範囲を終える。"""
        inner = script("B", row("For", variable="j", to=fixed("2")), log("j"), row("EndFor"), row("Return"), log("!"))
        loop = [row("For", variable="i", to=fixed("2")), LOG_I, row("Call", script="B"), row("EndFor"), log("終")]
        self.assertEqual(self.trace(*loop, others=[inner])[:2], ("completed", "1jj2jj終"))
        leave = script("C", when("While", "i"), row("Return"), row("EndWhile"))
        self.assertEqual(self.trace(*loop[:2], row("Call", script="C"), *loop[3:], others=[leave])[1], "12終")
        jump = script("D", log("D"))
        self.assertEqual(self.trace(*loop[:2], row("Jump", script="D"), *loop[3:], others=[jump])[:2], ("completed", "1D"))

    def test_breakpoints_in_loops(self):
        engine, _ = runner(script("A", row("For", variable="i", to=fixed("2")), row("EndFor"), when("While", "i", "less", "5"),
                                  row("CalculateVariable", variable="i"), row("EndWhile")))
        engine.breaks = {("A", 0, "before"), ("A", 1, "before"), ("A", 2, "before")}
        self.assertEqual([place[1] for place in self.broken(engine)], [0, 1, 1, 2, 2, 2])
        self.assertEqual(engine.result.status, "completed")

    def test_variables_are_exchanged_with_the_game(self):
        rows = row("CalculateVariable", variable="金", operation="subtract", value=fixed("50")), row("SetVariable", variable="作", value=var("金")), row("ShowMessage", text="{作}")
        data = shared(variables={"金": variable("100"), "名": variable("{金}", True)})
        engine, _ = runner(script("A", *rows), data=data, inputs={"金": "80"})
        engine.advance(0)
        self.assertEqual((engine.prompt["text"], engine.externals, engine.working), ("30", {"金": "30", "名": "{金}"}, {"作": "30"}))
        self.assertEqual(engine.cancel().variables, {"金": "30", "名": "{金}"})
        for inputs, code in (({"無い": "1"}, "unknown_variable"), ({"金": 1}, "invalid_value")):
            engine, events = runner(script("A", *rows), data=data, inputs=inputs)
            self.assertEqual((engine.result.status, engine.result.error.code), ("error", code))
        # まだ値を入れていない変数。入れた値の中の { は、もう一度置き換えない
        self.assertEqual(runner(script("A", rows[2], rows[1]), data=data)[0].advance(0).error.code, "unknown_variable")
        engine, _ = runner(script("A", row("ShowMessage", text="{名}")), data=data)
        engine.advance(0)
        self.assertEqual(engine.prompt["text"], "{金}")
        self.assertEqual(runner(script("A", row("SetVariable", variable="名")), data=data)[0].advance(0).error.code, "read_only_variable")
        # エラーになった計算は、変数を作らず、値も変えない
        engine, _ = runner(script("A", row("CalculateVariable", variable="新", value=var("名"))), data=data)
        self.assertEqual((engine.advance(0).error.code, engine.working), ("invalid_value", {}))

    def test_call_return_and_jump_keep_the_state(self):
        engine, _ = runner(script("A", ADD, row("Call", script="B"), row("ShowMessage", text="戻った"), row("Jump", script="C")),
                           script("B", row("Tween", instance="a", position={"to": [9, 9]}, duration=0), row("Return"), row("ShowMessage", text="通らない")),
                           script("C", row("ShowMessage", text="C")))
        engine.advance(0)
        self.assertEqual((engine.prompt["text"], engine.sprites["a"]["position"]), ("戻った", [9, 9]))
        engine.acknowledge()
        engine.advance(1)
        self.assertEqual((engine.prompt["text"], list(engine.sprites)), ("C", ["a"]))
        engine.acknowledge()
        self.assertEqual(engine.advance(2).status, "completed")
        self.assertFalse(engine.sprites or engine.operations)

    def test_return_without_a_caller_ends_the_event(self):
        engine, _ = runner(script("A", ADD, row("Return"), row("ShowMessage", text="通らない")))
        self.assertEqual(engine.advance(0).status, "completed")
        self.assertFalse(engine.sprites)

    def test_errors_name_the_row_and_the_calls(self):
        cases = ([ADD, ADD], "duplicate_instance", 1), ([ADD, row("RemoveSprite", instance="a"), row("RemoveSprite", instance="a")], "unknown_instance", 2), \
            ([row("ShowMessage", text="{無}")], "unknown_variable", 0), ([row("Future")], "unknown_command", 0), \
            ([row("Wait", duration="a")], "invalid_value", 0)
        for rows, code, index in cases:
            with self.subTest(code):
                engine, _ = runner(script("A", *rows))
                error = engine.advance(0).error
                self.assertEqual((error.code, error.script, error.row), (code, "A", index))
        engine, _ = runner(script("A", row("Call", script="B")), script("B", row("Future")))
        self.assertEqual(engine.advance(0).error.calls, ("A",))

    def test_limits(self):
        data = shared()
        data["settings"]["executionLimits"].update(maxRowsWithoutWait=1000, maxRowsPerFrame=100)
        endless = script("A", ALWAYS, FOREVER, row("Wait", duration=0), AGAIN)
        engine, _ = runner(endless, data=data)
        for now in range(20):
            if engine.advance(now * .01):
                break
        self.assertEqual(engine.result.error.code, "execution_limit")
        # 時間が進む繰り返しは、続けられる
        engine, _ = runner(script("A", ALWAYS, FOREVER, row("Wait", duration=.01), AGAIN), data=data)
        for now in range(2000):
            self.assertIsNone(engine.advance(now * .02))
        engine, _ = runner(script("A", row("Call", script="A")), data=data)
        self.assertEqual(engine.advance(0).error.code, "call_depth")

    def test_cancel_clears_everything(self):
        engine, events = runner(script("A", ADD, row("PlayBgm", asset="曲"), row("ShowMessage", text="文")))
        engine.advance(0)
        self.assertEqual(engine.cancel().status, "cancelled")
        self.assertEqual({event["type"] for event in events[-4:]}, {"ended", "sprite_removed", "screen", "prompt"})


if __name__ == "__main__":
    unittest.main()
