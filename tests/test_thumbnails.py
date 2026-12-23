import asyncio
import struct
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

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
			(160, 10, (8, 16), "c=19"), (160, 40, (8, 32), "c=19"), (40, 160, (8, 16), "r=2")):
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

	async def test_popup_only_hides_intersecting_thumbnails(self):
		await self.renderer.prepare(self.image)
		self.renderer.render(self.window, self.document, self.rows, obscured_regions=[(5, 5, 20, 10)])
		self.assertTrue(self.renderer.displayed)
		self.renderer.clear()
		self.renderer.render(self.window, self.document, self.rows, obscured_regions=[(5, 4, 20, 10)])
		self.assertFalse(self.renderer.displayed)
		self.renderer.render(self.window, self.document, self.rows)
		self.assertTrue(self.renderer.displayed)

	async def test_failed_load_is_logged_and_marked_without_crashing_render(self):
		self.load = AsyncMock(side_effect=RuntimeError("HTTP 502"))
		self.renderer = CThumbnailRenderer(self.app, self.load)
		self.renderer.render(self.window, self.document, self.rows)
		await asyncio.sleep(0)
		self.assertIn(self.image.url, self.renderer.failed)
		self.assertNotIn(self.image.url, self.renderer.images)
		self.assertNotIn(self.image.url, self.renderer.pending)
		# Повторный рендер в пределах интервала ретрая (THUMBNAIL_RETRY_SECONDS)
		# не пытается грузить упавшее превью, чтобы не дёргать сеть на каждом кадре.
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

	async def test_image_cache_is_bounded_and_evicts_least_recently_used(self):
		# Свыше лимита кэш миниатюр вытесняет давно не использованные записи,
		# чтобы base64-данные не накапливались без границы в медиа-чате.
		bFirst, bSecond, bThird = self.image, CImage("https://cdn.example/b.png"), CImage("https://cdn.example/c.png")
		with patch("max_term.thumbnails.THUMBNAIL_MAX_IMAGES", 2):
			await self.renderer.prepare(bFirst)     # первая — самая старая
			await self.renderer.prepare(bSecond)
			await self.renderer.prepare(bThird)     # превышение лимита → вытеснение первой
		self.assertIn(bSecond.url, self.renderer.images)
		self.assertIn(bThird.url, self.renderer.images)
		self.assertNotIn(bFirst.url, self.renderer.images)
		# '+' touch: обращение к записи делает её актуальной (LRU-порядок не ломается).
		self.renderer._touch(bSecond.url)
		self.assertEqual(list(self.renderer.images), [bThird.url, bSecond.url])

	async def test_evicted_thumbnail_releases_terminal_slot_and_stays_consistent(self):
		# Вытеснение отображаемой миниатюры снимает её с экрана (команда a=d)
		# и убирает id из uploaded/displayed, не оставляя мёртвых записей.
		with patch("max_term.thumbnails.THUMBNAIL_MAX_IMAGES", 1):
			await self.renderer.prepare(self.image)   # единственная запись
			self.renderer.render(self.window, self.document, self.rows)  # отображена
			nId = self.renderer.images[self.image.url][0]
			self.assertIn(nId, self.renderer.displayed)
			self.app.output.reset_mock()
			other = CImage("https://cdn.example/other.png")
			await self.renderer.prepare(other)         # вытеснение первой
			self.assertNotIn(self.image.url, self.renderer.images)
			self.assertNotIn(nId, self.renderer.displayed)
			self.assertNotIn(nId, self.renderer.uploaded)
			self.assertIn(f"a=d,d=i,i={nId},q=2", self.commands())

	async def test_failed_thumbnail_retries_after_interval_instead_of_forever(self):
		# Упавшая из-за временного сбоя миниатюра не должна пропадать навсегда:
		# сразу после сбоя ретрай ещё ждёт интервал, а по истечении
		# THUMBNAIL_RETRY_SECONDS загрузка возобновляется.
		self.load = AsyncMock(side_effect=[RuntimeError("offline"), b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", 160, 80)])
		self.renderer = CThumbnailRenderer(self.app, self.load)
		self.renderer.render(self.window, self.document, self.rows)
		await asyncio.sleep(0)
		self.assertIn(self.image.url, self.renderer.failed)
		self.load.assert_awaited_once_with(self.image)
		self.app.output.reset_mock()
		# Сразу после сбоя ретрай ещё запрещён (интервал не истёк).
		self.renderer.render(self.window, self.document, self.rows)
		self.load.assert_awaited_once()
		self.assertEqual(self.commands(), "")
		# Откатываем время последней попытки в прошлое — ретрай разрешён.
		self.renderer.failed[self.image.url] = time.monotonic() - 60
		self.renderer.render(self.window, self.document, self.rows)
		await asyncio.sleep(0)
		self.assertEqual(self.load.await_count, 2)
		self.assertNotIn(self.image.url, self.renderer.failed)
		self.assertIn(self.image.url, self.renderer.images)

	async def test_successful_load_clears_previous_failure(self):
		# Успешная загрузка сбрасывает отметку failed, чтобы при будущем сбое
		# таймер ретрая начинался заново для этого URL.
		self.renderer.failed[self.image.url] = time.monotonic() - 999
		await self.renderer.prepare(self.image)
		self.assertNotIn(self.image.url, self.renderer.failed)
		self.assertIn(self.image.url, self.renderer.images)

	async def test_short_image_data_is_rejected_and_marked_failed(self):
		# Изображение короче PNG-заголовка (24 байта) не должно ронять подготовку:
		# миниатюра помечается failed и ретраится по интервалу, как при сетевом сбое.
		self.load = AsyncMock(return_value=b"\x89PNG\r\n\x1a\nshort")
		self.renderer = CThumbnailRenderer(self.app, self.load)
		await self.renderer.prepare(self.image)
		self.assertIn(self.image.url, self.renderer.failed)
		self.assertNotIn(self.image.url, self.renderer.images)
		self.assertNotIn(self.image.url, self.renderer.pending)

	async def test_failed_budget_evicts_oldest_beyond_limit(self):
		# Словарь failed ограничен сверху: в чате, где картинки стабильно падают,
		# он не должен расти без границы на каждый новый неудачный URL.
		async def fail(image):
			await asyncio.sleep(0.01)
			raise OSError("boom")
		self.renderer = CThumbnailRenderer(self.app, fail)
		with patch("max_term.thumbnails.THUMBNAIL_MAX_IMAGES", 3):
			for n in range(6):
				await self.renderer.prepare(CImage(f"https://cdn.example/f{n}.png"))
		# После 6 сбоев остаются не более 3 самых свежих URL.
		self.assertLessEqual(len(self.renderer.failed), 3)
		self.assertNotIn("https://cdn.example/f0.png", self.renderer.failed)
		self.assertIn("https://cdn.example/f5.png", self.renderer.failed)
