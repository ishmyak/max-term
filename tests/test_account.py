import asyncio
import os
from collections import OrderedDict
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch

from pymax import WebClient
from pymax.protocol import OutboundFrame, Opcode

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

	async def test_sticker_attachment_displays_as_image_not_marker(self):
		from pymax.types.domain.attachments.sticker import StickerAttachment
		sticker = StickerAttachment.model_validate({
			"_type": "STICKER", "stickerId": 1, "url": "https://cdn.example/sticker.webp",
			"width": 32, "height": 32, "stickerType": "STATIC", "audio": False, "time": 0,
		})
		message = SimpleNamespace(id=9, chat_id=-100, sender=42, text="", time=1000, attaches=[sticker])
		converted = self.backend.convert(message)
		self.assertNotIn("[STICKER]", converted.text)
		self.assertEqual([image.url for image in converted.images], ["https://cdn.example/sticker.webp"])
		self.assertEqual(converted.images[0].label, "Стикер")
		self.assertEqual(converted.files, [])

	async def test_sticker_without_url_falls_back_to_marker(self):
		message = SimpleNamespace(id=10, chat_id=-100, sender=42, text="", time=1000,
			attaches=[SimpleNamespace(type="STICKER", url=None)])
		converted = self.backend.convert(message)
		self.assertIn("[STICKER]", converted.text)
		self.assertEqual(converted.images, [])

	async def test_file_url_requests_download_link_from_server(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.get_file_by_id = AsyncMock(return_value=SimpleNamespace(url="https://cdn.example/report.pdf"))
		file = CFileAttachment("отчёт.pdf", size=2048, fileId=99, chatId=-100, messageId="7")
		self.assertEqual(await self.backend.file_url(file), "https://cdn.example/report.pdf")
		self.backend.client.get_file_by_id.assert_awaited_once_with(chat_id=-100, message_id=7, file_id=99)

	async def test_delete_message_calls_service_with_for_me(self):
		service = AsyncMock()
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client._app.api.messages.delete_message = service
		self.assertIsNone(await self.backend.delete_message(-100, "7", False))
		service.assert_awaited_once_with(chat_id=-100, message_ids=[7], for_me=False)
		# bForSelf=True транслируется в for_me=True; messageId приводится к int.
		self.assertIsNone(await self.backend.delete_message(5, 77, True))
		service.assert_awaited_with(chat_id=5, message_ids=[77], for_me=True)

	async def test_forward_message_calls_service_with_chats_and_callback(self):
		service = AsyncMock()
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client._app.api.messages.forward_message = service
		self.backend.myUserId = 99
		self.backend.callback = AsyncMock()
		wire = SimpleNamespace(id=8, chat_id=5, sender=99, text="Переслано", time=1000, attaches=[])
		service.return_value = wire
		result = await self.backend.forward_message(-100, "7", 5)
		service.assert_awaited_once_with(chat_id=5, message_id=7, source_chat_id=-100)
		self.backend.callback.assert_awaited_once()
		converted = self.backend.callback.await_args.args[0]
		self.assertIs(result, converted)
		self.assertEqual(converted.chatId, 5)
		self.assertEqual(converted.sender, "Вы")
		self.assertEqual(converted.text, "Переслано")

	async def test_mark_read_calls_service_with_message_id_first(self):
		service = AsyncMock()
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client._app.api.messages.read_message = service
		# В pymax 2.4.1 read_message(message_id, chat_id) — message_id идёт первым.
		self.assertIsNone(await self.backend.mark_read(-100, "7"))
		service.assert_awaited_once_with(message_id=7, chat_id=-100)

	async def test_edit_message_calls_service_with_text(self):
		service = AsyncMock()
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client._app.api.messages.edit_message = service
		self.assertIsNone(await self.backend.edit_message(-100, "7", "Новый"))
		service.assert_awaited_once_with(chat_id=-100, message_id=7, text="Новый")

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

	async def test_offline_presence_set_before_connect_and_kept_after(self):
		self.backend.client = MagicMock()
		self.backend.client._config = None
		self.backend.client._prepare_config = AsyncMock(return_value=SimpleNamespace(interactive=True))
		await self.backend._preset_offline()
		self.backend.client._prepare_config.assert_awaited_once()
		self.assertFalse(self.backend.client._config.interactive)
		self.backend._keep_offline()
		self.backend.client.set_presence.assert_called_once_with(online=False)

	async def test_offline_presence_keeps_existing_config_flag(self):
		self.backend.client = MagicMock()
		self.backend.client._config = SimpleNamespace(interactive=True)
		await self.backend._preset_offline()
		self.backend.client._prepare_config.assert_not_called()
		self.assertFalse(self.backend.client._config.interactive)
		self.backend._keep_offline()
		self.backend.client.set_presence.assert_called_once_with(online=False)

	async def test_online_mode_env_disables_offline_presence(self):
		with patch.dict(os.environ, {"MAX_TERM_ONLINE": "1"}):
			self.backend.client = MagicMock()
			self.backend.client._config = None
			await self.backend._preset_offline()
			self.backend.client._prepare_config.assert_not_called()
			self.backend._keep_offline()
			self.backend.client.set_presence.assert_not_called()
			self.assertIsNone(self.backend.client._config)

	async def test_offline_presence_falls_back_after_connect_when_preset_fails(self):
		self.backend.client = MagicMock()
		self.backend.client._config = None
		self.backend.client._prepare_config = AsyncMock(side_effect=RuntimeError("приватное API изменилось"))
		await self.backend._preset_offline()
		self.backend._keep_offline()
		self.backend.client.set_presence.assert_called_once_with(online=False)

	async def test_connect_sets_offline_presence(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=42))
		self.backend.client.connect = AsyncMock()
		self.backend.client._config = None
		self.backend.client._prepare_config = AsyncMock(return_value=SimpleNamespace(interactive=True))
		await self.backend.connect(print)
		self.backend.client._prepare_config.assert_awaited_once()
		self.backend.client.set_presence.assert_called_once_with(online=False)

	async def test_set_online_toggles_presence_and_pings_immediately(self):
		self.backend.client = MagicMock()
		self.backend.client._app = SimpleNamespace(started=True, connection=SimpleNamespace(is_open=True), invoke=AsyncMock())
		await self.backend.set_online(True)
		self.backend.client.set_presence.assert_called_once_with(online=True)
		self.assertTrue(self.backend.bOnlineDesired)
		self.assertEqual(self.backend.client._app.invoke.await_args.kwargs["payload"], {"interactive": True})
		await self.backend.set_online(False)
		self.assertEqual(self.backend.client.set_presence.call_args_list, [call(online=True), call(online=False)])
		self.assertFalse(self.backend.bOnlineDesired)
		self.assertEqual(self.backend.client._app.invoke.await_args.kwargs["payload"], {"interactive": False})

	async def test_set_online_skips_ping_when_connection_closed(self):
		self.backend.client = MagicMock()
		self.backend.client._app = SimpleNamespace(started=True, connection=SimpleNamespace(is_open=False), invoke=AsyncMock())
		await self.backend.set_online(True)
		self.backend.client.set_presence.assert_called_once_with(online=True)
		self.backend.client._app.invoke.assert_not_awaited()

	async def test_set_online_without_runtime_sets_flag_only(self):
		self.backend.client = MagicMock()
		self.backend.client._app = None
		await self.backend.set_online(True)
		self.backend.client.set_presence.assert_called_once_with(online=True)

	async def test_refresh_presence_parses_snapshot_and_online_flag(self):
		self.backend.client = MagicMock()
		self.backend.client._app = SimpleNamespace(started=True, invoke=AsyncMock(return_value=SimpleNamespace(payload={
			"presence": {"42": {"seen": 100, "status": 2}, "7": {"seen": 99}},
		})))
		self.backend.myUserId = 1
		await self.backend.refresh_presence([42, 7])
		self.assertEqual(self.backend.presence[42], {"seen": 100, "status": 2})
		self.assertEqual(self.backend.presence[7], {"seen": 99})
		self.assertTrue(self.backend.is_online(42))
		self.assertFalse(self.backend.is_online(7))
		self.assertFalse(self.backend.is_online(424242))

	async def test_refresh_presence_accepts_active_status_codes(self):
		for n, status in ((1000, 1), (2000, 2), (3000, 3)):
			self.backend.presence[n] = {"seen": 1, "status": status}
		self.backend.presence[4000] = {"seen": 1, "status": None}
		self.backend.presence[4001] = {"seen": 1, "status": 0}
		self.backend.presence[4002] = {}  # пустая запись — не «в сети»
		for nId in (1000, 2000, 3000):
			self.assertTrue(self.backend.is_online(nId))
		for nId in (4000, 4001, 4002, 9999):
			self.assertFalse(self.backend.is_online(nId))

	async def test_refresh_presence_skips_empty_and_self_ids(self):
		self.backend.client = MagicMock()
		self.backend.client._app = SimpleNamespace(started=True, invoke=AsyncMock())
		self.backend.myUserId = 1
		await self.backend.refresh_presence([None, -5, 1])
		self.backend.client._app.invoke.assert_not_awaited()

	async def test_refresh_presence_handles_api_error_silently(self):
		self.backend.client = MagicMock()
		self.backend.client._app = SimpleNamespace(started=True, invoke=AsyncMock(side_effect=RuntimeError("нет сети")))
		self.backend.myUserId = 1
		await self.backend.refresh_presence([42])
		self.assertEqual(self.backend.presence, {})

	async def test_stale_competitor_refresh_presence_is_discarded(self):
		# Конкурентные опросы (watch_presence + refresh_chats→load_presence): если
		# более старый ответ завершается позже более нового, он не должен перезаписывать
		# свежие данные — «последний запуск выигрывает» (версия-счётчик).
		self.backend.client = MagicMock()
		self.backend.myUserId = 1
		releaseA = asyncio.Event()
		invokeCalls = 0
		async def invoke_later(opcode=None, payload=None, **kwargs):
			nonlocal invokeCalls
			invokeCalls += 1
			if payload and payload.get("contactIds") == [42]:
				await releaseA.wait()  # старый опрос «застревает» в сети
				return SimpleNamespace(payload={"presence": {"42": {"seen": 1, "status": 2}}})
			return SimpleNamespace(payload={"presence": {"7": {"seen": 1, "status": 0}}})
		self.backend.client._app = SimpleNamespace(started=True, invoke=AsyncMock(side_effect=invoke_later))
		# Запускаем старый опрос (устареет) и новый — в конкуренции.
		taskOld = asyncio.create_task(self.backend.refresh_presence([42]))
		await asyncio.sleep(0)
		await self.backend.refresh_presence([7])   # новый — побеждает
		releaseA.set()                              # старый ответ теперь приходит
		await taskOld
		self.assertEqual(self.backend.presence.get(7), {"seen": 1, "status": 0})
		self.assertNotIn(42, self.backend.presence, "устаревший ответ не должен применяться")

	async def test_presence_event_updates_cache_and_calls_callback(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=42))
		self.backend.client.connect = AsyncMock()
		self.backend.client._config = None
		self.backend.client._prepare_config = AsyncMock(return_value=SimpleNamespace(interactive=True))
		captured = []
		self.backend.client.on_presence = MagicMock(side_effect=lambda: (lambda handler: (captured.append(handler), handler)[1]))
		nCalls = []
		self.backend.presenceCallback = lambda userId: nCalls.append(userId)
		await self.backend.connect(print)
		self.assertEqual(len(captured), 1)
		await captured[0](SimpleNamespace(user_id=7, presence=SimpleNamespace(seen=111, status=2)), None)
		self.assertEqual(self.backend.presence[7], {"seen": 111, "status": 2})
		self.assertEqual(nCalls, [7])

	async def test_list_chats_sets_contact_id_for_dialogs(self):
		chatDialog = SimpleNamespace(id=10, title="", type="DIALOG", participants=[1, 7])
		chatSelf = SimpleNamespace(id=11, title="", type="DIALOG", participants=[1])
		chatGroup = SimpleNamespace(id=12, title="Команда", type="CHAT", participants=[1, 7, 8])
		chatChannel = SimpleNamespace(id=13, title="Канал", type="CHANNEL", participants=[1])
		self.backend.client = MagicMock()
		self.backend.client.fetch_chats = AsyncMock(return_value=[chatDialog, chatSelf, chatGroup, chatChannel])
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=1))
		self.backend.client.contacts = []
		self.backend.load_names = AsyncMock()
		self.backend.userNames = {7: "Пётр", 8: "Иван"}
		chats = await self.backend.list_chats()
		self.assertEqual(chats[0].nContactId, 7)
		self.assertEqual(chats[0].title, "Пётр")
		self.assertIsNone(chats[1].nContactId)
		self.assertEqual(chats[1].title, "Избранное")
		self.assertIsNone(chats[2].nContactId)
		self.assertIsNone(chats[3].nContactId)

	async def test_bots_are_detected_from_profile_options(self):
		from types import SimpleNamespace as NS
		userBot = NS(id=7, options=["TT", "ONEME", "OFFICIAL", "BOT", "HAS_WEBAPP"], names=[NS(name="Робот", first_name="", last_name="")])
		userService = NS(id=8, options=["SERVICE_ACCOUNT", "TT", "ONEME"], names=[NS(name="Сервис", first_name="", last_name="")])
		userMan = NS(id=9, options=["TT", "ONEME"], names=[NS(name="Пётр", first_name="", last_name="")])
		self.backend.cache_names([userBot, userService, userMan])
		self.assertTrue(self.backend.is_bot(7))
		self.assertTrue(self.backend.is_bot(8))
		self.assertFalse(self.backend.is_bot(9))
		self.assertEqual(self.backend.userNames.get(9), "Пётр")

	async def test_list_chats_skips_presence_dot_for_bot_dialogs(self):
		chatBot = SimpleNamespace(id=20, title="", type="DIALOG", participants=[1, 7])
		chatMan = SimpleNamespace(id=21, title="", type="DIALOG", participants=[1, 9])
		self.backend.client = MagicMock()
		self.backend.client.fetch_chats = AsyncMock(return_value=[chatBot, chatMan])
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=1))
		self.backend.client.contacts = []
		self.backend.load_names = AsyncMock()
		self.backend.userNames = {7: "Робот", 9: "Пётр"}
		self.backend.botIds = {7}
		chats = await self.backend.list_chats()
		self.assertIsNone(chats[0].nContactId)
		self.assertEqual(chats[1].nContactId, 9)

	async def test_share_attachment_becomes_link_preview(self):
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[
			SimpleNamespace(type="SHARE", url="https://example.com/page", title="Пример"),
		])
		converted = self.backend.convert(message)
		self.assertEqual(len(converted.shares), 1)
		self.assertEqual(converted.shares[0].url, "https://example.com/page")
		self.assertEqual(converted.shares[0].title, "Пример")
		self.assertNotIn("[SHARE]", converted.text)

	async def test_share_without_url_stays_technical_marker(self):
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="", time=1000, attaches=[
			SimpleNamespace(type="SHARE", url=None, title="Без ссылки"),
		])
		converted = self.backend.convert(message)
		self.assertEqual(converted.shares, [])
		self.assertIn("[SHARE]", converted.text)

	async def test_forward_share_is_collected_from_source_message(self):
		source = SimpleNamespace(id=5, chat_id=-100, sender=42, text="", time=1000,
			attaches=[SimpleNamespace(type="SHARE", url="max.ru/docs", title="Доки")])
		message = SimpleNamespace(id=7, chat_id=-100, sender=42, text="переслано", time=1000,
			attaches=[], link=SimpleNamespace(type="FORWARD", message=source))
		converted = self.backend.convert(message)
		self.assertEqual(len(converted.shares), 1)
		self.assertEqual(converted.shares[0].url, "max.ru/docs")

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

	async def test_file_send_uses_sdk_file_attachment(self):
		from max_term.outgoing import COutgoingFile
		pFile = Path(self.temp.name) / "документ.txt"
		pFile.write_bytes(b"hello")
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		await self.backend.send(-100, "Смотрите", attachments=[COutgoingFile(pFile, "документ.txt")])
		options = self.backend.client.send_message.await_args.kwargs
		self.assertEqual(options["text"], "Смотрите")
		self.assertEqual(len(options["attachments"]), 1)
		self.assertEqual(options["attachments"][0].path, str(pFile))
		self.assertEqual(await options["attachments"][0].read(), b"hello")

	async def test_timed_media_uses_sdk_voice_and_video_note_with_duration(self):
		from pymax import Voice, VideoNote
		from pymax.files.base import TimedMediaFile
		from max_term.outgoing import COutgoingFile

		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(
			id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		for sKind, sName, mediaType in (("voice", "voice.ogg", Voice), ("video_note", "note.mp4", VideoNote)):
			with self.subTest(kind=sKind), patch.object(TimedMediaFile, "get_duration", return_value=2500):
				pMedia = Path(self.temp.name) / sName
				await self.backend.send(-100, "", attachments=[COutgoingFile(pMedia, sName, sKind)])
				media, = self.backend.client.send_message.await_args.kwargs["attachments"]
				self.assertIsInstance(media, mediaType)
				self.assertEqual(media.duration, 2500)

	async def test_timed_media_without_duration_support_fails_before_upload(self):
		from pymax.files.base import TimedMediaFile
		from max_term.outgoing import COutgoingFile

		self.backend.client = MagicMock(send_message=AsyncMock())
		pMedia = Path(self.temp.name) / "voice.ogg"
		with patch.object(TimedMediaFile, "get_duration", side_effect=RuntimeError):
			with self.assertRaisesRegex(ValueError, r"max-term\[media\]"):
				await self.backend.send(-100, "", attachments=[COutgoingFile(pMedia, pMedia.name, "voice")])
		self.backend.client.send_message.assert_not_awaited()

	async def test_scheduled_messages_use_delayed_history_and_delivery_time(self):
		from pymax.api.messages.enums import ItemType

		self.backend.client = MagicMock(is_connected=True)
		messages = [SimpleNamespace(id=nId, chat_id=-100, sender=None, text=sText, time=10, attaches=[],
			delayed_attributes=SimpleNamespace(time_to_fire=nTime))
			for nId, sText, nTime in [(1, "Позже", 2500), (2, "Раньше", 1500)]]
		self.backend.client.fetch_history = AsyncMock(return_value=messages)
		result = await self.backend.scheduled_messages(-100)
		self.backend.client.fetch_history.assert_awaited_once_with(
			chat_id=-100, item_type=ItemType.DELAYED, forward=50, backward=50)
		self.assertEqual([(item.text, item.timestamp) for item in result], [("Раньше", 1500), ("Позже", 2500)])

	async def test_account_pin_and_unpin_use_chat_state(self):
		pinned = SimpleNamespace(id=42, chat_id=-100, sender=None, text="Закреплено", time=10, attaches=[])
		self.backend.client = MagicMock(is_connected=True, pin_message=AsyncMock(), get_chat=AsyncMock(
			side_effect=[SimpleNamespace(pinned_message=pinned), SimpleNamespace(pinned_message=None)]))
		self.backend.client._app.invoke = AsyncMock()
		await self.backend.pin_message(-100, "42")
		self.backend.client.pin_message.assert_awaited_once_with(chat_id=-100, message_id=42, notify_pin=False)
		item, = await self.backend.pinned_messages(-100)
		self.assertEqual((item.id, item.text), ("42", "Закреплено"))
		await self.backend.unpin_message(-100)
		self.backend.client._app.invoke.assert_awaited_once_with(Opcode.CHAT_UPDATE, {"chatId": -100, "pinMessageId": ""})
		self.assertEqual(self.backend.client.get_chat.await_count, 2)

	async def test_account_unpin_requires_cleared_pin_in_chat_state(self):
		self.backend.client = MagicMock(is_connected=True, get_chat=AsyncMock(return_value=SimpleNamespace(
			pinned_message=object())))
		self.backend.client._app.invoke = AsyncMock()
		with self.assertRaisesRegex(RuntimeError, "не подтвердил"):
			await self.backend.unpin_message(-100)

	async def test_scheduled_send_does_not_deliver_to_regular_history(self):
		from datetime import timedelta

		self.backend.client = MagicMock(is_connected=True)
		self.backend.client.send_message = AsyncMock()
		self.backend.callback = AsyncMock()
		delay = timedelta(minutes=15)
		await self.backend.send(-100, "Позже", sendAt=delay)
		self.backend.client.send_message.assert_awaited_once_with(chat_id=-100, text="Позже", send_at=delay)
		self.backend.callback.assert_not_awaited()

	async def test_mixed_image_and_file_attachments_route_to_photo_and_file(self):
		from max_term.outgoing import COutgoingFile, COutgoingImage
		pImage = Path(self.temp.name) / "foto.png"
		pImage.write_bytes(b"image")
		pFile = Path(self.temp.name) / "doc.bin"
		pFile.write_bytes(b"\x00\x01")
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		await self.backend.send(-100, "", attachments=[COutgoingImage(pImage, "Фото"), COutgoingFile(pFile, "doc.bin")])
		attachments = self.backend.client.send_message.await_args.kwargs["attachments"]
		from pymax import File, Photo
		self.assertIsInstance(attachments[0], Photo)
		self.assertIsInstance(attachments[1], File)

	async def test_video_attachment_routes_to_pymax_video(self):
		from max_term.outgoing import COutgoingFile
		pVideo = Path(self.temp.name) / "клип.mp4"
		pVideo.write_bytes(b"video")
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		await self.backend.send(-100, "", attachments=[COutgoingFile(pVideo, "клип.mp4", kind="video")])
		attachments = self.backend.client.send_message.await_args.kwargs["attachments"]
		from pymax import Video
		self.assertEqual(len(attachments), 1)
		self.assertIsInstance(attachments[0], Video)
		self.assertEqual(attachments[0].path, str(pVideo))
		# Обычный файл с тем же источником остаётся документом.
		await self.backend.send(-100, "", attachments=[COutgoingFile(pVideo, "клип.mp4", kind="file")])
		attachments = self.backend.client.send_message.await_args.kwargs["attachments"]
		from pymax import File
		self.assertIsInstance(attachments[0], File)

	async def test_send_at_is_forwarded_to_send_message(self):
		from datetime import timedelta
		self.backend.client = MagicMock()
		self.backend.callback = AsyncMock()
		self.backend.client.send_message = AsyncMock(return_value=SimpleNamespace(id=9, chat_id=-100, sender=None, text=None, time=0, attaches=[]))
		await self.backend.send(-100, "через час", sendAt=timedelta(hours=1))
		kwargs = self.backend.client.send_message.await_args.kwargs
		self.assertEqual(kwargs["text"], "через час")
		sendAt = kwargs["send_at"]
		self.assertIsInstance(sendAt, timedelta)
		self.assertGreater(sendAt.total_seconds(), 3500)
		# Без sendAt ключ не передаётся.
		await self.backend.send(-100, "сразу")
		self.assertNotIn("send_at", self.backend.client.send_message.await_args.kwargs)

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

	async def test_reconnect_bounds_a_hanging_close(self):
		import asyncio
		# Закрытие транспорта при обрыве может зависнуть; reconnect не должен
		# висеть на нём бесконечно (иначе монитор и все call_connected блокируются).
		# Лимит close() ограничен, а reconnect прерывается TimeoutError.
		self.backend.client = MagicMock()
		async def hung_close():
			await asyncio.sleep(3600)
		self.backend.client.close = hung_close
		self.backend.client.connect = AsyncMock()
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=42))
		with patch("max_term.account.RECONNECT_CLOSE_TIMEOUT", 0.05):
			with self.assertRaises(asyncio.TimeoutError):
				await self.backend.reconnect()
		self.backend.client.connect.assert_not_awaited()

	async def test_reconnect_restores_online_status_chosen_by_f8(self):
		self.backend.client = MagicMock()
		self.backend.client.close = AsyncMock()
		self.backend.client.connect = AsyncMock()
		self.backend.client.me = SimpleNamespace(contact=SimpleNamespace(id=42))
		self.backend.client._app = SimpleNamespace(started=True, connection=SimpleNamespace(is_open=True), invoke=AsyncMock())
		await self.backend.set_online(True)
		self.backend.client.set_presence.reset_mock()
		await self.backend.reconnect()
		self.backend.client.set_presence.assert_called_once_with(online=True)

	async def test_offline_send_is_not_retried(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = False
		self.backend.client.send_message = AsyncMock()
		with self.assertRaises(ConnectionError):
			await self.backend.send(-100, "Сообщение")
		self.backend.client.send_message.assert_not_awaited()

	async def test_call_connected_maps_transport_drop_to_connection_error(self):
		# Операция сетевая: соединение оборвалось в момент запроса (транспорт
		# бросил ConnectionError). call_connected должен дать канонический сигнал
		# потери связи, а не «ошибку выполнения запроса».
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		async def operation():
			raise ConnectionError("Соединение с MAX потеряно при отправке запроса.")
		with self.assertRaisesRegex(ConnectionError, "Ожидайте восстановления связи"):
			await self.backend.call_connected(operation)

	async def test_call_connected_maps_offline_after_operation_to_connection_error(self):
		# Операция упала по другой причине, но за это время соединение пропало
		# (is_connected стало False) — это тоже обрыв, а не обычная ошибка запроса.
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		async def operation():
			self.backend.client.is_connected = False
			raise RuntimeError("сервер не ответил")
		with self.assertRaisesRegex(ConnectionError, "Ожидайте восстановления связи"):
			await self.backend.call_connected(operation)

	async def test_call_connected_preserves_generic_error_when_still_connected(self):
		# Нет обрыва (is_connected всё ещё True, исключение не ConnectionError) —
		# исходная ошибка запроса должна дойти до вызывающего без переписывания.
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		async def operation():
			raise RuntimeError("внутренняя ошибка")
		with self.assertRaisesRegex(RuntimeError, "внутренняя ошибка"):
			await self.backend.call_connected(operation)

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
			protocol = client._app.connection.protocol
			wire = protocol.encode(OutboundFrame(ver=10, opcode=Opcode.NOTIF_MESSAGE, cmd=0, seq=1, payload={
				"id": 7, "chatId": -100, "sender": 42, "text": "Привет", "time": 1000, "type": "TEXT",
				"attaches": [{"_type": "INLINE_KEYBOARD", "callbackId": "cb",
					"keyboard": {"buttons": [[{"type": "CALLBACK", "text": "Кнопка", "payload": "data"}]]}}],
			}))
			await client._app.on_event(protocol.decode(wire))
			await client._app.on_event(protocol.decode(wire))
			callback.assert_awaited_once()
			message = callback.await_args.args[0]
			self.assertEqual(message.chatId, -100)
			self.assertEqual(message.text, "Привет")
			self.assertEqual(message.sender, "Иван Петров")
		finally:
			await self.backend.close()

	async def test_presence_and_username_caches_are_bounded(self):
		# presence и userNames (в отличие от LRU-кэшей) не должны расти без границы
		# в long-running сессии: свыше бюджета вытесняются записи по порядку вставки.
		from max_term.account import MAX_PRESENCE, MAX_USERNAMES
		self.assertIsInstance(self.backend.userNames, OrderedDict)
		self.assertIsInstance(self.backend.presence, OrderedDict)
		# presence (заполняем той же логикой, что on_presence/refresh_presence)
		for n in range(MAX_PRESENCE + 50):
			self.backend.presence[n] = {"status": 2}
			self.backend._cap_cache(self.backend.presence, MAX_PRESENCE)
		self.assertEqual(len(self.backend.presence), MAX_PRESENCE)
		# старейшие вытеснены, поздние вставки остались
		self.assertNotIn(0, self.backend.presence)
		self.assertIn(MAX_PRESENCE + 49, self.backend.presence)
		# userNames
		for n in range(MAX_USERNAMES + 50):
			self.backend.userNames[n] = f"Имя {n}"
			self.backend._cap_cache(self.backend.userNames, MAX_USERNAMES)
		self.assertEqual(len(self.backend.userNames), MAX_USERNAMES)
		self.assertNotIn(0, self.backend.userNames)
		self.assertIn(MAX_USERNAMES + 49, self.backend.userNames)

	async def test_create_group_calls_service_and_returns_chat_id(self):
		service = AsyncMock()
		chat = SimpleNamespace(id=77)
		service.return_value = (chat, SimpleNamespace(id="m1"))
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.create_group = service
		result = await self.backend.create_group("Команда", [1, 2])
		self.assertEqual(result, 77)
		service.assert_awaited_once_with(name="Команда", participant_ids=[1, 2])

	async def test_create_group_rejects_empty_name_and_uses_none_participants(self):
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.create_group = AsyncMock(return_value=None)
		with self.assertRaisesRegex(ValueError, "название"):
			await self.backend.create_group("   ")
		with self.assertRaisesRegex(RuntimeError, "не вернул новую группу"):
			await self.backend.create_group("Команда")
		self.backend.client.create_group.assert_awaited_once_with(name="Команда", participant_ids=None)

	async def test_invite_users_calls_service_with_ids(self):
		service = AsyncMock(return_value=None)
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.invite_users_to_group = service
		self.assertEqual(await self.backend.invite_users(77, [1, 2, "3"]), 77)
		service.assert_awaited_once_with(chat_id=77, user_ids=[1, 2, 3])
		with self.assertRaisesRegex(ValueError, "участники"):
			await self.backend.invite_users(77, [])

	async def test_remove_users_calls_service_with_ids(self):
		service = AsyncMock(return_value=True)
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.remove_users_from_group = service
		self.assertEqual(await self.backend.remove_users(77, [1, 2]), 77)
		service.assert_awaited_once_with(chat_id=77, user_ids=[1, 2], clean_msg_period=0)
		with self.assertRaisesRegex(ValueError, "участники"):
			await self.backend.remove_users(77, [])

	async def test_join_group_calls_service_and_returns_chat_id(self):
		service = AsyncMock(return_value=SimpleNamespace(id=88))
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.join_group = service
		self.assertEqual(await self.backend.join_group("https://t.me/invite"), 88)
		service.assert_awaited_once_with(link="https://t.me/invite")
		with self.assertRaisesRegex(ValueError, "ссылку"):
			await self.backend.join_group("   ")

	async def test_join_channel_calls_service_and_returns_chat_id(self):
		service = AsyncMock(return_value=SimpleNamespace(id=55))
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.join_channel = service
		self.assertEqual(await self.backend.join_channel("https://t.me/ch"), 55)
		service.assert_awaited_once_with(link="https://t.me/ch")

	async def test_get_members_lists_chat_members_with_names(self):
		service = AsyncMock(return_value=([SimpleNamespace(user_id=1), SimpleNamespace(user_id=2)], 0))
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.client.get_chat_members = service
		self.backend.userNames = {1: "Анна", 2: "Борис"}
		self.assertEqual(await self.backend.get_members(77), [(1, "Анна"), (2, "Борис")])
		service.assert_awaited_once_with(chat_id=77, count=200)

	async def test_contacts_excludes_self_and_bots(self):
		self.backend.myUserId = 99
		self.backend.userNames = OrderedDict([(1, "Алиса"), (99, "Я"), (2, "Боб"), (10, "Утилита")])
		self.backend.botIds = {10}
		result = await self.backend.contacts()
		self.assertEqual(result, [(1, "Алиса"), (2, "Боб")])
