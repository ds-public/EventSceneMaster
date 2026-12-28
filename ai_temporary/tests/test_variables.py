"""変数の値の決まり。"""

import unittest

from event_scene_master.variables import ValueProblem, calculate, compare, fill, names_in, number, rename_in, valid_name


class Values(unittest.TestCase):
    def test_numbers(self):
        for text in ("10", "-3.5", "007", "+1", "123456789012", "0.123456"):
            self.assertIsNotNone(number(text), text)
        for text in ("", " 1", "1 ", "１", ".5", "1.", "1,000", "1e3", "1234567890123", "0.1234567", "--1", "1\n", "NaN", None, 1):
            self.assertIsNone(number(text), repr(text))

    def test_calculation(self):
        for given, expected in ((("add", "0.1", "0.2"), "0.3"), (("divide", "10", "3"), "3.333333"), (("divide", "-2", "3"), "-0.666667"),
                                (("divide", "1", "2000000"), "0.000001"), (("divide", "-1", "2000000"), "-0.000001"), (("divide", "1", "3000000"), "0"),
                                (("divide", "-7", "2", True), "-3"), (("divide", "-1", "2", True), "0"), (("add", "+2.50", "0"), "2.5"),
                                (("multiply", "-0", "5"), "0"), (("multiply", "100", "10"), "1000"), (("subtract", "999999999999", "0.000001"), "999999999998.999999"),
                                (("multiply", "999999999999", "0.999999"), "999998999999.000001")):
            with self.subTest(given):
                self.assertEqual(calculate(*given), expected)
        for given in (("divide", "1", "0"), ("divide", "1", "-0.0"), ("add", "a", "1"), ("add", "1", ""), ("add", "999999999999", "1"),
                      ("divide", "999999999999", "0.000001")):
            with self.subTest(given), self.assertRaises(ValueProblem):
                calculate(*given)

    def test_comparison(self):
        for given in (("equal", "10", "10.0"), ("equal", "あ", "あ"), ("notEqual", "10", "10 "), ("notEqual", "", "0"), ("less", "9", "10"),
                      ("lessOrEqual", "1", "1.0"), ("greater", "-1", "-2"), ("greaterOrEqual", "0", "-0")):
            with self.subTest(given):
                self.assertTrue(compare(*given))
        with self.assertRaises(ValueProblem):
            compare("less", "a", "1")

    def test_names_in_text(self):
        text = "{a}% {{a}} {b c}}}"
        self.assertEqual(names_in(text), ["a", "b c"])
        self.assertEqual(fill(text, {"a": "{b c}", "b c": "3"}.get), "{b c}% {a} 3}")
        self.assertEqual(rename_in(text, "a", "z"), "{z}% {{a}} {b c}}}")
        self.assertEqual([valid_name(name) for name in ("名 前", "a%", " ", "a:b", "{a", "a}", "a\nb", 1)], [True, True] + [False] * 6)


if __name__ == "__main__":
    unittest.main()
