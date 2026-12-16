"""Exercise visual requests over an in-process transport with synthetic image bytes."""

import asyncio
import base64
import json
import unittest
from copy import deepcopy

import httpx
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage

from skydive import narrator, reasoning, targeting
from skydive.agent import PROMPT, DeepSeek, InvalidCommand, PlanUsage, UserError, parse_proposal
from skydive.preferences import Preferences

DONE = {"message": "已核实", "action": "done"}
KEY = {"message": "可达", "action": "key", "key": "a"}
BOX = [0, 35, 790, 1000]


def reply(action, *, usage=None, reason="stop"):
    message = {"content": json.dumps(action), "reasoning_content": "discarded"}
    choice = {"message": message, "finish_reason": reason}
    return httpx.Response(200, json={"choices": [choice], "usage": usage})


class TrackingTests(unittest.TestCase):
    def test_tracking_hint_survives_action_validation_without_becoming_a_target(self):
        for action in (
            KEY,
            {"action": "right_click", "message": "目标", "x": 16, "y": 0},
            {"action": "sequence", "message": "方向", "commands": [["press", "a"]]},
            {"action": "up", "message": "上方"},
            {"action": "wait", "message": "动画中"},
        ):
            value = dict(action, attention=BOX, steering_complete=True, checkpoint="完成第一段")
            plan = parse_proposal(json.dumps(value), visual_step=True)
            self.assertEqual(plan.attention, tuple(BOX))
            self.assertEqual(plan.point, (16, 0) if action["action"] == "right_click" else None)
            self.assertEqual(plan.checkpoint, "完成第一段")
            self.assertTrue(plan.steering_complete)
            self.assertNotIn("attention", plan.record())

    def test_bad_attention_is_ignored_but_bad_input_is_still_rejected(self):
        for value in (
            None,
            "box",
            {},
            [],
            [1, 2, 3],
            [1, 2, 3, 4, 5],
            [False, 0, 1, 2],
            [-1, 0, 1, 2],
            [0, 0, 1001, 1],
            [1.5, 2, 4, 6],
            [1, 2, 1, 5],
            [4, 5, 2, 7],
            [1, 3, 9, 2],
        ):
            with self.subTest(value=value):
                self.assertIsNone(parse_proposal(json.dumps(KEY | {"attention": value})).attention)
        with self.assertRaises(UserError):
            parse_proposal(json.dumps({"action": "click", "message": "点", "attention": BOX}))


class EffortTests(unittest.TestCase):
    def test_every_effort_has_an_absolute_request_limit(self):
        for effort in ("none", "low", "high"):
            options = reasoning.options(effort, 50000)
            self.assertEqual(options["max_tokens"], 3072)
        self.assertEqual(reasoning.options("none", 260)["max_tokens"], 260)

    def test_only_substantive_analysis_uses_high_effort(self):
        self.assertEqual(reasoning.choose("你好"), "none")
        self.assertEqual(reasoning.choose("再看看对比度", planning=True), "none")
        self.assertEqual(reasoning.choose("查询开放时间", planning=True), "low")
        self.assertEqual(reasoning.choose("第一项然后第二项再去末尾"), "low")
        self.assertEqual(reasoning.choose("对比分析这两条曲线"), "high")
        self.assertEqual(reasoning.choose("请用最高推理强度仔细分析"), "high")
        self.assertEqual(reasoning.choose("继续", progress={"当前步": 3}), "none")
        self.assertEqual(reasoning.choose("继续", progress={"重试次数": 2}), "low")
        self.assertEqual(reasoning.choose("继续", progress={"连续静帧": 2}), "low")
        self.assertEqual(reasoning.choose("分析图表", retry=True), "low")

    def test_compound_desktop_tasks_only_think_for_the_first_step_and_corrections(self):
        payload = {"用户口述": "切到目标然后选择菜单"}
        self.assertEqual(reasoning.visual(payload, fast=False), "low")
        payload["工作记忆"] = {"当前步": 2}
        self.assertEqual(reasoning.visual(payload, fast=False), "none")
        self.assertEqual(reasoning.visual(payload, fast=True), "none")
        payload["工作记忆"]["连续静帧"] = 2
        self.assertEqual(reasoning.visual(payload, fast=False), "low")
        self.assertEqual(reasoning.visual(payload, fast=True), "low")
        payload["工作记忆"] = {"当前步": 2, "纠错": 1}
        self.assertEqual(reasoning.visual(payload, fast=False), "low")
        self.assertEqual(reasoning.visual(payload, fast=True), "low")
        self.assertEqual(reasoning.intent("今天怎么样"), "low")
        self.assertEqual(reasoning.intent("按上"), "none")
        self.assertEqual(reasoning.intent("改成蓝色", active=True), "low")


class PlannerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.responses = []

        async def serve(request):
            self.requests.append(json.loads(request.content))
            return self.responses.pop(0)

        client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.MockTransport(serve))
        )
        self.agent = DeepSeek("test", client)

    def payload(self, index=-1):
        return json.loads(self.requests[index]["messages"][-1]["content"][0]["text"])

    async def test_focus_event_sends_one_trusted_system_reminder_before_new_frame(self):
        self.responses.extend([reply(DONE)] * 3)
        event = {"类型": "控件焦点变化", "当前": "不可信窗口标题", "已发出输入": 0}
        self.agent.progress = {"焦点事件": event, "目标按键": "up"}
        await self.agent.plan("按上", b"fresh", [])
        messages = self.requests[-1]["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "system", "user"])
        self.assertEqual(self.requests[-1]["reasoning_effort"], "low")
        self.assertIn("先获取焦点", messages[1]["content"])
        self.assertIn("重新看图确认", messages[1]["content"])
        self.assertNotIn("不可信窗口标题", str(messages[:-1]))
        self.assertEqual(self.payload()["工作记忆"]["焦点事件"], event)
        self.agent.progress["本步已输入"] = True
        await self.agent.plan("按上", b"after", [])
        self.assertEqual(self.requests[-1]["reasoning_effort"], "none")
        self.assertIn("禁止再次操作", self.requests[-1]["messages"][1]["content"])
        self.agent.progress = {}
        await self.agent.plan("继续", b"next", [])
        self.assertEqual([m["role"] for m in self.requests[-1]["messages"]], ["system", "user"])

    async def test_simple_intent_and_public_query_use_separate_budgets_and_exclude_assistant_terms(
        self,
    ):
        self.responses.extend(
            [
                reply({"kind": "command"}),
                reply({"action": "web_search", "query": "展览 日期 上轮回答"}),
            ]
        )
        self.agent.context = [{"口述": "展览", "结果": "上轮回答"}]
        await self.agent.complete("日期呢")
        answer = await self.agent.answer("日期呢")
        self.assertEqual(answer.text, "展览 日期")
        self.assertEqual(len(self.requests), 2)
        for request, effort, limit in zip(self.requests, ("none", "low"), (320, 834), strict=True):
            self.assertEqual(request["model"], "deepseek-flash")
            self.assertEqual(
                request["thinking"]["type"], "disabled" if effort == "none" else "enabled"
            )
            self.assertEqual(request["reasoning_effort"], effort)
            self.assertEqual(request["max_tokens"], limit)

    async def test_compact_history_preserves_feedback_steering_and_the_original_objects(self):
        self.agent.fast = True
        self.agent.progress = {
            "当前步": 4,
            "目标持续": True,
            "只做一步": False,
            "连续静帧": 0,
            "进展摘要": ["已切换", "已切换"],
            "上段执行": "已执行完毕，共 2 次输入",
            "临时要求": "走到第一列",
            "最近有画面变化的输入": "move_to(0,0)\nclick('right')",
            "画面未明显变化的输入": [],
        }
        item = {
            "action": "script",
            "code": "move_to(0,0)\nclick('right')",
            "point": [0, 0],
            "text": "",
            "反馈": "画面已变化，检查目标是否达成",
            "message": "展开",
        }
        history = [item, item]
        snapshot = deepcopy((self.agent.progress, history))
        self.responses.append(reply(KEY | {"attention": BOX, "steering_complete": True}))
        plan = await self.agent.plan("持续操作", [b"before", b"after"], history)
        self.assertTrue(plan.steering_complete)
        self.assertEqual(plan.attention, tuple(BOX))
        self.assertEqual((self.agent.progress, history), snapshot)
        sent = self.payload()
        self.assertEqual(
            sent["工作记忆"],
            {
                "当前步": 4,
                "目标持续": True,
                "进展摘要": ["已切换"],
                "临时要求": "走到第一列",
                "上段执行": "已执行完毕，共 2 次输入",
            },
        )
        self.assertEqual(sent["刚做过"][0]["次数"], 2)
        self.assertIn("已变化", sent["刚做过"][0]["反馈"])
        self.assertNotIn("point", sent["刚做过"][0])
        self.assertNotIn("之前", sent)
        messages = self.requests[-1]["messages"]
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(messages[1]["content"]), 3)
        self.assertIn("sequence", messages[0]["content"])
        self.assertIn("attention", messages[0]["content"])
        self.assertIn("(0,0)", messages[0]["content"])
        self.assertIn("(1000,1000)", messages[0]["content"])
        self.assertEqual(messages[1]["content"][1]["image_url"]["detail"], "low")
        self.assertNotIn("detail", messages[1]["content"][2]["image_url"])
        self.assertNotIn('": ', messages[1]["content"][0]["text"])

    async def test_desktop_retains_denied_permissions_and_follows_drawing_references(self):
        self.agent.preferences = Preferences(all_access=False, handoff=False, watch=False)
        self.agent.pointer = {"位置": [0, 0], "按下": []}
        self.agent.context = [{"口述": "圈出来", "图形": "ring(25,40,10)"}]
        self.responses.append(reply(DONE))
        await self.agent.plan("把圈改大", b"frame", [])
        sent = self.payload()
        self.assertEqual(sent["Skydive 指针"], {"位置": [0, 0]})
        self.assertEqual(sent["已结束的最近对话"], self.agent.context)
        for field in ("允许监看", "全部权限", "允许切换窗口"):
            self.assertIs(sent[field], False)
        for field in ("用户偏好", "已执行", "工作记忆", "监看秒数上限"):
            self.assertNotIn(field, sent)

    async def test_usage_counts_rejected_frames_once_and_excludes_speech(self):
        self.agent.fast = True
        self.agent.progress = {"只做一步": True}
        self.responses.extend(
            [
                reply(
                    {"message": "多步", "action": "sequence", "commands": [["press", "a"]]},
                    usage={
                        "prompt_tokens": 53,
                        "completion_tokens": 7,
                        "total_tokens": 60,
                        "prompt_cache_hit_tokens": 30,
                        "prompt_cache_miss_tokens": 23,
                    },
                ),
                reply(
                    KEY,
                    usage={
                        "prompt_tokens": 50,
                        "completion_tokens": 20,
                        "prompt_tokens_details": {"cached_tokens": 10},
                    },
                ),
                reply({"kind": "command"}, usage={"total_tokens": 11}),
                reply(DONE),
            ]
        )
        with self.assertRaisesRegex(UserError, "用户只要求一步"):
            await self.agent.plan("只做一步", b"now", [])
        self.assertEqual(len(self.requests), 1)
        first = self.requests[0]
        self.assertNotIn("sequence", first["messages"][0]["content"])
        self.assertEqual(first["thinking"]["type"], "disabled")
        self.assertEqual(
            self.agent.last_plan_usage,
            PlanUsage(
                requests=1,
                reported=1,
                prompt_tokens=53,
                completion_tokens=7,
                total_tokens=60,
                prompt_cache_hit_tokens=30,
                prompt_cache_miss_tokens=23,
            ),
        )
        plan = await self.agent.plan("只做一步", b"fresh", [])
        self.assertEqual(plan.program.source, "press('a')")
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("格式反馈", self.payload())
        self.assertEqual(self.requests[1]["reasoning_effort"], "none")
        self.assertEqual(self.requests[1]["thinking"]["type"], "disabled")
        self.assertEqual(self.agent.last_plan_effort, "none")
        self.assertEqual(
            self.agent.last_plan_usage,
            PlanUsage(
                requests=1,
                reported=1,
                prompt_tokens=50,
                completion_tokens=20,
                total_tokens=70,
                prompt_cache_hit_tokens=10,
            ),
        )
        expected = PlanUsage(
            requests=2,
            reported=2,
            prompt_tokens=103,
            completion_tokens=27,
            total_tokens=130,
            prompt_cache_hit_tokens=40,
            prompt_cache_miss_tokens=23,
        )
        self.assertEqual(self.agent.plan_usage, expected)
        await self.agent.complete("下一步")
        self.assertEqual(self.agent.plan_usage, expected)
        await self.agent.plan("继续", b"next", [])
        self.assertEqual(self.agent.last_plan_usage, PlanUsage(requests=1))
        self.assertEqual(self.agent.last_plan_effort, "none")
        self.assertEqual(self.agent.plan_usage.total_tokens, 130)
        self.assertEqual(self.agent.plan_usage.requests, 3)
        self.assertNotIn("discarded", str(self.requests))

    async def test_nearby_click_uses_one_full_frame_and_ignores_malformed_usage(self):
        image = QImage(960, 540, QImage.Format.Format_RGB32)
        image.fill(QColor("white"))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(image.save(buffer, "JPEG"))
        jpeg = bytes(buffer.data())
        self.responses.extend(
            [
                reply(
                    {"action": "click", "message": "中心", "x": 500, "y": 500},
                    usage={"total_tokens": 31},
                ),
                reply(DONE, usage={"prompt_tokens": True, "total_tokens": -4}),
            ]
        )
        click = await self.agent.plan("点击图标", jpeg, [{"action": "click", "point": [490, 500]}])
        self.assertEqual(click.action, "click")
        self.assertEqual(click.point, (500, 500))
        self.assertEqual(len(self.requests), 1)
        parts = self.requests[0]["messages"][1]["content"]
        self.assertEqual([part["type"] for part in parts], ["text", "image_url"])
        encoded = parts[1]["image_url"]["url"].split(",", 1)[1]
        sent = base64.b64decode(encoded)
        self.assertNotEqual(sent, jpeg)
        self.assertEqual(QImage.fromData(sent).size(), image.size())
        self.assertEqual(
            self.agent.last_plan_usage, PlanUsage(requests=1, reported=1, total_tokens=31)
        )
        await self.agent.plan("查看", jpeg, [])
        self.assertEqual(self.agent.last_plan_usage, PlanUsage(requests=1))
        self.assertEqual(self.agent.plan_usage, PlanUsage(requests=2, reported=1, total_tokens=31))
        self.assertEqual(len(self.requests), 2)

    async def test_desktop_invalid_action_does_not_reuse_the_current_or_previous_frame(self):
        self.responses.extend(
            [reply({"action": "click", "message": "看这里", "x": 1001, "y": 0}), reply(DONE)]
        )
        with self.assertRaisesRegex(UserError, "操作格式不正确"):
            await self.agent.plan("点击图标", [b"old", b"new"], [])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.agent.last_plan_usage, PlanUsage(requests=1))

    async def test_text_only_plan_can_correct_an_attempt_to_type_without_a_screen(self):
        self.responses.extend(
            [reply({"action": "type", "message": "输入", "text": "a"}), reply(DONE)]
        )
        result = await self.agent.plan("整理指令", None, [])
        self.assertEqual(result.action, "done")
        self.assertEqual(len(self.requests), 2)
        first, second = [json.loads(req["messages"][1]["content"]) for req in self.requests]
        self.assertNotIn("格式反馈", first)
        self.assertIn("缺少画面", second["格式反馈"])
        self.assertEqual(self.agent.last_plan_usage, PlanUsage(requests=2))

    async def test_text_only_plan_keeps_connection_retry_separate_from_model_usage(self):
        async def reconnect(request):
            self.requests.append(request.content)
            if len(self.requests) == 1:
                raise httpx.ConnectError("offline", request=request)
            return reply(DONE, usage={"total_tokens": 21})

        async with httpx.AsyncClient(transport=httpx.MockTransport(reconnect)) as client:
            agent = DeepSeek("test", client)
            result = await agent.plan("整理指令", None, [])
        self.assertEqual(result.action, "done")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0], self.requests[1])
        self.assertEqual(agent.latency.model.count, 2)
        self.assertEqual(agent.last_plan_usage, PlanUsage(requests=1, reported=1, total_tokens=21))

    async def test_routine_turns_stay_fast_while_stagnation_and_repairs_escalate_to_low(self):
        for fast in (True, False):
            self.agent.fast = fast
            for stagnant in range(4):
                self.agent.progress = {"当前步": 2, "连续静帧": stagnant}
                self.responses.append(reply(KEY))
                await self.agent.plan("继续操作", b"scene", [])
                body = self.requests[-1]
                expected_effort = "low" if stagnant >= 2 else "none"
                self.assertEqual(
                    body["thinking"]["type"],
                    "enabled" if expected_effort == "low" else "disabled",
                )
                self.assertEqual(body["reasoning_effort"], expected_effort)
        self.assertEqual(self.agent.plan_usage.requests, 8)
        self.assertEqual(self.agent.latency.thinking, 4)

    def test_composable_drawing_confirm_and_trimmed_prompt_budget(self):
        self.assertLess(len(PROMPT), 1700)
        self.assertIn("steering_complete:true", PROMPT)
        plan = parse_proposal(
            json.dumps(
                {
                    "action": "click",
                    "x": 510,
                    "y": 420,
                    "confirm": True,
                    "steering_complete": True,
                    "drawing": "ring(510,420,28)",
                    "message": "确认发送",
                }
            ),
            desktop_keys=True,
        )
        self.assertTrue(plan.confirm)
        self.assertTrue(plan.steering_complete)
        self.assertEqual(plan.drawing, "ring(510,420,28)")

        cont_watch = parse_proposal(
            json.dumps(
                {
                    "action": "watch",
                    "seconds": 15,
                    "goal": "找到戴墨镜的人",
                    "continue": True,
                    "message": "监看视频",
                }
            )
        )
        self.assertTrue(cont_watch.follow_up)

        # Live model tolerance: {"type":"key","key":"left"} without "action" or "message"
        terse_key = parse_proposal(
            json.dumps({"type": "key", "key": "left"}),
            visual_step=True,
        )
        self.assertEqual(terse_key.program.source, "press('left')")
        self.assertTrue(terse_key.message)

        # Live model tolerance: nested drawing.code with comments, semicolons, and CSS colors
        wrapped_draw = parse_proposal(
            json.dumps(
                {
                    "action": "draw",
                    "drawing": {
                        "code": "// peak annotation\narrow(500,150,500,232,'orange');\nlabel(560,148,'最高峰','yellow');"
                    },
                }
            )
        )
        self.assertEqual(wrapped_draw.action, "draw")
        self.assertIn("'#FF9F43'", wrapped_draw.drawing)
        self.assertIn("'#FFD84D'", wrapped_draw.drawing)

        # Live model tolerance: array-form card with >6 items and extra trailing int
        card_draw = parse_proposal(
            json.dumps(
                {
                    "drawing": [
                        "card",
                        600,
                        260,
                        "购物清单",
                        ["鸡蛋", "牛奶", "面粉", "黄油", "白糖", "海盐", "香草精"],
                        0,
                    ],
                    "message": "提取食谱",
                }
            )
        )
        self.assertEqual(card_draw.action, "draw")
        self.assertIn("card(600, 260, '购物清单'", card_draw.drawing)

        # Live model tolerance: concatenated JSON objects & clamped card with string lines
        concat_raw = json.dumps(
            {
                "action": "draw",
                "code": "card(1030, 90, '摘要', '第一行\\n第二行', 'amber')",
                "message": "卡片",
            }
        ) + json.dumps({"action": "watch", "seconds": 5, "goal": "查看", "message": "观察"})
        concat_plan = parse_proposal(concat_raw)
        self.assertEqual(concat_plan.action, "draw")
        self.assertIn("card(1000, 90, '摘要', ['第一行', '第二行'], 'amber')", concat_plan.drawing)

        clear_then_draw = (
            '{"action":"clear","message":"清除旧图"}'
            '{"action":"draw","code":"ring(500,500,30,\'orange\')","message":"画橙圈"}'
        )
        promoted = parse_proposal(clear_then_draw)
        self.assertEqual(promoted.action, "draw")
        self.assertIn("'#FF9F43'", promoted.drawing)

    async def test_low_effort_plan_uses_full_token_budget_and_falls_back_on_length(self):
        self.responses.extend(
            [
                reply(DONE, reason="length", usage={"total_tokens": 3072}),
                reply(KEY, usage={"total_tokens": 90}),
            ]
        )
        result = await self.agent.plan("先画出三步清单，然后点击左侧工具", b"scene", [])
        self.assertEqual(result.program.source, "press('a')")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0]["reasoning_effort"], "low")
        self.assertEqual(self.requests[0]["max_tokens"], 3072)
        self.assertEqual(self.requests[1]["reasoning_effort"], "none")
        self.assertEqual(self.requests[1]["thinking"]["type"], "disabled")

    def test_conversational_initial_brief_and_proposal_summary_never_emit_fragments_or_enums(self):
        self.assertEqual(narrator.initial_brief("嘿，帮我打开微信"), "正在打开微信")
        self.assertEqual(narrator.initial_brief("那个，搜一下深圳天气"), "正在搜索深圳天气")
        self.assertEqual(narrator.initial_brief("嗨，你好，麻烦帮我看看这个报错"), "正在查看这个报错")
        self.assertEqual(narrator.initial_brief("再次点击确定按钮"), "正在处理 · 再次点击确定按钮")
        self.assertEqual(narrator.initial_brief("嗯，诶，"), "正在查看当前画面")
        for sample in ("嘿，打开浏览器", "那个，点一下登录", "你好，查一下高铁票"):
            brief = narrator.initial_brief(sample)
            self.assertNotIn("· 嘿", brief)
            self.assertNotIn("· 那个", brief)
            self.assertGreaterEqual(len(brief), 4)

        passive_click = parse_proposal(
            json.dumps({"action": "click", "x": 360, "y": 65, "message": "搜索框可见"})
        )
        self.assertEqual(passive_click.summary, "点击搜索框")
        self.assertEqual(
            narrator.local_brief("搜索天气", [{"action": "click", "message": "搜索框可见"}]),
            "点击搜索框",
        )

        enum_seq = parse_proposal(
            json.dumps(
                {
                    "action": "sequence",
                    "commands": [["click", 360, 65], ["type", "Open Skydive"], ["press", "enter"]],
                    "message": "sequence",
                }
            ),
            desktop_keys=True,
        )
        self.assertEqual(enum_seq.summary, "点击并输入「Open Skydi…」")

        done_ok = parse_proposal(json.dumps({"action": "done", "message": "OK"}))
        self.assertEqual(done_ok.summary, "OK")

    def test_boolean_or_blank_drawing_field_is_ignored_without_invalid_command(self):
        for flag in (True, False, "", "   "):
            seq = parse_proposal(
                json.dumps(
                    {
                        "action": "sequence",
                        "commands": [["click", 360, 65], ["type", "hello"]],
                        "drawing": flag,
                        "message": "点击并输入",
                    }
                ),
                desktop_keys=True,
            )
            self.assertEqual(seq.action, "sequence")
            self.assertEqual(seq.drawing, "")

        for bad_missing in (
            {"drawing": True, "message": "无动作"},
            {"drawing": "", "message": "空"},
        ):
            with self.assertRaises(InvalidCommand):
                parse_proposal(json.dumps(bad_missing), desktop_keys=True)

    def test_press_hotkey_shortcut_aliases_resolve_across_play_and_desktop_modes(self):
        play_press = parse_proposal(
            json.dumps({"action": "press", "press": "left", "message": "向左合并"}),
            visual_step=True,
        )
        self.assertEqual(play_press.program.source, "press('left')")
        desktop_press = parse_proposal(
            json.dumps({"action": "press", "press": "left", "message": "向左合并"}),
            desktop_keys=True,
        )
        self.assertEqual(desktop_press.program.source, "press('left')")
        desktop_hotkey = parse_proposal(
            json.dumps({"action": "hotkey", "hotkey": ["ctrl", "c"], "message": "复制"}),
            desktop_keys=True,
        )
        self.assertEqual(desktop_hotkey.program.source, "press('ctrl+c')")

    def test_drawing_normalizer_tolerates_trailing_style_args_and_default_checklist_done(self):
        proposal = parse_proposal(
            json.dumps(
                {
                    "action": "draw",
                    "code": (
                        "sheet(590,160,360,680,'#222222','#FFFFFF')\n"
                        "line(615,240,925,240,'#FFFFFF',2)\n"
                        "ring(500,500,35,'#3cf',3)\n"
                        "checklist(610,300,['定位目标','点击工具'],'#38C8FFCC')"
                    ),
                    "message": "绘制清单面板",
                }
            )
        )
        self.assertEqual(proposal.action, "draw")
        self.assertIn("sheet(590, 160, 360, 680, '#222222')", proposal.drawing)
        self.assertIn("line(615, 240, 925, 240, '#FFFFFF')", proposal.drawing)
        self.assertIn("ring(500, 500, 35, '#33CCFF')", proposal.drawing)
        self.assertIn("checklist(610, 300, ['定位目标', '点击工具'], 0, '#38C8FF')", proposal.drawing)

    async def test_focus_and_edit_boxes_forward_to_targeting_grid_when_supported(self):
        captured = {}

        def fake_grid_qimage(image, limit=1920, quality=90, *, focus_box=None, edit_box=None):
            captured["focus_box"] = focus_box
            captured["edit_box"] = edit_box
            return b"\xff\xd8gridded"

        raw_img = QImage(640, 360, QImage.Format.Format_RGB32)
        raw_img.fill(QColor("#101824"))
        frame_bytes = b"\xff\xd8clean"
        self.agent.latest_image = (frame_bytes, raw_img)
        self.agent.focus_box = (0, 0, 500, 960)
        self.agent.edit_box = (180, 48, 720, 82)
        self.responses.append(reply(DONE))
        with unittest.mock.patch.object(targeting, "grid_qimage", fake_grid_qimage, create=True):
            await self.agent.plan("点击右侧输入框", frame_bytes, [])
        self.assertEqual(captured["focus_box"], (0, 0, 500, 960))
        self.assertEqual(captured["edit_box"], (180, 48, 720, 82))

    async def test_advice_has_its_own_cap_and_cannot_change_the_foreground_plan_meter(self):
        question = "下一步要留出什么空间？"
        self.agent.fast = True
        self.responses.extend(
            [
                reply(KEY | {"think": question}, usage={"total_tokens": 40}),
                reply(
                    {"advice": "保留左侧通道"},
                    usage={
                        "total_tokens": 148,
                        "completion_tokens_details": {"reasoning_tokens": 29},
                    },
                ),
            ]
        )
        result = await self.agent.plan("继续", [b"old", b"latest"], [])
        self.assertEqual(result.think, question)
        self.assertNotIn("think", result.record())
        self.assertEqual(len(self.requests), 1)
        hint = await self.agent.advise("继续", question, b"latest")
        self.assertEqual(hint, "保留左侧通道")
        body = self.requests[-1]
        self.assertIn("JSON", body["messages"][0]["content"])
        self.assertEqual(body["max_tokens"], 512)
        self.assertEqual(body["thinking"]["type"], "enabled")
        self.assertEqual(body["reasoning_effort"], "high")
        parts = body["messages"][-1]["content"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[1]["image_url"]["detail"], "low")
        self.assertEqual(self.agent.last_plan_effort, "none")
        self.assertEqual(self.agent.last_plan_usage.total_tokens, 40)
        self.assertEqual(self.agent.plan_usage.reasoning_tokens, 29)
        self.assertEqual(self.agent.plan_usage.total_tokens, 188)
        self.assertEqual(self.agent.latency.thinking, 1)

    async def test_bad_hint_is_ignored_and_advice_never_supplies_an_action(self):
        for value in (True, [], {}, "", "a\nb", "sk-" + "x" * 30):
            proposal = parse_proposal(json.dumps(KEY | {"think": value}))
            self.assertFalse(proposal.think)
            self.assertEqual(proposal.program.source, "press('a')")
        self.responses.extend(
            [
                reply({"action": "click", "advice": "点开", "x": 3, "y": 4}),
                reply({"advice": "不完整"}, reason="length"),
                reply({"advice": ["不是文字"]}),
            ]
        )
        for _ in range(3):
            self.assertEqual(await self.agent.advise("继续", "策略", b"frame"), "")

    async def test_visual_request_is_never_replayed_after_transport_failure(self):
        for failure in (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.ReadError,
            httpx.RemoteProtocolError,
        ):
            with self.subTest(failure=failure):
                self.requests.clear()

                async def fail(request, error=failure):
                    self.requests.append(request)
                    raise error("simulated failure", request=request)

                async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
                    agent = DeepSeek("test", client)
                    reason = "超时" if issubclass(failure, httpx.TimeoutException) else "无法连接"
                    with self.assertRaisesRegex(UserError, reason):
                        await agent.plan("继续", b"scene", [])
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(agent.latency.model.count, 1)
                self.assertEqual(agent.last_plan_usage, PlanUsage())

    async def test_game_rejects_other_apps_and_truncated_answers_even_if_json_is_valid(self):
        self.agent.fast = True
        self.responses.extend(
            [
                reply({"action": "launch", "message": "启动", "app": "浏览器"}),
                reply(KEY, reason="length"),
            ]
        )
        with self.assertRaisesRegex(UserError, "请根据游戏画面"):
            await self.agent.plan("游戏", b"frame", [])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.agent.last_plan_usage, PlanUsage(requests=1))
        with self.assertRaisesRegex(UserError, "操作格式不正确"):
            await self.agent.plan("游戏", b"fresh", [])
        self.assertEqual(self.agent.last_plan_usage, PlanUsage(requests=1))
        self.assertEqual(self.agent.plan_usage.requests, 2)
        with self.assertRaisesRegex(UserError, "暂未获取游戏画面"):
            await self.agent.plan("游戏", None, [])
        self.assertEqual(self.agent.last_plan_usage, PlanUsage())
        self.assertEqual(len(self.requests), 2)

    async def test_concurrent_answer_never_leaks_into_the_active_plan_meter(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def serve(request):
            body = json.loads(request.content)
            if isinstance(body["messages"][1]["content"], list):
                entered.set()
                await release.wait()
                return reply(DONE, usage={"total_tokens": 45})
            return reply({"message": "你好"}, usage={"total_tokens": 60})

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            agent = DeepSeek("test", client)
            planning = asyncio.create_task(agent.plan("继续操作", b"image", []))
            await asyncio.wait_for(entered.wait(), 1)
            self.assertEqual(await agent.answer("查询开放时间"), "你好")
            release.set()
            await planning
        self.assertEqual(agent.last_plan_effort, "none")
        self.assertEqual(agent.plan_usage.total_tokens, 45)
        self.assertEqual(agent.last_plan_usage.requests, 1)
