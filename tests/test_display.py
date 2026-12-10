import asyncio
from io import StringIO
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth
from wcwidth import wcswidth

from max_term.model import CDemoBackend, CImage, CMessage, format_message
from max_term.tui import CTerminal
from test_tui import CScreenOutput


class CDisplayTests(unittest.IsolatedAsyncioTestCase):
	async def wait_until(self, predicate):
		for attempt in range(200):
			if predicate():
				return
			await asyncio.sleep(0.005)
		self.fail("Terminal did not repaint or process input")

	async def test_raw_terminal_width_source_copy_and_mouse_mapping_after_emoji(self):
		sSource = "⚠️ главные правила ❤️ телефон 👍🏽 🇷🇺 1️⃣"
		sDisplay = "⚠ главные правила ❤ телефон 👍 RU 1"
		message = CMessage("1", 1, "Иван❤️", sSource, images=[CImage("https://example.org/image.png")])
		sFormatted = format_message(message)
		self.assertIn(sSource, sFormatted)
		sProof = format_message(CMessage("proof", 1, "Иван", "⚠️ главные правила ❤️ телефон"))
		self.assertNotEqual(get_cwidth(sProof), wcswidth(sProof))
		with create_pipe_input() as input, patch.dict(os.environ, {"KITTY_WINDOW_ID": ""}):
			stream = StringIO()
			dimensions = [Size(rows=30, columns=120)]
			backend = CDemoBackend()
			backend.messages = [message]
			# KITTY_WINDOW_ID отключён: без него CTerminal не включает режим
			# превью, и маркеры [Картинка n · F2] остаются в тексте истории
			# независимо от того, из какого окружения запущены тесты.
			terminal = CTerminal(backend, "test", input=input, output=Vt100_Output(stream, lambda: dimensions[0], term="xterm-256color", enable_cpr=False))
			terminal.imageViewer = MagicMock()
			terminal.history.control.onImageClick = MagicMock(wraps=terminal.history.control.onImageClick)
			terminal.imageViewer.open = AsyncMock()
			rendered = {"text": None}
			def before_render(app):
				rendered["pending"] = terminal.history.text
			def after_render(app):
				rendered["text"] = rendered["pending"]
			terminal.app.before_render += before_render
			terminal.app.after_render += after_render
			def current_snapshot():
				info = terminal.history.window.render_info
				return (info is not None and terminal.screenSize == dimensions[0]
					and info.window_width == terminal.nThumbnailWidth
					and rendered["text"] == terminal.history.text)
			task = asyncio.create_task(terminal.run())
			async def click(index, secondCell=False):
				await self.wait_until(current_snapshot)
				row, column = terminal.history.document.translate_index_to_position(index)
				column = terminal.history.control._last_get_processed_line(row).source_to_display(column)
				await self.wait_until(lambda: (row, column) in terminal.history.window.render_info._rowcol_to_yx)
				y, x = terminal.history.window.render_info._rowcol_to_yx[row, column]
				if secondCell:
					screen = terminal.app.renderer._last_screen
					self.assertEqual(screen.data_buffer[y][x].char, "👎")
					self.assertEqual(screen.data_buffer[y][x + 1].char, "")
				nRender = terminal.app.render_counter
				nCalls = terminal.history.control.onImageClick.call_count
				input.send_text(f"\x1b[<0;{x + 1 + int(secondCell)};{y + 1}M\x1b[<0;{x + 1 + int(secondCell)};{y + 1}m")
				await self.wait_until(lambda: terminal.history.control.onImageClick.call_count > nCalls and terminal.app.render_counter > nRender and current_snapshot())
			try:
				await self.wait_until(lambda: 1 in terminal.ready and sDisplay in stream.getvalue())
				self.assertIn("--:-- Иван❤: " + sDisplay, stream.getvalue())
				self.assertEqual(get_cwidth("--:-- Иван❤: " + sDisplay), wcswidth("--:-- Иван❤: " + sDisplay))
				self.assertIn(sFormatted, terminal.history.text)
				terminal.history.buffer.cursor_position = 0
				terminal.history.buffer.start_selection()
				terminal.history.buffer.cursor_position = len(terminal.history.text)
				self.assertIn(sSource, terminal.history.buffer.copy_selection().text)
				for columns in (120, 40, 80):
					dimensions[0] = Size(rows=30, columns=columns)
					nRender = terminal.app.render_counter
					terminal.app._on_resize()
					await self.wait_until(lambda: terminal.app.render_counter > nRender)
					# The original name includes VS16 before this colon.
					await click(terminal.senderRanges[0][1] - 1)
					self.assertEqual(terminal.reactionSelector, (1, "1"))
					start = next(item[0] for item in terminal.reactionRanges if item[4] == "👎")
					await click(start, secondCell=True)
					await self.wait_until(lambda: terminal.reactionSelector is None and terminal.sStatus == "Реакции обновлены")
					self.assertEqual(message.ownReaction, None if columns == 40 else "👎")
					self.assertIn(sSource, terminal.history.text)
					await click(terminal.imageRanges[0][0] + 2)
					await self.wait_until(lambda: terminal.imageViewer.open.await_count == (120, 40, 80).index(columns) + 1)
				terminal.imageViewer.open.assert_awaited_with(message.images[0], bEnlarged=True)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_tinted_scrollbar_tracks_visual_rows_of_emoji_giant_line(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.messages = [CMessage("1", 1, "Иван❤️", "⚠️ ❤️ 👍🏽 🇷🇺 1️⃣ " * 90)]
			output = CScreenOutput()
			output.nColumns = 40
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			def position():
				return terminal.history.window.vertical_scroll, terminal.history.window.vertical_scroll_2
			def thumb():
				screen = terminal.app.renderer._last_screen
				cells = [(y, char) for y, row in screen.data_buffer.items() for char in row.values()
					if "scrollbar.thumb" in char.style]
				self.assertTrue(cells)
				self.assertTrue(all(char.char == " " for _, char in cells))
				rows = [y for y, _ in cells]
				return min(rows), max(rows)
			async def wheel(up):
				info = terminal.history.window.render_info
				y, x = next(iter(info._rowcol_to_yx.values()))
				nRender = terminal.app.render_counter
				input.send_text(f"\x1b[<{64 if up else 65};{x + 1};{y + 1}M")
				await self.wait_until(lambda: terminal.app.render_counter > nRender)
			try:
				await self.wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None and terminal.history.window.render_info.get_height_for_line(0) > 30)
				style = terminal.app.style
				track = style.get_attrs_for_style_str("class:scrollbar.track").bgcolor
				thumbBackground = style.get_attrs_for_style_str("class:scrollbar.thumb").bgcolor
				self.assertRegex(track, r"^[0-9a-f]{6}$")
				self.assertRegex(thumbBackground, r"^[0-9a-f]{6}$")
				self.assertNotEqual(track, thumbBackground)
				for up in (True, False, True):
					previous, previousThumb = position(), thumb()[0]
					changed = 0
					for attempt in range(200):
						await wheel(up)
						current, currentThumb = position(), thumb()[0]
						self.assertTrue(current <= previous if up else current >= previous)
						self.assertTrue(currentThumb <= previousThumb if up else currentThumb >= previousThumb)
						if current == previous:
							break
						changed += 1
						previous, previousThumb = current, currentThumb
					else:
						self.fail("Wheel did not reach boundary")
					self.assertGreater(changed, 3)
					info = terminal.history.window.render_info
					contentTop = min(y for y, x in info._rowcol_to_yx.values())
					if up:
						self.assertEqual(position(), (0, 0))
						self.assertEqual(thumb()[0], contentTop)
					else:
						self.assertEqual(thumb()[1], contentTop + info.window_height - 1)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)
