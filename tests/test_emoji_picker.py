import asyncio
import unittest

from prompt_toolkit.input import create_pipe_input

from max_term.model import CDemoBackend
from max_term.tui import CTerminal, EMOJI_PICKER
from test_tui import CScreenOutput


class CEmojiPickerSetTests(unittest.TestCase):
	def test_palette_has_expected_count_and_no_duplicates(self):
		# Задача 25: палитра 10 → 20 эмодзи; без повторов внутри палитры,
		# чтобы клик вставлял ожидаемый символ, а не первый из дубля.
		self.assertEqual(len(EMOJI_PICKER), 20)
		self.assertEqual(len(set(EMOJI_PICKER)), len(EMOJI_PICKER))
		# Прежние 10 остались на месте, новые популярные добавлены.
		for sEmoji in ("🙂", "😀", "😂", "😉", "😍", "😢", "👍", "👎", "❤", "🎉",
				"😭", "🔥", "🥰", "😊", "🙏", "😅", "✨", "🤣", "💯", "😬"):
			self.assertIn(sEmoji, EMOJI_PICKER)


class CEmojiPickerTests(unittest.IsolatedAsyncioTestCase):
	async def wait_until(self, predicate):
		for attempt in range(200):
			if predicate():
				return
			await asyncio.sleep(0.005)
		self.fail("Emoji panel did not update")

	async def test_click_insert_at_cursor_and_outside_dismiss_with_f3_and_resize(self):
		with create_pipe_input() as input:
			output = CScreenOutput()
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			def palette():
				info = terminal.emojiWindow.render_info
				return "".join(fragment[1] for fragment in info.ui_content.get_line(0)) if info else ""
			async def click(x, y):
				nRender = terminal.app.render_counter
				input.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
				await self.wait_until(lambda: terminal.app.render_counter > nRender)
			async def click_palette(column, secondCell=False):
				y, x = terminal.emojiWindow.render_info._rowcol_to_yx[0, column]
				await click(x + int(secondCell), y)
			async def show():
				await self.wait_until(lambda: palette() == "[🙂]")
				await click_palette(1, secondCell=True)
				await self.wait_until(lambda: terminal.bEmojiPickerOpen and "😂" in palette())
			try:
				await self.wait_until(lambda: 1 in terminal.ready and palette() == "[🙂]")
				terminal.composer.text = "ДоПосле"
				terminal.composer.buffer.cursor_position = 2
				for columns, mode in ((100, 0), (60, 2)):
					output.nColumns = columns
					terminal.nLayoutMode = mode
					terminal.bChromeVisible = mode == 0
					nRender = terminal.app.render_counter
					terminal.app._on_resize()
					await self.wait_until(lambda: terminal.app.render_counter > nRender)
					await show()
					before = terminal.composer.text
					position = terminal.composer.buffer.cursor_position
					column = palette().index("😂")
					await click_palette(column, secondCell=True)
					await self.wait_until(lambda: terminal.composer.text == before[:position] + "😂" + before[position:])
					self.assertEqual(terminal.composer.buffer.cursor_position, position + 1)
					self.assertTrue(terminal.bEmojiPickerOpen)
					self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
					# A gap closes the panel without inserting an emoji.
					before = terminal.composer.text
					await click_palette(2)
					await self.wait_until(lambda: not terminal.bEmojiPickerOpen and palette() == "[🙂]")
					self.assertEqual(terminal.composer.text, before)
					await show()
					# Clicking the editor also closes it and keeps normal mouse behaviour.
					y, x = terminal.composer.window.render_info._rowcol_to_yx[0, 0]
					await click(x, y)
					await self.wait_until(lambda: not terminal.bEmojiPickerOpen and palette() == "[🙂]")
					self.assertEqual(terminal.composer.text, before)
					await show()
					# The frame/empty screen must dismiss just like other controls.
					await click(0, 0)
					await self.wait_until(lambda: not terminal.bEmojiPickerOpen and palette() == "[🙂]")
				self.assertEqual(terminal.chatId, 1)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)
