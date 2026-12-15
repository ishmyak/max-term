import asyncio
from urllib.parse import parse_qs, urlsplit

import aiohttp
from pydantic import ValidationError
from pymax.api.response import payload_item
from pymax.api.uploads.models import PhotoUploadResponse
from pymax.api.uploads.payloads import AttachPhotoPayload, UploadPayload
from pymax.exceptions import UploadError
from pymax.protocol import Opcode


class CPhotoUploadService:
	def __init__(self, service):
		self.service = service
		self.app = service.app

	def __getattr__(self, sName):
		return getattr(self.service, sName)

	async def upload_photo(self, photo, profile=False):
		data = await self.app.invoke(Opcode.PHOTO_UPLOAD, payload=UploadPayload(profile=profile).to_payload())
		try:
			sUrl = payload_item(data, "url", str)
			parsed = urlsplit(sUrl)
			if parsed.scheme != "https" or not parsed.hostname:
				raise ValueError()
			photoIds = parse_qs(parsed.query).get("photoIds", [])
			sPhotoId = photoIds[0] if photoIds else None
		except (TypeError, ValueError, KeyError):
			raise UploadError("MAX вернул некорректный адрес загрузки изображения.") from None
		try:
			photoData = photo.validate_photo()
			if not photoData:
				raise UploadError("Не удалось определить формат изображения.")
		except (TypeError, ValueError, KeyError):
			raise UploadError("Не удалось определить формат изображения.") from None
		photoBytes = await photo.read()
		form = aiohttp.FormData()
		form.add_field("file", photoBytes, filename="image." + photoData[0], content_type=photoData[1])
		timeout = aiohttp.ClientTimeout(total=self.app.config.upload_timeout, sock_read=60)
		try:
			async with aiohttp.ClientSession(proxy=self.app.config.proxy, timeout=timeout, trust_env=True) as session:
				async with session.post(sUrl, data=form, allow_redirects=False) as response:
					if response.status != 200:
						raise UploadError(f"Не удалось загрузить изображение: HTTP {response.status}.")
					result = await response.json(content_type=None)
		except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
			raise UploadError("Не удалось загрузить изображение. Проверьте соединение и повторите отправку.") from None
		try:
			model = PhotoUploadResponse.model_validate(result)
			if sPhotoId is None:
				if len(model.photos) != 1:
					raise ValueError()
				token = next(iter(model.photos.values())).token
			else:
				token = model.photos[sPhotoId].token
			if not token:
				raise ValueError()
		except (ValidationError, ValueError, KeyError):
			raise UploadError("MAX не вернул однозначный токен загруженного изображения.") from None
		return AttachPhotoPayload(photo_token=token)
