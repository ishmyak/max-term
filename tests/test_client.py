import unittest
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from max_term.bot import CBotBackend


class CBotTests(unittest.IsolatedAsyncioTestCase):
	def make_message(self, sId="mid.1"):
		return {"body": {"mid": sId, "text": "Привет"}, "sender": {"name": "Иван", "user_id": 5}, "recipient": {"chat_id": -100}, "timestamp": 1000}

	async def test_message_conversion_and_deduplication(self):
		backend = CBotBackend("test")
		backend.callback = AsyncMock()
		message = backend.convert(self.make_message())
		await backend.deliver(message)
		await backend.deliver(message)
		backend.callback.assert_awaited_once_with(message)
		self.assertEqual(message.chatId, -100)
		self.assertEqual(message.sender, "Иван")
		self.assertIn(-100, backend.chats)

	async def test_image_attachment_preserves_url_for_viewer(self):
		backend = CBotBackend("test")
		message = self.make_message()
		message["body"]["attachments"] = [{"type": "image", "payload": {"url": "https://cdn.example/image.png"}}]
		converted = backend.convert(message)
		self.assertEqual(converted.images[0].url, "https://cdn.example/image.png")

	async def test_call_attachment_renders_phone_emoji(self):
		backend = CBotBackend("test")
		message = self.make_message()
		message["body"]["text"] = ""
		message["body"]["attachments"] = [{"type": "call"}]
		converted = backend.convert(message)
		self.assertEqual(converted.text, "📞")
		self.assertNotIn("[call]", converted.text)
		message["body"]["text"] = "Был звонок"
		self.assertEqual(backend.convert(message).text, "Был звонок 📞")

	async def test_file_attachment_keeps_name_and_url_for_download(self):
		backend = CBotBackend("test")
		message = self.make_message()
		message["body"]["text"] = ""
		message["body"]["attachments"] = [{"type": "file", "payload": {"url": "https://cdn.example/report.pdf", "name": "отчёт.pdf", "size": 4096}}]
		converted = backend.convert(message)
		self.assertNotIn("[file]", converted.text)
		self.assertEqual(converted.images, [])
		self.assertEqual(len(converted.files), 1)
		self.assertEqual((converted.files[0].name, converted.files[0].size, converted.files[0].url),
			("отчёт.pdf", 4096, "https://cdn.example/report.pdf"))
		self.assertEqual(await backend.file_url(converted.files[0]), "https://cdn.example/report.pdf")

	async def test_file_attachment_without_url_keeps_marker_and_rejects_download(self):
		backend = CBotBackend("test")
		message = self.make_message()
		message["body"]["text"] = ""
		message["body"]["attachments"] = [{"type": "file", "payload": {"name": "lost.pdf"}}]
		converted = backend.convert(message)
		self.assertEqual(converted.text, "[file]")
		self.assertEqual(converted.files, [])
		with self.assertRaisesRegex(RuntimeError, "не вернул ссылку на файл"):
			await backend.file_url(type("F", (), {"kind": "file", "url": ""})())

	async def test_send_contract(self):
		backend = CBotBackend("test")
		backend.callback = AsyncMock()
		backend.request = AsyncMock(return_value={"message": self.make_message()})
		await backend.send(-100, "Привет")
		backend.request.assert_awaited_once_with("POST", "/messages", params={"chat_id": -100}, body={"text": "Привет"})

	async def test_delete_message_reports_unsupported_for_bot(self):
		backend = CBotBackend("test")
		with self.assertRaisesRegex(NotImplementedError, "для бота"):
			await backend.delete_message(-100, "7", False)
		with self.assertRaisesRegex(NotImplementedError, "для бота"):
			await backend.delete_message(-100, "7", True)

	async def test_delete_message_unsupported_in_base_contract(self):
		from max_term.model import CBackendBase
		with self.assertRaisesRegex(NotImplementedError, "недоступно в этом режиме"):
			await CBackendBase().delete_message(1, "2", False)

	async def test_forward_message_reports_unsupported_for_bot(self):
		backend = CBotBackend("test")
		with self.assertRaisesRegex(NotImplementedError, "для бота"):
			await backend.forward_message(-100, "7", 5)

	async def test_forward_message_unsupported_in_base_contract(self):
		from max_term.model import CBackendBase
		with self.assertRaisesRegex(NotImplementedError, "недоступна в этом режиме"):
			await CBackendBase().forward_message(1, "2", 3)

	async def test_mark_read_reports_unsupported_for_bot(self):
		backend = CBotBackend("test")
		with self.assertRaisesRegex(NotImplementedError, "для бота"):
			await backend.mark_read(-100, "7")

	async def test_mark_read_unsupported_in_base_contract(self):
		from max_term.model import CBackendBase
		with self.assertRaisesRegex(NotImplementedError, "недоступна в этом режиме"):
			await CBackendBase().mark_read(1, "2")

	async def test_edit_message_reports_unsupported_for_bot(self):
		backend = CBotBackend("test")
		with self.assertRaisesRegex(NotImplementedError, "для бота"):
			await backend.edit_message(-100, "7", "Новый")

	async def test_edit_message_unsupported_in_base_contract(self):
		from max_term.model import CBackendBase
		with self.assertRaisesRegex(NotImplementedError, "недоступно в этом режиме"):
			await CBackendBase().edit_message(1, "2", "Новый")

	async def test_image_upload_and_message_use_returned_token(self):
		from max_term.outgoing import COutgoingImage
		backend = CBotBackend("test")
		backend.callback = AsyncMock()
		backend.request = AsyncMock(side_effect=[{"url": "https://upload.example/image"}, {"message": self.make_message()}])
		response = AsyncMock()
		response.status = 200
		response.json.return_value = {"photos": {"photo-id": {"token": "image-token"}}}
		context = AsyncMock()
		context.__aenter__.return_value = response
		backend.session = MagicMock()
		backend.session.post.return_value = context
		with tempfile.TemporaryDirectory() as directory:
			pImage = Path(directory) / "photo.png"
			pImage.write_bytes(b"image")
			image = COutgoingImage(pImage, "Фото")
			await backend.send(-100, "", attachments=[image])
			self.assertEqual(await backend.upload_image(image), "image-token")
		backend.request.assert_any_await("POST", "/uploads", params={"type": "image"})
		backend.request.assert_awaited_with("POST", "/messages", params={"chat_id": -100}, body={"text": "", "attachments": [{"type": "image", "payload": {"token": "image-token"}}]})
		backend.session.post.assert_called_once()
		self.assertFalse(backend.session.post.call_args.kwargs["allow_redirects"])

	async def test_invalid_upload_url_does_not_send_image(self):
		from max_term.outgoing import COutgoingImage
		backend = CBotBackend("test")
		backend.request = AsyncMock(return_value={"url": "http://upload.example/image"})
		backend.session = MagicMock()
		with self.assertRaises(RuntimeError):
			await backend.send(-100, "", attachments=[COutgoingImage(Path("unused"), "Фото")])
		backend.session.post.assert_not_called()
		self.assertEqual(backend.request.await_count, 1)

	async def test_upload_image_uses_correct_mime_for_jpg(self):
		# MIME по расширению: для .jpg отдаём image/jpeg, а не наивное "image/jpg".
		from max_term.outgoing import COutgoingImage
		backend = CBotBackend("test")
		backend.request = AsyncMock(return_value={"url": "https://upload.example/image", "token": "t"})
		response = AsyncMock()
		response.status = 200
		response.json.return_value = {"token": "t"}
		context = AsyncMock()
		context.__aenter__.return_value = response
		backend.session = MagicMock()
		backend.session.post.return_value = context
		with tempfile.TemporaryDirectory() as sDirectory:
			pImage = Path(sDirectory) / "photo.jpg"
			pImage.write_bytes(b"jpeg")
			await backend.upload_image(COutgoingImage(pImage, "Фото"))
		sForm = backend.session.post.call_args.kwargs["data"]
		self.assertIsInstance(sForm, aiohttp.FormData)
		self.assertEqual(sForm._fields[0][1]["Content-Type"], "image/jpeg")

	async def test_no_send_when_over_limit(self):
		backend = CBotBackend("test")
		backend.request = AsyncMock()
		with self.assertRaises(ValueError):
			await backend.send(-100, "a" * 4001)
		backend.request.assert_not_awaited()

	async def test_history_chronological_order(self):
		backend = CBotBackend("test")
		first = self.make_message("first")
		last = self.make_message("last")
		last["timestamp"] = 3000
		backend.request = AsyncMock(return_value={"messages": [last, first]})
		messages = await backend.history(-100)
		self.assertEqual([message.id for message in messages], ["first", "last"])

	async def test_request_endpoint_and_no_redirect(self):
		backend = CBotBackend("not-in-url")
		response = AsyncMock()
		response.status = 200
		response.json.return_value = {"user_id": 5}
		context = AsyncMock()
		context.__aenter__.return_value = response
		backend.session = MagicMock()
		backend.session.request.return_value = context
		await backend.request("GET", "/me")
		backend.session.request.assert_called_once_with("GET", "https://platform-api2.max.ru/me", params=None, json=None, allow_redirects=False)

	async def test_http_error_does_not_expose_body(self):
		backend = CBotBackend("secret")
		response = AsyncMock()
		response.status = 401
		context = AsyncMock()
		context.__aenter__.return_value = response
		backend.session = MagicMock()
		backend.session.request.return_value = context
		with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
			await backend.request("GET", "/me")
		response.json.assert_not_awaited()


if __name__ == "__main__":
	unittest.main()
