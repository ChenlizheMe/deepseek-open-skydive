"""UI Automation simulation only. No access to a running application or clipboard."""

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from skydive import applications, delivery
from skydive.agent import UserError
from skydive.windows import Window


def control(kind, *, name="", identifier="", klass="", children=None):
    node = Mock(
        ControlTypeName=kind + "Control",
        AutomationId=identifier,
        ClassName=klass,
        ProcessId=42,
        IsEnabled=True,
        IsOffscreen=False,
        Name=name,
    )
    node.GetChildren.return_value = children or []
    node.GetRuntimeId.return_value = [id(node)]
    node.GetValuePattern.return_value.Value = ""
    node.GetSelectionItemPattern.return_value.IsSelected = True
    return node


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.report = self.folder / "会议记录.html"
        self.report.write_text("<html>offline test</html>", encoding="utf-8")
        self.owner = (42, self.folder / "Weixin.exe")
        self.enterContext(patch.object(delivery.sys, "platform", "win32"))
        self.open_app = self.enterContext(
            patch.object(applications, "open_app", AsyncMock(return_value=Window(1, "test")))
        )
        self.enterContext(patch.object(applications, "resolve", return_value=self.owner[1]))
        self.identity = self.enterContext(
            patch.object(applications, "identity", return_value=self.owner)
        )
        self.auto, self.gui = Mock(), Mock()
        self.gui.GetWindow.return_value = 1
        self.gui.GetForegroundWindow.return_value = 1
        self.gui.GetClassName.return_value = "#32770"
        self.item = control(
            "ListItem", identifier="session_item_filehelper", klass="mmui::ChatSessionCell"
        )
        self.sessions = control("List", identifier="session_list", children=[self.item])
        self.title = control("Text", name="文件传输助手")
        self.draft = control("Edit", identifier="chat_input_field")
        self.history = control("List", identifier="msg_list")
        self.upload = control("Button", name="发送文件")
        self.field = control("Edit", identifier="1148")
        self.choose = control("Button", name="打开(O)", identifier="1")
        self.send = control("Button", name="发送")
        self.addressee = control("Text", name="文件传输助手")
        self.attachment = control("Text", name=self.report.name)
        self.dialogs = {
            1: control(
                "Window",
                klass="mmui::MainWindow",
                children=[self.sessions, self.title, self.draft, self.history, self.upload],
            ),
            2: control("Window", children=[self.field, self.choose]),
            3: control(
                "Window", name="发送文件", children=[self.addressee, self.attachment, self.send]
            ),
        }
        self.auto.ControlFromHandle.side_effect = self.dialogs.get
        self.upload.GetInvokePattern.return_value.Invoke.side_effect = lambda **k: self.front(2)
        self.choose.GetInvokePattern.return_value.Invoke.side_effect = lambda **k: self.front(3)
        self.send.GetInvokePattern.return_value.Invoke.side_effect = self.receipt
        self.field.GetValuePattern.return_value.SetValue.side_effect = self.select_path
        self.worker = self.enterContext(patch.object(delivery, "_deliver", side_effect=self.fake))

    def front(self, hwnd):
        self.gui.GetForegroundWindow.return_value = hwnd
        return True

    def select_path(self, path, **kwargs):
        self.field.GetValuePattern.return_value.Value = path
        return True

    def receipt(self, **kwargs):
        self.history.GetChildren.return_value.append(
            control("ListItem", name="文件\n" + self.report.name, klass="ChatFile")
        )
        return self.front(1)

    def fake(self, hwnd, owner, path, stamp, cancel):
        # No actual waits or native UI calls.
        cancel.wait = lambda _: cancel.is_set()
        return delivery._Transfer(hwnd, owner, path, stamp, cancel, self.auto, self.gui).run()

    async def test_verified_helper_uses_attachment_picker_and_checks_new_receipt(self):
        result = await delivery.send_to_helper(self.report)
        self.assertIn("新附件", result)
        self.open_app.assert_awaited_once_with("微信")
        self.field.GetValuePattern.return_value.SetValue.assert_called_once_with(
            str(self.report), waitTime=0.05
        )
        self.draft.GetValuePattern.return_value.SetValue.assert_not_called()
        self.send.GetInvokePattern.return_value.Invoke.assert_called_once()
        self.assertGreaterEqual(self.item.GetSelectionItemPattern.call_count, 3)

    async def test_no_startup_until_valid_report_is_present(self):
        empty = self.folder / "empty.html"
        empty.touch()
        for path in (empty, self.folder, self.folder / "missing.html", "relative.html"):
            with self.subTest(path), self.assertRaises(UserError):
                await delivery.send_to_helper(path)
        self.open_app.assert_not_called()

    async def test_untrusted_process_rejected_before_inspecting_any_ui(self):
        self.identity.return_value = 42, self.folder / "Other.exe"
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.worker.assert_not_called()
        self.auto.ControlFromHandle.assert_not_called()

    async def test_display_name_is_insufficient_and_duplicates_are_rejected(self):
        self.item.AutomationId = "session_item_文件传输助手"
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.item.AutomationId = "session_item_filehelper"
        self.sessions.GetChildren.return_value.append(self.item)
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.upload.GetInvokePattern.return_value.Invoke.assert_not_called()

    async def test_draft_or_switched_recipient_prevents_upload(self):
        self.draft.GetValuePattern.return_value.Value = "draft"
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.upload.GetInvokePattern.return_value.Invoke.assert_not_called()
        self.draft.GetValuePattern.return_value.Value = ""

        def change(path, **kwargs):
            self.title.Name = "other"
            return self.select_path(path)

        self.field.GetValuePattern.return_value.SetValue.side_effect = change
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.choose.GetInvokePattern.return_value.Invoke.assert_not_called()
        self.send.GetInvokePattern.return_value.Invoke.assert_not_called()

    async def test_foreground_or_attachment_change_invalidates_send(self):
        self.gui.GetWindow.return_value = 4
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.gui.GetWindow.return_value = 1
        self.front(1)
        self.attachment.Name = "other.html"
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.send.GetInvokePattern.return_value.Invoke.assert_not_called()

    async def test_changed_report_or_additional_recipient_must_not_send(self):
        def replace_file(**kwargs):
            self.report.write_text("changed")
            return self.front(2)

        self.upload.GetInvokePattern.return_value.Invoke.side_effect = replace_file
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.front(1)
        self.upload.GetInvokePattern.return_value.Invoke.side_effect = lambda **k: self.front(2)
        self.dialogs[3].GetChildren.return_value.append(control("Text", name="other"))
        with self.assertRaises(UserError):
            await delivery.send_to_helper(self.report)
        self.send.GetInvokePattern.return_value.Invoke.assert_not_called()

    async def test_cancel_in_worker_invalidates_all_later_steps(self):
        started = threading.Event()
        stopped = threading.Event()

        def wait(*args):
            started.set()
            if args[-1].wait(1):
                stopped.set()

        self.worker.side_effect = wait
        task = asyncio.create_task(delivery.send_to_helper(self.report))
        self.assertTrue(await asyncio.to_thread(started.wait, 1))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(await asyncio.to_thread(stopped.wait, 1))
