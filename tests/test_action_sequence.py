"""Model-supplied groups use the same checked input path as direct actions."""

import json
import unittest
from unittest.mock import AsyncMock, Mock

from skydive.agent import UserError, parse_proposal


def parse(commands):
    raw = json.dumps({"action": "sequence", "message": "调整位置", "commands": commands})
    return parse_proposal(raw)


class SequenceTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_drag_also_checks_the_result_without_restarting_loops(self):
        steps = ["move_to(250,500)", "mouse_down('left')", "move_to(750,500)", "mouse_up('left')"]
        drag = {"action": "script", "message": "拖动", "code": "\n".join(steps), "seconds": 3}
        self.assertTrue(parse_proposal(json.dumps(drag)).observe)
        self.assertFalse(parse_proposal(json.dumps({**drag, "observe": False})).observe)
        loop = {**drag, "code": "move_to(250,500)\nfor i in range(2):\n    press('a')"}
        self.assertFalse(parse_proposal(json.dumps(loop)).observe)

    def test_whole_group_is_validated_before_first_move(self):
        for command in (
            ["move_to", True, 80],
            ["move_by", -1001, 0],
            ["press", ["z"]],
            ["click", "invalid"],
            ["sleep", 12],
            ["scroll", 12, 0],
            ["drag_to", 20, 0, float("nan")],
            ["python", "print(1)"],
            ["mouse_down", "left"],
            [],
            None,
        ):
            with self.subTest(command=command), self.assertRaises(UserError):
                parse([["move_to", 1, 1], command])
        for commands in ([], {}, [["click", "left"]], [["press", "a"]] * 9, [["sleep", 0.3]]):
            with self.subTest(commands=commands), self.assertRaises(UserError):
                parse(commands)

    async def test_review_and_dispatch_agree_on_order_coordinates_and_button(self):
        commands = [["move_to", 13, 512], ["click", "right"], ["scroll", 0, -2]]
        proposal = parse(commands)
        self.assertTrue(proposal.observe)
        self.assertTrue(proposal.executable)
        self.assertEqual(proposal.point, (13, 512))
        self.assertIn("click('right')", proposal.preview)
        dispatch = AsyncMock()
        self.assertEqual(await proposal.program.run(dispatch, Mock()), (3, False))
        self.assertEqual([list(c.args) for c in dispatch.await_args_list], commands)

    async def test_click_type_and_enter_run_in_one_sequence_turn(self):
        raw = json.dumps(
            {
                "action": "sequence",
                "message": "聚焦并搜索",
                "commands": [["click", 360, 65], ["type", "hello"], ["press", "enter"]],
            }
        )
        proposal = parse_proposal(raw, desktop_keys=True)
        self.assertEqual(proposal.point, (360, 65))
        self.assertEqual(
            [(c.name, c.args) for c in proposal.program.body],
            [
                ("move_to", (360, 65)),
                ("click", ("left",)),
                ("type", ("hello",)),
                ("shortcut", ("enter",)),
            ],
        )
        multiline = "First line\nSecond line\nThird line"
        long_seq = parse_proposal(
            json.dumps(
                {
                    "action": "sequence",
                    "message": "多行输入",
                    "commands": [["type", 400, 300, multiline]],
                }
            ),
            desktop_keys=True,
        )
        self.assertEqual(long_seq.program.body[-1].args, (multiline,))

    def test_top_level_double_click_drag_hover_and_unified_type_parse_cleanly(self):
        typed = parse_proposal(
            json.dumps(
                {
                    "action": "type",
                    "x": 360,
                    "y": 65,
                    "text": "深圳天气\n明日预报",
                    "enter": True,
                    "message": "在搜索框输入",
                }
            ),
            desktop_keys=True,
        )
        self.assertEqual(typed.point, (360, 65))
        self.assertEqual(typed.text, "深圳天气\n明日预报")
        self.assertTrue(typed.submit)
        self.assertIn("回车", typed.preview)

        dbl = parse_proposal(
            json.dumps({"action": "double_click", "x": 420, "y": 310, "message": "选中词语"})
        )
        self.assertEqual(dbl.point, (420, 310))
        self.assertIn("double_click('left')", dbl.program.source)

        drag = parse_proposal(
            json.dumps(
                {
                    "action": "drag",
                    "x": 120,
                    "y": 200,
                    "to_x": 540,
                    "to_y": 380,
                    "duration": 0.4,
                    "message": "拖动日程",
                }
            )
        )
        self.assertEqual(drag.point, (120, 200))
        self.assertIn("drag_to(540, 380, 0.4)", drag.program.source)

        hover = parse_proposal(
            json.dumps({"action": "hover", "x": 280, "y": 90, "message": "悬停展开菜单"})
        )
        self.assertEqual(hover.action, "hover")
        self.assertTrue(hover.executable)
        self.assertEqual(hover.point, (280, 90))
