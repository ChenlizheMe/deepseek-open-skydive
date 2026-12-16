"""Exercise model proposals and measured positions without desktop access."""

import json
import unittest
from dataclasses import replace

from skydive.agent import Proposal, parse_proposal
from skydive.scripts import Call, Program
from skydive.tracked_input import adjust_click, within_target
from skydive.tracking import Track

BOX = (200, 300, 250, 350)
POINT = (209, 332)
INITIAL = Proposal("click", "选择目标", point=POINT, attention=BOX)
OBSERVED = Track(
    (220, 285, 270, 335),
    timestamp=1.0,
    confidence=0.92,
    velocity=(450, 620),
    acceleration=(800, -150),
)


def model(action, **kwargs):
    data = dict(action=action, message="点击目标", attention=BOX, checkpoint="就绪", **kwargs)
    return parse_proposal(json.dumps(data))


class TrackedInputTests(unittest.TestCase):
    def test_single_click_preserves_offset_without_extrapolation(self):
        adjusted = adjust_click(INITIAL, OBSERVED, 1.18)
        self.assertEqual(adjusted.point, (229, 317))
        self.assertEqual(adjusted.attention, OBSERVED.roi)
        self.assertEqual(INITIAL.point, POINT)
        self.assertEqual(INITIAL.attention, BOX)
        self.assertEqual(adjust_click(INITIAL, OBSERVED, 1.0), adjusted)
        self.assertIs(adjust_click(adjusted, OBSERVED, 1.2), adjusted)
        self.assertTrue(within_target(adjusted, OBSERVED, 1.2))

    def test_right_click_script_and_sequence_preserve_button_duration_and_history(self):
        proposals = [
            ("right", model("right_click", x=209, y=332)),
            ("left", model("script", code="move_to(209,332)\nclick('left')", seconds=8)),
            ("middle", model("sequence", commands=[["move_to", 209, 332], ["click", "middle"]])),
        ]
        for button, original in proposals:
            with self.subTest(button=button):
                adjusted = adjust_click(original, OBSERVED, 1.05)
                self.assertEqual(adjusted.action, original.action)
                self.assertEqual(adjusted.checkpoint, original.checkpoint)
                self.assertEqual(adjusted.observe, original.observe)
                self.assertEqual(adjusted.point, (229, 317))
                self.assertEqual(adjusted.program.seconds, original.program.seconds)
                self.assertEqual(
                    adjusted.program.body, (Call("move_to", (229, 317)), Call("click", (button,)))
                )
                replay = Program.parse(adjusted.record()["code"], original.program.seconds)
                self.assertEqual(replay, adjusted.program)
                self.assertEqual(original.program.body[0].args, POINT)
                self.assertTrue(within_target(adjusted, OBSERVED, 1.1))

    def test_attention_never_supplies_a_missing_action_or_rewrites_other_input(self):
        complex_actions = [
            replace(INITIAL, attention=None),
            replace(INITIAL, point=None),
            replace(INITIAL, point=(190, 300)),
            replace(INITIAL, action="scroll", steps=2),
            replace(INITIAL, action="move"),
            model("script", code="move_to(209,332)\ndouble_click('left')", seconds=4),
            model("script", code="move_to(209,332)\ndrag_to(230,310,0.2)", seconds=4),
            model("script", code="move_to(209,332)\nclick('left')\npress('x')", seconds=4),
            model("script", code="for i in range(2):\n    click('left')", seconds=4),
            replace(model("right_click", x=209, y=332), point=(210, 332)),
        ]
        for proposal in complex_actions:
            with self.subTest(action=proposal.action, point=proposal.point):
                self.assertIs(adjust_click(proposal, OBSERVED, 1.1), proposal)
                self.assertIs(adjust_click(proposal, replace(OBSERVED, lost=True), 1.1), proposal)
                self.assertFalse(within_target(proposal, OBSERVED, 1.1))

    def test_missing_or_static_observation_does_not_shift_a_click(self):
        self.assertIs(adjust_click(INITIAL, None, 1.1), INITIAL)
        static = replace(OBSERVED, roi=BOX, confidence=0.4, stationary=True)
        self.assertIs(adjust_click(INITIAL, static, 1.1), INITIAL)
        self.assertFalse(within_target(INITIAL, None, 1.1))
        self.assertFalse(within_target(INITIAL, static, 1.1))
        self.assertIsNone(adjust_click(INITIAL, replace(static, lost=True), 1.1))

    def test_unreliable_movement_requires_a_fresh_view(self):
        for invalid in [
            replace(OBSERVED, lost=True),
            replace(OBSERVED, scene_changed=True),
            replace(OBSERVED, timestamp=0.1),
            replace(OBSERVED, timestamp=1.5),
            replace(OBSERVED, confidence=0.7),
            replace(OBSERVED, confidence=float("nan")),
            replace(OBSERVED, roi=(250, 350, 300, 400)),
            replace(OBSERVED, roi=(220, 285, 271, 335)),
            replace(OBSERVED, roi=(980, 285, 1030, 335)),
            replace(OBSERVED, roi=(220.5, 285, 270.5, 335)),
        ]:
            with self.subTest(track=invalid):
                self.assertIsNone(adjust_click(INITIAL, invalid, 1.1))
                self.assertFalse(within_target(INITIAL, invalid, 1.1))

    def test_last_moment_recheck_cannot_chase_or_click_outside_the_latest_box(self):
        adjusted = adjust_click(INITIAL, OBSERVED, 1.1)
        small = replace(OBSERVED, roi=(225, 290, 275, 340), timestamp=1.2)
        departed = replace(small, roi=(230, 290, 280, 340))
        self.assertTrue(within_target(adjusted, small, 1.3))
        self.assertFalse(within_target(adjusted, departed, 1.3))
        self.assertFalse(within_target(adjusted, small, 1.9))
        self.assertFalse(within_target(adjusted, replace(small, lost=True), 1.3))
        self.assertEqual(adjusted.point, (229, 317))
