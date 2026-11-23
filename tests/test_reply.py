import asyncio
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import DummyOutput

from max_term.account import CAccountBackend
from max_term.model import CDemoBackend, CImage, CMessage, CReply
from max_term.tui import CTerminal
from test_tui import CScreenOutput


def wire(text="Текст", sender=42, messageId=7, time=1000, chatId=1, link=None):
	return SimpleNamespace(id=messageId, chat_id=chatId, sender=sender, text=text, time=time, attaches=[], reaction_info=None, link=link)


def reply_link(sourceId=5, sourceSender=7, sourceText="Исходный", chatId=1):
	return SimpleNamespace(type="REPLY", chat_id=chatId,
		message=SimpleNamespace(id=sourceId, chat_id=chatId, sender=sourceSender, text=sourceText, time=1, attaches=[], reaction_info=None, link=None))


class CAccountReplyTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.temp = tempfile.TemporaryDirectory()
		nMask = os.umask(0o077)
		try:
			self.backend = CAccountBackend(self.temp.name)
		finally:
			os.umask(nMask)
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.myUserId = 99
		self.backend.callback = AsyncMock()

	def tearDown(self):
		self.temp.cleanup()

	async def test_convert_extracts_reply_link_with_names(self):
		self.backend.userNames = {42: "Иван", 7: "Пётр"}
		message = self.backend.convert(wire(link=reply_link()), 1)
		self.assertEqual(message.reply, CReply("5", "Пётр", "Исходный"))
		self.assertEqual(message.text, "Текст")

	async def test_convert_uses_fallback_name_for_unknown_author(self):
		self.backend.userNames = {}
		message = self.backend.convert(wire(link=reply_link()), 1)
		self.assertEqual(message.reply, CReply("5", "7", "Исходный"))

	async def test_convert_ignores_plain_and_forward_links(self):
		plain = self.backend.convert(wire(), 1)
		self.assertIsNone(plain.reply)
		forward = self.backend.convert(wire(link=SimpleNamespace(type="FORWARD", chat_id=1,
			message=SimpleNamespace(id=5, chat_id=1, sender=7, text="Исходный", time=1, attaches=[], reaction_info=None))), 1)
		self.assertIsNone(forward.reply)

	async def test_send_passes_reply_to_as_int(self):
		self.backend.client.send_message = AsyncMock(return_value=wire(messageId=8, sender=99))
		await self.backend.send(1, "текст", replyTo="7")
		self.backend.client.send_message.assert_awaited_once_with(chat_id=1, text="текст", reply_to=7)

	async def test_send_without_reply_omits_reply_to(self):
		self.backend.client.send_message = AsyncMock(return_value=wire(messageId=8, sender=99))
		await self.backend.send(1, "текст")
		self.backend.client.send_message.assert_awaited_once_with(chat_id=1, text="текст")


class CDemoReplyTests(unittest.IsolatedAsyncioTestCase):
	async def test_demo_send_attaches_reply_copy_and_plain_send_has_none(self):
		backend = CDemoBackend()
		await backend.connect(AsyncMock())
		await backend.send(1, "Первый ответ", replyTo="1")
		self.assertEqual(backend.messages[-1].reply, CReply("1", "MAX Term", "Добро пожаловать! Слева — ваши чаты. Tab переключает панели, Enter отправляет сообщение."))
		await backend.send(1, "Обычное")
		self.assertIsNone(backend.messages[-1].reply)


class CReplyRenderingTests(unittest.IsolatedAsyncioTestCase):
	async def test_history_renders_reply_line(self):
		backend = CDemoBackend()
		backend.messages.append(CMessage("9", 1, "Иван", "Ответ на приветствие", 2000, reply=CReply("1", "MAX Term", "Добро пожаловать! Слева — ваши чаты.")))
		terminal = CTerminal(backend, "test", input=DummyInput(), output=DummyOutput())
		await backend.connect(terminal.receive)
		await terminal.refresh_chats()
		await terminal.open_chat(1)
		self.assertIn("↩ MAX Term: Добро пожаловать! Слева — ваши чаты.", terminal.history.text)
		self.assertIn("Иван: Ответ на приветствие", terminal.history.text)
		self.assertTrue(any(nStart < nStop for nStart, nStop, chatId, messageId in terminal.replyLineRanges))


class CReplyScreenTests(unittest.IsolatedAsyncioTestCase):
	async def test_reply_button_flow_selects_sends_and_clears(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.send = AsyncMock(wraps=backend.send)
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			terminal.history.control.onImageClick = MagicMock(wraps=terminal.history.control.onImageClick)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for attempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Terminal did not reach the expected reply state")
			async def click_index(index):
				row, column = terminal.history.document.translate_index_to_position(index)
				await wait_until(lambda: (row, column) in terminal.history.window.render_info._rowcol_to_yx)
				y, x = terminal.history.window.render_info._rowcol_to_yx[row, column]
				nCalls = terminal.history.control.onImageClick.call_count
				input.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
				await wait_until(lambda: terminal.history.control.onImageClick.call_count > nCalls)
			async def click_sender(messageId):
				start = next(item[0] for item in terminal.senderRanges if item[3] == messageId)
				await click_index(start)
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				await click_sender("1")
				await wait_until(lambda: terminal.reactionSelector == (1, "1"))
				self.assertIn("↩ ❤ 👍 👎 🤣", terminal.history.text)
				# Клик по кнопке ↩ открывает режим ответа на это сообщение.
				await click_index(terminal.replyButtonRanges[0][0])
				self.assertEqual(terminal.replyTarget.id, "1")
				self.assertIn("↩ Ответ на сообщение от MAX Term", terminal.reply_banner_text())
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				# Отправка уходит с replyTo и сбрасывает режим ответа.
				input.send_text("Спасибо!\r")
				await wait_until(lambda: terminal.replyTarget is None and backend.send.await_count == 1)
				self.assertEqual(backend.send.await_args.kwargs["replyTo"], "1")
				self.assertEqual(terminal.reply_banner_text(), "")
				await wait_until(lambda: "↩ MAX Term: Добро пожаловать!" in terminal.history.text and "Вы: Спасибо!" in terminal.history.text)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_alt_r_marks_last_message_and_esc_cancels(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for attempt in range(300):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Terminal did not reach the expected reply state")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				input.send_text("\x1br")
				await wait_until(lambda: terminal.replyTarget is not None)
				self.assertEqual(terminal.replyTarget.id, "1")
				self.assertIn("↩ Ответ на сообщение от MAX Term", terminal.reply_banner_text())
				# Esc отменяет ответ, фокус остаётся в поле ввода.
				input.send_text("\x1b")
				await wait_until(lambda: terminal.replyTarget is None)
				self.assertEqual(terminal.reply_banner_text(), "")
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_reply_target_resets_on_chat_switch(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for attempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Terminal did not reach the expected reply state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				input.send_text("\x1br")
				await wait_until(lambda: terminal.replyTarget is not None)
				await terminal.open_chat(2)
				self.assertIsNone(terminal.replyTarget)
				self.assertEqual(terminal.reply_banner_text(), "")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)