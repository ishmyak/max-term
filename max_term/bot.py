import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp

from .model import CChat, CFileAttachment, CImage, CMessage, CBackendBase, safe_text


# Лимит на число запомненных токенов загрузки изображений (path → token) и
# принятых URL вложений. Каждый загруженный уникальный путь добавляет запись;
# без лимита в долго живущей бот-сессии словарь растёт без границы.
UPLOAD_TOKENS_MAX = 256

# Корректный MIME по расширению файла. Невозможно наивно брать
# "image/" + суффикс: для .jpg получилось бы "image/jpg" вместо "image/jpeg".
# Бот API принимает только правильные MIME, поэтому используем явный маппинг.
EXT_MIME = {
	"jpg": "image/jpeg",
	"jpeg": "image/jpeg",
	"png": "image/png",
	"gif": "image/gif",
	"webp": "image/webp",
	"bmp": "image/bmp",
}


class CBotBackend(CBackendBase):
	"""Официальный Bot API. GET /chats отсутствует в актуальном API."""
	canCancelScheduled = True

	def __init__(self, sToken, chatIds=(), sCaFile=None):
		super().__init__()
		self.sToken = sToken
		self.chats = {chatId: CChat(chatId, f"Чат {chatId}") for chatId in chatIds}
		self.context = ssl.create_default_context(cafile=sCaFile)
		self.session = None
		self.pollTask = None
		self.marker = None
		self.seen = deque(maxlen=2000)
		self.uploadTokens = {}
		# Порядок вставки токенов (путь) для вытеснения старого сверх лимита.
		self._uploadOrder = deque()

	async def request(self, sMethod, sPath, params=None, body=None, **options):
		async with self.session.request(sMethod, "https://platform-api2.max.ru" + sPath, params=params, json=body, allow_redirects=False, **options) as response:
			if response.status >= 300:
				raise RuntimeError(f"MAX Bot API: HTTP {response.status}. Проверьте токен, доступ к чату и настройки Webhook.")
			try:
				# content_type=None: не отвергать валидный JSON из-за нестандартного
				# Content-Type (например text/plain), иначе классифицируем его как не-JSON.
				return await response.json(content_type=None)
			except (aiohttp.ContentTypeError, ValueError):
				raise RuntimeError("MAX Bot API вернул ответ, отличный от JSON. Проверьте настройки Webhook и доступность API.") from None

	def convert(self, message, chatId=None):
		body = message.get("body") or {}
		recipient = message.get("recipient") or {}
		sender = message.get("sender") or {}
		nChatId = recipient.get("chat_id")
		if nChatId is None:
			nChatId = chatId
		if nChatId is None:
			raise ValueError("В сообщении отсутствует chat_id")
		sName = sender.get("name") or sender.get("first_name") or str(sender.get("user_id", "?"))
		sText = body.get("text") or ""
		images = []
		files = []
		for attachment in body.get("attachments") or []:
			sUrl = (attachment.get("payload") or {}).get("url")
			sType = attachment.get("type", "вложение")
			if sType == "image" and sUrl:
				images.append(CImage(sUrl))
			elif sType == "call":
				# Звонок: показываем трубку вместо технического маркера [call].
				sText += " 📞"
			elif sType == "file":
				# Файл: имя и размер показываем в чате, ссылка для скачивания
				# приходит вместе с вложением.
				payload = attachment.get("payload") or {}
				if not sUrl:
					sText += " [file]"
					continue
				sFile = payload.get("name") or urlsplit(sUrl).path.rsplit("/", 1)[-1] or "файл"
				files.append(CFileAttachment(sFile, size=payload.get("size", 0) or 0, url=sUrl))
			else:
				sText += f" [{sType}]"
		return CMessage(str(body.get("mid", "")), nChatId, sName, sText.strip(), message.get("timestamp", 0), images, files)

	async def file_url(self, file):
		"""Прямой URL файла в Bot API: ссылка приходит вместе с вложением."""
		if getattr(file, "kind", "image") != "file" or not getattr(file, "url", ""):
			raise RuntimeError("MAX не вернул ссылку на файл. Обновите историю чата.")
		return file.url

	async def deliver(self, message):
		self.chats.setdefault(message.chatId, CChat(message.chatId, f"Чат {message.chatId}"))
		key = (message.chatId, message.id)
		if key not in self.seen:
			self.seen.append(key)
			await self.callback(message)

	async def connect(self, callback):
		self.callback = callback
		self.session = aiohttp.ClientSession(headers={"Authorization": self.sToken}, timeout=aiohttp.ClientTimeout(total=45), connector=aiohttp.TCPConnector(ssl=self.context), trust_env=True)
		me = await self.request("GET", "/me")
		print(f"Бот: {safe_text(me.get('name') or me.get('first_name'))}")
		subscriptions = await self.request("GET", "/subscriptions")
		if subscriptions.get("subscriptions"):
			raise RuntimeError("У бота настроен Webhook: Long Polling недоступен. Используйте отдельного бота без Webhook.")
		self.pollTask = asyncio.create_task(self.poll())

	async def poll(self):
		nDelay = 1
		while True:
			try:
				params = {"timeout": 30, "limit": 100}
				if self.marker is not None:
					params["marker"] = self.marker
				result = await self.request("GET", "/updates", params=params)
				for update in result.get("updates", []):
					if update.get("update_type") == "message_created":
						await self.deliver(self.convert(update["message"]))
					elif update.get("chat_id") is not None:
						nChatId = update["chat_id"]
						self.chats.setdefault(nChatId, CChat(nChatId, f"Чат {nChatId}"))
				self.marker = result.get("marker")
				nDelay = 1
			except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, ValueError, KeyError) as error:
				print(f"Не удалось получить события ({safe_text(type(error).__name__)}). Повтор через {nDelay} с.")
				await asyncio.sleep(nDelay)
				nDelay = min(nDelay * 2, 30)

	async def list_chats(self):
		for nChatId in list(self.chats):
			chat = await self.request("GET", f"/chats/{nChatId}")
			self.chats[nChatId].title = chat.get("title") or f"Диалог {nChatId}"
			self.chats[nChatId].bChannel = chat.get("type") == "channel"
		return list(self.chats.values())

	async def history(self, chatId, nCount=30):
		result = await self.request("GET", "/messages", params={"chat_id": chatId, "count": nCount})
		return sorted((self.convert(message) for message in result.get("messages", [])), key=lambda message: message.timestamp)

	async def pinned_messages(self, chatId):
		result = await self.request("GET", f"/chats/{chatId}/pin")
		if result.get("code"):
			raise RuntimeError("MAX не вернул закреплённое сообщение.")
		message = result.get("message")
		return [self.convert(message)] if isinstance(message, dict) else []

	async def scheduled_messages(self, chatId):
		result = await self.request("GET", "/scheduled-messages", params={"chat_id": chatId, "count": 100})
		messages = []
		for item in result["messages"]:
			message = self.convert(item, chatId)
			if message.chatId != chatId:
				continue
			message.timestamp = int(item["scheduled_at"])
			messages.append(message)
		return sorted(messages, key=lambda message: message.timestamp)

	async def cancel_scheduled_message(self, messageId):
		if not messageId:
			raise ValueError("MAX не вернул ID отложенного сообщения.")
		result = await self.request("DELETE", "/scheduled-messages", params={"message_id": messageId})
		if result.get("code") or result.get("success") is False:
			raise RuntimeError("MAX не отменил отправку отложенного сообщения.")

	async def pin_message(self, chatId, messageId):
		result = await self.request("PUT", f"/chats/{chatId}/pin", body={"message_id": messageId, "notify": False})
		if result.get("success") is not True:
			raise RuntimeError("MAX не закрепил сообщение.")

	async def unpin_message(self, chatId):
		result = await self.request("DELETE", f"/chats/{chatId}/pin")
		if result.get("success") is not True:
			raise RuntimeError("MAX не открепил сообщение.")

	async def upload_image(self, image):
		if image.path in self.uploadTokens:
			return self.uploadTokens[image.path]
		result = await self.request("POST", "/uploads", params={"type": "image"})
		sUrl = result.get("url", "")
		if urlsplit(sUrl).scheme != "https" or not urlsplit(sUrl).hostname:
			raise RuntimeError("MAX вернул некорректный адрес загрузки изображения.")
		with image.path.open("rb") as stream:
			form = aiohttp.FormData()
			sExt = image.path.suffix[1:].lower()
			sMime = EXT_MIME.get(sExt, "image/octet-stream")
			form.add_field("data", stream, filename=image.path.name, content_type=sMime)
			async with self.session.post(sUrl, data=form, allow_redirects=False) as response:
				if response.status != 200:
					raise RuntimeError(f"Не удалось загрузить изображение: HTTP {response.status}.")
				result = await response.json(content_type=None)
		tokens = [photo.get("token") for photo in (result.get("photos") or {}).values() if isinstance(photo, dict) and photo.get("token")]
		sToken = result.get("token") or (tokens[0] if tokens else None)
		if not sToken:
			raise RuntimeError("MAX не вернул токен загруженного изображения.")
		self.uploadTokens[image.path] = sToken
		# LRU-budget: сверх лимита вытесняем самый старый путь.
		self._uploadOrder.append(image.path)
		while len(self.uploadTokens) > UPLOAD_TOKENS_MAX and self._uploadOrder:
			sOldest = self._uploadOrder.popleft()
			if sOldest in self.uploadTokens:
				del self.uploadTokens[sOldest]
		return sToken

	async def send(self, chatId, sText, attachments=(), replyTo=None, sendAt=None):
		if replyTo is not None:
			raise NotImplementedError("Ответы доступны в режиме личного аккаунта и деморежиме.")
		if any(getattr(item, "kind", "image") in ("voice", "video_note") for item in attachments):
			raise NotImplementedError("Голосовые и круглые видео доступны в режиме личного аккаунта.")
		if len(sText) > 4000:
			raise ValueError("Bot API допускает не более 4000 символов.")
		body = {"text": sText}
		if sendAt is not None:
			now = datetime.now(timezone.utc)
			if isinstance(sendAt, timedelta):
				sendAt = now + sendAt
			nScheduledAt = int(sendAt.timestamp() * 1000) if isinstance(sendAt, datetime) else sendAt * 1000
			if nScheduledAt <= int(now.timestamp() * 1000) or nScheduledAt > int((now + timedelta(days=365)).timestamp() * 1000):
				raise ValueError("Задержка для бота должна быть больше нуля и не превышать 365 дней.")
			body["scheduled_at"] = nScheduledAt
		if attachments:
			body["attachments"] = [{"type": "image", "payload": {"token": await self.upload_image(image)}} for image in attachments]
		if sendAt is not None:
			result = await self.request("POST", "/scheduled-messages", params={"chat_id": chatId},
				body=body, headers={"Idempotency-key": str(uuid4())})
			if not isinstance(result.get("message"), dict):
				raise RuntimeError("MAX не подтвердил планирование сообщения.")
			return
		result = await self.request("POST", "/messages", params={"chat_id": chatId}, body=body)
		await self.deliver(self.convert(result["message"]))

	async def react(self, chatId, messageId, sReaction):
		raise NotImplementedError("Реакции доступны в режиме личного аккаунта и деморежиме.")

	async def delete_message(self, chatId, messageId, bForSelf):
		raise NotImplementedError("Удаление сообщений недоступно для бота.")

	async def forward_message(self, chatId, messageId, targetChatId):
		raise NotImplementedError("Пересылка сообщений недоступна для бота.")

	async def mark_read(self, chatId, messageId):
		raise NotImplementedError("Отметка прочитанным недоступна для бота.")

	async def edit_message(self, chatId, messageId, sText):
		raise NotImplementedError("Редактирование сообщений недоступно для бота.")

	async def create_group(self, sName, participantIds=()):
		raise NotImplementedError("Создание групп недоступно для бота.")

	async def invite_users(self, chatId, userIds):
		raise NotImplementedError("Приглашение участников недоступно для бота.")

	async def remove_users(self, chatId, userIds):
		raise NotImplementedError("Удаление участников недоступно для бота.")

	async def join_group(self, sLink):
		raise NotImplementedError("Вступление по ссылке недоступно для бота.")

	async def join_channel(self, sLink):
		raise NotImplementedError("Вступление по ссылке недоступно для бота.")

	async def get_members(self, chatId):
		return []

	async def close(self):
		if self.pollTask:
			self.pollTask.cancel()
			await asyncio.gather(self.pollTask, return_exceptions=True)
		if self.session:
			await self.session.close()
