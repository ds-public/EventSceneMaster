"""編集中の内容と、元に戻す・やり直し。"""

import unittest

from event_scene_master.document import Document
from event_scene_master.script import ContractError
from event_scene_master.storage import new_entry
from runtime_support import row, script, shared, variable


class Editing(unittest.TestCase):
    def setUp(self):
        self.document = Document([new_entry(script("A", row("Wait"), row("ShowMessage", text="{名}"), row("AddSprite", asset="actor", instance="a"),
                                                   row("ScreenEffect", effect="dark"))),
                                  new_entry(script("B", row("Jump", script="A")))], shared(events=["A"]))

    def test_every_change_can_be_undone(self):
        document, first = self.document, self.document.state
        changes = (lambda: document.set_variable("金", variable("1")), lambda: document.insert_rows("A", 1, [row("WaitAll")]),
                   lambda: document.remove_rows("A", [0, 2]), lambda: document.move_rows("A", [1], -1),
                   lambda: document.set_parameters("A", 0, {"duration": 2}), lambda: document.add_script("C"),
                   lambda: document.configure_script("A", "新", True), lambda: document.remove_script("B"),
                   lambda: document.set_asset("役者", {"kind": "sprite", "path": "x.json"}, "actor"),
                   lambda: document.remove_asset("音"), lambda: document.set_variable("財布", variable("2"), "金"), lambda: document.remove_variable("財布"))
        states = [first]
        for change in changes:
            change()
            self.assertIsNot(document.state, states[-1])
            states.append(document.state)
        for state in reversed(states[:-1]):
            self.assertTrue(document.undo())
            self.assertIs(document.state, state)
        self.assertFalse(document.undo() or document.dirty)
        for state in states[1:]:
            document.redo()
            self.assertIs(document.state, state)
        self.assertFalse(document.redo())

    def test_typing_is_one_step(self):
        for text in ("あ", "あい", "あいう"):
            self.document.set_parameters("A", 0, {"duration": text}, key="a")
        self.document.undo()
        self.assertFalse(self.document.dirty)

    def test_saved_state(self):
        self.document.set_deploy("A", False)
        self.document.mark_saved()
        self.document.undo()
        self.assertTrue(self.document.dirty)
        self.document.redo()
        self.assertFalse(self.document.dirty)

    def test_renaming_follows_references(self):
        document = self.document
        document.set_variable("名", variable())
        document.set_variable("名前", variable("x"), "名")
        document.configure_script("A", "新", True)
        document.set_asset("役者", shared()["assets"]["actor"], "actor")
        document.set_effect("black", shared()["effects"]["dark"], "dark")
        rows = document.rows("新")
        self.assertEqual((rows[1]["parameters"]["text"], rows[2]["parameters"]["asset"], rows[3]["parameters"]["effect"]),
                         ("{名前}", "役者", "black"))
        self.assertEqual(document.rows("B")[0]["parameters"]["script"], "新")
        self.assertEqual(document.shared["events"], ["新"])
        self.assertEqual(document.entry("新")["script"]["scriptId"], "新")

    def test_used_items_and_wrong_ids_are_refused(self):
        document, state = self.document, self.document.state
        for wrong in (lambda: document.remove_asset("actor"), lambda: document.remove_effect("dark"), lambda: document.add_script("A"),
                      lambda: document.add_script(" "), lambda: document.configure_script("A", "B", True),
                      lambda: document.set_asset("音", {"kind": "se", "path": "x.wav"})):
            with self.assertRaises(ContractError):
                wrong()
        self.assertIs(document.state, state)

    def test_moving_several_rows(self):
        self.assertEqual(self.document.move_rows("A", [2, 0], 1), [1, 3])
        self.assertEqual([item["command"] for item in self.document.rows("A")], ["ShowMessage", "Wait", "ScreenEffect", "AddSprite"])
        self.assertEqual(self.document.move_rows("A", [1, 3], 1), [1, 3], "端を越えない")

    def test_breaks_stay_with_the_row(self):
        document, before = self.document, self.document.rows("A")[1]
        document.set_break("A", 1, "after", True)
        document.set_break("A", 1, "before", True)
        self.assertEqual((document.rows("A")[1]["breaks"], document.count_breaks()), (["before", "after"], 2))
        document.drop_rows("A", [1], 0)
        self.assertEqual(document.rows("A")[0]["breaks"], ["before", "after"])
        for side in ("before", "after"):
            document.set_break("A", 0, side, False)
        self.assertEqual((document.rows("A")[0], document.count_breaks()), (before, 0))

    def test_dropping_rows(self):
        """飛び飛びの行も、まとめて入れる。場所が変わらなければ、変更としない。"""
        document, state = self.document, self.document.state
        before = document.rows("A")
        for target in (1, 2, 3):
            self.assertEqual(document.drop_rows("A", [1, 2], target), [1, 2])
        self.assertIs(document.state, state)
        self.assertEqual(document.drop_rows("A", [3, 0], 2), [1, 2])
        self.assertEqual(document.rows("A"), [before[index] for index in (1, 0, 3, 2)])
        self.assertEqual(document.drop_rows("A", [0], 4), [3])
        self.assertEqual(document.rows("A"), [before[index] for index in (0, 3, 2, 1)])


if __name__ == "__main__":
    unittest.main()
