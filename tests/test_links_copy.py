import asyncio
import base64
import unittest
from unittest.mock import MagicMock, patch

from prompt_toolkit.input import create_pipe_input

from max_term.model import CDemoBackend, CMessage
from max_term.tui import CTerminal
from test_tui import CScreenOutput


class CLinksCopyTests(unittest.IsolatedAsyncioTestCase):
	async def wait_until(self, predicate):
		for attempt in range(1000):
			if predicate():
				return
			await asyncio.sleep(0.005)
		self.fail("Terminal did not process input or repaint")

	async def test_links_click_wrap_selector_offsets_and_drag_selection(self):
		with create_pipe_input() as input, patch("max_term.tui_history.webbrowser.open", return_value=True) as browser:
			backend = CDemoBackend()
			message = CMessage("7", 1, "Иван❤️", "⚠️ Ссылка (https://example.org/a(b)).\nЕщё https://example.org/путь?q=1 и file:///tmp/private javascript:alert(1)")
			backend.messages = [message]
			output = CScreenOutput()
			output.nColumns = 60
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			def coords(index):
				row, column = terminal.history.document.translate_index_to_position(index)
				column = terminal.history.control._last_get_processed_line(row).source_to_display(column)
				y, x = terminal.history.window.render_info._rowcol_to_yx[row, column]
				return x + 1, y + 1
			async def repaint():
				nRender = terminal.app.render_counter
				terminal.app.invalidate()
				await self.wait_until(lambda: terminal.app.render_counter > nRender)
			try:
				await self.wait_until(lambda: 1 in terminal.ready and len(terminal.linkRanges) == 2)
				terminal.composer.text = "Черновик"
				for opened in (False, True):
					terminal.reactionSelector = (1, "7") if opened else None
					terminal.render_history()
					await repaint()
					start, end, url = terminal.linkRanges[0]
					self.assertEqual(url, "https://example.org/a(b)")
					self.assertEqual(terminal.history.text[start:end], url)
					x, y = coords(start + 5)
					nCalls = browser.call_count
					input.send_text(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")
					await self.wait_until(lambda: browser.call_count == nCalls + 1 and terminal.sStatus == "Ссылка открыта в браузере")
					browser.assert_called_with(url, new=2)
					self.assertEqual(terminal.composer.text, "Черновик")
				# Drag over a link selects text without opening a browser.
				start, end, url = terminal.linkRanges[1]
				x1, y1 = coords(start)
				x2, y2 = coords(start + 6)
				nCalls = browser.call_count
				input.send_text(f"\x1b[<0;{x1};{y1}M\x1b[<32;{x2};{y2}M\x1b[<0;{x2};{y2}m")
				await self.wait_until(lambda: terminal.history.buffer.selection_state is not None)
				self.assertEqual(browser.call_count, nCalls)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_copy_chords_preserve_source_and_draft_and_empty_selection(self):
		with create_pipe_input() as input:
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			try:
				await self.wait_until(lambda: 1 in terminal.ready)
				terminal.composer.text = "Черновик"
				terminal.app.layout.focus(terminal.history)
				terminal.terminal_sequence = MagicMock()
				# Includes display-normalized VS16: copied text must remain original.
				await terminal.receive(CMessage("new", 1, "Иван", "⚠️ исходный текст ❤️"))
				for sequence in ("\x1b[99;6u", "\x1b[67;6u", "\x1b[27;6;99~", "\x03"):
					buffer = terminal.history.buffer
					start = buffer.text.index("⚠️")
					buffer.cursor_position = start
					buffer.start_selection()
					buffer.cursor_position = len(buffer.text)
					_, expected = buffer.document.cut_selection()
					terminal.terminal_sequence.reset_mock()
					input.send_text(sequence)
					await self.wait_until(lambda: terminal.terminal_sequence.called)
					payload = terminal.terminal_sequence.call_args.args[0]
					self.assertTrue(payload.startswith("\x1b]52;c;"))
					self.assertEqual(base64.b64decode(payload[len("\x1b]52;c;"):-1]).decode(), expected.text)
					self.assertEqual(terminal.app.clipboard.get_data().text, expected.text)
					self.assertEqual(terminal.composer.text, "Черновик")
				buffer.exit_selection()
				terminal.terminal_sequence.reset_mock()
				input.send_text("\x1b[99;6u")
				await self.wait_until(lambda: terminal.sStatus == "Сначала выделите текст мышью")
				terminal.terminal_sequence.assert_not_called()
				self.assertEqual(terminal.composer.text, "Черновик")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)
