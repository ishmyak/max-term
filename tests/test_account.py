import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pymax import WebClient
from pymax.protocol import InboundFrame, Opcode

from max_term.account import CAccountBackend
from max_term.model import CFileAttachment, CImage, CMessage


class CAccountTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.temp = tempfile.TemporaryDirectory()
		nMask = os.umask(0o077)
		try:
			self.backend = CAccountBackend(self.temp.name)
		finally:
			os.umask(nMask)

	def tearDown(self):
		self.temp.cleanup()

	def test_session_security_and_web_mode(self):
		self.assertIsInstance(self.backend.client, WebClient)
		self.assertFalse(self.backend.client.extra_config.telemetry)
		self.assertEqual(Path(self.temp.name).stat().st_mode & 0o777, 0o700)
		self.assertEqual(self.backend.client.extra_config.sync.chats_sync, -1)

	async def test_personal_message_mapping(self):
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="Фото", time=1000, attaches=[SimpleNamespace(type="PHOTO")])
		converted = self.backend.convert(message)
		self.assertEqual(converted.chatId, -100)
		self.assertEqual(converted.text, "Фото [PHOTO]")
		self.assertEqual(converted.id, "7")

	async def test_call_attachment_renders_phone_emoji(self):
		from pymax.types.domain.attachments.call import CallAttachment
		call = CallAttachment.model_validate({"_type": "CALL"})
		self.assertEqual(call.type, "CALL")
		with_text = self.backend.convert(SimpleNamespace(id=7, chat_id=-100, sender=42, text="Позвонил", time=1000, attaches=[call]))
		self.assertEqual(with_text.text, "Позвонил 📞")
		self.assertNotIn("[CALL]", with_text.text)
		standalone = self.backend.convert(SimpleNamespace(id=8, chat_id=-100, sender=42, text="", time=1000, attaches=[call]))
		self.assertEqual(standalone.text, "📞")
		self.assertEqual(with_text.images, [])

	async def test_video_attachment_renders_like_photo_with_playback_metadata(self):
		from pymax.types.domain.attachments.video import VideoAttachment
		video = VideoAttachment.model_validate({"_type": "VIDEO", "height": 720, "width": 1280, "videoId": 42,
			"thumbnail": "https://cdn.example/thumb.jpg", "token": "secret", "videoType": 1})
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="Смотри", time=1000, attaches=[video])
		converted = self.backend.convert(message)
		self.assertEqual(converted.text, "Смотри")
		self.assertNotIn("[VIDEO]", converted.text)
		self.assertEqual(len(converted.images), 1)
		image = converted.images[0]
		self.assertEqual((image.url, image.label, image.kind, image.videoId, image.chatId, image.messageId),
			("https://cdn.example/thumb.jpg", "Видео", "video", 42, -100, "7"))

	async def test_video_without_thumbnail_keeps_marker(self):
		from pymax.types.domain.attachments.video import VideoAttachment
		video = VideoAttachment.model_validate({"_type": "VIDEO", "height": 720, "width": 1280, "videoId": 42,
			"thumbnail": "https://cdn.example/thumb.jpg", "token": "secret", "videoType": 1})
		video.thumbnail = None
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[video])
		converted = self.backend.convert(message)
		self.assertEqual(converted.text, "[VIDEO]")
		self.assertEqual(converted.images, [])

	async def test_video_url_requests_playable_link_from_server(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.get_video_by_id = AsyncMock(return_value=SimpleNamespace(url="https://cdn.example/video.mp4"))
		image = CImage("https://cdn.example/thumb.jpg", "Видео", kind="video", videoId=42, chatId=-100, messageId="7")
		self.assertEqual(await self.backend.video_url(image), "https://cdn.example/video.mp4")
		self.backend.client.get_video_by_id.assert_awaited_once_with(chat_id=-100, message_id=7, video_id=42)

	async def test_video_url_rejects_non_video_and_missing_server_url(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		with self.assertRaises(ValueError):
			await self.backend.video_url(CImage("https://cdn.example/photo.png"))
		self.backend.client.get_video_by_id = AsyncMock(return_value=None)
		image = CImage("https://cdn.example/thumb.jpg", "Видео", kind="video", videoId=42, chatId=-100, messageId="7")
		with self.assertRaisesRegex(RuntimeError, "MAX не вернул ссылку на видео"):
			await self.backend.video_url(image)

	async def test_video_url_external_link_without_direct_url_is_explained(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.get_video_by_id = AsyncMock(return_value=SimpleNamespace(url=None, external="https://player.example/v/123"))
		image = CImage("https://cdn.example/thumb.jpg", "Видео", kind="video", videoId=42, chatId=-100, messageId="7")
		with self.assertRaisesRegex(RuntimeError, "внешняя ссылка на видео"):
			await self.backend.video_url(image)

	async def test_file_attachment_converts_to_downloadable_entry(self):
		from pymax.types.domain.attachments.file import FileAttachment
		file = FileAttachment.model_validate({"_type": "FILE", "fileId": 99, "name": "отчёт.pdf", "size": 2048, "token": "secret"})
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="Документы", time=1000, attaches=[file])
		converted = self.backend.convert(message)
		self.assertEqual(converted.text, "Документы")
		self.assertNotIn("[FILE]", converted.text)
		self.assertEqual(converted.images, [])
		self.assertEqual(len(converted.files), 1)
		item = converted.files[0]
		self.assertEqual((item.name, item.size, item.fileId, item.chatId, item.messageId, item.kind),
			("отчёт.pdf", 2048, 99, -100, "7", "file"))
		standalone = self.backend.convert(SimpleNamespace(id=8, chat_id=-100, sender=42, text="", time=1000, attaches=[file]))
		self.assertEqual(standalone.text, "")

	async def test_file_url_requests_download_link_from_server(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.get_file_by_id = AsyncMock(return_value=SimpleNamespace(url="https://cdn.example/report.pdf"))
		file = CFileAttachment("отчёт.pdf", size=2048, fileId=99, chatId=-100, messageId="7")
		self.assertEqual(await self.backend.file_url(file), "https://cdn.example/report.pdf")
		self.backend.client.get_file_by_id.assert_awaited_once_with(chat_id=-100, message_id=7, file_id=99)

	async def test_file_url_rejects_non_file_and_missing_server_url(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		with self.assertRaises(ValueError):
			await self.backend.file_url(CFileAttachment("a.txt", size=1))
		self.backend.client.get_file_by_id = AsyncMock(return_value=None)
		file = CFileAttachment("a.txt", size=1, fileId=99, chatId=-100, messageId="7")
		with self.assertRaisesRegex(RuntimeError, "MAX не вернул ссылку на файл"):
			await self.backend.file_url(file)

	async def test_forwarded_video_attachment_renders_thumbnail(self):
		from pymax.types.domain.attachments.video import VideoAttachment
		video = VideoAttachment.model_validate({"_type": "VIDEO", "height": 720, "width": 1280, "videoId": 103,
			"thumbnail": "https://cdn.example/thumb.jpg", "token": "secret", "videoType": 1})
		link = SimpleNamespace(type="FORWARD", message=SimpleNamespace(id=101, chat_id=None, attaches=[video]))
		message = SimpleNamespace(id=102, chat_id=-100, sender=42, text="", time=1000, attaches=[], link=link)
		converted = self.backend.convert(message)
		self.assertEqual(converted.text, "")
		self.assertIsNone(converted.reply)
		self.assertEqual(len(converted.images), 1)
		image = converted.images[0]
		self.assertEqual((image.kind, image.videoId, image.chatId, image.messageId),
			("video", 103, -100, "102"))

	async def test_forwarded_photo_and_file_attachments_merge_into_message(self):
		from pymax.types.domain.attachments.photo import PhotoAttachment
		from pymax.types.domain.attachments.file import FileAttachment
		photo = PhotoAttachment.model_validate({"_type": "PHOTO", "baseUrl": "https://cdn.example/forward.png", "height": 100, "width": 200, "photoId": 7, "photoToken": "t"})
		file = FileAttachment.model_validate({"_type": "FILE", "fileId": 5, "name": "архив.zip", "size": 1024, "token": "t"})
		link = SimpleNamespace(type="FORWARD", message=SimpleNamespace(id=99, chat_id=None, attaches=[photo, file]))
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[], link=link)
		converted = self.backend.convert(message)
		self.assertEqual(len(converted.images), 1)
		self.assertEqual(converted.images[0].url, "https://cdn.example/forward.png")
		self.assertEqual(len(converted.files), 1)
		self.assertEqual(converted.files[0].name, "архив.zip")
		self.assertEqual(converted.files[0].messageId, "7")

	async def test_forward_without_source_message_keeps_empty_body(self):
		link = SimpleNamespace(type="FORWARD", message=None)
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[], link=link)
		converted = self.backend.convert(message)
		self.assertEqual(converted.text, "")
		self.assertEqual(converted.images, [])
		self.assertEqual(converted.files, [])

	async def test_control_pin_attachment_becomes_pinned_reference(self):
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[
			SimpleNamespace(type="CONTROL", event="pin", pinnedMessage={"id": 777, "text": "закреплено"}),
		])
		converted = self.backend.convert(message)
		self.assertEqual(converted.pins, [777])
		self.assertNotIn("[CONTROL]", converted.text)

	async def test_control_pin_without_id_stays_technical_marker(self):
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[
			SimpleNamespace(type="CONTROL", event="pin", pinnedMessage={"text": "без id"}),
		])
		converted = self.backend.convert(message)
		self.assertEqual(converted.pins, [])
		self.assertIn("[CONTROL]", converted.text)

	async def test_control_non_pin_events_stay_technical_marker(self):
		for sEvent in ("system", "new", "joinByLink"):
			message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000,
				attaches=[SimpleNamespace(type="CONTROL", event=sEvent)])
			converted = self.backend.convert(message)
			self.assertEqual(converted.pins, [])
			self.assertIn("[CONTROL]", converted.text)

	async def test_forward_control_pin_is_collected_from_source_message(self):
		source = SimpleNamespace(id=5, chat_id=-100, sender=42, text="", time=1000,
			attaches=[SimpleNamespace(type="CONTROL", event="pin", pinnedMessage={"id": 888})])
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="переслано", time=1000,
			attaches=[], link=SimpleNamespace(type="FORWARD", message=source))
		converted = self.backend.convert(message)
		self.assertEqual(converted.pins, [888])

	async def test_broken_attachment_does_not_lose_message_and_is_logged(self):
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="Осталось", time=1000)
		with patch.object(self.backend, "collect_attachments", side_effect=RuntimeError("битое вложение")), \
				self.assertLogs("max_term.account", level="ERROR") as logs:
			converted = self.backend.convert(message)
		self.assertEqual(converted.text, "Осталось")
		self.assertEqual(converted.images, [])
		self.assertEqual(converted.files, [])
		self.assertTrue(any("Не удалось разобрать вложения" in sMessage for sMessage in logs.output))

	async def test_photo_attachments_preserve_urls_for_viewer(self):
		from pymax.types.domain.attachments.photo import PhotoAttachment
		photo = PhotoAttachment.model_validate({"_type": "PHOTO", "baseUrl": "https://cdn.example/image.png", "height": 100, "width": 200, "photoId": 7, "photoToken": "private-token"})
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="Смотри", time=1000, attaches=[photo, photo])
		converted = self.backend.convert(message)
		self.assertEqual(len(converted.images), 2)
		self.assertEqual(converted.images[0].url, "https://cdn.example/image.png")
		self.assertEqual(converted.text, "Смотри")

	async def test_dialog_titles_and_sender_names(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=1))
		self.backend.client.contacts = []
		self.backend.client.fetch_chats = AsyncMock(return_value=[
			SimpleNamespace(id=10, type="DIALOG", title=None, participants={1: 0, 2: 0}),
			SimpleNamespace(id=20, type="CHANNEL", title="Новости", participants={}),
		])
		self.backend.client.fetch_users = AsyncMock(return_value=[SimpleNamespace(id=2, names=[SimpleNamespace(name=None, first_name="Иван", last_name="Петров")])])
		chats = await self.backend.list_chats()
		self.assertEqual([chat.title for chat in chats], ["Иван Петров", "Новости"])
		message = SimpleNamespace(id=7, chat_id=10, sender=2, text="Привет", time=0, attaches=[])
		self.assertEqual(self.backend.convert(message).sender, "Иван Петров")
		message.sender = 1
		self.assertEqual(self.backend.convert(message).sender, "Вы")

	async def test_failed_name_lookup_keeps_chats_available(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=1))
		self.backend.client.contacts = []
		self.backend.client.fetch_chats = AsyncMock(return_value=[SimpleNamespace(id=10, type="DIALOG", title=None, participants={1: 0, 2: 0})])
		self.backend.client.fetch_users = AsyncMock(side_effect=ConnectionError())
		chats = await self.backend.list_chats()
		self.assertEqual(chats[0].title, "Диалог 10")

	async def test_own_echo_delivered_once(self):
		self.backend.callback = AsyncMock()
		message = CMessage("1", 42, "Вы", "тест")
		await self.backend.deliver(message)
		await self.backend.deliver(message)
		self.backend.callback.assert_awaited_once_with(message)

	async def test_send_response_without_chat_id_uses_recipient_and_deduplicates_echo(self):
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		message = SimpleNamespace(id=7, chat_id=None, sender=None, text="Привет", time=1000, attaches=[])
		self.backend.client.send_message = AsyncMock(return_value=message)
		await self.backend.send(-100, "Привет")
		delivered = self.backend.callback.await_args.args[0]
		self.assertEqual(delivered.chatId, -100)
		self.assertEqual(delivered.sender, "Вы")
		message.chat_id = -100
		message.sender = 1
		await self.backend.deliver(self.backend.convert(message))
		self.backend.callback.assert_awaited_once()

	async def test_image_send_uses_sdk_photo_and_allows_empty_caption(self):
		from max_term.outgoing import COutgoingImage
		pImage = Path(self.temp.name) / "photo.png"
		pImage.write_bytes(b"image")
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		await self.backend.send(-100, "", attachments=[COutgoingImage(pImage, "Фото")])
		options = self.backend.client.send_message.await_args.kwargs
		self.assertEqual(options["chat_id"], -100)
		self.assertIsNone(options["text"])
		self.assertEqual(options["attachments"][0].path, str(pImage))
		self.assertEqual(await options["attachments"][0].read(), b"image")

	async def test_image_upload_adapter_is_installed_once_and_after_runtime_reset(self):
		from max_term.outgoing import COutgoingImage
		from max_term.uploads import CPhotoUploadService
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		attachments = [COutgoingImage(Path(self.temp.name) / "image.png", "Фото")]
		await self.backend.send(-100, "", attachments=attachments)
		service = self.backend.client._app.api.uploads
		self.assertIsInstance(service, CPhotoUploadService)
		await self.backend.send(-100, "", attachments=attachments)
		self.assertIs(self.backend.client._app.api.uploads, service)
		self.backend.client._app = MagicMock()
		await self.backend.send(-100, "", attachments=attachments)
		self.assertIsInstance(self.backend.client._app.api.uploads, CPhotoUploadService)
		self.assertIsNot(self.backend.client._app.api.uploads, service)

	async def test_history_without_chat_id_uses_requested_chat(self):
		self.backend.client = MagicMock()
		message = SimpleNamespace(id=7, chat_id=None, sender=None, text="Сообщение", time=1000, attaches=[])
		self.backend.client.fetch_history = AsyncMock(return_value=[message])
		messages = await self.backend.history(-100)
		self.assertEqual(messages[0].chatId, -100)
		self.assertEqual(messages[0].sender, "Неизвестный отправитель")

	async def test_history_fetches_missing_sender_names_once(self):
		self.backend.client = MagicMock()
		self.backend.myUserId = 1
		self.backend.client.fetch_history = AsyncMock(return_value=[
			SimpleNamespace(id=7, chat_id=-100, sender=42, text="Привет", time=1000, attaches=[]),
			SimpleNamespace(id=8, chat_id=-100, sender=42, text="Ещё сообщение", time=2000, attaches=[]),
			SimpleNamespace(id=9, chat_id=-100, sender=1, text="Ответ", time=3000, attaches=[]),
		])
		self.backend.client.fetch_users = AsyncMock(return_value=[SimpleNamespace(id=42, names=[SimpleNamespace(name="Иван Петров", first_name=None, last_name=None)])])
		messages = await self.backend.history(-100)
		self.assertEqual([message.sender for message in messages], ["Иван Петров", "Иван Петров", "Вы"])
		await self.backend.history(-100)
		self.backend.client.fetch_users.assert_awaited_once_with([42])

	async def test_name_lookup_failure_keeps_messages_and_retries_later(self):
		self.backend.client = MagicMock()
		self.backend.client.fetch_history = AsyncMock(return_value=[SimpleNamespace(id=7, chat_id=-100, sender=42, text="Привет", time=1000, attaches=[])])
		self.backend.client.fetch_users = AsyncMock(side_effect=ConnectionError())
		messages = await self.backend.history(-100)
		self.assertEqual(messages[0].sender, "42")
		self.assertEqual(messages[0].text, "Привет")
		await self.backend.history(-100)
		self.assertEqual(self.backend.client.fetch_users.await_count, 1)
		self.backend.nameRetryAfter[42] = 0
		self.backend.client.fetch_users.side_effect = None
		self.backend.client.fetch_users.return_value = [SimpleNamespace(id=42, names=[SimpleNamespace(name="Иван", first_name=None, last_name=None)])]
		messages = await self.backend.history(-100)
		self.assertEqual(messages[0].sender, "Иван")

	async def test_sender_names_are_requested_in_batches(self):
		self.backend.client = MagicMock()
		async def fetch_users(userIds):
			return [SimpleNamespace(id=userId, names=[SimpleNamespace(name=f"Имя {userId}", first_name=None, last_name=None)]) for userId in userIds]
		self.backend.client.fetch_users = AsyncMock(side_effect=fetch_users)
		await self.backend.load_names(range(1, 206))
		self.assertEqual(len(self.backend.userNames), 205)
		self.assertEqual(self.backend.client.fetch_users.await_count, 3)
		self.assertTrue(all(len(call.args[0]) <= 100 for call in self.backend.client.fetch_users.await_args_list))

	async def test_close_cancels_monitor_and_closes_transport(self):
		import asyncio
		self.backend.client = MagicMock()
		self.backend.client.close = AsyncMock()
		self.backend.monitorTask = asyncio.create_task(asyncio.sleep(3600))
		await self.backend.close()
		self.assertTrue(self.backend.monitorTask.cancelled())
		self.backend.client.close.assert_awaited_once()

	async def test_reconnect_reuses_client_and_refreshes_profile(self):
		self.backend.client = MagicMock()
		self.backend.client.close = AsyncMock()
		self.backend.client.connect = AsyncMock()
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=42))
		await self.backend.reconnect()
		self.backend.client.close.assert_awaited_once()
		self.backend.client.connect.assert_awaited_once()
		self.assertEqual(self.backend.myUserId, 42)

	async def test_offline_send_is_not_retried(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = False
		self.backend.client.send_message = AsyncMock()
		with self.assertRaises(ConnectionError):
			await self.backend.send(-100, "Сообщение")
		self.backend.client.send_message.assert_not_awaited()

	async def test_monitor_retries_and_reports_recovered_connection(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = False
		self.backend.reconnect = AsyncMock(side_effect=[ConnectionError("offline"), None])
		notifications = []
		def on_connection(bConnected, sText):
			notifications.append(bConnected)
			if bConnected:
				self.backend.bClosing = True
		self.backend.set_connection_handler(on_connection)
		with patch("max_term.account.asyncio.sleep", new_callable=AsyncMock):
			await self.backend.monitor()
		self.assertEqual(self.backend.reconnect.await_count, 2)
		self.assertEqual(notifications, [False, False, True])

	async def test_incomplete_login_does_not_start_monitor(self):
		self.backend.client = MagicMock()
		self.backend.client.connect = AsyncMock()
		self.backend.client.me = None
		self.backend.client.is_connected = True
		with self.assertRaisesRegex(ConnectionError, "профиль не получен"):
			await self.backend.connect(AsyncMock())
		self.assertIsNone(self.backend.monitorTask)

	async def test_incoming_frame_reaches_callback_through_pymax_dispatcher(self):
		client = self.backend.client
		await client._ensure_runtime()
		client._app.connection._is_open = True
		client._app.me = SimpleNamespace(contact=SimpleNamespace(id=1))
		client.connect = AsyncMock()
		client.fetch_users = AsyncMock(return_value=[SimpleNamespace(id=42, names=[SimpleNamespace(name="Иван Петров", first_name=None, last_name=None)])])
		callback = AsyncMock()
		try:
			await self.backend.connect(callback)
			frame = InboundFrame(opcode=Opcode.NOTIF_MESSAGE, cmd=0, seq=1, payload={
				"id": 7, "chatId": -100, "sender": 42, "text": "Привет", "time": 1000, "type": "TEXT",
			})
			await client._app.on_event(frame)
			await client._app.on_event(frame)
			callback.assert_awaited_once()
			message = callback.await_args.args[0]
			self.assertEqual(message.chatId, -100)
			self.assertEqual(message.text, "Привет")
			self.assertEqual(message.sender, "Иван Петров")
		finally:
			await self.backend.close()
