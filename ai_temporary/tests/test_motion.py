"""アニメーションの重ね方とつなぎ方。documents/07-AnimationPlayback.md の検算の表と同じ値で比べる。"""

import unittest

from event_scene_master.motion import CHAIN, Motions, blend, span

BASE = {"position": {"x": 0, "y": 0}, "rotation": 0, "image": "A", "visible": True, "color": "#FFFFFFFF", "size": {"width": 8, "height": 8}}


def slide(start, end, **others):
    """60 フレームで、横の位置を start から end へ動かす。"""
    return 60, {"e": {"elementId": "e", "position": [{"frame": 0, "x": start, "y": 0}, {"frame": 60, "x": end, "y": 0}], **others}}


ANIMATIONS = {
    "P": slide(0, 60), "Q": slide(100, 160),
    "Turn": (60, {"e": {"rotation": [{"frame": 0, "value": 90}]}}), "Spin": (60, {"e": {"rotation": [{"frame": 0, "value": 730}]}}),
    "Face": (30, {"e": {"image": [{"frame": 0, "value": "B"}], "size": [{"frame": 0, "width": 4, "height": 4}],
                        "visible": [{"frame": 0, "value": False}]}}),
    "Pose": (0, {"e": {"position": [{"frame": 0, "x": 40, "y": 0}]}}),
}


class MotionTest(unittest.TestCase):
    def setUp(self):
        self.motions = Motions(ANIMATIONS)

    def play(self, frame, name, blend=0, layer=0, loop=False):
        self.motions.play(layer, name, loop, blend, frame / 60)

    def pose(self, frame):
        return self.motions.pose("e", BASE, frame / 60)

    def x(self, frame):
        return round(self.pose(frame)["position"]["x"], 4)

    def test_blend_table(self):
        """30 フレーム目に P から Q へ切り替える。"""
        for length, table in ((0, {30: 100, 35: 105, 40: 110, 41: 111, 45: 115, 90: 160, 100: 160}), (10, {30: 30, 35: 70, 40: 110, 41: 111, 45: 115, 90: 160, 100: 160}),
                              (-10, {30: 30, 35: 65, 40: 100, 41: 101, 45: 105, 90: 150, 100: 160})):
            self.setUp()
            self.play(0, "P")
            self.play(30, "Q", length)
            for frame, expected in table.items():
                with self.subTest(blend=length, frame=frame):
                    self.assertEqual(self.x(frame), expected)

    def test_blend_starts_from_the_shown_pose(self):
        """つなぐ途中で次を始めても、姿は飛ばない。何度続けても、同じとする。"""
        for length in (10, -10):
            self.setUp()
            self.play(0, "P")
            shown = self.x(30)
            for step in range(CHAIN - 1):
                self.play(30 + step * 2, "PQ"[step % 2 - 1], length)
                self.assertEqual(self.x(30 + step * 2), shown)
                shown = self.x(32 + step * 2)
        for step in range(CHAIN * 3):
            self.play(60 + step, "PQ"[step % 2], 20)
        count, clip = 0, self.motions.layers[0]
        while clip:
            count, clip = count + 1, clip.previous
        self.assertLessEqual(count, CHAIN + 1)

    def test_nothing_playing_starts_from_the_base_pose(self):
        self.play(0, "Q", 10)
        self.assertEqual((self.x(0), self.x(5), self.x(10)), (0, 52.5, 110))

    def test_items_that_only_one_side_moves(self):
        """新しいものが動かさない項目は、下のレイヤーか基本姿勢の値へ近づける。"""
        self.play(0, "Turn")
        self.play(10, "P", 10)
        self.assertEqual([self.pose(frame)["rotation"] for frame in (10, 15, 20)], [90, 45, 0])
        self.setUp()
        self.play(0, "Pose")
        self.play(0, "Q", layer=1)
        self.play(0, "Turn", 10, layer=1)
        self.assertEqual((self.x(0), self.x(5), self.x(10)), (100, 72.5, 40))

    def test_layers(self):
        self.play(0, "Q", layer=5)
        self.play(0, "P", layer=2)
        self.play(0, "Turn", layer=0)
        self.assertEqual((self.x(30), self.pose(30)["rotation"]), (130, 90))
        # 同じものは、後から指示したレイヤーへ移る
        self.play(30, "Q", layer=1)
        self.assertEqual((sorted(self.motions.layers), self.x(30)), ([0, 1, 2], 30))

    def test_last_pose_stays_until_stopped(self):
        self.play(0, "P", loop=True)
        self.play(0, "Pose", layer=1)
        self.assertEqual(self.x(500), 40)
        self.motions.stop(1, 10, 510 / 60)
        # 下のレイヤーは動き続ける（510 フレーム目で 30）
        self.assertEqual([self.x(frame) for frame in (510, 515, 520)], [40, 37.5, 40])
        self.motions.stop(0, 0, 520 / 60)
        self.motions.stop(7, 10, 520 / 60)
        self.assertEqual((self.x(520), list(self.motions.layers)), (0, [1]))

    def test_items_without_interpolation_change_at_once(self):
        for length, before, after in ((10, 0, 0), (-10, 9, 10)):
            self.setUp()
            self.play(0, "Face", length)
            found = self.pose(after)
            self.assertEqual((found["image"], found["size"]["width"], found["visible"]), ("B", 4, False))
            if length < 0:
                found = self.pose(before)
                self.assertEqual((found["image"], found["size"]["width"], found["visible"]), ("A", 8, True))

    def test_rotation_takes_the_near_side(self):
        self.play(0, "Spin")
        self.motions.stop(0, 10, 1)
        self.assertEqual([self.pose(frame)["rotation"] for frame in (60, 65, 70)], [730, 725, 0])
        self.assertEqual((blend("rotation", 350, 10, .5), blend("color", "#FF000000", "#00FFFFFF", .5)), (360, "#80808080"))

    def test_time_to_finish(self):
        self.assertEqual((span(0, 1), span(30, 1), span(90, 1), span(-30, 1), span(30, 0)), (1, 1, 1.5, 1.5, .5))
        self.play(0, "P", -30)
        self.assertEqual(self.motions.finish(), 1.5)
        self.play(0, "Q", loop=True, layer=1)
        self.assertIsNone(self.motions.finish())


if __name__ == "__main__":
    unittest.main()
