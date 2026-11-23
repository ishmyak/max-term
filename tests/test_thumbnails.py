import asyncio
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

from prompt_toolkit.document import Document

from max_term.model import CImage
from max_term.thumbnails import CThumbnailRenderer


class CThumbnailTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.app = MagicMock()
		self.app.is_done = False
		self.app.create_background_task = asyncio.create_task
		self.window = SimpleNamespace(render_info=SimpleNamespace(
			_rowcol_to_yx={(0, 0): (3, 5), (1, 0): (4, 5)}, window_width=70))
		self.app.layout.visible_windows = [self.window]
		self.document = Document(" " * 16 + "\n" + " " * 16)
		self.image = CImage("https://cdn.example/image.png")
		self.load = AsyncMock(return_value=b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", 160, 80))
		self.renderer = CThumbnailRenderer(self.app, self.load)
		self.rows = [(0, self.image)]

	def commands(self):
		return "".join(call.args[0] for call in self.app.output.write_raw.call_args_list)

	async def test_two_row_placement_keeps_cursor_and_reuses_uploaded_data(self):
		self.renderer.render(self.window, self.document, self.rows)
		await asyncio.sleep(0)
		self.renderer.render(self.window, self.document, self.rows)
		self.load.assert_awaited_once_with(self.image)
		self.assertIn("a=t,f=100,", self.commands())
		self.assertIn("r=2,C=1,q=2", self.commands())
		self.app.output.cursor_goto.assert_called_once_with(4, 6)
		self.assertIn("\x1b7", self.commands())
		self.assertIn("\x1b8", self.commands())
		self.app.output.reset_mock()
		self.renderer.clear()
		self.renderer.render(self.window, self.document, self.rows)
		self.assertIn("a=d,d=i,", self.commands())
		self.assertNotIn("a=t,", self.commands())
		self.assertIn("a=p,", self.commands())
		self.renderer.close()
		self.assertIn("a=d,d=I,", self.commands())

	async def test_aspect_ratio_uses_one_axis_and_actual_terminal_cell_size(self):
		for nWidth, nHeight, cell, sExpected in ((160, 80, (8, 16), "r=2"),
			(160, 10, (8, 16), "c=16"), (160, 40, (8, 32), "c=16"), (40, 160, (8, 16), "r=2")):
			self.load.return_value = bytes(16) + struct.pack(">II", nWidth, nHeight)
			self.renderer.cell_size = lambda: cell
			await self.renderer.prepare(self.image)
			self.app.output.reset_mock()
			self.renderer.render(self.window, self.document, self.rows)
			sPlacement = next(call.args[0] for call in self.app.output.write_raw.call_args_list if "a=p," in call.args[0])
			self.assertIn(sExpected, sPlacement)
			self.assertFalse("c=" in sPlacement and "r=" in sPlacement)

	async def test_indent_moves_thumbnail_and_is_included_in_available_width(self):
		self.document = Document(" " * 22 + "\n" + " " * 22)
		self.window.render_info._rowcol_to_yx = {(0, 6): (3, 11), (1, 6): (4, 11)}
		await self.renderer.prepare(self.image)
		self.renderer.render(self.window, self.document, [(6, self.image)])
		self.app.output.cursor_goto.assert_called_once_with(4, 12)
		self.app.output.reset_mock()
		self.window.render_info.window_width = 13
		self.renderer.render(self.window, self.document, [(6, self.image)])
		self.app.output.cursor_goto.assert_not_called()

	async def test_partial_offscreen_and_obscured_thumbnails_are_not_loaded(self):
		self.renderer.render(self.window, self.document, self.rows, bObscured=True)
		self.window.render_info._rowcol_to_yx.pop((1, 0))
		self.renderer.render(self.window, self.document, self.rows)
		self.load.assert_not_awaited()
		self.assertFalse(self.renderer.pending)
		self.assertEqual(self.commands(), "")

	async def test_failed_load_is_logged_and_marked_without_crashing_render(self):
		self.load = AsyncMock(side_effect=RuntimeError("HTTP 502"))
		self.renderer = CThumbnailRenderer(self.app, self.load)
		self.renderer.render(self.window, self.document, self.rows)
		await asyncio.sleep(0)
		self.assertIn(self.image.url, self.renderer.failed)
		self.assertNotIn(self.image.url, self.renderer.images)
		self.assertNotIn(self.image.url, self.renderer.pending)
		# Повторный рендер больше не пытается грузить сломанное превью.
		self.renderer.render(self.window, self.document, self.rows)
		self.load.assert_awaited_once_with(self.image)
		self.assertEqual(self.commands(), "")

	async def test_scrolling_offscreen_clears_old_placement(self):
		await self.renderer.prepare(self.image)
		self.renderer.render(self.window, self.document, self.rows)
		self.app.output.reset_mock()
		self.renderer.clear()
		self.window.render_info._rowcol_to_yx.clear()
		self.renderer.render(self.window, self.document, self.rows)
		self.assertIn("a=d,d=i,", self.commands())
		self.assertNotIn("a=p,", self.commands())
		self.assertFalse(self.renderer.displayed)

	async def test_download_failure_does_not_retry_on_every_frame(self):
		self.load.side_effect = RuntimeError("offline")
		self.renderer.render(self.window, self.document, self.rows)
		await asyncio.sleep(0)
		self.renderer.render(self.window, self.document, self.rows)
		self.load.assert_awaited_once()
		self.assertFalse(self.renderer.pending)
		self.assertIn(self.image.url, self.renderer.failed)

	async def test_duplicate_images_have_distinct_placements_and_one_upload(self):
		self.document = Document((" " * 16 + "\n") * 4)
		self.window.render_info._rowcol_to_yx.update({(2, 0): (5, 5), (3, 0): (6, 5)})
		await self.renderer.prepare(self.image)
		self.renderer.render(self.window, self.document, [(0, self.image), (34, self.image)])
		self.assertEqual(self.commands().count("a=t,"), 1)
		self.assertIn("p=1,r=2", self.commands())
		self.assertIn("p=2,r=2", self.commands())

	async def test_transfer_is_chunked_and_suppresses_terminal_replies(self):
		self.load.return_value += b"x" * 4000
		await self.renderer.prepare(self.image)
		self.renderer.render(self.window, self.document, self.rows)
		commands = [call.args[0] for call in self.app.output.write_raw.call_args_list if call.args[0].startswith("\x1b_G")]
		self.assertIn("m=1;", commands[0])
		self.assertTrue(commands[1].startswith("\x1b_Gq=2,m=0;"))
		for sCommand in commands:
			self.assertLessEqual(len(sCommand.split(";", 1)[1][:-2]), 4096)
