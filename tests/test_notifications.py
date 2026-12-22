import asyncio
from io import StringIO
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output

from max_term.model import CDemoBackend, CMessage
from max_term.tui import CTerminal


class CNotificationTests(unittest.IsolatedAsyncioTestCase):
	async def wait_until(self, predicate):
		async def wait():
			while not predicate():
				await asyncio.sleep(.01)
		await asyncio.wait_for(wait(), 3)

	async def test_focus_speech_follows_tab_without_repeating_on_redraw(self):
		with create_pipe_input() as input, patch.dict(os.environ, {"MAX_TERM_SPEAK_FOCUS": "1"}), \
				patch("max_term.accessibility.shutil.which", return_value="/usr/bin/spd-say"):
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=DummyOutput())
			with patch.object(terminal.focusSpeech, "speak", new_callable=AsyncMock) as speak:
				task = asyncio.create_task(terminal.run())
				try:
					await self.wait_until(lambda: speak.await_count == 1 and 1 in terminal.ready)
					speak.assert_awaited_with("Поле сообщения")
					input.send_text("\t")
					await self.wait_until(lambda: speak.await_count == 2)
					speak.assert_awaited_with("Список чатов")
					nRender = terminal.app.render_counter
					terminal.app.invalidate()
					await self.wait_until(lambda: terminal.app.render_counter > nRender)
					self.assertEqual(speak.await_count, 2)
				finally:
					input.send_text("\x11")
					await asyncio.wait_for(task, 3)

	async def test_only_new_incoming_messages_in_inactive_running_window_notify(self):
		for nChatId in (1, 2):
			for sSender, bFocused, bReporting, bRunning, bDuplicate, bBusy, bNotify in (
				("Иван", False, True, True, False, False, True),
				("Иван", True, True, True, False, False, False),
				("Вы", False, True, True, False, False, False),
				("Иван", False, True, True, True, False, False),
				("Иван", False, False, True, False, False, False),
				("Иван", False, True, False, False, False, False),
				("Иван", False, True, True, False, True, False),
			):
				with self.subTest(chat=nChatId, sender=sSender, focused=bFocused,
					reporting=bReporting, running=bRunning, duplicate=bDuplicate, busy=bBusy):
					terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput())
					terminal.app = MagicMock(is_running=bRunning)
					terminal.flash_window = AsyncMock()
					terminal.app.create_background_task.side_effect = lambda coroutine: coroutine.close()
					terminal.chatId = 1
					terminal.bWindowFocused = bFocused
					terminal.bFocusReporting = bReporting
					terminal.notificationTask = object() if bBusy else None
					message = CMessage("new", nChatId, sSender, "Сообщение")
					if bDuplicate:
						terminal.remember(nChatId, [message])
					await terminal.receive(message)
					# Два фоновых задания при уведомлении: мигание окна + системный notify-send.
					self.assertEqual(terminal.app.create_background_task.call_count, 2 if bNotify else 0)
					self.assertEqual(terminal.messages[nChatId][message.id], message)
					self.assertEqual(terminal.unread[nChatId], int(nChatId != 1 and not bDuplicate))

	async def test_system_notify_invokes_notify_send(self):
		terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput())
		proc = MagicMock()
		proc.wait = AsyncMock(return_value=0)
		with patch("max_term.tui.shutil.which", return_value="/usr/bin/notify-send"), \
			 patch("max_term.tui.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)) as spawn:
			await terminal.system_notify("max-term · Чат", "Иван: привет")
		spawn.assert_awaited_once()
		sArgs = spawn.await_args.args
		self.assertEqual(sArgs[0], "notify-send")
		self.assertIn("max-term", sArgs)
		proc.wait.assert_awaited_once()

	async def test_system_notify_skips_when_notify_send_missing(self):
		terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput())
		with patch("max_term.tui.shutil.which", return_value=None), \
			 patch("max_term.tui.asyncio.create_subprocess_exec", new=AsyncMock()) as spawn:
			await terminal.system_notify("t", "b")
		spawn.assert_not_awaited()

	async def test_flash_lasts_one_second_and_restores_saved_window_mode(self):
		stream = StringIO()
		output = Vt100_Output(stream, lambda: Size(rows=24, columns=80), enable_cpr=False)
		terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=output)
		nStart = len(stream.getvalue())
		dTime = 0
		def time():
			return dTime
		async def sleep(dDelay):
			nonlocal dTime
			self.assertGreater(dDelay, 0)
			dTime += dDelay
		loop = MagicMock(time=time)
		terminal.notificationTask = asyncio.current_task()
		with patch("max_term.tui.asyncio.get_running_loop", return_value=loop), patch("max_term.tui.asyncio.sleep", side_effect=sleep) as sleepMock:
			await terminal.flash_window()
		self.assertEqual(sleepMock.await_count, 8)
		self.assertEqual(dTime, 1)
		self.assertEqual(stream.getvalue()[nStart:], "\x1b[?5s\a" + "\x1b[?5h\x1b[?5l" * 4 + "\x1b[?5r")
		self.assertFalse(terminal.bWindowFlashing)
		self.assertIsNone(terminal.notificationTask)

	async def test_newer_flash_invalidates_older_generation(self):
		# Гонка при быстрой смене фокуса: устаревшее (отменённое) мигание не должно
		# в finally писать сброс \x1b[?5r поверх уже запущенного нового мигания.
		stream = StringIO()
		output = Vt100_Output(stream, lambda: Size(rows=24, columns=80), enable_cpr=False)
		terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=output)
		nStart = len(stream.getvalue())
		# Стартуем первое мигание и прерываем его на полпути, как делает stop_notification
		# при новом событии: cancel + инвалидация поколения производится ДО завершения
		# первого. Первое поколение получает отмену и в finally НЕ пишет \x1b[?5r.
		first = asyncio.create_task(terminal.flash_window())
		terminal.notificationTask = first
		await asyncio.sleep(0)  # внутри первого мигания (после \x1b[?5s\a, до шагов)
		terminal.stop_notification()      # инвалидирует поколение + cancel + \x1b[?5r
		# Даём отменённому первому миганию завершиться; свежих \x1b[?5r оно не пишет.
		await asyncio.gather(first, return_exceptions=True)
		self.assertTrue(first.cancelled())
		self.assertEqual(stream.getvalue()[nStart:].count("\x1b[?5r"), 1)  # только от stop_notification
		self.assertIn("\x1b[?5s\a", stream.getvalue()[nStart:])

	async def test_focus_reports_cancel_flash_and_exit_restores_terminal(self):
		with create_pipe_input() as input, patch.dict(os.environ, {"TERM": "xterm-256color"}):
			stream = StringIO()
			output = Vt100_Output(stream, lambda: Size(rows=24, columns=80), enable_cpr=False)
			backend = CDemoBackend()
			backend.close = AsyncMock()
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			try:
				await self.wait_until(lambda: 1 in terminal.ready and terminal.bFocusReporting)
				self.assertIn("\x1b[?1004s\x1b[?1004h", stream.getvalue())
				terminal.composer.text = "Черновик"
				input.send_text("\x1b[O")
				await self.wait_until(lambda: not terminal.bWindowFocused)
				await terminal.receive(CMessage("first", 1, "Иван", "Сообщение"))
				first = terminal.notificationTask
				await self.wait_until(lambda: "\x1b[?5h" in stream.getvalue())
				await terminal.receive(CMessage("second", 2, "Иван", "Ещё сообщение"))
				self.assertIs(terminal.notificationTask, first)
				input.send_text("\x1b[I")
				await self.wait_until(lambda: terminal.bWindowFocused and first.done())
				self.assertTrue(first.cancelled())
				self.assertIsNone(terminal.notificationTask)
				self.assertFalse(terminal.bWindowFlashing)
				self.assertIn("\x1b[?5r", stream.getvalue())
				self.assertEqual(terminal.composer.text, "Черновик")
				await terminal.receive(CMessage("focused", 1, "Иван", "В активном окне"))
				self.assertIsNone(terminal.notificationTask)
				input.send_text("\x1b[O")
				await self.wait_until(lambda: not terminal.bWindowFocused)
				nFlashes = stream.getvalue().count("\x1b[?5h")
				await terminal.receive(CMessage("third", 2, "Иван", "Перед выходом"))
				last = terminal.notificationTask
				await self.wait_until(lambda: stream.getvalue().count("\x1b[?5h") > nFlashes)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 3)
			self.assertTrue(last.cancelled())
			self.assertFalse(terminal.bFocusReporting)
			self.assertFalse(terminal.bWindowFlashing)
			self.assertIsNone(terminal.notificationTask)
			self.assertEqual(stream.getvalue().count("\x1b[?5r"), 2)
			self.assertGreater(stream.getvalue().rfind("\x1b[?1004r"), stream.getvalue().rfind("\x1b[?5r"))
			backend.close.assert_awaited_once()

	async def test_unsupported_output_does_not_enable_focus_reporting(self):
		for bVt100, sTerm in ((False, "xterm-256color"), (True, "dumb")):
			with self.subTest(vt100=bVt100, term=sTerm), patch.dict(os.environ, {"TERM": sTerm, "KITTY_WINDOW_ID": ""}):
				stream = StringIO()
				output = Vt100_Output(stream, lambda: Size(rows=24, columns=80), enable_cpr=False) if bVt100 else DummyOutput()
				terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=output)
				terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
				nStart = len(stream.getvalue())
				terminal.start_notifications()
				self.assertFalse(terminal.bFocusReporting)
				self.assertEqual(stream.getvalue()[nStart:], "")
				terminal.spawn.assert_called_once()
