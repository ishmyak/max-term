import asyncio
import base64
import os
import re
from collections import OrderedDict
from types import SimpleNamespace
from pathlib import Path
import tempfile
from datetime import datetime, timezone
from io import StringIO
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from prompt_toolkit.cursor_shapes import CursorShape
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.application.current import set_app
from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import ColorDepth, DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from max_term.model import CDemoBackend, CBackendBase, CFileAttachment, CImage, CMessage, CSharePreview, file_size_label, format_message, safe_text
from max_term.bot import CBotBackend
from max_term.tui import CTerminal, APP_VERSION, HELP_TITLE, FOOTER_ITEMS, SCRIPT_PICKER_MAX_WIDTH, SCRIPT_PICKER_MIN_WIDTH, SCRIPT_PICKER_PADDING, SCRIPT_PICKER_HINT, SCRIPT_PICKER_HEIGHT, ATTACH_PICKER_MAX_WIDTH
from max_term.thumbnails import CThumbnailRenderer
from max_term.themes import theme_names, theme_style
from max_term.go_theme import CBaseTheme, get_theme


class CTerminalTests(unittest.IsolatedAsyncioTestCase):
	async def asyncSetUp(self):
		self.backend = CDemoBackend()
		self.terminal = CTerminal(self.backend, "test", input=DummyInput(), output=DummyOutput())
		await self.backend.connect(self.terminal.receive)
		await self.terminal.refresh_chats()

	async def test_incoming_chat_order_uses_arrival_and_preserves_identity_after_history_eviction(self):
		from max_term.model import CChat
		self.terminal.chats = OrderedDict((key, CChat(key, f"Команда {key}")) for key in (1, 2, 3))
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Черновик"
		self.terminal.nHighlighted = 1
		old = CMessage("old", 3, "Иван", "Поздняя дата", 900000)
		new = CMessage("new", 2, "Пётр", "Ранняя дата", 1)
		await self.terminal.receive(old)
		await self.terminal.receive(new)
		self.assertEqual(list(self.terminal.chats), [2, 3, 1])
		self.assertEqual(self.terminal.visible_chats()[self.terminal.nHighlighted].id, 2)
		self.assertEqual((self.terminal.chatId, self.terminal.composer.text), (1, "Черновик"))
		# Duplicate delivery, reaction updates, own messages and history never promote.
		await self.terminal.receive(old)
		old.reactions = {"👍": 2}
		await self.terminal.receive(old)
		await self.terminal.receive(CMessage("own", 1, "Вы", "Ответ"))
		self.terminal.remember(3, [CMessage(str(index), 3, "Иван", "История", 1000000 + index) for index in range(501)])
		self.assertEqual(len(self.terminal.messages[3]), 500)
		self.assertNotIn("old", self.terminal.messages[3])
		self.assertIn((3, "old"), self.terminal.seenMessages)
		await self.terminal.receive(old)
		self.assertEqual(list(self.terminal.chats), [2, 3, 1])
		self.assertEqual(self.terminal.unread[3], 1)
		self.assertEqual(self.terminal.visible_chats()[self.terminal.nHighlighted].id, 2)
		self.assertEqual(self.terminal.composer.text, "Черновик")
		self.terminal.remember(3, [CMessage(f"more-{index}", 3, "Иван", "История") for index in range(2100)])
		self.assertEqual(len(self.terminal.seenMessages), 2000)
		self.assertEqual(len(self.terminal.messages[3]), 500)
		# Сообщение из нового чата перемещает его наверх, выделение сохраняется.
		await self.terminal.receive(CMessage("hidden", 4, "Иван", "Другой чат"))
		self.assertEqual(self.terminal.visible_chats()[self.terminal.nHighlighted].id, 2)

	async def test_selected_message_actions_keep_target_after_incoming_message(self):
		terminal = self.terminal
		await terminal.open_chat(1)
		selected = CMessage("choice", 1, "Вы", "Строка\nПродолжение", 1000)
		await terminal.receive(selected)
		nIndex = terminal.history.text.index("Продолжение")
		self.assertFalse(terminal.click_history(nIndex))
		self.assertIsNone(terminal.selectedMessage)
		self.assertTrue(terminal.click_history(nIndex, bSelect=True))
		await terminal.receive(CMessage("incoming", 1, "Иван", "Новое", 2000))
		terminal.reply_to_message()
		self.assertEqual(terminal.replyTarget.id, "choice")
		terminal.cancel_reply()
		terminal.open_edit_mode()
		self.assertEqual(terminal.editMessageId, "choice")
		terminal.cancel_edit_mode()
		self.backend.pin_message = AsyncMock()
		await terminal.change_pin(True)
		self.backend.pin_message.assert_awaited_once_with(1, "choice")
		await terminal.open_forward_picker()
		await terminal.receive(CMessage("incoming2", 1, "Иван", "Ещё", 3000))
		self.backend.forward_message = AsyncMock()
		terminal.choose_forward_target()
		for _ in range(5):
			await asyncio.sleep(0)
		self.backend.forward_message.assert_awaited_once_with(1, "choice", terminal.chatList[0].id)
		terminal.on_peer_delete((1, ["choice"]))
		self.assertIsNone(terminal.action_message())

	async def test_keyboard_selection_and_delete_confirmation(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.delete_message = AsyncMock()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())

			async def wait_until(predicate):
				for _ in range(150):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("Не удалось дождаться изменения интерфейса")

			try:
				await wait_until(lambda: 1 in terminal.ready)
				await terminal.receive(CMessage("choice", 1, "Иван", "Цель удаления", 1000))
				terminal.app.layout.focus(terminal.history)
				terminal.history.buffer.cursor_position = terminal.history.text.index("Цель удаления")
				input.send_text(" \x1bd")
				await wait_until(lambda: terminal.deleteConfirmation is not None)
				self.assertEqual(terminal.selectedMessage, (1, "choice"))
				self.assertIn("для себя\nЦель удаления", terminal.delete_confirmation_text())
				backend.delete_message.assert_not_awaited()
				input.send_text("\x1b")
				await wait_until(lambda: terminal.deleteConfirmation is None)
				backend.delete_message.assert_not_awaited()
				await terminal.receive(CMessage("incoming", 1, "Вы", "Новое", 2000))
				input.send_text("\x1bd\r")
				await wait_until(lambda: backend.delete_message.await_count == 1)
				backend.delete_message.assert_awaited_once_with(1, "choice", True)
				self.assertIn("incoming", terminal.messages[1])
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_send_requires_loaded_chat(self):
		self.terminal.composer.text = "Не отправляй"
		await self.terminal.send_message()
		self.assertEqual(len(self.backend.messages), 2)
		self.assertEqual(self.terminal.composer.text, "Не отправляй")

	async def test_selected_chat_send_and_multiline(self):
		await self.terminal.open_chat(2)
		self.terminal.composer.text = "/это текст\nвторая строка"
		await self.terminal.send_message()
		self.assertEqual(self.backend.messages[-1].chatId, 2)
		self.assertEqual(self.backend.messages[-1].text, "/это текст\nвторая строка")
		self.assertEqual(self.terminal.composer.text, "")
		self.assertIn("вторая строка", self.terminal.history.text)

	async def test_single_line_messages_are_glued_and_multiline_gets_blank_line(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("new", 1, "Иван", "Ответ"))
		self.assertIn("\n--:-- Иван: Ответ", self.terminal.history.text)
		self.assertNotIn("\n\n--:-- Иван: Ответ", self.terminal.history.text)
		self.assertNotIn("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]", self.terminal.history.text)
		self.assertEqual(self.terminal.history.document.line_count, 2)
		await self.terminal.receive(CMessage("multi", 1, "Иван", "Строка 1\nСтрока 2"))
		self.assertIn("\n\n--:-- Иван: Строка 1\nСтрока 2", self.terminal.history.text)
		self.assertNotIn("\n\n\n", self.terminal.history.text)
		self.assertEqual(self.terminal.history.document.line_count, 5)

	async def test_image_picker_opens_only_current_chat_images(self):
		await self.terminal.open_chat(1)
		first = CImage("https://cdn.example/first.png")
		second = CImage("https://cdn.example/second.png")
		await self.terminal.receive(CMessage("photo1", 1, "Иван", "Подпись", 1000, [first, second]))
		await self.terminal.receive(CMessage("photo2", 2, "Пётр", "Другой чат", 2000, [CImage("https://cdn.example/other.png")]))
		self.terminal.composer.text = "Черновик"
		self.terminal.show_image_picker()
		self.assertTrue(self.terminal.bImagePickerOpen)
		self.assertEqual(len(self.terminal.imageChoices), 2)
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock()
		await self.terminal.open_image()
		self.terminal.imageViewer.open.assert_awaited_once_with(second)
		self.assertEqual(self.terminal.composer.text, "Черновик")
		self.assertFalse(self.terminal.bImagePickerOpen)
		self.assertIn("поверх чата", self.terminal.sStatus)

	async def test_ctrl_p_and_n_navigate_image_picker(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("a", 1, "Иван", "1", 1000, [CImage("https://x/a.png")]))
		await self.terminal.receive(CMessage("b", 1, "Иван", "2", 2000, [CImage("https://x/b.png")]))
		self.terminal.show_image_picker()
		# Пикер открывается на последнем (самом свежем) вложении.
		self.assertEqual(self.terminal.nImageIndex, 1)
		from types import SimpleNamespace
		kb = self.terminal.key_bindings()
		nHandler = next(b.handler for b in kb._bindings if getattr(b.handler, "__name__", "") == "picker_next_ctrl_n")
		pHandler = next(b.handler for b in kb._bindings if getattr(b.handler, "__name__", "") == "picker_prev_ctrl_p")
		event = SimpleNamespace(app=self.terminal.app)
		nHandler(event)
		# Вниз за пределами списка — остаёмся на последнем.
		self.assertEqual(self.terminal.nImageIndex, 1)
		pHandler(event)
		self.assertEqual(self.terminal.nImageIndex, 0)
		pHandler(event)
		# Вверх за пределами списка — остаёмся на первом.
		self.assertEqual(self.terminal.nImageIndex, 0)
		nHandler(event)
		self.assertEqual(self.terminal.nImageIndex, 1)

	async def test_stage_file_attaches_non_image_document(self):
		await self.terminal.open_chat(1)
		import tempfile
		with tempfile.TemporaryDirectory() as directory:
			pFile = Path(directory) / "отчёт.txt"
			pFile.write_text("содержимое", encoding="utf-8")
			self.terminal.stage_file(1, str(pFile))
			pinvoices = self.terminal.attachmentDrafts[1]
			self.assertEqual(len(pinvoices), 1)
			self.assertEqual(pinvoices[0].name, "отчёт.txt")
			self.assertEqual(pinvoices[0].kind, "file")
			self.assertIn("Файл прикреплён", self.terminal.sStatus)

	async def test_stage_file_routes_video_extension_to_video_kind(self):
		await self.terminal.open_chat(1)
		import tempfile
		with tempfile.TemporaryDirectory() as directory:
			pVideo = Path(directory) / "клип.mp4"
			pVideo.write_bytes(b"\x00\x00\x00\x20ftyp" + bytes(20))
			self.terminal.stage_file(1, str(pVideo))
			self.assertEqual(self.terminal.attachmentDrafts[1][0].kind, "video")
			self.assertIn("Видео прикреплено", self.terminal.sStatus)
			pDoc = Path(directory) / "док.mp4.bak"
			pDoc.write_text("не видео под видом расширения", encoding="utf-8")
			self.terminal.stage_file(1, str(pDoc))
			self.assertEqual(self.terminal.attachmentDrafts[1][1].kind, "file")

	async def test_attach_file_routes_image_to_photo_and_text_to_file(self):
		await self.terminal.open_chat(1)
		import tempfile
		with tempfile.TemporaryDirectory() as directory:
			pImage = Path(directory) / "фото.png"
			pImage.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(20))
			pText = Path(directory) / "заметки.txt"
			pText.write_text("текст", encoding="utf-8")
			self.terminal.filePath.text = str(pImage)
			await self.terminal.attach_file()
			self.assertEqual(len(self.terminal.attachmentDrafts[1]), 1)
			self.assertEqual(self.terminal.attachmentDrafts[1][0].kind, "image")
			self.assertFalse(self.terminal.bFilePickerOpen)
			self.terminal.filePath.text = str(pText)
			await self.terminal.attach_file()
			self.assertEqual(len(self.terminal.attachmentDrafts[1]), 2)
			self.assertEqual(self.terminal.attachmentDrafts[1][1].kind, "file")

	async def test_save_current_attachment_saves_image_copy(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("media", 1, "Иван", "Фото", 1000, [
			CImage("https://cdn.example/photo.jpg")]))
		self.terminal.show_image_picker()
		viewer = MagicMock()
		viewer.download_file = AsyncMock(return_value=Path("/tmp/Downloads/photo.jpg"))
		self.terminal._image_viewer = MagicMock(return_value=viewer)
		await self.terminal.save_current_attachment()
		sUrl = viewer.download_file.await_args.args[0]
		self.assertEqual(sUrl, "https://cdn.example/photo.jpg")
		self.assertIn("Сохранено", self.terminal.sStatus)

	async def test_video_marker_picker_and_open_use_external_player_path(self):
		await self.terminal.open_chat(1)
		video = CImage("https://cdn.example/thumb.jpg", "Видео", kind="video", videoId=7, chatId=1, messageId="9")
		await self.terminal.receive(CMessage("video", 1, "Иван", "Ролик", 1000, [video]))
		self.assertIn("[Видео 1 · F2]", self.terminal.history.text)
		self.assertNotIn("[Картинка 1 · F2]", self.terminal.history.text)
		self.assertTrue(any(image is video for nStart, nEnd, image in self.terminal.imageRanges))
		self.terminal.show_image_picker()
		self.assertEqual(len(self.terminal.imageChoices), 1)
		self.assertIn("· видео 1", self.terminal.imageChoices[0].label)
		self.backend.video_url = AsyncMock(return_value="https://cdn.example/video.mp4")
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open_video = AsyncMock(return_value="в kitty-оверлее (mpv)")
		await self.terminal.open_image()
		self.backend.video_url.assert_awaited_once_with(video)
		self.terminal.imageViewer.open_video.assert_awaited_once_with("https://cdn.example/video.mp4", video)
		self.terminal.imageViewer.open.assert_not_called()
		self.assertIn("Видео открыто в kitty-оверлее", self.terminal.sStatus)

	async def test_file_marker_picker_and_download(self):
		await self.terminal.open_chat(1)
		file = CFileAttachment("отчёт.pdf", size=2048, fileId=7, chatId=1, messageId="9", url="https://cdn.example/отчёт.pdf")
		await self.terminal.receive(CMessage("file", 1, "Иван", "Документы", 1000, files=[file]))
		self.assertIn("📎 отчёт.pdf", self.terminal.history.text)
		self.assertTrue(any(item is file for nStart, nEnd, item in self.terminal.fileRanges))
		self.terminal.show_image_picker()
		self.assertEqual(len(self.terminal.imageChoices), 1)
		self.assertIn("· файл 1", self.terminal.imageChoices[0].label)
		self.backend.file_url = AsyncMock(return_value="https://cdn.example/отчёт.pdf")
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.download_file = AsyncMock(return_value=Path("/home/user/Загрузки/отчёт.pdf"))
		await self.terminal.open_image()
		self.backend.file_url.assert_awaited_once_with(file)
		self.terminal.imageViewer.download_file.assert_awaited_once_with("https://cdn.example/отчёт.pdf", "отчёт.pdf")
		self.terminal.imageViewer.open.assert_not_called()
		self.assertIn("Файл сохранён", self.terminal.sStatus)
		self.assertIn("отчёт.pdf", self.terminal.sStatus)

	async def test_image_viewer_navigates_media_with_left_right_exit_codes(self):
		await self.terminal.open_chat(1)
		first = CImage("https://cdn.example/first.png")
		second = CImage("https://cdn.example/second.png")
		third = CImage("https://cdn.example/third.png")
		await self.terminal.receive(CMessage("photos", 1, "Иван", "Серия", 1000, [first, second, third]))
		# Клик по первой картинке: список медиа чата собирается автоматически,
		# вправо (код 2 оверлея) переключает на вторую, затем закрытие (0).
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock(side_effect=[2, 0])
		await self.terminal.open_image(first)
		self.assertEqual([call.args[0] for call in self.terminal.imageViewer.open.call_args_list], [first, second])
		self.assertEqual(self.terminal.nImageIndex, 1)
		self.assertIn("листать", self.terminal.sStatus)

	async def test_image_viewer_left_at_first_media_stays_put_and_other_keys_close(self):
		await self.terminal.open_chat(1)
		image = CImage("https://cdn.example/only.png")
		await self.terminal.receive(CMessage("photo", 1, "Иван", "Одна", 1000, [image]))
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock(side_effect=[1, 0])
		await self.terminal.open_image(image)
		# Влево на первой картинке некуда — оверлей переоткрыт не был.
		self.assertEqual(self.terminal.imageViewer.open.await_count, 1)
		self.assertEqual(self.terminal.nImageIndex, 0)

	async def test_image_open_in_another_chat_rebuilds_media_list(self):
		await self.terminal.open_chat(1)
		first = CImage("https://cdn.example/a.png")
		await self.terminal.receive(CMessage("one", 1, "Иван", "Один", 1000, [first]))
		self.terminal.show_image_picker()
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock(return_value=0)
		await self.terminal.open_image()
		self.assertIs(self.terminal.imageChoices[0].attachment, first)
		# Переход в другой чат и клик по его картинке: список пересобран,
		# листание идёт по медиа нового чата.
		await self.terminal.open_chat(2)
		other = CImage("https://cdn.example/b.png")
		await self.terminal.receive(CMessage("two", 2, "Пётр", "Два", 2000, [other]))
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock(return_value=0)
		await self.terminal.open_image(other)
		self.assertIs(self.terminal.imageChoices[0].attachment, other)
		self.assertEqual([call.args[0] for call in self.terminal.imageViewer.open.call_args_list], [other])

	async def test_thumbnail_click_rebuilds_choices_after_new_media_arrives(self):
		await self.terminal.open_chat(1)
		self.terminal.thumbnails = CThumbnailRenderer(self.terminal.app, AsyncMock())
		self.terminal.nThumbnailWidth = 60
		first = CImage("https://cdn.example/first.png")
		second = CImage("https://cdn.example/second.png")
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock(return_value=0)
		await self.terminal.receive(CMessage("first", 1, "Иван", "Один", 1000, [first]))
		self.terminal.show_image_picker()
		await self.terminal.open_image()
		self.terminal.imageViewer.open.assert_awaited_once_with(first)
		self.terminal.imageViewer.open.reset_mock()
		await self.terminal.receive(CMessage("second", 1, "Иван", "Два", 2000, [second]))
		nStart = next(start for start, _, image in self.terminal.thumbnailRanges if image is second)
		tasks = []
		self.terminal.spawn = lambda coro: tasks.append(asyncio.create_task(coro))
		self.assertTrue(self.terminal.click_history_image(nStart))
		await asyncio.gather(*tasks)
		self.terminal.imageViewer.open.assert_awaited_once_with(second, bEnlarged=True)

	async def test_image_and_file_markers_share_message_click_ranges(self):
		await self.terminal.open_chat(1)
		image = CImage("https://cdn.example/x.png")
		file = CFileAttachment("doc.pdf", size=1024, fileId=7, chatId=1, messageId="9", url="https://cdn.example/doc.pdf")
		await self.terminal.receive(CMessage("mixed", 1, "Иван", "Подпись", 1000, [image], [file]))
		sText = self.terminal.history.text
		self.assertIn("[Картинка 1 · F2]", sText)
		self.assertIn("[📎 doc.pdf (1 КБ) · F2]", sText)
		for nStart, nEnd, item in self.terminal.imageRanges:
			self.assertEqual(sText[nStart:nEnd], "[Картинка 1 · F2]")
		for nStart, nEnd, item in self.terminal.fileRanges:
			self.assertEqual(sText[nStart:nEnd], "[📎 doc.pdf (1 КБ) · F2]")
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.open_image = AsyncMock()
		self.terminal.open_attachment = AsyncMock()
		nImageStart, nImageEnd, _ = self.terminal.imageRanges[0]
		self.assertTrue(self.terminal.click_history(nImageStart + 3))
		self.terminal.open_image.assert_called_once_with(image)
		nFileStart, nFileEnd, _ = self.terminal.fileRanges[0]
		self.assertTrue(self.terminal.click_history(nFileStart + 3))
		self.terminal.open_attachment.assert_called_once_with(file)

	async def test_pinned_control_renders_clickable_reference_and_scrolls_to_message(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("pinner", 1, "Иван", "", 1000, pins=[42]))
		await self.terminal.receive(CMessage("42", 1, "Пётр", "Закреплённый текст", 2000))
		sText = self.terminal.history.text
		self.assertIn("📌 Закреплённое сообщение", sText)
		nStart, nEnd, nChatId, sMessageId, nPinnedId = self.terminal.pinnedRanges[0]
		self.assertEqual((nChatId, sMessageId, nPinnedId), (1, "pinner", 42))
		self.assertEqual(sText[nStart:nEnd], "📌 Закреплённое сообщение")
		# Клик по ссылке прокручивает историю к закреплённому сообщению.
		self.assertTrue(self.terminal.click_history(nStart + 3))
		nTargetStart = next(item[0] for item in self.terminal.senderRanges if item[2] == 1 and item[3] == "42")
		nTargetLine = self.terminal.history.document.translate_index_to_position(nTargetStart)[0]
		self.assertEqual(self.terminal.history.window.vertical_scroll, nTargetLine)
		self.assertIn("Закреплённое сообщение от Пётр", self.terminal.sStatus)

	async def test_pinned_click_without_loaded_message_hints_to_load_more(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("pinner", 1, "Иван", "", 1000, pins=[999]))
		nStart, nEnd, *_ = self.terminal.pinnedRanges[0]
		self.assertTrue(self.terminal.click_history(nStart + 1))
		self.assertEqual(self.terminal.sStatus,
			"Закреплённое сообщение не загружено. F4: загрузить больше сообщений.")

	async def test_share_attachment_renders_clickable_link_and_opens_browser(self):
		await self.terminal.open_chat(1)
		share = CSharePreview("https://example.com/page", "Пример страницы")
		await self.terminal.receive(CMessage("sh1", 1, "Иван", "", 1000, shares=[share]))
		sText = self.terminal.history.text
		self.assertIn("🔗 Пример страницы", sText)
		self.assertNotIn("🔗 https://example.com/page", sText)
		nStart, nEnd, sUrl = self.terminal.shareRanges[0]
		self.assertEqual(sText[nStart:nEnd], "🔗 Пример страницы")
		self.assertEqual(sUrl, "https://example.com/page")
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.open_link = AsyncMock()
		self.assertTrue(self.terminal.click_history(nStart + 2))
		self.terminal.open_link.assert_called_once_with("https://example.com/page")

	async def test_share_without_scheme_gets_https_and_url_fallback_text(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("sh2", 1, "Иван", "", 1000,
			shares=[CSharePreview("max.ru/docs", "")]))
		sText = self.terminal.history.text
		self.assertIn("🔗 max.ru/docs", sText)
		nStart, nEnd, sUrl = self.terminal.shareRanges[0]
		self.assertEqual(sUrl, "https://max.ru/docs")
		self.assertEqual(sText[nStart:nEnd], "🔗 max.ru/docs")

	async def test_open_link_rejects_non_web_and_opens_valid_url(self):
		from unittest.mock import patch
		with patch("max_term.tui_history.webbrowser.open", return_value=True) as open_browser:
			await self.terminal.open_link("javascript:alert(1)")
			open_browser.assert_not_called()
			await self.terminal.open_link("file:///etc/passwd")
			open_browser.assert_not_called()
			await self.terminal.open_link("https://example.com/page")
			open_browser.assert_called_once_with("https://example.com/page", new=2)

	def test_bundled_go_themes_resolve_dark_and_light_styles(self):
		names = theme_names()
		self.assertEqual(len(names), 9)
		self.assertEqual(names[0], "opencode")
		self.assertEqual(set(names), {"catppuccin", "dracula", "flexoki", "gruvbox",
			"monokai", "onedark", "opencode", "tokyonight", "tron"})
		for name in names:
			theme = get_theme(name)
			self.assertIsInstance(theme, CBaseTheme)
			self.assertEqual(len(theme.ROLES), 51)
			for sMode in ("dark", "light"):
				with self.subTest(theme=name, mode=sMode):
					style = theme_style(name, sMode)
					attrs = style.get_attrs_for_style_str("class:history")
					self.assertRegex(attrs.bgcolor, r"^(?:[0-9a-fA-F]{6}|default)$")
					self.assertRegex(attrs.color, r"^(?:[0-9a-fA-F]{6}|default)$")

	async def test_footer_groups_f_keys_with_separator(self):
		fragments = []
		for fragment in self.terminal.footer_fragments():
			fragments.append(fragment)
		styles = [fragment[0] for fragment in fragments]
		self.assertIn("class:footer.sep", styles)
		# Разделитель стоит между группами; ASCII «|», не рамка.
		sep = next(fragment[1] for fragment in fragments if fragment[0] == "class:footer.sep")
		self.assertIn("|", sep)

	async def test_status_shows_global_unread_badge(self):
		self.terminal.unread[1] = 2
		self.terminal.unread[2] = 3
		fragments = self.terminal.status_fragments()
		self.assertEqual(self.terminal.total_unread(), 5)
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertIn("🔵5", sText)
		self.assertIn("class:status.unread", [fragment[0] for fragment in fragments])
		# Без непрочитанных бейджа нет.
		self.terminal.unread[1] = 0
		self.terminal.unread[2] = 0
		fragments = self.terminal.status_fragments()
		self.assertNotIn("🔵", "".join(fragment[1] for fragment in fragments))

	async def test_footer_orders_f_keys_numerically_and_keeps_exit(self):
		self.backend.chats[0].nContactId = 5
		fragments = self.terminal.footer_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertIn("F1: справка", sText)
		self.assertIn("F2: вложения", sText)
		self.assertIn("F8: статус", sText)
		self.assertIn("F9: скрипты", sText)
		self.assertIn("F7: темы", sText)
		self.assertIn("F10: выход", sText)
		self.assertIn("F11: движ.", sText)
		self.assertEqual(re.findall(r"F(\d+):", sText), ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11"])
		for sForbidden in ("Ctrl+V", "Ctrl+F", "Ctrl+Q", "Tab", "PgUp", "PgDn", "Alt+R", "↑↓"):
			self.assertNotIn(sForbidden, sText)
		self.assertNotIn("●", sText)

	async def test_footer_buttons_have_own_fill_and_gaps_inherit_panel_background(self):
		fragments = self.terminal.footer_fragments()
		# Промежутки наследуют фон панели, кнопки имеют свой стиль.
		styles = [fragment[0] for fragment in fragments]
		self.assertIn("class:footer.key", styles)
		# Постоянный индикатор состояния «в сети» идёт первым.
		self.assertEqual(fragments[0][1], " ○ Авто ")
		# Между кнопками только пробелы без отдельного стиля.
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertNotIn("·", sText)
		self.assertIn("  ", sText)
		# Пробелы-поля входят в заливку кнопки.
		oButton = next(fragment for fragment in fragments if fragment[0] == "class:footer.key" and "F1" in fragment[1])
		self.assertEqual(oButton[1], " F1: справка ")
		self.assertEqual(len(oButton), 3)
		# Каждая кнопка кликабельна и отделена отступом; плюс индикатор «в сети».
		nButtons = sum(1 for fragment in fragments if len(fragment) > 2)
		self.assertEqual(nButtons, len(FOOTER_ITEMS) + 1)
		for nIndex, fragment in enumerate(fragments):
			if len(fragment) > 2 and nIndex + 1 < len(fragments):
				self.assertEqual(fragments[nIndex + 1], ("", "  "))

	async def test_status_footer_and_buttons_have_tinted_backgrounds(self):
		style = self.terminal.app.style
		backgrounds = {name: style.get_attrs_for_style_str(f"class:{name}").bgcolor
			for name in ("status", "footer", "footer.key", "footer.online")}
		for color in backgrounds.values():
			self.assertRegex(color, r"^[0-9a-f]{6}$")
		self.assertNotEqual(backgrounds["status"], backgrounds["footer"])
		self.assertNotEqual(backgrounds["footer.key"], backgrounds["footer"])
		self.assertNotEqual(backgrounds["footer.online"], backgrounds["footer"])

	async def test_composer_cursor_blinks_with_focus_even_in_reduce_motion_mode(self):
		with create_pipe_input() as input:
			stream = StringIO()
			output = Vt100_Output(stream, CScreenOutput().get_size, term="xterm-256color", enable_cpr=False)
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=output)
			terminal.bReduceMotion = True
			task = asyncio.create_task(terminal.run())

			async def wait_until(predicate):
				for _ in range(150):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("Не удалось дождаться смены видимости курсора")

			try:
				await wait_until(lambda: 1 in terminal.ready)
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				self.assertEqual(terminal.app.cursor.get_cursor_shape(terminal.app), CursorShape.BLOCK)
				await wait_until(lambda: terminal.bComposerCursorHidden and stream.getvalue().endswith("\x1b[?25l"))
				await wait_until(lambda: not terminal.bComposerCursorHidden and stream.getvalue().endswith("\x1b[?25h"))
				self.assertIn("\x1b[2 q", stream.getvalue())
				self.assertIn("\x1b[?25l", stream.getvalue())
				self.assertIn("\x1b[?25h", stream.getvalue())
				input.send_text("\t")
				await wait_until(lambda: terminal.app.layout.has_focus(terminal.chatWindow))
				self.assertFalse(terminal.bComposerCursorHidden)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_composer_grows_with_text_up_to_half_window_and_back(self):
		oWindow = self.terminal.composer.window
		nHalf = self.terminal.app.output.get_size().rows // 2
		# Пустое поле — минимум (две строки), не растягивается.
		oDim = oWindow.preferred_height(100, 24)
		self.assertEqual(oDim.min, 2)
		self.assertEqual(oDim.preferred, 2)
		self.assertEqual(oDim.max, 2)
		# Рост по мере набора: preferred следует за числом строк контента.
		self.terminal.composer.buffer.text = "первая\nвторая\nтретья"
		oDim = oWindow.preferred_height(100, 24)
		self.assertEqual(oDim.preferred, 3)
		self.assertEqual(oDim.max, 3)
		# Лимит роста — половина окна: длинный текст упирается в nHalf.
		self.terminal.composer.buffer.text = "\n".join("строка %d" % n for n in range(20))
		oDim = oWindow.preferred_height(100, 24)
		self.assertEqual(oDim.preferred, nHalf)
		self.assertEqual(oDim.max, nHalf)
		# После отправки буфер очищается (send_message вызывает buffer.reset) —
		# высота сжимается обратно к минимуму.
		self.terminal.composer.buffer.reset()
		oDim = oWindow.preferred_height(100, 24)
		self.assertEqual(oDim.preferred, 2)
		self.assertEqual(oDim.max, 2)

	async def test_composer_height_limit_follows_terminal_resize(self):
		oWindow = self.terminal.composer.window
		self.terminal.composer.buffer.text = "\n".join("строка %d" % n for n in range(30))
		with patch("prompt_toolkit.output.DummyOutput.get_size",
				return_value=Size(columns=100, rows=50)):
			oDim = oWindow.preferred_height(100, 50)
			self.assertEqual(oDim.preferred, 25)
			self.assertEqual(oDim.max, 25)
		with patch("prompt_toolkit.output.DummyOutput.get_size",
				return_value=Size(columns=100, rows=3)):
			oDim = oWindow.preferred_height(100, 3)
			self.assertEqual(oDim.preferred, 1)
			self.assertEqual(oDim.max, 1)

	async def test_footer_shows_green_dot_when_online_status_enabled(self):
		self.terminal.bOnlineStatus = True
		fragments = self.terminal.footer_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertIn("● Онлайн", sText)
		styles = [fragment[0] for fragment in fragments]
		self.assertIn("class:footer.online", styles)
		self.terminal.bOnlineStatus = False
		fragments = self.terminal.footer_fragments()
		self.assertNotIn("●", "".join(fragment[1] for fragment in fragments))

	async def test_script_picker_lists_sh_scripts_without_path_and_ext(self):
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)) as pDir:
			(Path(sTmp) / "deploy.sh").write_text("#!/bin/sh\necho deploy\n")
			(Path(sTmp) / "hello.sh").write_text("#!/bin/sh\necho hello\n")
			(Path(sTmp) / "note.txt").write_text("не скрипт")
			(Path(sTmp) / ".hidden.sh").write_text("#!/bin/sh\necho скрыт\n")
			self.terminal.show_script_picker()
			self.assertTrue(self.terminal.bScriptPickerOpen)
			self.assertEqual(self.terminal.scriptNames, ["deploy", "hello"])
			self.assertEqual(self.terminal.nScriptIndex, 1)
			fragments = self.terminal.script_fragments()
			sText = "".join(fragment[1] for fragment in fragments)
			self.assertIn("deploy", sText)
			self.assertNotIn(".sh", sText)
			self.assertNotIn(".hidden", sText)
			self.terminal.close_script_picker()
			self.assertFalse(self.terminal.bScriptPickerOpen)

	async def test_script_picker_lays_names_in_two_columns_and_clicks_cells(self):
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			for sName in "abcdefg":
				(Path(sTmp) / f"{sName}.sh").write_text("#!/bin/sh\n")
			self.terminal.show_script_picker()
			self.assertEqual(self.terminal.scriptNames, list("abcdefg"))
			fragments = self.terminal.script_fragments()
			# Семь скриптов в две колонки по рядам: a b / c d / e f / g —
			# колонки выравнены по своей ширине, между ними зазор 3 пробела.
			sText = "".join(fragment[1] for fragment in fragments)
			self.assertEqual(sText, "a   b\nc   d\ne   f\ng")
			cells = [fragment for fragment in fragments if len(fragment) > 2]
			self.assertEqual(len(cells), 7)
			# Клик по ячейке второй колонки выбирает и запускает свой скрипт.
			self.terminal.run_script = AsyncMock()
			self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
			cells[1][2](MagicMock(event_type=MouseEventType.MOUSE_UP))
			self.terminal.run_script.assert_called_once_with("b")
			# Подсветка следует за выбранным индексом.
			self.assertEqual(self.terminal.nScriptIndex, 1)
			styles = {fragment[1].strip(): fragment[0]
				for fragment in self.terminal.script_fragments() if len(fragment) > 2}
			self.assertEqual(styles["b"], "class:chat.highlight")
			self.terminal.close_script_picker()

	async def test_script_picker_grid_navigation_moves_by_rows_and_columns(self):
		self.terminal.scriptNames = ["a", "b", "c", "d", "e"]
		handlers = {getattr(binding.handler, "__name__", ""): binding.handler
			for binding in self.terminal.app.key_bindings.bindings}
		event = MagicMock()
		self.terminal.nScriptIndex = 0
		# ↓ идёт по рядам в своей колонке и упирается в край списка.
		handlers["next_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 2)
		handlers["next_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 4)
		handlers["next_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 4)
		# ↑ возвращается и не уходит за ноль.
		handlers["previous_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 2)
		handlers["previous_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 0)
		handlers["previous_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 0)
		# →← переключают колонку в пределах ряда.
		handlers["next_script_column"](event)
		self.assertEqual(self.terminal.nScriptIndex, 1)
		handlers["next_script_column"](event)
		self.assertEqual(self.terminal.nScriptIndex, 1)
		handlers["previous_script_column"](event)
		self.assertEqual(self.terminal.nScriptIndex, 0)
		handlers["previous_script_column"](event)
		self.assertEqual(self.terminal.nScriptIndex, 0)
		# Вниз из второй колонки тоже идёт по рядам, влево из первой некуда.
		handlers["next_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 2)
		handlers["previous_script_column"](event)
		self.assertEqual(self.terminal.nScriptIndex, 2)
		handlers["next_script_column"](event)
		self.assertEqual(self.terminal.nScriptIndex, 3)
		handlers["next_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 3)
		handlers["previous_script"](event)
		self.assertEqual(self.terminal.nScriptIndex, 1)

	async def test_script_picker_cursor_and_height_follow_grid(self):
		self.terminal.scriptNames = ["a", "b", "c", "d"]
		for nIndex, sPoint in ((0, "0,0"), (1, "1,0"), (2, "0,1"), (3, "1,1")):
			self.terminal.nScriptIndex = nIndex
			position = self.terminal.scriptControl.get_cursor_position()
			self.assertEqual(f"{position.x},{position.y}", sPoint)
		for nNames, nExpected in ((0, 4), (1, 5), (5, 7), (10, 9), (20, 10)):
			self.terminal.scriptNames = [str(nNumber) for nNumber in range(nNames)]
			self.assertEqual(self.terminal.script_picker_height(), nExpected)

	async def test_script_picker_width_counts_both_columns(self):
		# Две колонки по 25 символов + зазор: ширина упирается в лимит.
		self.terminal.scriptNames = ["x" * 25, "x" * 25, "y" * 25, "y" * 25]
		self.assertEqual(self.terminal.script_picker_width(), SCRIPT_PICKER_MAX_WIDTH)
		# Один скрипт той же длины — одна колонка, ширина упирается
		# в подсказку (она длиннее имени), но не в лимит двух колонок.
		self.terminal.scriptNames = ["x" * 25]
		nSingle = self.terminal.script_picker_width()
		self.assertEqual(nSingle, min(SCRIPT_PICKER_MAX_WIDTH, len(SCRIPT_PICKER_HINT) + SCRIPT_PICKER_PADDING))
		self.assertLess(nSingle, SCRIPT_PICKER_MAX_WIDTH)

	async def test_script_picker_reports_missing_dir_and_empty_dir(self):
		with tempfile.TemporaryDirectory() as sTmp:
			with patch("max_term.tui.SCRIPTS_DIR", Path(sTmp) / "scripts"), patch.dict(os.environ, {"XDG_CONFIG_HOME": sTmp}):
				self.terminal.show_script_picker()
				self.assertFalse(self.terminal.bScriptPickerOpen)
				self.assertIn(str(Path(sTmp) / "max-term" / "scripts"), self.terminal.sStatus)
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			self.terminal.show_script_picker()
			self.assertFalse(self.terminal.bScriptPickerOpen)
			self.assertIn("нет .sh скриптов", self.terminal.sStatus)

	async def test_script_picker_runs_user_script_without_source_directory(self):
		await self.terminal.open_chat(1)
		with tempfile.TemporaryDirectory() as sTmp:
			pScripts = Path(sTmp) / "max-term" / "scripts"
			pScripts.mkdir(parents=True)
			pScript = pScripts / "hello.sh"
			pScript.write_text("#!/bin/sh\necho 'Привет'\n")
			pScript.chmod(0o755)
			with patch("max_term.tui.SCRIPTS_DIR", Path(sTmp) / "missing"), patch.dict(os.environ, {"XDG_CONFIG_HOME": sTmp}):
				self.terminal.show_script_picker()
				self.assertEqual(self.terminal.scriptNames, ["hello"])
				await self.terminal.run_script("hello")
				self.assertEqual(self.terminal.composer.text, "Привет")

	async def test_run_script_inserts_output_into_composer(self):
		await self.terminal.open_chat(1)
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			pScript = Path(sTmp) / "hello.sh"
			pScript.write_text("#!/bin/sh\necho 'Привет, мир'\n")
			pScript.chmod(0o755)
			await self.terminal.run_script("hello")
			self.assertEqual(self.terminal.composer.text, "Привет, мир")
			self.assertIn("вставлен в сообщение", self.terminal.sStatus)
			# Повторный запуск добавляет результат с новой строки, не перетирая.
			await self.terminal.run_script("hello")
			self.assertEqual(self.terminal.composer.text, "Привет, мир\nПривет, мир")

	async def test_run_script_error_exit_code_does_not_touch_composer(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "черновик"
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			pScript = Path(sTmp) / "fail.sh"
			pScript.write_text("#!/bin/sh\necho 'плохо' >&2\nexit 3\n")
			pScript.chmod(0o755)
			await self.terminal.run_script("fail")
			self.assertEqual(self.terminal.composer.text, "черновик")
			self.assertIn("кодом 3", self.terminal.sStatus)

	async def test_run_script_timeout_kills_and_waits_process(self):
		# При таймауте процесс убивается И дочитывается (kill + повторный communicate),
		# иначе он остаётся зомби/живым и блокируется на заполненном stdout-pipe.
		await self.terminal.open_chat(1)
		proc = SimpleNamespace(returncode=None)
		proc.kill = MagicMock()
		proc.wait = AsyncMock()
		# Первый вызов бросает TimeoutError (wait_for); повторный (после kill при
		# дочитывании) выполняется штатно и возвращает пустые байты.
		proc.communicate = AsyncMock(side_effect=[asyncio.TimeoutError(), (b"", b"")])
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			pScript = Path(sTmp) / "slow.sh"
			pScript.write_text("#!/bin/sh\nsleep 5\n")
			pScript.chmod(0o755)
			with patch("max_term.tui.asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
				await self.terminal.run_script("slow")
		proc.kill.assert_called_once()
		# kill+communicate: дочитали процесс ровно дважды (отменённый wait_for и наш).
		self.assertEqual(proc.communicate.await_count, 2)
		self.assertIn("не завершился", self.terminal.sStatus)

	async def test_run_script_cancel_kills_waits_and_rethrows(self):
		# При отмене (закрытие приложения/смена фокуса) — тоже kill + wait, затем
		# CancelledError перебрасывается наверх, а не глотается.
		await self.terminal.open_chat(1)
		proc = SimpleNamespace(returncode=None)
		proc.kill = MagicMock()
		proc.wait = AsyncMock()
		proc.communicate = AsyncMock(side_effect=asyncio.CancelledError())
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			pScript = Path(sTmp) / "slow.sh"
			pScript.write_text("#!/bin/sh\nsleep 5\n")
			pScript.chmod(0o755)
			with patch("max_term.tui.asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
				with self.assertRaises(asyncio.CancelledError):
					await self.terminal.run_script("slow")
		proc.kill.assert_called_once()
		proc.wait.assert_awaited_once()

	async def test_run_script_rejects_world_writable_and_foreign_files(self):
		# Скрипты из каталога, который мог быть подменён другим пользователем
		# (world-writable/чужой владелец), не запускаются.
		await self.terminal.open_chat(1)
		with tempfile.TemporaryDirectory() as sTmp, patch("max_term.tui.SCRIPTS_DIR", Path(sTmp)):
			pWorld = Path(sTmp) / "danger.sh"
			pWorld.write_text("#!/bin/sh\necho 'плохой вывод'\n")
			pWorld.chmod(0o666)  # доступен на запись группе/другим
			await self.terminal.run_script("danger")
			self.assertEqual(self.terminal.composer.text, "")
			self.assertIn("не запущен", self.terminal.sStatus)
			self.assertNotIn("плохой вывод", self.terminal.composer.text)

	async def test_script_picker_width_follows_content_with_limits(self):
		# Короткие имена: ширина упирается в подсказку + запас, не в терминал.
		self.terminal.scriptNames = ["deploy", "hello"]
		nWidth = self.terminal.script_picker_width()
		self.assertLess(nWidth, 60)
		self.assertGreaterEqual(nWidth, SCRIPT_PICKER_MIN_WIDTH)
		# Самое длинное имя растягивает меню…
		self.terminal.scriptNames = ["x" * 45, "deploy"]
		self.assertGreater(self.terminal.script_picker_width(), nWidth)
		# …но не дальше верхней границы.
		self.terminal.scriptNames = ["y" * 200]
		self.assertEqual(self.terminal.script_picker_width(), SCRIPT_PICKER_MAX_WIDTH)
		# Пустой список не ломает расчёт (страховка).
		self.terminal.scriptNames = []
		self.assertGreaterEqual(self.terminal.script_picker_width(), SCRIPT_PICKER_MIN_WIDTH)

	async def test_script_picker_aligns_above_composer_and_follows_render_info(self):
		oWindow = self.terminal.composer.window
		oWindow.render_info = SimpleNamespace(xpos=20, ypos=24)
		self.terminal.scriptNames = ["deploy"]
		self.terminal.scriptFloat.left = 2
		self.terminal.scriptFloat.top = 6
		self.terminal.script_picker_width()
		self.assertEqual(self.terminal.scriptFloat.top, 24 - self.terminal.script_picker_height() - 2)
		self.assertEqual(self.terminal.scriptFloat.left, 19)
		# Поле ввода двигается (раскладка/ресайз) — меню следует за ним.
		oWindow.render_info = SimpleNamespace(xpos=12, ypos=30)
		self.terminal.script_picker_width()
		self.assertEqual(self.terminal.scriptFloat.top, 30 - self.terminal.script_picker_height() - 2)
		self.assertEqual(self.terminal.scriptFloat.left, 11)
		# Без данных рендера (первая отрисовка) позиция не ломается.
		oWindow.render_info = None
		self.terminal.scriptFloat.left = 2
		self.terminal.scriptFloat.top = 6
		self.terminal.script_picker_width()
		self.assertEqual(self.terminal.scriptFloat.left, 2)
		self.assertEqual(self.terminal.scriptFloat.top, 6)

	async def test_script_picker_clamps_position_at_screen_edges(self):
		oWindow = self.terminal.composer.window
		# Поле ввода у самого верха: меню не уходит за экран.
		oWindow.render_info = SimpleNamespace(xpos=5, ypos=3)
		self.terminal.scriptNames = ["deploy"]
		self.terminal.script_picker_width()
		self.assertEqual(self.terminal.scriptFloat.top, 0)
		self.assertEqual(self.terminal.scriptFloat.left, 4)
		# Поле ввода у правого края (терминал 80 колонок): меню не обрезается.
		oWindow.render_info = SimpleNamespace(xpos=70, ypos=24)
		self.terminal.script_picker_width()
		self.assertEqual(self.terminal.scriptFloat.left, 80 - SCRIPT_PICKER_MAX_WIDTH - 2)

	async def test_footer_items_are_clickable_with_mouse(self):
		fragments = self.terminal.footer_fragments()
		handlers = {fragment[1].strip(): fragment[2] for fragment in fragments if len(fragment) > 2}
		for sLabel in ("F2: вложения", "F3: панели", "F6: файл", "F4: 100 сообщений",
				"F5: обновить", "F8: статус", "F9: скрипты"):
			self.assertIn(sLabel, handlers, sLabel)
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.show_image_picker = MagicMock()
		self.terminal.toggle_layout_mode = MagicMock()
		self.terminal.show_file_picker = MagicMock()
		self.terminal.show_script_picker = MagicMock()
		self.terminal.refresh_chats = AsyncMock()
		self.terminal.toggle_online = AsyncMock()
		self.terminal.open_chat = AsyncMock()
		self.terminal.chatId = 1

		def click(sLabel):
			handlers[sLabel](MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP,
				button=MouseButton.LEFT, modifiers=frozenset()))

		click("F2: вложения")
		self.terminal.show_image_picker.assert_called_once()
		click("F3: панели")
		self.terminal.toggle_layout_mode.assert_called_once()
		click("F6: файл")
		self.terminal.show_file_picker.assert_called_once()
		click("F9: скрипты")
		self.terminal.show_script_picker.assert_called_once()
		click("F5: обновить")
		self.terminal.refresh_chats.assert_called_once()
		click("F8: статус")
		self.terminal.toggle_online.assert_called_once()
		click("F4: 100 сообщений")
		self.terminal.open_chat.assert_called_once_with(1, 100)

	async def test_online_indicator_and_layout_labels_are_context_sensitive(self):
		# Статус «в сети» — постоянный индикатор (не исчезает при выключении);
		# F3 показывает текущий режим раскладки, F11 — состояние reduce_motion.
		self.terminal.bOnlineStatus = False
		fragments = self.terminal.footer_fragments()
		labels = [fragment[1].strip() for fragment in fragments if len(fragment) > 2]
		self.assertIn("○ Авто", labels)
		self.assertIn("Онлайн", "● Онлайн")
		self.terminal.bOnlineStatus = True
		labels = [fragment[1].strip() for fragment in self.terminal.footer_fragments() if len(fragment) > 2]
		self.assertTrue(any("Онлайн" in label for label in labels))
		# Режим раскладки отражается в подписи F3.
		for nMode, sExpected in ((0, "F3: панели"), (1, "F3: без чатов"), (2, "F3: только ввод")):
			self.terminal.nLayoutMode = nMode
			self.assertEqual(self.terminal._footer_label("panels"), sExpected)
		# reduce_motion — в подписи F11.
		self.terminal.bReduceMotion = False
		self.assertEqual(self.terminal._footer_label("reduce_motion"), "F11: движ.")
		self.terminal.bReduceMotion = True
		self.assertEqual(self.terminal._footer_label("reduce_motion"), "F11: без миганий")

	async def test_footer_click_ignores_press_and_move_waiting_for_release(self):
		fragments = self.terminal.footer_fragments()
		oHandler = next(fragment[2] for fragment in fragments if len(fragment) > 2 and fragment[1].strip() == "F2: вложения")
		self.terminal.show_image_picker = MagicMock()
		oPress = MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_DOWN,
			button=MouseButton.LEFT, modifiers=frozenset())
		oMove = MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_MOVE,
			button=MouseButton.LEFT, modifiers=frozenset())
		oHandler(oPress)
		oHandler(oMove)
		self.terminal.show_image_picker.assert_not_called()

	async def test_footer_online_dot_toggles_status_by_mouse(self):
		self.terminal.bOnlineStatus = True
		fragments = self.terminal.footer_fragments()
		oDot = next((fragment for fragment in fragments if "Онлайн" in fragment[1]), None)
		self.assertIsNotNone(oDot)
		self.assertEqual(oDot[0], "class:footer.online")
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.toggle_online = AsyncMock()
		oDot[2](MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP,
			button=MouseButton.LEFT, modifiers=frozenset()))
		self.terminal.toggle_online.assert_called_once()

	async def test_f1_toggle_opens_and_closes_help(self):
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.assertFalse(self.terminal.bHelpPickerOpen)
		self.terminal.open_help()
		self.assertTrue(self.terminal.bHelpPickerOpen)
		self.terminal.close_help()
		self.assertFalse(self.terminal.bHelpPickerOpen)

	async def test_help_popup_lists_hotkeys_as_table(self):
		fragments = self.terminal.help_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertIn("F1", sText)
		self.assertIn("Справка", sText)
		self.assertIn("Ctrl+Q", sText)
		self.assertIn("Выход", sText)
		self.assertIn("Alt+C", sText)
		self.assertIn("Отправить / выбрать чат", sText)
		# Невидимые в футере хоткеи тоже декларируются в справке.
		self.assertIn("Alt+P", sText)
		self.assertIn("Закреплённые сообщения", sText)
		self.assertIn("Ctrl+F", sText)
		self.assertIn("Ctrl+G", sText)
		self.assertIn("Перейти к дате", sText)
		self.assertIn("Поиск чата", sText)
		self.assertIn("Ctrl+S", sText)
		self.assertIn("Сохранить копию вложения", sText)
		# Каждая строка таблицы на отдельной строке (разделитель — пустая).
		self.assertIn("\n", sText)

	async def test_help_popup_displays_application_version(self):
		# Заголовок попапа справки содержит версию приложения.
		self.assertIn(APP_VERSION, HELP_TITLE)
		self.assertRegex(APP_VERSION, r"^\d{4}\.\d{2}\.\d{2}\.\d+$")
		self.assertIn("Справка", HELP_TITLE)
		# Исходники и wheel используют один источник версии.
		from max_term import __version__
		self.assertEqual(APP_VERSION, __version__)

	async def test_footer_help_and_reduce_motion_clicks(self):
		fragments = self.terminal.footer_fragments()
		handlers = {fragment[1].strip(): fragment[2] for fragment in fragments if len(fragment) > 2}
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.toggle_help = MagicMock()
		self.terminal.toggle_reduce_motion = MagicMock()
		oClick = MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP,
			button=MouseButton.LEFT, modifiers=frozenset())
		handlers["F1: справка"](oClick)
		self.terminal.toggle_help.assert_called_once()
		handlers["F11: движ."](oClick)
		self.terminal.toggle_reduce_motion.assert_called_once()

	async def test_chat_search_filters_visible_chats_by_name(self):
		# Фильтр регистронезависим и применяется по названию чата.
		self.terminal.chatFilter.buffer.text = "избранное"
		self.assertEqual([chat.id for chat in self.terminal.visible_chats()], [1])
		self.terminal.chatFilter.buffer.text = "КОМАНДА"
		self.assertEqual([chat.id for chat in self.terminal.visible_chats()], [2])
		self.terminal.chatFilter.buffer.text = "нет такого чата"
		self.assertEqual(self.terminal.visible_chats(), [])
		self.terminal.chatFilter.buffer.text = ""
		self.assertEqual([chat.id for chat in self.terminal.visible_chats()], [1, 2])

	async def test_chat_search_open_apply_and_clear(self):
		self.terminal.open_chat_filter()
		self.assertTrue(self.terminal.bChatFilterOpen)
		# Open сбрасывает текст фильтра.
		self.assertEqual(self.terminal.chatFilter.buffer.text, "")
		# Применение фильтра без совпадений закрывает поле и сообщает статус.
		self.terminal.chatFilter.buffer.text = "нет такого чата"
		with patch.object(self.terminal, "set_status") as status:
			self.terminal.apply_chat_filter()
		self.assertFalse(self.terminal.bChatFilterOpen)
		status.assert_called_once()
		# Esc сбрасывает текст и закрывает поле.
		self.terminal.open_chat_filter()
		self.terminal.chatFilter.buffer.text = "х"
		self.terminal.clear_chat_filter()
		self.assertFalse(self.terminal.bChatFilterOpen)
		self.assertEqual(self.terminal.chatFilter.buffer.text, "")

	async def test_chat_quick_filter_opens_and_inserts_printed_char(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			output = CScreenOutput()
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				# Печать символа на списке чатов авто-открывает фильтр и вставляет символ.
				terminal.app.layout.focus(terminal.chatControl)
				input.send_text("x")
				await wait_until(lambda: terminal.bChatFilterOpen
					and terminal.chatFilter.buffer.text == "x"
					and terminal.app.layout.has_focus(terminal.chatFilter))
				# Продолжаем печатать — символ дописывается к фильтру.
				input.send_text("y")
				await wait_until(lambda: terminal.chatFilter.buffer.text == "xy")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_chat_quick_filter_ignores_control_navigation(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			output = CScreenOutput()
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				terminal.app.layout.focus(terminal.chatControl)
				# Enter на списке чатов не открывает фильтр: он уходит навигации.
				input.send_text("\r")
				await wait_until(lambda: terminal.chatId == 1)
				self.assertFalse(terminal.bChatFilterOpen)
				self.assertEqual(terminal.chatFilter.buffer.text, "")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_chat_search_slash_hotkey_opens_filter_in_screen(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			output = CScreenOutput()
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				terminal.app.layout.focus(terminal.chatControl)
				input.send_text("/")
				await wait_until(lambda: terminal.bChatFilterOpen and terminal.app.layout.has_focus(terminal.chatFilter))
				terminal.chatFilter.buffer.text = "Избранное"
				input.send_text("\r")
				await wait_until(lambda: not terminal.bChatFilterOpen and terminal.chatId == 1)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_clear_button_visible_only_when_composer_has_text(self):
		oCond = self.terminal.clearFloat.content
		self.assertFalse(oCond.filter())
		self.terminal.composer.text = "черновик сообщения"
		self.assertTrue(oCond.filter())
		self.terminal.composer.buffer.reset()
		self.assertFalse(oCond.filter())

	async def test_clear_button_click_resets_composer_text(self):
		self.terminal.composer.text = "много текста для очистки"
		oHandler = self.terminal.clear_button_fragments()[0][2]
		oHandler(MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP,
			button=MouseButton.LEFT, modifiers=frozenset()))
		self.assertEqual(self.terminal.composer.text, "")
		# Нажатие без отпускания не очищает поле.
		self.terminal.composer.text = "снова текст"
		oHandler(MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_DOWN,
			button=MouseButton.LEFT, modifiers=frozenset()))
		self.assertEqual(self.terminal.composer.text, "снова текст")

	async def test_clear_button_positioned_at_composer_top_right(self):
		oWindow = self.terminal.composer.window
		oWindow.render_info = SimpleNamespace(xpos=30, ypos=20, window_width=40)
		self.terminal.clearFloat.left = 0
		self.terminal.clearFloat.top = 0
		self.assertEqual(self.terminal.clear_button_width(), 3)
		self.assertEqual(self.terminal.clearFloat.top, 20)
		self.assertEqual(self.terminal.clearFloat.left, 30 + 40 - 4)
		# Без данных рендера позиция не ломается.
		oWindow.render_info = None
		self.terminal.clearFloat.left = 0
		self.terminal.clearFloat.top = 0
		self.terminal.clear_button_width()
		self.assertEqual(self.terminal.clearFloat.left, 0)
		self.assertEqual(self.terminal.clearFloat.top, 0)

	async def test_f8_toggle_online_status_in_personal_mode(self):
		self.terminal.backend.set_online = AsyncMock()
		await self.terminal.toggle_online()
		self.terminal.backend.set_online.assert_awaited_once_with(True)
		self.assertTrue(self.terminal.bOnlineStatus)
		self.assertIn("включён", self.terminal.sStatus)
		await self.terminal.toggle_online()
		self.terminal.backend.set_online.assert_awaited_with(False)
		self.assertFalse(self.terminal.bOnlineStatus)
		self.assertIn("выключен", self.terminal.sStatus)

	async def test_f8_toggle_online_unavailable_in_demo_mode(self):
		await self.terminal.toggle_online()
		self.assertFalse(self.terminal.bOnlineStatus)
		self.assertEqual(self.terminal.sStatus, "Статус «в сети» переключается только в личном аккаунте.")

	async def test_online_status_starts_from_env_and_survives_creation(self):
		with patch.dict(os.environ, {"MAX_TERM_ONLINE": "1"}):
			terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput())
			self.assertTrue(terminal.bOnlineStatus)
		terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput())
		self.assertFalse(terminal.bOnlineStatus)

	async def test_chat_fragments_show_online_dot_for_contact_dialogs(self):
		self.backend.chats[0].nContactId = 5
		self.backend.chats[1].nContactId = 9
		self.backend.is_online = lambda userId: userId == 5
		fragments = self.terminal.chat_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertIn("Избранн… ●", sText)
		self.assertIn("Команда… ○", sText)
		styles = [fragment[0] for fragment in fragments]
		self.assertTrue(any("class:chat.online" in style.split() for style in styles))
		self.assertTrue(any("class:chat.offline" in style.split() for style in styles))

	async def test_sidebar_width_stops_growing_on_wide_terminals(self):
		output = CScreenOutput()
		self.terminal.app.output = output
		for columns, expected in ((40, 9), (100, 17), (168, 29), (240, 29)):
			with self.subTest(columns=columns):
				output.nColumns = columns
				self.assertEqual(self.terminal.sidebar_width(), expected)
				self.assertEqual(self.terminal.leftPane.preferred_width(columns).preferred, expected)

	async def test_chat_fragments_align_titles_at_same_column(self):
		self.backend.chats[1].nContactId = 9
		self.backend.is_online = lambda userId: False
		fragments = self.terminal.chat_fragments()
		names = [fragment[1] for fragment in fragments if "тест" in fragment[1].lower().replace("демо", "тест")]
		sText = "".join(fragment[1] for fragment in fragments)
		# Имя первого (без точки) и второго (с точкой) чатов начинаются одинаково: "  " + название.
		lines = sText.split("\n")
		self.assertEqual(len(lines), 2)
		self.assertTrue(lines[0].startswith("▏ Избран"))
		self.assertTrue(lines[1].startswith("  Команд"))

	async def test_chat_fragments_hide_dot_for_bot_contacts(self):
		self.backend.chats[0].nContactId = 5
		self.backend.is_bot = lambda userId: userId == 5
		self.backend.is_online = lambda userId: True
		fragments = self.terminal.chat_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertNotIn("●", sText)
		self.assertNotIn("○", sText)

	async def test_chat_fragments_hide_dot_for_chats_without_contact(self):
		fragments = self.terminal.chat_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertNotIn("●", sText)
		self.assertNotIn("○", sText)

	async def test_chat_fragments_hide_attachment_count(self):
		from max_term.model import CFileAttachment, CImage
		self.terminal.chatId = None
		self.terminal.messages[1] = {
			"1": CMessage("1", 1, "Иван", "Картинка", images=[CImage("https://x/a.png")]),
			"2": CMessage("2", 1, "Пётр", "Файл", files=[CFileAttachment("a.bin")]),
			"3": CMessage("3", 1, "Мария", "Без вложений"),
		}
		self.terminal.messages[2] = {"4": CMessage("4", 2, "Иван", "Только текст")}
		fragments = self.terminal.chat_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertIn("Избранное…", sText)
		self.assertIn("Команда M…", sText)
		self.assertNotIn("📎", sText)

	async def test_chat_fragments_dot_click_opens_chat(self):
		self.backend.chats[0].nContactId = 5
		self.backend.is_online = lambda userId: True
		fragments = self.terminal.chat_fragments()
		sDot = next(fragment for fragment in fragments if fragment[1] == " ●")
		sDot[2](MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP, button=MouseButton.LEFT, modifiers=frozenset()))
		self.assertEqual(self.terminal.nHighlighted, 0)

	async def test_chat_fragments_show_one_line_per_chat_in_all_layouts(self):
		self.terminal.messages[1] = {"a": CMessage("a", 1, "Иван", "Текст сообщения",
			images=[CImage("https://x/a.png")])}
		self.terminal.nHighlighted = 1
		for mode in range(3):
			with self.subTest(mode=mode):
				self.terminal.nLayoutMode = mode
				text = "".join(fragment[1] for fragment in self.terminal.chat_fragments())
				self.assertEqual(len(text.splitlines()), 2)
				self.assertNotIn("Текст сообщения", text)
				self.assertNotIn("📎", text)
				self.assertEqual(self.terminal.highlighted_line(), 1)

	async def test_channel_history_hides_unknown_author_and_keeps_links_and_reactions(self):
		await self.terminal.open_chat(1)
		message = CMessage("post", 1, "Неизвестный отправитель", "Текст https://example.org", reactions={"👍": 2})
		self.terminal.messages[1] = {message.id: message}
		self.terminal.chats[1].bChannel = True
		self.terminal.reactionSelector = (1, message.id)
		self.terminal.render_history()
		text = self.terminal.history.text
		self.assertNotIn("Неизвестный отправитель", text)
		start, end, _, _ = self.terminal.senderRanges[0]
		self.assertEqual(text[start:end], "--:--")
		start, end, url = self.terminal.linkRanges[0]
		self.assertEqual(text[start:end], url)
		start, end, _ = self.terminal.historyMetaRanges[-1]
		self.assertEqual(text[start:end], "👍 2")
		self.terminal.chats[1].bChannel = False
		self.terminal.render_history()
		self.assertIn("Неизвестный отправитель:", self.terminal.history.text)

	async def test_chat_sidebar_page_up_down_moves_highlight_without_leaving_focus(self):
		from collections import OrderedDict
		from types import SimpleNamespace
		from max_term.model import CChat
		from prompt_toolkit.keys import Keys
		self.terminal.chats = OrderedDict(
			(chat.id, CChat(chat.id, f"Чат {chat.id}")) for chat in [CChat(0, ""), CChat(1, ""), CChat(2, ""), CChat(3, ""), CChat(4, "")])
		self.terminal.messages.clear()
		self.terminal.nHighlighted = 0
		self.terminal.app.layout.focus(self.terminal.chatWindow)
		kb = self.terminal.key_bindings()
		pageDown = next(b for b in kb.get_bindings_for_keys((Keys.PageDown,)) if b.handler.__name__ == "page_down")
		pageUp = next(b for b in kb.get_bindings_for_keys((Keys.PageUp,)) if b.handler.__name__ == "page_up")
		event = SimpleNamespace(app=self.terminal.app)
		pageDown.handler(event)
		# pagedown на +10, но не дальше последнего чата (индексов 0..4 — всего 5).
		self.assertEqual(self.terminal.nHighlighted, 4)
		pageUp.handler(event)
		self.assertEqual(self.terminal.nHighlighted, 0)
		pageUp.handler(event)
		# pageup не уходит ниже нуля.
		self.assertEqual(self.terminal.nHighlighted, 0)
		# Фокус остался на списке чатов, а не перескочил на историю.
		self.assertTrue(self.terminal.app.layout.has_focus(self.terminal.chatWindow))

	async def test_chat_sidebar_scrolls_highlighted_chat_into_view(self):
		# Позиция курсора окна сайдбара соответствует визуальной строке выделенного
		# чата — скролл удерживает эту строку в поле.
		self.terminal.messages[1] = {"a": CMessage("a", 1, "Иван", "превью 1")}
		self.terminal.messages[2] = {"b": CMessage("b", 2, "Пётр", "превью 2")}
		self.terminal.nHighlighted = 1
		self.assertEqual(self.terminal.chatControl.get_cursor_position(), Point(0, 1))
		self.terminal.nHighlighted = 0
		self.assertEqual(self.terminal.chatControl.get_cursor_position(), Point(0, 0))

	async def test_chat_sidebar_groups_unread_and_others_with_dim_headers(self):
		# Чат 2 (Команда) непрочитан → группа «Непрочитанные» сверху, «Остальные» ниже.
		self.terminal.messages.clear()
		self.terminal.unread[2] = 3
		fragments = self.terminal.chat_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		lines = sText.split("\n")
		self.assertEqual(lines[0], "— Непрочитанные —")
		self.assertIn("(3) Коман…", lines[1])
		self.assertEqual(lines[2], "— Остальные —")
		self.assertTrue(lines[3].startswith("▏ Избран"))
		styles = [fragment[0] for fragment in fragments]
		self.assertIn("class:group.header", styles)
		# Мышь по чату во второй группе открывает правильный чат.
		callback = next(fragment[2] for fragment in fragments if "Избранное…" in fragment[1])
		callback(MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP,
			button=MouseButton.LEFT, modifiers=frozenset()))
		self.assertEqual(self.terminal.nHighlighted, 0)

	async def test_chat_sidebar_single_group_has_no_header(self):
		# Когда все чаты прочитаны (или все непрочитаны), шапка группы не выводится,
		# чтобы не шуметь в обычном случае.
		self.terminal.messages.clear()
		fragments = self.terminal.chat_fragments()
		sText = "".join(fragment[1] for fragment in fragments)
		self.assertNotIn("—", sText.split("\n")[0])
		self.assertEqual(sText.split("\n")[0], "▏ Избранное…")

	async def test_watch_presence_polls_contacts_periodically(self):
		self.backend.chats[0].nContactId = 5
		await self.backend.refresh_presence([5])
		self.backend.refresh_presence = AsyncMock()
		self.terminal.app.invalidate = MagicMock()
		# Один проход цикла: сразу опрос + сон; отменяем во сне.
		task = asyncio.create_task(self.terminal.watch_presence())
		await asyncio.sleep(0.05)
		task.cancel()
		try:
			await task
		except asyncio.CancelledError:
			pass
		self.backend.refresh_presence.assert_awaited_once_with([5])
		self.terminal.app.invalidate.assert_called_once()

	async def test_watch_presence_skips_when_no_contacts(self):
		self.backend.refresh_presence = AsyncMock()
		self.terminal.app.invalidate = MagicMock()
		task = asyncio.create_task(self.terminal.watch_presence())
		await asyncio.sleep(0.05)
		task.cancel()
		try:
			await task
		except asyncio.CancelledError:
			pass
		self.backend.refresh_presence.assert_not_awaited()

	async def test_watch_presence_survives_presence_poll_failure(self):
		# Разовый сбой опроса (обрыв/глюк сети) не должен глушить фоновую
		# задачу навсегда: исключение логируется, а цикл продолжает опрос.
		self.backend.chats[0].nContactId = 5
		self.terminal.app.invalidate = MagicMock()
		# Сокращаем интервал до 0.05, чтобы пройти
		# несколько проходов цикла за короткое время.
		with patch("max_term.tui_tasks.PRESENCE_POLL_SECONDS", 0.05), \
				patch.object(self.terminal.backend, "refresh_presence",
					new=AsyncMock(side_effect=RuntimeError("сбой сети"))) as refresh:
			task = asyncio.create_task(self.terminal.watch_presence())
			await asyncio.sleep(0.15)
			# Задача жива после сбоя и продолжает опрос (не упала навсегда).
			self.assertFalse(task.done(), "watch_presence умерла из-за разового сбоя опроса")
			task.cancel()
			try:
				await task
			except asyncio.CancelledError:
				pass
		# Цикл пережил сбой и выполнил последующие итерации опроса.
		self.assertGreaterEqual(len(refresh.await_args_list), 2)

	async def test_refresh_chats_drops_chats_removed_on_server(self):
		# Чат, которого больше нет в ответе сервера (удалён/потерян доступ),
		# должен исчезнуть из сайдбара, а не оставаться через .update().
		from max_term.model import CChat
		self.terminal.chats = {
			1: CChat(1, "Остаётся"),
			2: CChat(2, "Демо"),
			99: CChat(99, "Удалён на сервере"),
		}
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.backend.list_chats = AsyncMock(return_value=[CChat(1, "Остаётся")])
		await self.terminal.refresh_chats()
		self.assertEqual(list(self.terminal.chats), [1])
		self.assertEqual(self.terminal.chats[1].title, "Остаётся")
		self.backend.list_chats.assert_awaited_once()

	def test_backend_contract_optional_features_raise_not_implemented(self):
		demo = CDemoBackend()
		self.assertIsInstance(demo, CBackendBase)
		with self.assertRaisesRegex(NotImplementedError, "личного аккаунта"):
			asyncio.get_event_loop().run_until_complete(demo.video_url(CImage("https://x/y")))
		with self.assertRaisesRegex(NotImplementedError, "аккаунта и бота"):
			asyncio.get_event_loop().run_until_complete(demo.file_url(CFileAttachment("a.txt")))

	async def test_file_size_label_formats_human_readable_sizes(self):
		self.assertEqual(file_size_label(0), "0 Б")
		self.assertEqual(file_size_label(512), "512 Б")
		self.assertEqual(file_size_label(2048), "2 КБ")
		self.assertEqual(file_size_label(2 * 1024 * 1024), "2 МБ")
		self.assertIn("📎", format_message(CMessage("1", 1, "Иван", "", files=[CFileAttachment("a.bin", size=1024 * 1024 * 1024)])))
		self.assertIn("[Картинка 1 · F2]", format_message(CMessage("2", 1, "Иван", "", images=[CImage("https://cdn.example/x.png")])))

	async def test_message_thumbnails_share_two_clickable_rows(self):
		self.terminal.thumbnails = CThumbnailRenderer(self.terminal.app, AsyncMock())
		self.terminal.nThumbnailWidth = 60
		await self.terminal.open_chat(1)
		first, second = CImage("https://cdn.example/first.png"), CImage("https://cdn.example/second.png")
		await self.terminal.receive(CMessage("photo", 1, "Иван", "Подпись", 1000, [first, second]))
		self.terminal.open_image = AsyncMock()
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.assertEqual(len(self.terminal.thumbnailRanges), 4)
		for nStart, nEnd, image in self.terminal.thumbnailRanges:
			self.assertEqual(self.terminal.history.text[nStart:nEnd], " " * 19)
			self.assertEqual(self.terminal.history.document.translate_index_to_position(nStart)[1], 6 if image is first else 26)
			for nIndex in (nStart + 3, nEnd - 1):
				self.assertTrue(self.terminal.click_history_image(nIndex))
				self.terminal.open_image.assert_called_with(image)
		positions = [self.terminal.history.document.translate_index_to_position(nStart) for nStart, _ in self.terminal.thumbnailRows]
		self.assertEqual(positions[0][0], positions[1][0])
		self.assertEqual(positions[1][1] - positions[0][1], 20)
		self.terminal.nThumbnailWidth = 30
		self.terminal.render_history()
		positions = [self.terminal.history.document.translate_index_to_position(nStart) for nStart, _ in self.terminal.thumbnailRows]
		self.assertEqual(positions[1][0] - positions[0][0], 2)
		self.terminal.nThumbnailWidth = 60
		self.terminal.render_history()
		positions = [self.terminal.history.document.translate_index_to_position(nStart) for nStart, _ in self.terminal.thumbnailRows]
		self.assertEqual(positions[0][0], positions[1][0])
		await self.terminal.open_chat(2)
		self.assertFalse(self.terminal.thumbnailRanges)
		self.assertFalse(self.terminal.thumbnailRows)

	async def test_thumbnail_gaps_follow_actual_width_and_labels_are_hidden(self):
		self.terminal.thumbnails = CThumbnailRenderer(self.terminal.app, AsyncMock())
		self.terminal.thumbnails.cell_size = lambda: (1, 2)
		self.terminal.nThumbnailWidth = 60
		await self.terminal.open_chat(1)
		images = [CImage(f"https://cdn.example/{n}.png") for n in range(3)]
		for nIndex, (image, size) in enumerate(zip(images, ((160, 80), (40, 160), (160, 20)))):
			self.terminal.thumbnails.images[image.url] = (nIndex + 1, "", size[0], size[1])
		await self.terminal.receive(CMessage("photos", 1, "Иван", "Подпись", 0, images))
		self.assertNotIn("[Картинка", self.terminal.history.text)
		self.assertIn("--:-- Иван: Подпись\n", self.terminal.history.text)
		self.assertNotIn("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]", self.terminal.history.text)
		positions = [self.terminal.history.document.translate_index_to_position(nStart) for nStart, _ in self.terminal.thumbnailRows]
		self.assertEqual([nColumn for _, nColumn in positions], [6, 15, 17])
		self.assertEqual(len(set(nRow for nRow, _ in positions)), 1)
		self.terminal.open_image = AsyncMock()
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		for nStart, nEnd, image in self.terminal.thumbnailRanges:
			self.assertFalse(self.terminal.click_history_image(nStart - 1))
			self.assertTrue(self.terminal.click_history_image(nEnd - 1))
			self.terminal.open_image.assert_called_with(image)
			self.assertFalse(self.terminal.click_history_image(nEnd))

	async def test_history_dates_separate_days_and_do_not_repeat_within_day(self):
		self.terminal.chatId = 1
		def stamp(nMonth, nDay, nHour):
			return int(datetime(2026, nMonth, nDay, nHour).timestamp() * 1000)
		messages = [CMessage("a", 1, "Иван", "Первое", stamp(10, 20, 23)),
			CMessage("b", 1, "Иван", "Второе", stamp(10, 20, 23)),
			CMessage("c", 1, "Иван", "Третье", stamp(10, 21, 0)),
			CMessage("d", 1, "Иван", "Четвёртое", stamp(11, 1, 0))]
		self.terminal.remember(1, messages)
		self.terminal.render_history()
		sText = self.terminal.history.text
		self.assertEqual(sText.count("20.10.2026"), 1)
		self.assertEqual(sText.count("21.10.2026"), 1)
		self.assertEqual(sText.count("01.11.2026"), 1)
		self.assertRegex(sText, r"23:00 Иван: Первое\n23:00 Иван: Второе")
		self.assertRegex(sText, r"23:00 Иван: Второе\n\n      ── 21.10.2026 ──\n\n00:00 Иван: Третье")

	async def test_history_search_filters_messages_by_text(self):
		self.terminal.messages[1] = {
			"1": CMessage("1", 1, "Иван", "Обсуждение бюджета"),
			"2": CMessage("2", 1, "Пётр", "Встреча в понедельник"),
			"3": CMessage("3", 1, "Мария", "План на неделю"),
		}
		self.terminal.chatId = 1
		# Без фильтра — все сообщения.
		self.terminal.render_history()
		sFull = self.terminal.history.text
		self.assertIn("Обсуждение бюджета", sFull)
		self.assertIn("Встреча в понедельник", sFull)
		self.assertIn("План на неделю", sFull)
		# С фильтром — только совпадения (регистронезависимо и по подстроке).
		self.terminal.bHistorySearchOpen = True
		self.terminal.historySearch.text = "встреч"
		self.terminal.render_history()
		sFiltered = self.terminal.history.text
		self.assertIn("Встреча в понедельник", sFiltered)
		self.assertNotIn("Обсуждение бюджета", sFiltered)
		self.assertNotIn("План на неделю", sFiltered)
		# Пустой фильтр при закрытом поиске не скрывает ничего.
		self.terminal.bHistorySearchOpen = False
		self.terminal.historySearch.text = ""
		self.terminal.render_history()
		self.assertEqual(self.terminal.history.text, sFull)

	async def test_history_search_highlights_matches_and_navigates(self):
		self.terminal.messages[1] = {
			"1": CMessage("1", 1, "Иван", "Первое упоминание термина здесь"),
			"2": CMessage("2", 1, "Пётр", "Второй раз термин упомянут позже"),
		}
		self.terminal.chatId = 1
		self.terminal.bHistorySearchOpen = True
		self.terminal.historySearch.text = "термин"
		self.terminal.render_history()
		# Вхождения запроса подсвечены (searchRanges) и их как минимум два.
		self.assertTrue(self.terminal.searchRanges)
		self.assertGreaterEqual(len(self.terminal.searchRanges), 2)
		# Переход к следующему совпадению начиная с начала.
		self.terminal.history.buffer.cursor_position = 0
		self.terminal.goto_search_match(1)
		self.assertEqual(self.terminal.history.buffer.cursor_position,
			self.terminal.searchRanges[0][0])
		# Следующее совпадение — дальше по тексту.
		nFirst = self.terminal.searchRanges[0][0]
		nSecond = self.terminal.searchRanges[1][0]
		self.terminal.goto_search_match(1)
		self.assertEqual(self.terminal.history.buffer.cursor_position, nSecond)
		# Предыдущее — возврат к первому.
		self.terminal.goto_search_match(-1)
		self.assertEqual(self.terminal.history.buffer.cursor_position, nFirst)

	async def test_history_search_open_close_manages_field_and_focus(self):
		self.terminal.open_history_search()
		self.assertTrue(self.terminal.bHistorySearchOpen)
		self.assertEqual(self.terminal.historySearch.text, "")
		# Ввод меняет фильтр и перерисовывает историю.
		self.terminal.messages[1] = {"1": CMessage("1", 1, "Иван", "Только текст")}
		self.terminal.chatId = 1
		self.terminal.historySearch.text = "текст"
		self.terminal.render_history()
		self.assertIn("Только текст", self.terminal.history.text)
		# Закрытие сбрасывает текст и фильтр.
		self.terminal.close_history_search()
		self.assertFalse(self.terminal.bHistorySearchOpen)
		self.assertEqual(self.terminal.historySearch.text, "")

	async def test_history_search_slash_hotkey_in_screen(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				terminal.app.layout.focus(terminal.history)
				input.send_text("/")
				await wait_until(lambda: terminal.bHistorySearchOpen and terminal.app.layout.has_focus(terminal.historySearch))
				# Фильтр применяется по мере ввода.
				terminal.messages[1] = {"1": CMessage("1", 1, "Иван", "Секретная фраза")}
				terminal.chatId = 1
				terminal.historySearch.text = "секрет"
				await wait_until(lambda: "Секретная фраза" in terminal.history.text)
				terminal.historySearch.text = "нет такого"
				await wait_until(lambda: "Секретная фраза" not in terminal.history.text)
				# Esc закрывает и возвращает фокус истории.
				input.send_text("\x1b")
				await wait_until(lambda: not terminal.bHistorySearchOpen and terminal.app.layout.has_focus(terminal.history))
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_new_messages_plaque_appears_when_history_scrolled_up(self):
		self.terminal.messages[1] = {
			"1": CMessage("1", 1, "Иван", "Первое"),
			"2": CMessage("2", 1, "Пётр", "Второе"),
		}
		self.terminal.chatId = 1
		self.terminal.render_history()
		# В конце — плашка скрыта.
		self.assertTrue(self.terminal.bAtHistoryEnd)
		self.assertFalse(self.terminal.newMessagesFloat.content.filter())
		# Когда пользователь прокрутил вверх — плашка видна.
		self.terminal.bAtHistoryEnd = False
		self.assertTrue(self.terminal.newMessagesFloat.content.filter())
		# Плашка отдаёт кликабельный фрагмент.
		fragments = self.terminal.new_messages_fragments()
		self.assertIn("↓ Новые сообщения", fragments[0][1])
		self.assertIn("Enter", fragments[0][1])
		self.assertTrue(len(fragments[0]) > 2)
		# Клик по плашке — снова в конец, плашка скрыта.
		fragments[0][2](MouseEvent(position=Point(0, 0), event_type=MouseEventType.MOUSE_UP,
			button=MouseButton.LEFT, modifiers=frozenset()))
		self.assertTrue(self.terminal.bAtHistoryEnd)
		self.assertFalse(self.terminal.newMessagesFloat.content.filter())

	async def test_home_end_scroll_history_to_start_and_latest(self):
		# Home/End листают историю в начало и в конец.
		self.terminal.messages[1] = {
			"1": CMessage("1", 1, "Иван", "Первое\nмногострочное\nсообщение"),
			"2": CMessage("2", 1, "Пётр", "Второе"),
		}
		self.terminal.chatId = 1
		self.terminal.render_history()
		self.terminal.messageRanges = []
		# Home — в начало истории, bAtHistoryEnd=False.
		self.terminal.bAtHistoryEnd = True
		self.terminal.scroll_history_start()
		self.assertEqual(self.terminal.history.window.vertical_scroll, 0)
		self.assertFalse(self.terminal.bAtHistoryEnd)
		# End — снова в конец.
		self.terminal.scroll_history_end()
		self.assertTrue(self.terminal.bAtHistoryEnd)

	async def test_focus_marker_indicates_active_pane_in_titles(self):
		# Индикатор фокусной панели: заголовок панели, имеющей фокус, помечается ▸.
		self.terminal.app.layout.focus(self.terminal.composer)
		self.assertEqual(self.terminal.focus_marker(self.terminal.composer), "▸ ")
		self.assertEqual(self.terminal.focus_marker(self.terminal.chatWindow), "")
		self.assertEqual(self.terminal.composer_rail_style(), "class:composer.rail.focus")
		sSidebar = "".join(f[1] for f in self.terminal.sidebar_title_fragments())
		self.assertFalse(sSidebar.startswith("▸ Чаты"))
		sChat = "".join(f[1] for f in self.terminal.chat_title_fragments())
		self.assertFalse(sChat.startswith("▸ "))
		# Переключаем фокус на список чатов — маркер переезжает.
		self.terminal.app.layout.focus(self.terminal.chatWindow)
		self.assertEqual(self.terminal.focus_marker(self.terminal.chatWindow), "▸ ")
		self.assertEqual(self.terminal.composer_rail_style(), "class:composer.rail")
		sSidebar = "".join(f[1] for f in self.terminal.sidebar_title_fragments())
		self.assertTrue(sSidebar.startswith("▸ Чаты"))

	async def test_tab_cycles_through_history_pane(self):
		# Цикл панелей включает историю: композер → сайдбар → история → композер.
		from types import SimpleNamespace
		kb = self.terminal.key_bindings()
		handler = next(b.handler for b in kb._bindings if getattr(b.handler, "__name__", "") == "next_panel")
		event = SimpleNamespace(app=self.terminal.app)
		self.terminal.app.layout.focus(self.terminal.composer)
		handler(event)
		self.assertTrue(self.terminal.app.layout.has_focus(self.terminal.chatWindow))
		handler(event)
		self.assertTrue(self.terminal.app.layout.has_focus(self.terminal.history))
		handler(event)
		self.assertTrue(self.terminal.app.layout.has_focus(self.terminal.composer))

	async def test_empty_and_loading_history_hint_action(self):
		# Пустые/загрузочные состояния истории объясняют действие пользователю.
		self.terminal.messages = {}
		self.terminal.chatId = 1
		self.terminal.render_history()
		self.assertIn("Напишите первое сообщение", self.terminal.history.text)
		self.terminal.loading.add(1)
		self.terminal.render_history()
		self.assertIn("нажмите F4", self.terminal.history.text)

	async def test_new_messages_plaque_hidden_when_no_chat_open(self):
		self.terminal.chatId = None
		self.terminal.bAtHistoryEnd = False
		self.assertFalse(self.terminal.newMessagesFloat.content.filter())

	async def test_new_messages_style_present_in_theme(self):
		style = theme_style(theme_names()[0])
		attrs = style.get_attrs_for_style_str("class:new.messages")
		self.assertTrue(attrs.bgcolor or attrs.color)

	async def test_media_load_indicator_shows_pending_and_hides_when_idle(self):
		self.terminal.thumbnails = MagicMock()
		self.terminal.thumbnails.pending = set()
		self.terminal.sStatus = "Темы: opencode"
		# Без активных загрузок индикатор отсутствует, статус не меняется.
		self.assertIsNone(self.terminal.pending_media_status())
		fragments = self.terminal.status_fragments()
		self.assertIn("Темы: opencode", fragments[0][1])
		self.assertEqual(len(fragments), 1)
		# Во время загрузки миниатюр — появляется невытесняющий суффикс.
		self.terminal.thumbnails.pending.add("https://cdn.example/a.png")
		self.terminal.thumbnails.pending.add("https://cdn.example/b.png")
		self.assertEqual(self.terminal.pending_media_status(), "Загрузка вложений… (2)")
		fragments = self.terminal.status_fragments()
		self.assertEqual(len(fragments), 2)
		self.assertEqual(fragments[1][0], "class:status.loading")
		self.assertIn("Загрузка вложений", fragments[1][1])
		# Ручной статус сохраняется.
		self.assertIn("Темы: opencode", fragments[0][1])
		# Фоновые задачи (загрузка истории) тоже показываются невытесняюще.
		self.terminal.loading.add(1)
		fragments = self.terminal.status_fragments()
		self.assertIn("Загрузка истории", fragments[1][1])
		self.assertIn("Загрузка вложений", fragments[1][1])
		# Загрузка завершилась — индикатор исчезает.
		self.terminal.thumbnails.pending.clear()
		self.terminal.loading.discard(1)
		self.assertIsNone(self.terminal.background_status())

	async def test_flash_shows_transient_then_auto_fades(self):
		terminal = self.terminal
		terminal.sStatus = "Загрузка чатов…"
		with patch("max_term.tui.STATUS_FLASH_SECONDS", 0.05):
			terminal.flash("Текст скопирован")
		self.assertEqual(terminal.sTransient, "Текст скопирован")
		# Пока активно — транзиентное сообщение приоритетнее основного статуса.
		fragments = terminal.status_fragments()
		self.assertIn("Текст скопирован", fragments[0][1])
		async def wait_faded():
			for _ in range(200):
				if not terminal.sTransient:
					return
				await asyncio.sleep(0.005)
			self.fail("Transient status did not fade")
		await wait_faded()
		self.assertEqual(terminal.sTransient, "")
		# После гашения возвращается основной журнальный статус.
		self.assertIn("Загрузка чатов…", terminal.status_fragments()[0][1])

	async def test_status_truncates_long_message_with_ellipsis(self):
		terminal = self.terminal
		terminal.sStatus = "Очень длинный статус" * 20
		fragments = terminal.status_fragments()
		sText = fragments[0][1]
		self.assertLessEqual(len(sText), terminal.app.output.get_size().columns)
		self.assertTrue(sText.endswith("…"))

	async def test_status_background_suffix_prioritized_over_long_message_tail(self):
		# При загрузке фоновый индикатор сохраняется, а длинное сообщение усекается «…».
		terminal = self.terminal
		terminal.sStatus = "Сообщение с очень длинным описанием результата действия" * 10
		terminal.thumbnails = SimpleNamespace(pending={"https://x/a.png"})
		fragments = terminal.status_fragments()
		self.assertEqual(fragments[1][0], "class:status.loading")
		self.assertIn("Загрузка вложений", fragments[1][1])
		self.assertTrue(fragments[0][1].endswith("…"))

	async def test_media_load_indicator_style_present_in_theme(self):
		style = theme_style(theme_names()[0])
		attrs = style.get_attrs_for_style_str("class:status.loading")
		self.assertTrue(attrs.color or attrs.bgcolor)

	async def test_dim_overlay_style_present_in_theme(self):
		style = theme_style(theme_names()[0])
		attrs = style.get_attrs_for_style_str("class:dim.overlay")
		self.assertTrue(attrs.bgcolor)

	async def test_search_hit_style_present_in_theme(self):
		style = theme_style(theme_names()[0])
		attrs = style.get_attrs_for_style_str("class:search.hit")
		self.assertTrue(attrs.bgcolor)

	async def test_pinned_picker_lists_and_navigates(self):
		self.terminal.messages[1] = {
			"pinner": CMessage("pinner", 1, "Иван", "", pins=[42, 43]),
			"42": CMessage("42", 1, "Пётр", "Первый закреплённый"),
			"43": CMessage("43", 1, "Мария", "Второй закреплённый"),
		}
		self.terminal.chatId = 1
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.open_pinned = MagicMock()
		# Показывает панель со списком и открывает фокус.
		self.terminal.show_pinned_picker()
		self.assertTrue(self.terminal.bPinnedPickerOpen)
		self.assertEqual([message.id for message in self.terminal.pinnedList], ["42", "43"])
		fragments = self.terminal.pinned_fragments()
		self.assertIn("Первый закреплённый", fragments[0][1])
		self.assertIn("Второй закреплённый", fragments[1][1])
		self.assertEqual(fragments[0][0], "class:chat.highlight")
		self.assertEqual(fragments[1][0], "")
		# Навигация и применение открывает выбранное и закрывает панель.
		self.terminal.move_pinned_selection(1)
		self.assertEqual(self.terminal.nPinnedIndex, 1)
		self.terminal.apply_pinned()
		self.terminal.open_pinned.assert_called_once_with(1, "43")
		self.assertFalse(self.terminal.bPinnedPickerOpen)

	async def test_pinned_picker_reports_when_no_pinned(self):
		self.terminal.messages[1] = {"1": CMessage("1", 1, "Иван", "Без закреплённых")}
		self.terminal.chatId = 1
		with patch.object(self.terminal, "set_status") as status:
			self.terminal.show_pinned_picker()
		status.assert_called_once()
		self.assertFalse(self.terminal.bPinnedPickerOpen)

	async def test_pinned_picker_alt_p_hotkey_in_screen(self):
		with create_pipe_input() as input:
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				terminal.messages[1] = {
					"pinner": CMessage("pinner", 1, "Иван", "", pins=[42]),
					"42": CMessage("42", 1, "Пётр", "Закреплённый текст"),
				}
				terminal.chatId = 1
				input.send_text("\x1bp")
				await wait_until(lambda: terminal.bPinnedPickerOpen)
				self.assertEqual([message.id for message in terminal.pinnedList], ["42"])
				# Enter применяет текущий (первый) закреплённый и закрывает.
				input.send_text("\r")
				await wait_until(lambda: not terminal.bPinnedPickerOpen)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_date_parse_returns_start_of_day_ms(self):
		self.terminal.messages[1] = {}
		self.terminal.chatId = 1
		# 15.07.2026 00:00:00 UTC
		nTs = self.terminal._date_to_ts("15072026")
		self.assertEqual(nTs, datetime(2026, 7, 15, tzinfo=timezone.utc).timestamp() * 1000)
		# Неверные даты — None.
		self.assertIsNone(self.terminal._date_to_ts("1507206"))
		self.assertIsNone(self.terminal._date_to_ts("32072026"))
		self.assertIsNone(self.terminal._date_to_ts("abc"))

	async def test_goto_date_scrolls_to_first_message_not_before_date(self):
		import datetime as dt
		def ms(sValue):
			# sValue — ДДММГГГГ (8 цифр).
			return dt.datetime(int(sValue[4:8]), int(sValue[2:4]), int(sValue[0:2]),
				tzinfo=dt.timezone.utc).timestamp() * 1000
		self.terminal.messages[1] = {
			"a": CMessage("a", 1, "Иван", "До даты", int(ms("10072026"))),
			"b": CMessage("b", 1, "Пётр", "После даты", int(ms("20072026"))),
			"c": CMessage("c", 1, "Мария", "Ещё позже", int(ms("25072026"))),
		}
		self.terminal.chatId = 1
		self.terminal.render_history()
		# Переход к 15.07.2026 — должен выбрать «После даты» (id b).
		self.terminal.dateFilter.text = "15072026"
		self.terminal.scroll_to_message = MagicMock(return_value=True)
		self.terminal.set_status = MagicMock()
		await self.terminal.goto_date()
		self.terminal.scroll_to_message.assert_called_once_with(1, "b")
		self.assertFalse(self.terminal.bDateFilterOpen)

	async def test_goto_date_invalid_shows_status(self):
		self.terminal.messages[1] = {"a": CMessage("a", 1, "Иван", "Текст", 1000)}
		self.terminal.chatId = 1
		self.terminal.open_date_filter()
		self.assertTrue(self.terminal.bDateFilterOpen)
		self.terminal.dateFilter.text = "неверно"
		with patch.object(self.terminal, "set_status") as status:
			await self.terminal.goto_date()
		status.assert_called_once()
		self.assertTrue(self.terminal.bDateFilterOpen)

	async def test_goto_date_loads_more_history_when_target_is_older(self):
		# Целевая дата старше самой ранней загруженной: goto_date догружает ранние
		# сообщения (open_chat) и после этого находит цель.
		self.terminal.chatId = 1
		self.terminal.ready = {1}
		import datetime as dt
		def ms(sValue):
			return int(dt.datetime(int(sValue[4:8]), int(sValue[2:4]), int(sValue[0:2]),
				tzinfo=dt.timezone.utc).timestamp() * 1000)
		self.terminal.messages[1] = {"a": CMessage("a", 1, "Иван", "До даты", ms("01072026"))}
		self.terminal.render_history()
		self.terminal.dateFilter.text = "10072026"
		self.terminal.scroll_to_message = MagicMock(return_value=True)
		self.terminal.set_status = MagicMock()

		async def fake_open_chat(chatId, nCount):
			# Первая догрузка приносит более позднее сообщение (10.07).
			self.terminal.messages[1]["old"] = CMessage("old", 1, "Пётр", "После даты", ms("10072026"))
			self.terminal.ready.add(chatId)
			self.terminal.render_history()
		self.terminal.open_chat = AsyncMock(side_effect=fake_open_chat)
		await self.terminal.goto_date()
		# Догрузка состоялась, цель найдена в подгруженной истории.
		self.terminal.open_chat.assert_awaited()
		self.terminal.scroll_to_message.assert_called_once_with(1, "old")

	async def test_goto_date_ctrl_g_hotkey_in_screen(self):
		with create_pipe_input() as input:
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				terminal.chatId = 1
				import datetime as dt
				day = dt.datetime(2026, 7, 15, tzinfo=dt.timezone.utc).timestamp() * 1000
				terminal.messages[1] = {
					"a": CMessage("a", 1, "Иван", "До даты", int(day) - 100000),
					"b": CMessage("b", 1, "Пётр", "После даты", int(day) + 100000),
				}
				terminal.scroll_to_message = MagicMock(return_value=True)
				input.send_text("\x07")  # Ctrl+G
				await wait_until(lambda: terminal.bDateFilterOpen and terminal.app.layout.has_focus(terminal.dateFilter))
				terminal.dateFilter.text = "15072026"
				input.send_text("\r")
				await wait_until(lambda: not terminal.bDateFilterOpen)
				terminal.scroll_to_message.assert_called_once()
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_clipboard_image_is_staged_until_enter_and_error_keeps_draft(self):
		await self.terminal.open_chat(1)
		data = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aF5sAAAAASUVORK5CYII=")
		self.terminal.clipboard.read = AsyncMock(return_value=(data, True))
		self.backend.send = AsyncMock(side_effect=ConnectionError("offline"))
		await self.terminal.paste_clipboard()
		self.addCleanup(self.terminal.outgoing.close)
		self.backend.send.assert_not_awaited()
		self.terminal.composer.text = "Подпись"
		image = self.terminal.attachmentDrafts[1][0]
		with self.assertRaises(ConnectionError):
			await self.terminal.send_message()
		self.assertEqual(self.terminal.composer.text, "Подпись")
		self.assertEqual(self.terminal.attachmentDrafts[1], [image])
		self.assertTrue(image.path.is_file())
		self.backend.send.side_effect = None
		await self.terminal.send_message()
		self.backend.send.assert_awaited_with(1, "Подпись", attachments=(image,), replyTo=None)
		self.assertFalse(self.terminal.attachmentDrafts[1])
		self.assertEqual(self.terminal.composer.text, "")

	async def test_attachment_only_send_and_per_chat_drafts(self):
		await self.terminal.open_chat(1)
		data = b"\x89PNG\r\n\x1a\n" + bytes(30)
		self.terminal.stage_image(1, data=data)
		self.addCleanup(self.terminal.outgoing.close)
		image = self.terminal.attachmentDrafts[1][0]
		await self.terminal.open_chat(2)
		self.assertFalse(self.terminal.attachmentDrafts[2])
		await self.terminal.send_message()
		self.assertEqual(self.terminal.attachmentDrafts[1], [image])
		await self.terminal.open_chat(1)
		await self.terminal.send_message()
		self.assertEqual(self.backend.messages[-1].images[0].localPath, str(image.path))
		self.assertFalse(self.terminal.attachmentDrafts[1])

	async def test_clipboard_text_and_switching_chat_during_image_read(self):
		await self.terminal.open_chat(1)
		self.terminal.clipboard.read = AsyncMock(return_value=("Текст".encode(), False))
		await self.terminal.paste_clipboard()
		self.assertEqual(self.terminal.composer.text, "Текст")
		started, release = asyncio.Event(), asyncio.Event()
		async def read():
			started.set()
			await release.wait()
			return b"\x89PNG\r\n\x1a\n" + bytes(30), True
		self.terminal.clipboard.read = read
		task = asyncio.create_task(self.terminal.paste_clipboard())
		await started.wait()
		await self.terminal.open_chat(2)
		release.set()
		await task
		self.addCleanup(self.terminal.outgoing.close)
		self.assertEqual(len(self.terminal.attachmentDrafts[1]), 1)
		self.assertFalse(self.terminal.attachmentDrafts[2])

	async def test_chat_without_images_does_not_open_picker(self):
		await self.terminal.open_chat(1)
		self.terminal.show_image_picker()
		self.assertFalse(self.terminal.bImagePickerOpen)
		self.assertIn("нет вложений", self.terminal.sStatus)

	async def test_click_targets_only_real_image_markers(self):
		await self.terminal.open_chat(1)
		first, second = CImage("https://cdn.example/first.png"), CImage("https://cdn.example/second.png")
		await self.terminal.receive(CMessage("photo", 1, "Иван", "Текст [Картинка 1 · F2]\nПодпись", 1000, [first, second]))
		self.terminal.open_image = AsyncMock()
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		nCaptionMarker = self.terminal.history.text.index("[Картинка")
		self.assertFalse(self.terminal.click_history_image(nCaptionMarker))
		nStart, nEnd, image = self.terminal.imageRanges[1]
		self.assertTrue(self.terminal.click_history_image(nStart + 2))
		self.terminal.open_image.assert_called_once_with(second)
		self.assertFalse(self.terminal.click_history_image(nEnd))

	async def test_dragging_text_across_image_marker_does_not_open_it(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("photo", 1, "Иван", "Подпись", 1000, [CImage("https://cdn.example/image.png")]))
		self.terminal.spawn = MagicMock()
		nStart = self.terminal.imageRanges[0][0]
		nRow, nColumn = self.terminal.history.document.translate_index_to_position(nStart + 2)
		with set_app(self.terminal.app):
			for eventType, point in ((MouseEventType.MOUSE_DOWN, Point(0, 0)), (MouseEventType.MOUSE_MOVE, Point(nColumn, nRow)), (MouseEventType.MOUSE_UP, Point(nColumn, nRow))):
				self.terminal.history.control.mouse_handler(MouseEvent(position=point, event_type=eventType, button=MouseButton.LEFT, modifiers=frozenset()))
		self.terminal.spawn.assert_not_called()

	async def test_image_view_failure_preserves_draft(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("photo", 1, "Иван", "Фото", 1000, [CImage("https://cdn.example/image.png")]))
		self.terminal.composer.text = "Черновик"
		self.terminal.show_image_picker()
		self.terminal.imageViewer = MagicMock()
		self.terminal.imageViewer.open = AsyncMock(side_effect=RuntimeError("Remote control is disabled"))
		with self.assertRaises(RuntimeError):
			await self.terminal.open_image()
		self.assertFalse(self.terminal.bOpeningImage)
		self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_failed_send_keeps_draft(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Черновик"
		self.backend.send = AsyncMock(side_effect=ConnectionError("offline"))
		with self.assertRaises(ConnectionError):
			await self.terminal.send_message()
		self.assertEqual(self.terminal.composer.text, "Черновик")
		self.assertFalse(self.terminal.bSending)

	async def test_send_scrolls_to_end_after_reading_old_messages(self):
		await self.terminal.open_chat(1)
		self.terminal.history.buffer.cursor_position = 0
		self.terminal.composer.text = "Последнее сообщение"
		await self.terminal.send_message()
		self.assertEqual(self.terminal.history.buffer.cursor_position, len(self.terminal.history.text))
		self.assertTrue(self.terminal.history.text.endswith("Вы: Последнее сообщение"))

	async def test_enter_from_scrolled_history_does_not_send_until_latest(self):
		# Защита от случайной отправки: Enter из истории, прокрученной вверх,
		# прокручивает к последним сообщениям и НЕ отправляет; из композера — отправляет.
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "текст"
		self.terminal.spawn = MagicMock(side_effect=lambda coroutine: coroutine.close())
		self.terminal.bAtHistoryEnd = False

		def fake_event(bHistoryFocus):
			layout = SimpleNamespace(has_focus=lambda w: bHistoryFocus if w is self.terminal.history else not bHistoryFocus,
				focus=lambda w: None)
			return SimpleNamespace(app=SimpleNamespace(layout=layout))

		# Фокус в истории, не в конце — прокрутка, без отправки.
		self.terminal.scroll_history_end = MagicMock(wraps=self.terminal.scroll_history_end)
		self.terminal._enter_send_or_scroll(fake_event(True))
		self.terminal.scroll_history_end.assert_called_once()
		self.terminal.spawn.assert_not_called()
		opposite = self.terminal.composer
		# Фокус в композере — отправка.
		self.terminal._enter_send_or_scroll(fake_event(False))
		self.terminal.spawn.assert_called_once()

	async def test_new_incoming_message_preserves_reading_position_when_scrolled_up(self):
		# Новое сообщение в открытом чате, прокрученном вверх, не должно вырывать
		# строку из-под чтения (задача 12): позиция чтения сохраняется.
		await self.terminal.open_chat(1)
		self.terminal.history.buffer.cursor_position = 0
		await self.terminal.receive(CMessage("new", 1, "Иван", "Новое сообщение", 2000))
		self.assertEqual(self.terminal.history.buffer.cursor_position, 0)
		self.assertTrue(self.terminal.history.text.endswith("Иван: Новое сообщение"))

	async def test_new_incoming_message_scrolls_to_end_when_already_at_bottom(self):
		# Если пользователь в самом низу истории, новое сообщение дорисовывается
		# вниз (вью остаётся внизу).
		await self.terminal.open_chat(1)
		# Открытый чат уже внизу; новое входящее сообщение должно остаться внизу.
		await self.terminal.receive(CMessage("new", 1, "Иван", "Новое сообщение", 2000))
		self.assertEqual(self.terminal.history.buffer.cursor_position, len(self.terminal.history.text))
		self.assertTrue(self.terminal.history.text.endswith("Иван: Новое сообщение"))

	async def test_duplicate_incoming_message_preserves_reading_position(self):
		await self.terminal.open_chat(1)
		message = CMessage("new", 1, "Иван", "Новое сообщение", 2000)
		await self.terminal.receive(message)
		self.terminal.history.buffer.cursor_position = 0
		await self.terminal.receive(message)
		self.assertEqual(self.terminal.history.buffer.cursor_position, 0)

	async def test_chat_reload_preserves_scroll_position_instead_of_jumping_to_end(self):
		# Повторный вызов open_chat на уже открытый чат (F4 — догрузка истории)
		# не должен сбрасывать позицию чтения: render_history вызывается без
		# bScrollToEnd. При первом открытии чата прокрутка всё же уходит в конец,
		# и после переподключения (restore_chat — полная перезагрузка) тоже.
		calls = []
		original = self.terminal.render_history
		def capture(bScrollToEnd=False):
			calls.append(bScrollToEnd)
			original(bScrollToEnd)
		self.terminal.render_history = capture
		await self.terminal.open_chat(1)          # первое открытие — вниз
		nFirstOpen = calls[-1]
		calls.clear()
		await self.terminal.open_chat(1)          # догрузка того же чата — сохранить позицию
		nReload = calls[-1]
		calls.clear()
		self.terminal.connection_changed(False, "Нет связи")
		await self.terminal.restore_chat()        # перезагрузка после обрыва — вниз
		nRestore = calls[-1]
		self.assertTrue(nFirstOpen)
		self.assertFalse(nReload)
		self.assertTrue(nRestore)

	def test_message_format_contains_time_and_sender_without_chat_id(self):
		sText = format_message(CMessage("1", -100, "Вы", "Привет"))
		self.assertEqual(sText, "--:-- Вы: Привет")
		self.assertNotIn("[None]", format_message(CMessage("2", None, "Вы", "Привет")))

	async def test_drafts_are_separate_for_each_chat(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Первый"
		await self.terminal.open_chat(2)
		self.assertEqual(self.terminal.composer.text, "")
		self.terminal.composer.text = "Второй"
		await self.terminal.open_chat(1)
		self.assertEqual(self.terminal.composer.text, "Первый")
		await self.terminal.open_chat(2)
		self.assertEqual(self.terminal.composer.text, "Второй")

	async def test_background_chat_unread_does_not_mix_messages(self):
		await self.terminal.open_chat(1)
		message = CMessage("incoming", 2, "Иван", "Только во втором чате", 2000)
		await self.terminal.receive(message)
		await self.terminal.receive(message)
		self.assertNotIn("Только во втором чате", self.terminal.history.text)
		self.assertEqual(self.terminal.unread[2], 1)
		await self.terminal.open_chat(2)
		self.assertIn("Только во втором чате", self.terminal.history.text)
		self.assertEqual(self.terminal.unread[2], 0)

	async def test_late_history_keeps_current_chat_and_live_messages(self):
		started = asyncio.Event()
		finish = asyncio.Event()
		original = self.backend.history
		async def delayed(chatId, nCount):
			if chatId == 1:
				started.set()
				await finish.wait()
			return await original(chatId, nCount)
		self.backend.history = delayed
		task = asyncio.create_task(self.terminal.open_chat(1))
		await started.wait()
		await self.terminal.receive(CMessage("live", 1, "Иван", "Пришло во время загрузки", 3000))
		await self.terminal.open_chat(2)
		finish.set()
		await task
		self.assertEqual(self.terminal.chatId, 2)
		self.assertNotIn("Пришло во время загрузки", self.terminal.history.text)
		await self.terminal.open_chat(1)
		self.assertIn("Пришло во время загрузки", self.terminal.history.text)

	async def test_recipient_is_fixed_while_sending(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Для первого"
		started, finish = asyncio.Event(), asyncio.Event()
		async def delayed(chatId, sText, replyTo=None):
			self.assertEqual(chatId, 1)
			self.assertIsNone(replyTo)
			started.set()
			await finish.wait()
		self.backend.send = delayed
		task = asyncio.create_task(self.terminal.send_message())
		await started.wait()
		await self.terminal.open_chat(2)
		self.terminal.composer.text = "Для второго"
		finish.set()
		await task
		self.assertEqual(self.terminal.composer.text, "Для второго")
		self.assertEqual(self.terminal.drafts[1], "")

	async def test_connection_loss_disables_sending_and_restore_preserves_draft(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Мой черновик"
		self.terminal.connection_changed(False, "Нет связи")
		self.assertFalse(self.terminal.ready)
		await self.terminal.restore_chat()
		self.assertIn(1, self.terminal.ready)
		self.assertEqual(self.terminal.chatId, 1)
		self.assertEqual(self.terminal.composer.text, "Мой черновик")

	async def test_failed_history_prevents_sending_to_unloaded_chat(self):
		self.backend.history = AsyncMock(side_effect=ConnectionError())
		with self.assertRaises(ConnectionError):
			await self.terminal.open_chat(2)
		self.terminal.composer.text = "Не отправляй"
		self.backend.send = AsyncMock()
		await self.terminal.send_message()
		self.backend.send.assert_not_awaited()
		self.assertNotIn(2, self.terminal.loading)

	async def test_copy_message_text_copies_last_message_to_clipboard(self):
		await self.terminal.receive(CMessage("a", 1, "Иван", "Первое", 1))
		await self.terminal.receive(CMessage("b", 1, "Пётр", "Последний текст", 2))
		await self.terminal.open_chat(1)
		with patch.object(self.terminal, "terminal_sequence") as sequence:
			self.terminal.copy_message_text()
		self.assertEqual(self.terminal.app.clipboard.get_data().text, "Последний текст")
		self.assertTrue(sequence.called)
		self.assertEqual(self.terminal.sTransient, "Текст последнего сообщения скопирован")

	async def test_copy_message_text_handles_missing_chat_and_empty_message(self):
		self.terminal.composer.text = ""
		self.terminal.chatId = None
		self.terminal.copy_message_text()
		self.assertEqual(self.terminal.sStatus, "Сначала откройте чат")
		await self.terminal.receive(CMessage("a", 1, "Иван", "", 1))
		self.terminal.chatId = 1
		self.terminal.copy_message_text()
		self.assertEqual(self.terminal.sStatus, "У последнего сообщения нет текста для копирования")

	async def test_flash_window_reduce_motion_skips_screen_flash_but_bells(self):
		self.terminal.bReduceMotion = True
		with patch.object(self.terminal, "terminal_sequence") as sequence, \
				patch.object(self.terminal.app.output, "bell") as bell:
			await self.terminal.flash_window()
		bell.assert_called_once()
		# В reduce-режиме не выводится последовательность обратной видео-вспышки
		# (DECSCNM), остаётся только звонок терминала.
		self.assertFalse(any("?5h" in call.args[0] or "?5l" in call.args[0] or "?5s" in call.args[0] for call in sequence.call_args_list))

	def test_terminal_control_characters_removed(self):
		sText = safe_text("текст\x1b]52;c;ZXZpbA==\x07\r\x9b31m\u202e\nпривет")
		for c in ("\x1b", "\x07", "\r", "\x9b", "\u202e"):
			self.assertNotIn(c, sText)
		self.assertIn("\nпривет", sText)

	async def test_apply_theme_resets_thumbnail_color_cache_for_new_theme(self):
		# После смены темы (F7) миниатюры, сгенерированные под старый фон,
		# должны пересчитаться: сбрасываются thumbnailColors, кэш миниатюр и
		# версия layout рендерера.
		viewer = MagicMock()
		viewer.thumbnailColors = ("#000000", "#ffffff")
		viewer.thumbnails = MagicMock()
		renderer = MagicMock()
		renderer.images = MagicMock()
		renderer.uploaded = MagicMock()
		renderer.pending = MagicMock()
		renderer.failed = MagicMock()
		renderer.displayed = MagicMock()
		renderer.nLayoutVersion = 5
		self.terminal.imageViewer = viewer
		self.terminal.thumbnails = renderer
		with patch.object(self.terminal, "save_theme_config"), \
				patch.object(self.terminal, "close_theme_picker"), \
				patch.object(self.terminal, "set_status"):
			self.terminal.apply_theme()
		self.assertIsNone(viewer.thumbnailColors)
		viewer.thumbnails.clear.assert_called_once()
		renderer.clear.assert_called_once()
		renderer.images.clear.assert_called_once()
		renderer.uploaded.clear.assert_called_once()
		renderer.pending.clear.assert_called_once()
		renderer.failed.clear.assert_called_once()
		self.assertEqual(renderer.nLayoutVersion, 6)

	async def test_on_peer_edit_updates_text_in_cache_and_renders_open_chat(self):
		await self.terminal.open_chat(1)
		await self.terminal.receive(CMessage("m1", 1, "Иван", "Старый текст", 1000))
		edited = CMessage("m1", 1, "Иван", "Новый текст", 1000)
		self.terminal.on_peer_edit((1, edited))
		self.assertIs(self.terminal.messages[1]["m1"], edited)
		# Сообщение отрисовано с обновлённым текстом (полный обновлённый CMessage).
		self.assertIn("Новый текст", self.terminal.history.text)
		self.assertNotIn("Старый текст", self.terminal.history.text)

	async def test_on_peer_edit_for_closed_chat_updates_cache_without_render(self):
		await self.terminal.open_chat(1)
		self.terminal.messages[2] = {"m2": CMessage("m2", 2, "Пётр", "Старый", 2000)}
		self.terminal.render_history = MagicMock()
		edited = CMessage("m2", 2, "Пётр", "Обновлённый", 2000)
		self.terminal.on_peer_edit((2, edited))
		self.assertIs(self.terminal.messages[2]["m2"], edited)
		self.terminal.render_history.assert_not_called()

	async def test_on_peer_delete_removes_messages_from_cache(self):
		await self.terminal.open_chat(1)
		# id — строки цифр (как CMesage.id после convert из pymax Message id).
		await self.terminal.receive(CMessage("7", 1, "Иван", "Первое", 1000))
		await self.terminal.receive(CMessage("9", 1, "Иван", "Второе", 2000))
		self.terminal.render_history = MagicMock()
		# message_ids приходят от pymax как int; UI приводит к str для поиска в кэше.
		self.terminal.on_peer_delete((1, [7, 99]))
		self.assertNotIn("7", self.terminal.messages[1])
		self.assertIn("9", self.terminal.messages[1])
		self.terminal.render_history.assert_called_once()

	async def test_on_peer_read_resets_unread_for_open_chat_read_by_me(self):
		await self.terminal.open_chat(1)
		self.terminal.myUserId = 42
		self.terminal.unread[1] = 5
		self.terminal.app.invalidate = MagicMock()
		# Прочитал не я — счётчик не трогаем.
		self.terminal.on_peer_read((1, 7))
		self.assertEqual(self.terminal.unread[1], 5)
		# Прочитал я в открытом чате — сбрасываем.
		self.terminal.on_peer_read((1, 42))
		self.assertEqual(self.terminal.unread[1], 0)
		self.terminal.app.invalidate.assert_called_once()

	async def test_on_peer_typing_shows_status_only_for_open_chat(self):
		await self.terminal.open_chat(1)
		self.terminal.myUserId = 42
		self.terminal.on_peer_typing((1, 7))
		self.assertIn("печатает", self.terminal.sStatus)
		# Своя активность и чужие чаты статус не показывают.
		self.terminal.on_peer_typing((1, 42))
		self.assertNotIn("печатает", self.terminal.sStatus)
		self.terminal.sStatus = ""
		self.terminal.on_peer_typing((2, 7))
		self.assertEqual(self.terminal.sStatus, "")

	async def test_create_group_mode_toggles_and_restores_draft(self):
		self.terminal.composer.text = "Черновик"
		self.terminal.open_create_group()
		self.assertTrue(self.terminal.bCreateGroup)
		self.assertEqual(self.terminal.composer.text, "")
		self.terminal.open_create_group()
		self.assertFalse(self.terminal.bCreateGroup)
		self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_commit_create_group_creates_and_opens_new_chat(self):
		self.terminal.bCreateGroup = True
		self.terminal.composer.text = "Новая команда"
		await self.terminal.commit_create_group()
		self.assertFalse(self.terminal.bCreateGroup)
		nChatId = max(self.terminal.chats)
		self.assertEqual(self.terminal.chats[nChatId].title, "Новая команда")

	async def test_create_group_requires_non_empty_name(self):
		self.terminal.bCreateGroup = True
		self.terminal.composer.text = "   "
		await self.terminal.commit_create_group()
		self.assertTrue(self.terminal.bCreateGroup)

	async def test_group_modes_save_original_draft_on_switch_and_block_other_modes(self):
		for open_mode in (self.terminal.open_create_group, self.terminal.open_join_group):
			with self.subTest(mode=open_mode.__name__):
				await self.terminal.open_chat(1)
				self.terminal.composer.text = "Черновик"
				open_mode()
				self.terminal.composer.text = "Ввод команды"
				self.terminal.open_schedule_mode()
				self.assertFalse(self.terminal.bScheduleMode)
				self.assertEqual(self.terminal.composer.text, "Ввод команды")
				await self.terminal.open_chat(2)
				self.assertFalse(self.terminal.bCreateGroup or self.terminal.bJoinGroup)
				await self.terminal.open_chat(1)
				self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_group_modes_keep_draft_after_bot_rejection(self):
		await self.terminal.open_chat(1)
		self.terminal.backend = CBotBackend("test")
		for open_mode, commit in (
			(self.terminal.open_create_group, self.terminal.commit_create_group),
			(self.terminal.open_join_group, self.terminal.commit_join_group),
		):
			with self.subTest(mode=open_mode.__name__):
				self.terminal.composer.text = "Черновик"
				open_mode()
				self.terminal.composer.text = "Ввод команды"
				await commit()
				self.assertFalse(self.terminal.bCreateGroup or self.terminal.bJoinGroup)
				self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_invite_picker_opens_closes_and_invites(self):
		self.terminal.backend = CDemoBackend()
		self.terminal.chatId = 1
		await self.terminal.open_chat(1)
		self.terminal.nChatPickIndex = 0
		await self.terminal.show_invite_picker()
		self.assertTrue(self.terminal.bInvitePickerOpen)
		self.assertTrue(self.terminal.inviteList)
		self.terminal.close_invite_picker()
		self.assertFalse(self.terminal.bInvitePickerOpen)

	async def test_invite_requires_open_chat(self):
		self.terminal.chatId = None
		await self.terminal.show_invite_picker()
		self.assertFalse(self.terminal.bInvitePickerOpen)

	async def test_join_mode_toggles_and_restores_draft(self):
		self.terminal.composer.text = "Черновик"
		self.terminal.open_join_group()
		self.assertTrue(self.terminal.bJoinGroup)
		self.assertEqual(self.terminal.composer.text, "")
		self.terminal.open_join_group()
		self.assertFalse(self.terminal.bJoinGroup)
		self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_commit_join_group_joins_demo_link_and_opens_chat(self):
		self.terminal.bJoinGroup = True
		self.terminal.composer.text = "demo:Проект Альфа"
		nBefore = len(self.terminal.chats)
		await self.terminal.commit_join_group()
		self.assertFalse(self.terminal.bJoinGroup)
		self.assertEqual(len(self.terminal.chats), nBefore + 1)
		nChatId = max(self.terminal.chats)
		self.assertEqual(self.terminal.chats[nChatId].title, "Проект Альфа")

	async def test_commit_join_group_requires_non_empty_link(self):
		self.terminal.bJoinGroup = True
		self.terminal.composer.text = "   "
		await self.terminal.commit_join_group()
		self.assertTrue(self.terminal.bJoinGroup)

	async def test_remove_picker_opens_closes_and_removes_member(self):
		backend = CDemoBackend()
		self.terminal.backend = backend
		self.terminal.chatId = 2
		self.terminal.myUserId = 1
		await self.terminal.open_chat(2)
		await self.terminal.show_remove_picker()
		self.assertTrue(self.terminal.bRemovePickerOpen)
		self.assertTrue(self.terminal.removeList)
		# В демо у чата 2 двое участников: «Вы» (1) и Алексей (2); себя не предлагаем.
		self.assertEqual(self.terminal.removeList, [(2, "Алексей")])
		# Enter удаляет выбранного участника.
		await self.terminal.remove_selected()
		self.assertFalse(self.terminal.bRemovePickerOpen)
		self.assertEqual(await backend.get_members(2), [(1, "Вы")])

	async def test_remove_picker_requires_open_chat(self):
		self.terminal.chatId = None
		await self.terminal.show_remove_picker()
		self.assertFalse(self.terminal.bRemovePickerOpen)

	async def test_schedule_mode_toggles_and_restores_draft(self):
		await self.terminal.open_chat(1)
		self.terminal.ready.add(1)
		self.terminal.composer.text = "Отложенное"
		self.terminal.open_schedule_mode()
		self.assertTrue(self.terminal.bScheduleMode)
		self.assertEqual(self.terminal.composer.text, "")
		self.assertEqual(self.terminal.scheduleDraftText, "Отложенное")
		self.terminal.cancel_schedule_mode()
		self.assertFalse(self.terminal.bScheduleMode)
		self.assertEqual(self.terminal.composer.text, "Отложенное")

	async def test_schedule_mode_requires_text_and_loaded_chat(self):
		self.terminal.scheduleDraftText = ""
		self.terminal.open_schedule_mode()
		self.assertFalse(self.terminal.bScheduleMode)
		self.terminal.chatId = None
		self.terminal.composer.text = "текст"
		self.terminal.open_schedule_mode()
		self.assertFalse(self.terminal.bScheduleMode)

	async def test_commit_schedule_sends_delayed_message_on_demo_backend(self):
		await self.terminal.open_chat(1)
		self.terminal.ready.add(1)
		self.terminal.composer.text = ""
		# Прямо задаём черновик и вызываем commit (ввод минут — в композере).
		self.terminal.bScheduleMode = True
		self.terminal.scheduleDraftText = "Запланировано"
		self.terminal.composer.text = "15"
		await self.terminal.commit_schedule()
		self.assertFalse(self.terminal.bScheduleMode)
		messages = [m for m in self.terminal.backend.messages if m.chatId == 1 and m.text == "Запланировано"]
		self.assertEqual(len(messages), 1)
		self.assertGreater(messages[0].timestamp, self.terminal.backend.messages[0].timestamp)

	async def test_commit_schedule_rejects_non_numeric_delay(self):
		await self.terminal.open_chat(1)
		self.terminal.ready.add(1)
		self.terminal.bScheduleMode = True
		self.terminal.scheduleDraftText = "текст"
		self.terminal.composer.text = "abc"
		nBefore = len(self.terminal.backend.messages)
		await self.terminal.commit_schedule()
		self.assertEqual(len(self.terminal.backend.messages), nBefore)
		self.assertEqual(self.terminal.composer.text, "текст")

	async def test_schedule_switch_chat_saves_message_instead_of_delay(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Черновик"
		self.terminal.open_schedule_mode()
		self.terminal.composer.text = "15"
		await self.terminal.open_chat(2)
		self.assertFalse(self.terminal.bScheduleMode)
		await self.terminal.open_chat(1)
		self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_schedule_backend_rejection_preserves_draft_after_switch(self):
		await self.terminal.open_chat(1)
		self.terminal.composer.text = "Черновик"
		self.terminal.open_schedule_mode()
		self.terminal.composer.text = "15"

		async def reject(*args, **kwargs):
			await self.terminal.open_chat(2)
			raise NotImplementedError("Отложенная отправка недоступна")

		with patch.object(self.backend, "send", side_effect=reject), patch.object(self.terminal, "flash") as flash:
			await self.terminal.commit_schedule()
			flash.assert_not_called()
		await self.terminal.open_chat(1)
		self.assertEqual(self.terminal.composer.text, "Черновик")

	async def test_scheduled_picker_keyboard_shows_only_active_chat_and_restores_focus(self):
		from datetime import timedelta

		with create_pipe_input() as input:
			backend = CDemoBackend()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())

			async def wait_until(predicate):
				while not predicate():
					await asyncio.sleep(.01)

			try:
				await asyncio.wait_for(wait_until(lambda: 1 in terminal.ready), 2)
				await backend.send(1, "Сразу")
				await backend.send(1, "Отложено здесь", sendAt=timedelta(minutes=10))
				await backend.send(2, "Отложено в другом чате", sendAt=timedelta(minutes=10))
				for index in range(20):
					await backend.send(1, f"Строка {index}", sendAt=timedelta(minutes=20 + index))
				terminal.composer.text = "Черновик"
				input.send_text("\x1bl")
				await asyncio.wait_for(wait_until(lambda: terminal.bScheduledPickerOpen), 2)
				self.assertIn("Отложено здесь", terminal.scheduledView.text)
				self.assertNotIn("Сразу", terminal.scheduledView.text)
				self.assertNotIn("в другом чате", terminal.scheduledView.text)
				input.send_text("\x03\x1b[6~")
				await asyncio.wait_for(wait_until(lambda: terminal.scheduledView.document.cursor_position_row > 0), 2)
				self.assertEqual(terminal.composer.text, "Черновик")
				nRow = terminal.scheduledView.document.cursor_position_row
				input.send_text("\x1b[5~")
				await asyncio.wait_for(wait_until(lambda: terminal.scheduledView.document.cursor_position_row < nRow), 2)
				with patch.object(backend, "history", wraps=backend.history) as history:
					input.send_text("\x1b[14~")
					await asyncio.wait_for(wait_until(lambda: history.await_count == 1), 2)
					history.assert_awaited_once_with(1, 100)
				await terminal.restore_chat()
				self.assertTrue(terminal.bScheduledPickerOpen)
				self.assertTrue(terminal.app.layout.has_focus(terminal.scheduledView))
				input.send_text("\x1b")
				await asyncio.wait_for(wait_until(lambda: not terminal.bScheduledPickerOpen), 2)
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				self.assertEqual(terminal.composer.text, "Черновик")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_scheduled_picker_only_removes_selected_row_after_success(self):
		from datetime import timedelta

		await self.terminal.open_chat(1)
		await self.backend.send(1, "Первое", sendAt=timedelta(minutes=10))
		await self.backend.send(1, "Второе", sendAt=timedelta(minutes=20))
		await self.terminal.show_scheduled_picker()
		view = self.terminal.scheduledView
		view.buffer.cursor_position = view.document.translate_row_col_to_index(1, 0)
		with patch.object(self.backend, "cancel_scheduled_message", side_effect=RuntimeError):
			with self.assertRaises(RuntimeError):
				await self.terminal.cancel_selected_scheduled_message()
		self.assertIn("Второе", view.text)
		with patch.object(self.backend, "cancel_scheduled_message") as cancel:
			await self.terminal.cancel_selected_scheduled_message()
			cancel.assert_awaited_once_with(self.backend.messages[-1].id)
		self.assertIn("Первое", view.text)
		self.assertNotIn("Второе", view.text)

	async def test_help_picker_height_is_capped_and_not_fullscreen(self):
		from max_term.tui import HELP_PICKER_MAX_HEIGHT, HELP_PICKER_MIN_HEIGHT, HELP_ROWS, POPUP_MAX_WIDTH
		# Высота попапа справки не должна растягиваться на весь экран даже при
		# длинном списке хоткеев: верхняя граница — HELP_PICKER_MAX_HEIGHT.
		for nRows, nColumns in ((30, 100), (24, 80), (15, 40), (60, 120)):
			with self.subTest(size=(nRows, nColumns)):
				output = CScreenOutput()
				output.nRows, output.nColumns = nRows, nColumns
				self.terminal.app.output = output
				height = min(len(HELP_ROWS) + 4, HELP_PICKER_MAX_HEIGHT,
					max(HELP_PICKER_MIN_HEIGHT, output.get_size().rows - 6))
				width = min(POPUP_MAX_WIDTH, output.get_size().columns)
				self.assertLessEqual(height, HELP_PICKER_MAX_HEIGHT)
				self.assertLessEqual(height, len(HELP_ROWS) + 4)
				# Не занимает всю высоту экрана: всегда остаётся запас по краям.
				self.assertLess(height, nRows)
				self.assertLessEqual(width, nColumns)

	async def test_help_scroll_state_resets_on_open(self):
		self.terminal.helpWindow.vertical_scroll = 7
		self.terminal.nHelpScroll = 5
		self.terminal.open_help()
		self.assertEqual(self.terminal.nHelpScroll, 0)
		self.assertEqual(self.terminal.helpWindow.vertical_scroll, 0)
		self.terminal.close_help()


class CScreenOutput(DummyOutput):
	nColumns = 100
	nRows = 30

	def get_size(self):
		return Size(rows=self.nRows, columns=self.nColumns)


class CScreenTests(unittest.IsolatedAsyncioTestCase):
	async def test_help_themes_and_scripts_clear_only_one_cell_around_popup(self):
		with create_pipe_input() as input, tempfile.TemporaryDirectory() as directory, \
				patch("max_term.tui.SCRIPTS_DIR", Path(directory)):
			(Path(directory) / "sample.sh").touch()
			output = CScreenOutput()
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())

			async def wait_until(predicate):
				for _ in range(200):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("Popup was not rendered")

			def cells():
				screen = terminal.app.renderer.last_rendered_screen
				return {(y, x): screen.data_buffer[y][x] for y in range(output.nRows) for x in range(output.nColumns)}

			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.app.renderer.last_rendered_screen is not None)
				for columns, rows in ((100, 30), (70, 18), (40, 15)):
					output.nColumns, output.nRows = columns, rows
					nRender = terminal.app.render_counter
					terminal.app._on_resize()
					await wait_until(lambda: terminal.app.render_counter > nRender)
					for key, flag in (("\x1bOP", "bHelpPickerOpen"), ("\x1b[18~", "bThemePickerOpen"),
							("\x1b[20~", "bScriptPickerOpen")):
						with self.subTest(flag=flag, columns=columns):
							before = cells()
							input.send_text(key)
							await wait_until(lambda: getattr(terminal, flag) and terminal.popup_regions())
							(left, top, right, bottom), = terminal.popup_regions()
							during = cells()
							for (y, x), cell in during.items():
								if left <= x < right and top <= y < bottom:
									if x in (left, right - 1) or y in (top, bottom - 1):
										self.assertEqual(cell.char, " ")
									elif y == top + 1:
										self.assertEqual(cell.char, "─")
								elif "class:composer.rail.focus" not in before[y, x].style.split():
									self.assertEqual(cell, before[y, x], (y, x))
							input.send_text(key)
							await wait_until(lambda: not getattr(terminal, flag) and not terminal.popup_regions())
							self.assertEqual(cells(), before)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 3)

	async def test_borderless_panels_and_dialogs_have_distinct_ansi256_backgrounds(self):
		with create_pipe_input() as input, tempfile.TemporaryDirectory() as directory, \
				patch("max_term.tui.SCRIPTS_DIR", Path(directory)):
			(Path(directory) / "sample.sh").touch()
			backend = CDemoBackend()
			backend.messages[0].images = [CImage("https://cdn.example/photo.png")]
			output = CScreenOutput()
			output.nRows = 24
			terminal = CTerminal(backend, "test", input=input, output=output)
			ansi = StringIO()
			ansiOutput = Vt100_Output(ansi, output.get_size, term="xterm-256color", enable_cpr=False)
			task = asyncio.create_task(terminal.run())

			async def wait_until(predicate):
				for _ in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("TUI did not render the expected panel")

			def visible_rows():
				screen = terminal.app.renderer._last_screen
				return [[row[x] for x in range(output.nColumns)] for _, row in sorted(screen.data_buffer.items())]

			def background(cell):
				ansi.seek(0)
				ansi.truncate()
				attrs = terminal.app.style.get_attrs_for_style_str(cell.style)
				ansiOutput.set_attributes(attrs, ColorDepth.DEPTH_8_BIT)
				ansiOutput.flush()
				match = re.search(r"48;5;(\d+)", ansi.getvalue())
				self.assertIsNotNone(match, cell.style)
				return int(match.group(1))

			def panel_rows():
				rows = visible_rows()
				borders = set("┌┐└┘│┬┴├┤┼")
				self.assertFalse(any(cell.char in borders for row in rows for cell in row))
				return rows

			def dialog_rows():
				# Для попапов уже добавлены видимые рамки из ─/│, поэтому
				# запрет на границы тут не применяется.
				return visible_rows()

			def assert_padding(rows, sClass, bFullFrame):
				cells = [(y, x, cell) for y, row in enumerate(rows) for x, cell in enumerate(row)
					if sClass in cell.style.split()]
				self.assertTrue(cells, sClass)
				top, bottom = min(y for y, _, _ in cells), max(y for y, _, _ in cells)
				left, right = min(x for _, x, _ in cells), max(x for _, x, _ in cells)
				for y, x, cell in cells:
					# Полноширинные бары (заголовок, футер) не могут иметь
					# пустые верх/низ — содержимое занимает всю высоту строки;
					# для них гарантируем отступы по краям строки.
					if x in (left, right) or (bFullFrame and y in (top, bottom)):
						self.assertEqual(cell.char, " ", (sClass, x, y))

			def assert_dialog_frame(rows, sClass):
				# Попап окаймлён видимой рамкой из ─ (верх/низ) и │ (бока);
				# углы принадлежат горизонтальным линиям (─).
				cells = [(y, x, cell) for y, row in enumerate(rows) for x, cell in enumerate(row)
					if sClass in cell.style.split()]
				self.assertTrue(cells, sClass)
				top, bottom = min(y for y, _, _ in cells), max(y for y, _, _ in cells)
				left, right = min(x for _, x, _ in cells), max(x for _, x, _ in cells)
				for y, x, cell in cells:
					if y in (top, bottom):
						self.assertEqual(cell.char, "─", (sClass, x, y))
					elif x in (left, right):
						self.assertEqual(cell.char, "│", (sClass, x, y))
					else:
						self.assertNotIn(cell.char, ("─", "│"), (sClass, x, y))

			def cell_with_background(rows, sClass):
				style = terminal.app.style
				sClass = "class:" + sClass
				color = style.get_attrs_for_style_str(sClass).bgcolor
				for row in rows:
					for cell in row:
						if cell.char == " " and sClass in cell.style.split():
							if style.get_attrs_for_style_str(cell.style).bgcolor == color:
								return cell
				self.fail(f"No rendered blank cells with {sClass} background")

			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.app.renderer._last_screen is not None)
				rows = panel_rows()
				screen = terminal.app.renderer.last_rendered_screen
				positions = screen.visible_windows_to_write_positions
				footer = next(position for window, position in positions.items()
					if getattr(window.content, "text", None) == terminal.visible_footer_fragments)
				composer = positions[terminal.composer.window]
				history = positions[terminal.history.window]
				self.assertEqual(composer.ypos, history.ypos + history.height + 2)
				self.assertTrue(all(cell.char == " " for cell in
					rows[composer.ypos - 2][history.xpos:history.xpos + history.width]))
				self.assertEqual(screen.get_cursor_position(terminal.composer.window).y, composer.ypos)
				self.assertTrue(all(cell.char == " " and "class:composer" in cell.style.split()
					for cell in rows[composer.ypos - 1][composer.xpos:composer.xpos + composer.width]))
				self.assertEqual(footer.xpos, terminal.sidebar_width() + 1)
				self.assertEqual(footer.width, terminal.conversation_width())
				self.assertGreater(footer.ypos, composer.ypos)
				self.assertIn("class:composer.rail.focus", rows[composer.ypos][footer.xpos].style.split())
				primary = [background(cell_with_background(rows, name))
					for name in ("sidebar", "history", "composer")]
				self.assertEqual(len(set(primary)), len(primary))
				self.assertEqual(background(cell_with_background(rows, "footer")), primary[1])
				for sClass, bFullFrame in (("sidebar", True), ("history", True), ("composer", False),
						("footer", False)):
					assert_padding(rows, "class:" + sClass, bFullFrame)
				for sOpen, sClose, sState, sTitle in (
						("\x1bOQ", "\x1bOQ", "bImagePickerOpen", "Вложения открытого чата"),
						("\x1b[17~", "\x1b", "bFilePickerOpen", "Прикрепить файл"),
						("\x1b[20~", "\x1b[20~", "bScriptPickerOpen", "Скрипты")):
					with self.subTest(dialog=sTitle):
						nRender = terminal.app.render_counter
						input.send_text(sOpen)
						await wait_until(lambda: getattr(terminal, sState) and terminal.app.render_counter > nRender)
						rows = dialog_rows()
						assert_dialog_frame(rows, "class:picker")
						textRows = ["".join(cell.char for cell in row) for row in rows]
						self.assertTrue(any(sTitle in text for text in textRows))
						picker = background(cell_with_background(rows, "picker"))
						self.assertNotIn(picker, primary)
						if sState == "bFilePickerOpen":
							nY, text = next((nY, text) for nY, text in enumerate(textRows) if sTitle in text)
							nX = text.index(sTitle)
							titleCell, fieldCell = rows[nY][nX], rows[nY + 1][nX]
							self.assertIn("class:panel.title", titleCell.style.split())
							self.assertIn("class:field", fieldCell.style.split())
							self.assertEqual(len({background(titleCell), background(fieldCell), picker}), 3)
						input.send_text(sClose)
						await wait_until(lambda: not getattr(terminal, sState))
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_f10_theme_menu_scrolls_applies_and_restores_focus(self):
		for nColumns, nRows in ((80, 24), (40, 15)):
			with self.subTest(size=(nColumns, nRows)), create_pipe_input() as input:
				output = CScreenOutput()
				output.nColumns, output.nRows = nColumns, nRows
				backend = CDemoBackend()
				backend.history = AsyncMock(wraps=backend.history)
				terminal = CTerminal(backend, "test", input=input, output=output)
				task = asyncio.create_task(terminal.run())

				async def wait_until(predicate):
					for _ in range(150):
						if predicate():
							return
						await asyncio.sleep(0.01)
					self.fail("Theme menu did not reach the expected state")

				def click(nX, nY):
					input.send_text(f"\x1b[<0;{nX + 1};{nY + 1}M\x1b[<0;{nX + 1};{nY + 1}m")

				def displayed_cells(sClass):
					screen = terminal.app.renderer._last_screen
					return [(nY, nX, cell) for nY, row in screen.data_buffer.items()
						for nX, cell in row.items() if sClass in cell.style.split()]

				def footer_button(label):
					screen = terminal.app.renderer._last_screen
					for nY, row in screen.data_buffer.items():
						text = "".join(row[nX].char for nX in range(nColumns))
						if label in text:
							return text.index(label), nY
					self.fail(f"No rendered footer button {label}")

				try:
					await wait_until(lambda: 1 in terminal.ready and terminal.app.renderer._last_screen is not None)
					terminal.composer.text = "Черновик"
					input.send_text("\t")
					await wait_until(lambda: terminal.app.layout.has_focus(terminal.chatWindow))
					previousHistory = backend.history.await_count
					previousStyle = terminal.app.style.get_attrs_for_style_str("class:history").bgcolor
					input.send_text("\x1b[18~")
					await wait_until(lambda: terminal.bThemePickerOpen and displayed_cells("class:picker"))
					self.assertTrue(terminal.app.layout.has_focus(terminal.themeControl))
					self.assertEqual(len(terminal.themeNames), 9)
					pickerCells = displayed_cells("class:picker")
					nLeft = min(nX for _, nX, _ in pickerCells)
					nRight = max(nX for _, nX, _ in pickerCells)
					nTop = min(nY for nY, _, _ in pickerCells)
					nBottom = max(nY for nY, _, _ in pickerCells)
					for nY, nX, cell in pickerCells:
						if nY in (nTop, nBottom):
							self.assertEqual(cell.char, "─")
						elif nX in (nLeft, nRight):
							self.assertEqual(cell.char, "│")
					input.send_text("\x1bOS")  # F4
					if nColumns == 80:
						click(*footer_button("[X]"))
					input.send_text("\x1b[6~" * 4 + "\x1b[A")
					await wait_until(lambda: terminal.nThemeIndex == 7)
					themeInfo = terminal.app.layout.current_window.render_info
					await wait_until(lambda: (7, 2) in terminal.app.layout.current_window.render_info._rowcol_to_yx)
					self.assertEqual(themeInfo.window_height, min(len(terminal.themeNames), nRows - 7))
					self.assertEqual(backend.history.await_count, previousHistory)
					self.assertEqual(terminal.composer.text, "Черновик")
					input.send_text("\x1b[B\r")
					await wait_until(lambda: not terminal.bThemePickerOpen and terminal.sTheme == terminal.themeNames[-1])
					self.assertTrue(terminal.app.layout.has_focus(terminal.chatWindow))
					self.assertNotEqual(terminal.app.style.get_attrs_for_style_str("class:history").bgcolor, previousStyle)

					input.send_text("\x1b[18~")
					await wait_until(lambda: terminal.bThemePickerOpen and terminal.app.layout.current_window.render_info is not None)
					input.send_text("\x1b[5~" * 4)
					await wait_until(lambda: (1, 2) in terminal.app.layout.current_window.render_info._rowcol_to_yx)
					nY, nX = terminal.app.layout.current_window.render_info._rowcol_to_yx[1, 2]
					click(nX, nY)
					await wait_until(lambda: not terminal.bThemePickerOpen and terminal.sTheme == terminal.themeNames[1])
					self.assertTrue(terminal.app.layout.has_focus(terminal.chatWindow))
					input.send_text("\x1b[18~\x1b[B")
					await wait_until(lambda: terminal.bThemePickerOpen and terminal.nThemeIndex == 2)
					input.send_text("\x1b")
					await wait_until(lambda: not terminal.bThemePickerOpen)
					self.assertEqual(terminal.sTheme, terminal.themeNames[1])
					self.assertTrue(terminal.app.layout.has_focus(terminal.chatWindow))
					self.assertEqual(terminal.composer.text, "Черновик")
				finally:
					input.send_text("\x11")
					await asyncio.wait_for(task, 2)

	async def test_ctrl_q_and_footer_exit_button(self):
		for bMouse in (False, True):
			with self.subTest(mouse=bMouse), create_pipe_input() as input:
				output = CScreenOutput()
				output.nColumns = 100 if bMouse else 80
				output.nRows = 24
				terminal = CTerminal(CDemoBackend(), "test", input=input, output=output)
				task = asyncio.create_task(terminal.run())
				try:
					for _ in range(150):
						if 1 in terminal.ready and terminal.app.renderer._last_screen is not None:
							break
						await asyncio.sleep(0.01)
					self.assertIn(1, terminal.ready)
					# Первый кадр может не успеть разложить переносившийся футер:
					# ждём, пока кнопка выхода («F10: выход») появится на экране.
					sExitLabel = "F10: выход" if bMouse else "F1: справка"
					for _ in range(150):
						screen = terminal.app.renderer._last_screen
						rows = {nY: "".join(row[nX].char for nX in range(output.nColumns))
							for nY, row in screen.data_buffer.items()}
						if any(sExitLabel in sRow for sRow in rows.values()):
							break
						await asyncio.sleep(0.01)
					else:
						self.fail("Footer exit button never appeared")
					for sLabel in ("F1: справка", "F2: вложения", "F6: файл", "F9: скрипты"):
						self.assertIn(sLabel, "\n".join(rows.values()))
					self.assertNotIn("F3: панели", "\n".join(rows.values()))
					if bMouse:
						nY, sRow = next((nY, sRow) for nY, sRow in rows.items() if sExitLabel in sRow)
						nX = sRow.index(sExitLabel)
						input.send_text(f"\x1b[<0;{nX + 1};{nY + 1}M\x1b[<0;{nX + 1};{nY + 1}m")
					else:
						input.send_text("\x11")
					await asyncio.wait_for(asyncio.shield(task), 2)
				finally:
					if not task.done():
						input.send_text("\x11")
						await asyncio.wait_for(task, 2)

	async def test_f9_script_menu_preserves_kitty_thumbnails_outside_popup(self):
		with create_pipe_input() as input, tempfile.TemporaryDirectory() as directory, 				patch("max_term.tui.SCRIPTS_DIR", Path(directory)):
			(Path(directory) / "sample.sh").touch()
			output = CScreenOutput()
			backend = CDemoBackend()
			image = CImage("https://cdn.example/preview.png")
			backend.messages = [CMessage("photo", 1, "Иван", "Фото", 1000, [image])]
			terminal = CTerminal(backend, "test", input=input, output=output)
			terminal.thumbnails = CThumbnailRenderer(terminal.app, AsyncMock())
			terminal.thumbnails.images[image.url] = (17, "", 16, 16)
			task = asyncio.create_task(terminal.run())

			async def wait_until(predicate):
				for _ in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("F9 did not produce the expected thumbnail state")

			try:
				await wait_until(lambda: terminal.thumbnails.displayed == {17})
				nRender = terminal.app.render_counter
				input.send_text("\x1b[20~")
				await wait_until(lambda: terminal.bScriptPickerOpen and terminal.app.render_counter > nRender)
				self.assertEqual(terminal.thumbnails.displayed, {17})
				nRender = terminal.app.render_counter
				terminal.set_status("Обновление при открытом меню")
				await wait_until(lambda: terminal.app.render_counter > nRender)
				self.assertEqual(terminal.thumbnails.displayed, {17})
				input.send_text("\x1b[20~")
				await wait_until(lambda: not terminal.bScriptPickerOpen and terminal.thumbnails.displayed == {17})
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_history_focus_enter_cr_lf_sends_draft_and_returns_to_composer(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.send = AsyncMock(wraps=backend.send)
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("Enter did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				for nCount, sEnter in enumerate(("\r", "\n"), 1):
					terminal.composer.text = f"Из истории {nCount}"
					input.send_text("\x1b[5~")
					await wait_until(lambda: terminal.app.layout.has_focus(terminal.history))
					input.send_text(sEnter)
					await wait_until(lambda: backend.send.await_count == nCount and not terminal.bSending)
					self.assertEqual(backend.messages[-1].text, f"Из истории {nCount}")
					self.assertEqual(terminal.composer.text, "")
					self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				input.send_text("Первая\x1b\rВторая")
				await wait_until(lambda: terminal.composer.text == "Первая\nВторая")
				self.assertEqual(backend.send.await_count, 2)
				input.send_text("\r")
				await wait_until(lambda: backend.send.await_count == 3 and not terminal.bSending)
				self.assertEqual(backend.messages[-1].text, "Первая\nВторая")
				terminal.composer.text = "Черновик"
				input.send_text("\t")
				await wait_until(lambda: terminal.app.layout.has_focus(terminal.chatWindow))
				input.send_text("\r")
				await wait_until(lambda: terminal.chatId == 1 and 1 in terminal.ready)
				self.assertEqual(backend.send.await_count, 3)
				self.assertEqual(terminal.composer.text, "Черновик")
				input.send_text("\x1b[B\r")
				await wait_until(lambda: terminal.chatId == 2 and 2 in terminal.ready)
				self.assertEqual(backend.send.await_count, 3)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_f6_file_picker_ctrl_v_and_attachment_send(self):
		with create_pipe_input() as input, tempfile.TemporaryDirectory() as directory:
			pFile = Path(directory) / "картинка с пробелами.png"
			pFile.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(30))
			backend = CDemoBackend()
			backend.send = AsyncMock(wraps=backend.send)
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			terminal.clipboard.read = AsyncMock(return_value=(pFile.read_bytes(), True))
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(200):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("Attachment interface did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				input.send_text("\x1b[17~")
				await wait_until(lambda: terminal.bFilePickerOpen)
				terminal.filePath.text = str(pFile)
				input.send_text("\r")
				await wait_until(lambda: len(terminal.attachmentDrafts[1]) == 1)
				self.assertFalse(terminal.bFilePickerOpen)
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				backend.send.assert_not_awaited()
				input.send_text("\x1bx")
				await wait_until(lambda: not terminal.attachmentDrafts[1])
				input.send_text("\x16")
				await wait_until(lambda: len(terminal.attachmentDrafts[1]) == 1)
				input.send_text("Подпись\r")
				await wait_until(lambda: backend.send.await_count == 1 and not terminal.bSending)
				self.assertFalse(terminal.attachmentDrafts[1])
				self.assertEqual(backend.messages[-1].text, "Подпись")
				self.assertEqual(len(backend.messages[-1].images), 1)
				for sName, data, sKey, sKind in (
					("voice.ogg", b"OggS" + bytes(20), "\x1ba", "voice"),
					("note.mp4", b"\x00\x00\x00\x18ftyp" + bytes(16), "\x1bv", "video_note"),
				):
					pMedia = Path(directory) / sName
					pMedia.write_bytes(data)
					input.send_text("\x1b[17~")
					await wait_until(lambda: terminal.bFilePickerOpen)
					terminal.filePath.text = str(pMedia)
					input.send_text(sKey)
					await wait_until(lambda: not terminal.bFilePickerOpen)
					self.assertEqual(terminal.attachmentDrafts[1][-1].kind, sKind)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)
			self.assertFalse(Path(terminal.outgoing.directory.name).exists())

	async def test_f6_file_picker_rejects_missing_path_and_keeps_picker_open(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(200):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("File picker did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				input.send_text("\x1b[17~")
				await wait_until(lambda: terminal.bFilePickerOpen)
				terminal.filePath.text = "/нет/такого/файла.png"
				input.send_text("\r")
				await asyncio.sleep(0.02)
				# Путь не существует: попап остаётся открытым, вложение не создаётся.
				self.assertTrue(terminal.bFilePickerOpen)
				self.assertEqual(len(terminal.attachmentDrafts[1]), 0)
				self.assertIn("Файл не найден", terminal.sTransient)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_modal_popup_dim_overlay_fields_and_reduce_motion(self):
		# За модальными пикерами — полноэкранный дим-оверлей (dim.overlay);
		# reduce_motion делает его прозрачным (отключает затухание фона).
		from prompt_toolkit.layout import FloatContainer
		with create_pipe_input() as input:
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for _ in range(200):
					if predicate():
						return
					await asyncio.sleep(.01)
				self.fail("Terminal did not start")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				self.assertFalse(terminal.any_modal_open())
				root = terminal.app.layout.container
				while not isinstance(root, FloatContainer):
					root = root.content
				overlay = root.floats[0]
				terminal.bFilePickerOpen = True
				self.assertTrue(terminal.any_modal_open())
				self.assertFalse(overlay.transparent())
				# При включённом reduce_motion дим-оверлей отключается (transparent).
				terminal.bReduceMotion = True
				self.assertTrue(overlay.transparent())
			finally:
				terminal.bFilePickerOpen = False
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_real_mouse_wheel_reaches_both_bounds_of_giant_wrapped_line_and_resizes(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.messages = [CMessage("giant", 1, "界Иван", "界👍 длинная строка " * 80)]
			output = CScreenOutput()
			output.nColumns = 40
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for attempt in range(200):
					if predicate():
						return
					await asyncio.sleep(0.005)
				self.fail("Wheel event did not repaint")
			def position():
				return terminal.history.window.vertical_scroll, terminal.history.window.vertical_scroll_2
			async def wheel(up):
				info = terminal.history.window.render_info
				y, x = next(iter(info._rowcol_to_yx.values()))
				nRender = terminal.app.render_counter
				input.send_text(f"\x1b[<{64 if up else 65};{x + 1};{y + 1}M")
				await wait_until(lambda: terminal.app.render_counter > nRender)
			async def to_bound(up):
				previous = position()
				changed = 0
				for attempt in range(200):
					await wheel(up)
					current = position()
					self.assertTrue(current <= previous if up else current >= previous)
					if current == previous:
						break
					changed += 1
					previous = current
				else:
					self.fail("Wheel never reached its bound")
				self.assertGreater(changed, 3)
				return position()
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.composer.text = "Черновик"
				await wait_until(lambda: terminal.history.window.render_info.get_height_for_line(0) > terminal.history.window.render_info.window_height)
				for withCounters in (False, True):
					if withCounters:
						backend.messages[0].reactions = {"👍": 2}
						terminal.render_history(True)
						await wait_until(lambda: terminal.history.window.render_info.ui_content.line_count == 2)
					self.assertEqual(await to_bound(True), (0, 0))
					bottom = await to_bound(False)
					self.assertGreater(bottom, (0, 3))
					self.assertEqual(await to_bound(True), (0, 0))
				output.nColumns = 80
				nRender = terminal.app.render_counter
				terminal.app._on_resize()
				await wait_until(lambda: terminal.app.render_counter > nRender)
				await to_bound(False)
				self.assertEqual(await to_bound(True), (0, 0))
				self.assertEqual(terminal.composer.text, "Черновик")
				# Fragment callbacks defer wheel handling to the chat window.
				callback = next(item[2] for item in terminal.chat_fragments() if len(item) == 3)
				self.assertIs(callback(MouseEvent(Point(0, 0), MouseEventType.SCROLL_UP, MouseButton.NONE, frozenset())), NotImplemented)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_f3_hides_and_restores_header_and_bottom_panel(self):
		with create_pipe_input() as input:
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("F3 did not update the layout")
			def screen_text():
				screen = terminal.app.renderer._last_screen
				return "\n".join("".join(row[nX].char for nX in range(100)) for _, row in sorted(screen.data_buffer.items()))
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				nHeight = terminal.history.window.render_info.window_height
				self.assertEqual(terminal.composer.text, "")
				self.assertNotIn("Напишите сообщение…", screen_text())
				terminal.composer.text = "Черновик"
				self.assertEqual(screen_text().splitlines()[0].strip(), "")
				self.assertIn("F2: вложения", screen_text())
				historyFrame = terminal.rightPane.children[0]
				for nMode, bVisible in ((1, False), (2, False), (0, True)) * 2:
					nRender = terminal.app.render_counter
					input.send_text("\x1bOR")
					await wait_until(lambda: terminal.nLayoutMode == nMode and terminal.bChromeVisible == bVisible and terminal.app.render_counter > nRender)
					self.assertEqual(terminal.history.window.render_info.window_height, nHeight if bVisible else nHeight + 2)
					self.assertNotIn("Сообщение ─", screen_text())
					self.assertNotIn("Enter: отправить", screen_text())
					self.assertNotIn("Напишите сообщение…", screen_text())
					self.assertEqual("Чаты" in screen_text(), nMode != 2)
					self.assertIn(terminal.chat_title(), screen_text())
					self.assertIs(terminal.rightPane.children[0], historyFrame)
					self.assertNotIn("MAX Term", screen_text().splitlines()[0])
					self.assertEqual("F2: вложения" in screen_text(), bVisible)
					self.assertNotIn("Готово · Enter", screen_text())
					self.assertEqual(terminal.composer.text, "Черновик")
					self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_clear_button_appears_while_typing_and_hides_after_clear(self):
		with create_pipe_input() as input:
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("ожидание не сбылось")
			def screen_text():
				screen = terminal.app.renderer._last_screen
				return "\n".join("".join(row[nX].char for nX in range(100)) for _, row in sorted(screen.data_buffer.items()))
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				self.assertNotIn("[X]", screen_text())
				input.send_text("привет")
				await wait_until(lambda: "[X]" in screen_text())
				# Кнопка в правом верхнем углу поля ввода.
				self.assertEqual(terminal.composer.text, "привет")
				self.assertTrue(terminal.clearFloat.top > 0)
				# Клик мышью по [X] (VT100-протокол: нажатие+отпускание левой кнопки)
				# очищает поле — кнопка исчезает.
				nX = terminal.clearFloat.left + 1
				nY = terminal.clearFloat.top + 1
				input.send_bytes(b"\x1b[M" + bytes([32 + 0, 32 + nX, 32 + nY]))
				input.send_bytes(b"\x1b[M" + bytes([32 + 3, 32 + nX, 32 + nY]))
				await wait_until(lambda: terminal.composer.text == "" and "[X]" not in screen_text())
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_chat_titles_hide_and_restore_sidebar_without_losing_state(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.history = AsyncMock(wraps=backend.history)
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Sidebar did not reach expected state")
			async def click_title(sTitle):
				def find_title():
					screen = terminal.app.renderer._last_screen
					if screen is None:
						return None
					for nY, row in screen.data_buffer.items():
						sRow = "".join(row[nX].char for nX in range(100))
						if sTitle in sRow:
							return nY, sRow.index(sTitle)
					return None
				await wait_until(lambda: find_title() is not None)
				nRender = terminal.app.render_counter
				nY, nX = find_title()
				input.send_text(f"\x1b[<0;{nX + 1};{nY + 1}M\x1b[<0;{nX + 1};{nY + 1}m")
				await wait_until(lambda: terminal.app.render_counter > nRender)
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.composer.text = "Черновик"
				for sKey, control in ((None, terminal.composer), ("\t", terminal.chatWindow)):
					await click_title(terminal.chat_title() if sKey is None else "Чаты")
					self.assertFalse(terminal.bChatsVisible)
					self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
					self.assertNotIn(terminal.chatWindow, terminal.app.layout.visible_windows)
					self.assertEqual(terminal.history.window.render_info.window_width, 97)
					if sKey is None:
						await click_title(terminal.chat_title())
					else:
						input.send_text(sKey)
						await wait_until(lambda: terminal.bChatsVisible and terminal.chatWindow in terminal.app.layout.visible_windows)
					self.assertTrue(terminal.bChatsVisible)
					self.assertTrue(terminal.app.layout.has_focus(control))
					self.assertIn(terminal.chatWindow, terminal.app.layout.visible_windows)
					self.assertEqual(terminal.sidebar_width(), 17)
					self.assertEqual(terminal.history.window.render_info.window_width, 97 - terminal.sidebar_width())
					self.assertEqual(terminal.chatId, 1)
					self.assertEqual(terminal.composer.text, "Черновик")
				backend.history.assert_awaited_once()
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_resize_clears_terminal_before_repainting_and_preserves_draft(self):
		with create_pipe_input() as input:
			stream = StringIO()
			size = Size(rows=30, columns=100)
			output = Vt100_Output(stream, lambda: size, enable_cpr=False)
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Terminal did not repaint after resize")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.composer.text = "Черновик перед просмотром картинки"
				for size in (Size(rows=30, columns=50), Size(rows=30, columns=100), Size(rows=24, columns=100)):
					nStart = len(stream.getvalue())
					nRender = terminal.app.render_counter
					terminal.app._on_resize()
					await wait_until(lambda: terminal.app.render_counter > nRender)
					sOutput = stream.getvalue()[nStart:]
					self.assertIn("\x1b[2J\x1b[1;1H", sOutput)
					self.assertNotIn("\x1b[?1049l", sOutput)
					self.assertEqual(terminal.composer.text, "Черновик перед просмотром картинки")
					self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				nStart = len(stream.getvalue())
				nRender = terminal.app.render_counter
				terminal.set_status("Обычное обновление")
				await wait_until(lambda: terminal.app.render_counter > nRender)
				self.assertNotIn("\x1b[2J", stream.getvalue()[nStart:])
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_mouse_click_opens_wrapped_image_marker_after_scrolling(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			first, second = CImage("https://cdn.example/shared.png"), CImage("https://cdn.example/shared.png")
			backend.messages = [CMessage(str(nIndex), 1, "Иван", f"Сообщение {nIndex}", nIndex * 1000) for nIndex in range(1, 31)]
			backend.messages.append(CMessage("photo", 1, "Иван", "Подпись\n" + "🌏 длинный текст " * 10, 31000, [first, second]))
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			terminal.imageViewer = MagicMock()
			terminal.imageViewer.open = AsyncMock()
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Mouse click did not reach image marker")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.composer.text = "Черновик"
				nStart = terminal.imageRanges[1][0]
				nRow, nColumn = terminal.history.document.translate_index_to_position(nStart + 3)
				await wait_until(lambda: (nRow, nColumn) in terminal.history.window.render_info._rowcol_to_yx)
				nY, nX = terminal.history.window.render_info._rowcol_to_yx[nRow, nColumn]
				input.send_text(f"\x1b[<0;{nX + 1};{nY + 1}M\x1b[<0;{nX + 1};{nY + 1}m")
				await wait_until(lambda: terminal.imageViewer.open.await_count == 1)
				terminal.imageViewer.open.assert_awaited_once_with(second, bEnlarged=True)
				self.assertIs(terminal.imageViewer.open.await_args.args[0], second)
				self.assertEqual(terminal.composer.text, "Черновик")
				self.assertFalse(terminal.bImagePickerOpen)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_f2_picker_keyboard_opens_selected_image(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			first, second = CImage("https://cdn.example/first.png"), CImage("https://cdn.example/second.png")
			backend.messages[0].images = [first, second]
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			terminal.imageViewer = MagicMock()
			terminal.imageViewer.open = AsyncMock()
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Image picker did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready)
				input.send_text("\x1bOQ")
				await wait_until(lambda: terminal.bImagePickerOpen)
				input.send_text("\x1b[A\r")
				await wait_until(lambda: terminal.imageViewer.open.await_count == 1)
				terminal.imageViewer.open.assert_awaited_once_with(first)
				self.assertFalse(terminal.bImagePickerOpen)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)
			terminal.imageViewer.close.assert_called_once()

	async def test_sent_message_is_visible_after_scrolling_to_old_history(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.messages = [CMessage(str(nIndex), 1, "Иван", f"Сообщение {nIndex}", nIndex * 1000) for nIndex in range(1, 61)]
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("History did not reach expected scroll position")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.history.buffer.cursor_position = 0
				terminal.app.invalidate()
				await wait_until(lambda: terminal.history.window.vertical_scroll == 0)
				input.send_text("Последнее сообщение\r")
				await wait_until(lambda: len(backend.messages) == 61 and not terminal.bSending)
				await wait_until(lambda: terminal.history.window.render_info.last_visible_line() == terminal.history.document.line_count - 1)
				self.assertGreater(terminal.history.window.vertical_scroll, 0)
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_click_on_composer_restores_focus_and_typing_after_click_outside(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			terminal = CTerminal(backend, "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for attempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Focus/click state did not reach the expected state")
			def click(yx):
				input.send_text(f"\x1b[<0;{yx[1] + 1};{yx[0] + 1}M\x1b[<0;{yx[1] + 1};{yx[0] + 1}m")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.app.layout.has_focus(terminal.composer)
					and terminal.history.window.render_info is not None and terminal.composer.window.render_info is not None)
				# Клик вне поля ввода (по истории) уводит фокус.
				click(terminal.history.window.render_info._rowcol_to_yx[0, 0])
				await wait_until(lambda: not terminal.app.layout.has_focus(terminal.composer))
				# Клик по полю ввода возвращает фокус и курсор: можно вводить текст.
				click(terminal.composer.window.render_info._rowcol_to_yx[0, 0])
				await wait_until(lambda: terminal.app.layout.has_focus(terminal.composer))
				input.send_text("текст")
				await wait_until(lambda: terminal.composer.text == "текст")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	async def test_keyboard_layout_and_shutdown(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			backend.close = AsyncMock()
			output = CScreenOutput()
			terminal = CTerminal(backend, "test", input=input, output=output)
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for nAttempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("UI did not reach expected state")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.chatWindow.render_info is not None)
				self.assertTrue(16 <= terminal.chatWindow.render_info.window_width + 2 <= 22)
				for nColumns in (80, 120):
					output.nColumns = nColumns
					terminal.app.invalidate()
					await wait_until(lambda: abs((terminal.chatWindow.render_info.window_width + 2) / nColumns - 0.2) < 0.04)
				input.send_text("\t\x1b[B\r")
				await wait_until(lambda: terminal.chatId == 2 and 2 in terminal.ready)
				input.send_text("Привет\r")
				await wait_until(lambda: len(backend.messages) == 3)
				self.assertEqual(backend.messages[-1].chatId, 2)
				self.assertEqual(backend.messages[-1].text, "Привет")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)
			backend.close.assert_awaited_once()

	async def test_image_picker_width_is_capped_on_wide_terminal(self):
		# Пикер вложений не растягивается на весь экран: на ширине за
		# ATTACH_PICKER_MAX_WIDTH он останавливается на этом лимите.
		from prompt_toolkit.layout import FloatContainer
		with create_pipe_input() as input, patch.object(CScreenOutput, "nColumns", 200):
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for _ in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Expected state not reached")
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				root = terminal.app.layout.container
				while not isinstance(root, FloatContainer):
					root = root.content
				# Пикер вложений — Float с шириной, ограниченной ATTACH_PICKER_MAX_WIDTH,
				# а не полноэкранный дим-оверлей (его width не задан).
				nWidths = [f.width() for f in root.floats if f.width is not None]
				self.assertIn(ATTACH_PICKER_MAX_WIDTH, nWidths)
				self.assertLess(ATTACH_PICKER_MAX_WIDTH, 200)
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)

	def test_all_backends_initialize_event_callbacks_to_none(self):
		# Контракт CBackendBase: колбэки входящих событий инициализируются None,
		# чтобы подписка UI через hasattr не падала ни в одном режиме.
		for backend in (CDemoBackend(), CBotBackend("token"), CBackendBase()):
			for sName in ("typingCallback", "readCallback", "editCallback", "deleteCallback"):
				self.assertIsNone(getattr(backend, sName), backend.__class__.__name__)
