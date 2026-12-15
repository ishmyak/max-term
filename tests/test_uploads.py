from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pymax import Photo
from pymax.api.messages.service import MessageService
from pymax.exceptions import UploadError
from pymax.protocol import InboundFrame, Opcode

from max_term.uploads import CPhotoUploadService


class CPhotoUploadTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.app = SimpleNamespace(config=SimpleNamespace(proxy="http://proxy:3128", upload_timeout=45), invoke=AsyncMock())
		self.original = SimpleNamespace(app=self.app, upload_photo=AsyncMock(), upload_file=AsyncMock())
		self.service = CPhotoUploadService(self.original)
		self.app.api = SimpleNamespace(uploads=self.service)
		self.photo = Photo(raw=b"local image data", name="image.png")
		self.response = AsyncMock()
		self.response.status = 200
		self.response.json.return_value = {"photos": {"server-id": {"token": "private-photo-token"}}}
		context = MagicMock()
		context.__aenter__ = AsyncMock(return_value=self.response)
		context.__aexit__ = AsyncMock(return_value=False)
		self.session = MagicMock()
		self.session.post.return_value = context
		self.sessionContext = MagicMock()
		self.sessionContext.__aenter__ = AsyncMock(return_value=self.session)
		self.sessionContext.__aexit__ = AsyncMock(return_value=False)

	def set_url(self, sUrl):
		self.app.invoke.return_value = InboundFrame(opcode=Opcode.PHOTO_UPLOAD, payload={"url": sUrl})

	async def test_real_sdk_attachment_pipeline_accepts_url_without_photo_ids(self):
		self.set_url("https://upload.example/image?apiToken=private")
		with patch("max_term.uploads.aiohttp.ClientSession", return_value=self.sessionContext) as create:
			attachments = await MessageService(self.app)._upload_attachments([self.photo])
		self.assertEqual(attachments[0].to_payload(), {"_type": "PHOTO", "photoToken": "private-photo-token"})
		self.original.upload_photo.assert_not_awaited()
		self.app.invoke.assert_awaited_once_with(Opcode.PHOTO_UPLOAD, payload={"count": 1, "type": 0, "uploaderType": 0, "profile": False})
		self.assertEqual(create.call_args.kwargs["proxy"], "http://proxy:3128")
		self.assertTrue(create.call_args.kwargs["trust_env"])
		self.assertEqual(create.call_args.kwargs["timeout"].total, 45)
		self.assertFalse(self.session.post.call_args.kwargs["allow_redirects"])
		form = self.session.post.call_args.kwargs["data"]
		self.assertEqual(form._fields[0][0]["name"], "file")
		self.assertEqual(form._fields[0][2], b"local image data")

	async def test_legacy_photo_ids_selects_matching_token(self):
		self.set_url("https://upload.example/image?photoIds=expected")
		self.response.json.return_value = {"photos": {"other": {"token": "wrong"}, "expected": {"token": "right"}}}
		with patch("max_term.uploads.aiohttp.ClientSession", return_value=self.sessionContext):
			result = await self.service.upload_photo(self.photo)
		self.assertEqual(result.photo_token, "right")

	async def test_ambiguous_or_missing_token_is_rejected_without_exposing_secrets(self):
		self.set_url("https://upload.example/image?apiToken=private")
		for result in ({"photos": {}}, {"photos": {"a": {"token": "first-secret"}, "b": {"token": "second-secret"}}}, {"photos": {"a": {"token": ""}}}, {"unexpected": "private"}):
			self.response.json.return_value = result
			with patch("max_term.uploads.aiohttp.ClientSession", return_value=self.sessionContext):
				with self.assertRaises(UploadError) as error:
					await self.service.upload_photo(self.photo)
			self.assertNotIn("private", str(error.exception))
			self.assertNotIn("secret", str(error.exception))

	async def test_legacy_missing_matching_id_is_not_replaced_with_other_photo(self):
		self.set_url("https://upload.example/image?photoIds=missing")
		with patch("max_term.uploads.aiohttp.ClientSession", return_value=self.sessionContext):
			with self.assertRaises(UploadError):
				await self.service.upload_photo(self.photo)

	async def test_insecure_upload_url_does_not_upload(self):
		self.set_url("http://upload.example/image?photoIds=id")
		with patch("max_term.uploads.aiohttp.ClientSession") as create:
			with self.assertRaises(UploadError):
				await self.service.upload_photo(self.photo)
		create.assert_not_called()

	async def test_http_failure_does_not_read_or_accept_token(self):
		self.set_url("https://upload.example/image")
		self.response.status = 503
		with patch("max_term.uploads.aiohttp.ClientSession", return_value=self.sessionContext):
			with self.assertRaisesRegex(UploadError, "HTTP 503"):
				await self.service.upload_photo(self.photo)
		self.response.json.assert_not_awaited()

	async def test_other_upload_types_keep_sdk_implementation(self):
		await self.service.upload_file("file")
		self.original.upload_file.assert_awaited_once_with("file")

	async def test_invalid_photo_format_raises_upload_error_not_raw_valueerror(self):
		# Сырой ValueError/None от validate_photo (+ некорректный формат) должен
		# превращаться в понятный UploadError, а не утекать наверх.
		self.set_url("https://upload.example/image?photoIds=id")
		with patch.object(self.photo, "validate_photo", side_effect=ValueError("bad format")):
			with self.assertRaises(UploadError) as error:
				await self.service.upload_photo(self.photo)
		self.assertIn("формат изображения", str(error.exception))
		self.response.json.assert_not_awaited()
