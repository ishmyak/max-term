import asyncio
from collections import deque
import ssl
from urllib.parse import urlsplit

import aiohttp

from .model import CChat, CImage, CMessage, safe_text


class CBotBackend:
	"""Официальный Bot API. GET /chats отсутствует в актуальном API."""
	def __init__(self, sToken, chatIds=(), sCaFile=None):
		self.sToken = sToken
		self.chats = {chatId: CChat(chatId, f"Чат {chatId}") for chatId in chatIds}
		self.context = ssl.create_default_context(cafile=sCaFile)
		self.session = None
		self.pollTask = None
		self.marker = None
		self.seen = deque(maxlen=2000)
		self.uploadTokens = {}

	async def request(self, sMethod, sPath, params=None, body=None):
		async with self.session.request(sMethod, "https://platform-api2.max.ru" + sPath, params=params, json=body, allow_redirects=False) as response:
			if response.status >= 300:
				raise RuntimeError(f"MAX Bot API: HTTP {response.status}. Проверьте токен, доступ к чату и настройки Webhook.")
			return await response.json()

	def convert(self, message):
		body = message.get("body") or {}
		recipient = message.get("recipient") or {}
		sender = message.get("sender") or {}
		nChatId = recipient.get("chat_id")
		if nChatId is None:
			raise ValueError("В сообщении отсутствует chat_id")
		sName = sender.get("name") or sender.get("first_name") or str(sender.get("user_id", "?"))
		sText = body.get("text") or ""
		images = []
		for attachment in body.get("attachments") or []:
			sUrl = (attachment.get("payload") or {}).get("url")
			if attachment.get("type") == "image" and sUrl:
				images.append(CImage(sUrl))
			else:
				sText += f" [{attachment.get('type', 'вложение')}]"
		return CMessage(str(body.get("mid", "")), nChatId, sName, sText, message.get("timestamp", 0), images)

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
		return list(self.chats.values())

	async def history(self, chatId, nCount=30):
		result = await self.request("GET", "/messages", params={"chat_id": chatId, "count": nCount})
		return sorted((self.convert(message) for message in result.get("messages", [])), key=lambda message: message.timestamp)

	async def upload_image(self, image):
		if image.path in self.uploadTokens:
			return self.uploadTokens[image.path]
		result = await self.request("POST", "/uploads", params={"type": "image"})
		sUrl = result.get("url", "")
		if urlsplit(sUrl).scheme != "https" or not urlsplit(sUrl).hostname:
			raise RuntimeError("MAX вернул некорректный адрес загрузки изображения.")
		with image.path.open("rb") as stream:
			form = aiohttp.FormData()
			form.add_field("data", stream, filename=image.path.name, content_type="image/" + image.path.suffix[1:])
			async with self.session.post(sUrl, data=form, allow_redirects=False) as response:
				if response.status != 200:
					raise RuntimeError(f"Не удалось загрузить изображение: HTTP {response.status}.")
				result = await response.json(content_type=None)
		tokens = [photo.get("token") for photo in (result.get("photos") or {}).values() if isinstance(photo, dict) and photo.get("token")]
		sToken = result.get("token") or (tokens[0] if tokens else None)
		if not sToken:
			raise RuntimeError("MAX не вернул токен загруженного изображения.")
		self.uploadTokens[image.path] = sToken
		return sToken

	async def send(self, chatId, sText, attachments=()):
		if len(sText) > 4000:
			raise ValueError("Bot API допускает не более 4000 символов.")
		body = {"text": sText}
		if attachments:
			body["attachments"] = [{"type": "image", "payload": {"token": await self.upload_image(image)}} for image in attachments]
		result = await self.request("POST", "/messages", params={"chat_id": chatId}, body=body)
		await self.deliver(self.convert(result["message"]))

	async def react(self, chatId, messageId, sReaction):
		raise NotImplementedError("Реакции доступны в режиме личного аккаунта и деморежиме.")

	async def close(self):
		if self.pollTask:
			self.pollTask.cancel()
			await asyncio.gather(self.pollTask, return_exceptions=True)
		if self.session:
			await self.session.close()
