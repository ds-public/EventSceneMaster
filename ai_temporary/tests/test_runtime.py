"""命令の実行。並列の決まり、流れ、上限、片付け。"""

import unittest

from runtime_support import goto, row, runner, script, shared

ADD = row("AddSprite", asset="actor", instance="a")


def last(events, kind):
    return next(event for event in reversed(events) if event["type"] == kind)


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
        rows = script("A", row("Call", script="B"), goto("先"), row("RemoveSprite", instance="ない"), row("WaitAll", "先"), row("Wait", duration=1), row("Return")), \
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
        engine, _ = runner(script("A", row("WaitAll", "頭"), goto("頭")), data=shared(settings={
            "viewportPivot": {"x": 0, "y": 0}, "executionLimits": {"maxRowsPerFrame": 256, "maxRowsWithoutWait": 5, "maxCallDepth": 4}}))
        engine.breaks = {("A", 0, "before")}
        engine.advance(0)
        for _ in range(20):
            self.assertEqual(engine.broken, ("A", 0, "before"))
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

    def test_choices_go_to_the_label(self):
        ask = row("ShowChoices", "問", text="？", choices=[{"text": "%名%", "label": "終"}, {"text": "もう一度", "label": "問"}])
        engine, _ = runner(script("A", ask, row("ShowMessage", text="飛ばす"), row("ShowMessage", "終", text="100%%")), inputs={"名": 7})
        engine.advance(0)
        self.assertEqual(engine.prompt["choices"][0]["text"], "7")
        self.assertFalse(engine.acknowledge() or engine.choose(5))
        engine.choose(1)
        engine.advance(1)
        self.assertEqual(engine.prompt["text"], "？")
        engine.choose(0)
        engine.advance(2)
        self.assertEqual(engine.prompt["text"], "100%")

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
            ([row("ShowMessage", text="%無%")], "unknown_value", 0), ([row("Future")], "unknown_command", 0), \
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
        endless = script("A", row("Wait", "上", duration=0), goto("上"))
        engine, _ = runner(endless, data=data)
        for now in range(20):
            if engine.advance(now * .01):
                break
        self.assertEqual(engine.result.error.code, "execution_limit")
        # 時間が進む繰り返しは、続けられる
        engine, _ = runner(script("A", row("Wait", "上", duration=.01), goto("上")), data=data)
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
