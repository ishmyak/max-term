import asyncio
from collections import deque, defaultdict, OrderedDict
import os
import logging
from pathlib import Path

from .model import CChat, CFileAttachment, CImage, CMessage, CReply, CSharePreview, CBackendBase, safe_text, reaction_key


from .logging_setup import configure_sdk_logging


logger = logging.getLogger(__name__)

# Предел времени на client.close() при восстановлении связи. Закрытие может
# зависнуть на «застрявшем» сокете/WebSocket; без лимита reconnect держал бы
# connectionLock неограниченно, зависая на восстановлении и блокируя все
# call_connected. При таймауте close() reconnect прерывается, а monitor
# отступает с экспоненциальной задержкой и повторяет попытку.
RECONNECT_CLOSE_TIMEOUT = 10

# Бюджет кэшей контактов: без ограничения presence и userNames, заполняемые на
# каждый увиденный контакт, в long-running сессии растут без границы. Свыше
# лимита вытесняются записи, вставленные раньше всех (по порядку вставки).
MAX_PRESENCE = 2000
MAX_USERNAMES = 2000


class CAccountBackend(CBackendBase):
	def __init__(self, sStateDir, sPhone=None, sProxy=None):
		from pymax import ExtraConfig, ConsolePasswordProvider, SyncOverrides
		pStateDir = Path(sStateDir).expanduser()
		pStateDir.mkdir(mode=0o700, parents=True, exist_ok=True)
		pStateDir.chmod(0o700)
		# Приватность сессии обеспечивается приватным state-dir (0o700),
		# а не глобальным os.umask(0o077): точечная защита не влияет на
		# остальные файлы процесса. Все чувствительные данные (web.db,
		# phone.db, логи, кэши) создаются внутри приватного каталога,
		# поэтому недоступны другим пользователям даже при 0o644 на файлах.
		config = ExtraConfig(proxy=sProxy, telemetry=False, log_level="ERROR", sync=SyncOverrides(chats_sync=-1))
		options = dict(work_dir=str(pStateDir), extra_config=config)
		if sPhone:
			from .connection import CPhoneClient
			self.client = CPhoneClient(phone=sPhone, session_name="phone.db", password_provider=ConsolePasswordProvider(), **options)
		else:
			from .auth import CQRAuthFlow
			from .connection import CWebClient
			self.client = CWebClient(session_name="web.db", auth_flow=CQRAuthFlow(), **options)
		configure_sdk_logging()
		self.seen = deque(maxlen=2000)
		self.monitorTask = None
		self.userNames = OrderedDict()
		self.myUserId = None
		self.connectionLock = asyncio.Lock()
		self.connectionHandler = None
		self.bClosing = False
		self.bOnlineDesired = None
		self.presence = OrderedDict()
		self.presenceCallback = None
		self.typingCallback = None
		self.readCallback = None
		self.editCallback = None
		self.deleteCallback = None
		self._presenceVersion = 0
		self.botIds = set()
		self.nameLock = asyncio.Lock()
		self.nameRetryAfter = {}
		self.reactionLocks = defaultdict(asyncio.Lock)
		self.reactionMessages = {}
		self.reactionSyncLock = asyncio.Lock()
		self.nReactionVersion = 0
		self.reactionVersions = {}
		self.reactionCatalog = None
		self.reactionCatalogLock = asyncio.Lock()

	def set_connection_handler(self, handler):
		self.connectionHandler = handler

	def connection_changed(self, bConnected, sText):
		if self.connectionHandler:
			self.connectionHandler(bConnected, sText)
		else:
			print(sText, flush=True)

	async def call_connected(self, operation):
		async with self.connectionLock:
			if self.bClosing or not self.client.is_connected:
				raise ConnectionError("Нет соединения с MAX. Ожидайте восстановления связи.")
			from pymax.exceptions import ApiError
			try:
				return await operation()
			except ApiError as error:
				logger.exception("Ошибка запроса MAX: opcode=%s error=%s", error.opcode, error.error)
				if error.opcode not in (178, 179):
					raise
				sReason = error.localized_message or error.message or error.error or "причина не указана"
				sCode = " [" + error.error + "]" if error.error and error.error != sReason else ""
				raise RuntimeError("MAX отклонил изменение реакции: " + sReason + sCode) from error
			except Exception as error:
				# Соединение могло оборваться не только до, но и во время запроса
				# (TOCTOU): даже если стартовая проверка is_connected прошла, транспорт
				# бросит ConnectionError либо is_connected станет False. Такой обрыв не
				# должен выглядеть как обычная «ошибка запроса» — транслируем его в
				# единый понятный сигнал для UI, что связь потеряна и клиент
				# восстанавливается. При закрытии приложения (bClosing) не трогаем.
				if not self.bClosing and (isinstance(error, ConnectionError) or not self.client.is_connected):
					logger.warning("Соединение с MAX потеряно во время запроса: %s: %s", type(error).__name__, error)
					raise ConnectionError("Соединение с MAX потеряно. Ожидайте восстановления связи.") from error
				logger.exception("Ошибка выполнения запроса MAX")
				raise

	@staticmethod
	def collect_attachments(items, images, files, nChatId, sMessageId, sText, pins=None, shares=None):
		"""Разложить вложения по images/files/shares; вернуть текст с маркерами."""
		for item in items or []:
			sType = getattr(item, "type", "вложение")
			if sType == "PHOTO" and getattr(item, "base_url", None):
				images.append(CImage(item.base_url))
			elif sType == "VIDEO":
				# Видео показываем как фото: миниатюра в чате, просмотр по клику.
				sThumbnail = getattr(item, "thumbnail", None)
				if sThumbnail:
					images.append(CImage(sThumbnail, "Видео", kind="video", videoId=getattr(item, "video_id", None), chatId=nChatId, messageId=sMessageId))
				else:
					sText += " [VIDEO]"
			elif sType == "CALL":
				# Звонок: показываем трубку вместо технического маркера [CALL].
				sText += " 📞"
			elif sType == "CONTROL" and getattr(item, "event", None) == "pin":
				# Закрепление сообщения: вместо служебного [CONTROL] рисуем
				# кликабельную строку-ссылку на закреплённое сообщение.
				pinned = getattr(item, "pinnedMessage", None) or {}
				nPinnedId = pinned.get("id") if isinstance(pinned, dict) else None
				if nPinnedId is not None and pins is not None:
					pins.append(int(nPinnedId))
				else:
					sText += " [CONTROL]"
			elif sType == "SHARE":
				# Превью ссылки: рисуется подчёркнутой кликабельной строкой.
				sUrl = getattr(item, "url", None)
				if sUrl and shares is not None:
					shares.append(CSharePreview(sUrl, getattr(item, "title", None) or ""))
				else:
					sText += " [SHARE]"
			elif sType == "FILE":
				# Файл: имя и размер показываем в чате, скачивание — по клику.
				files.append(CFileAttachment(
					getattr(item, "name", "") or "файл",
					size=getattr(item, "size", 0) or 0,
					fileId=getattr(item, "file_id", None),
					chatId=nChatId,
					messageId=sMessageId))
			elif sType == "STICKER":
				# Стикер: показываем как изображение (url), а не маркер [STICKER].
				sUrl = getattr(item, "url", None)
				if sUrl:
					images.append(CImage(sUrl, "Стикер"))
				else:
					sText += " [STICKER]"
			else:
				sText += f" [{sType}]"
		return sText

	def convert(self, message, chatId=None):
		sText = message.text or ""
		images = []
		files = []
		pins = []
		shares = []
		nChatId = message.chat_id if message.chat_id is not None else chatId
		try:
			sText = self.collect_attachments(message.attaches, images, files, nChatId, str(message.id), sText, pins, shares)
		except Exception:
			# Сообщение не должно теряться из-за одного битого вложения:
			# логируем и продолжаем без него.
			logger.exception("Не удалось разобрать вложения сообщения id=%s", message.id)
		link = getattr(message, "link", None)
		if link is not None and getattr(link, "type", None) == "FORWARD":
			# Пересланные вложения показываем как свои: миниатюры и превью
			# в чате, просмотр/скачивание по координатам текущего сообщения
			# (MAX отдаёт ссылки видео/файла по пересланному id).
			source = getattr(link, "message", None)
			if source is not None and getattr(source, "id", None) is not None:
				try:
					sText = self.collect_attachments(source.attaches, images, files, nChatId, str(message.id), sText, pins, shares)
				except Exception:
					logger.exception("Не удалось разобрать пересланные вложения сообщения id=%s", message.id)
		sSender = "Вы" if self.myUserId is not None and message.sender == self.myUserId else self.userNames.get(message.sender, str(message.sender) if message.sender is not None else "Неизвестный отправитель")
		converted = CMessage(str(message.id), nChatId, sSender, sText.strip(), message.time or 0, images, files, pins=pins, shares=shares)
		if link is not None and getattr(link, "type", None) == "REPLY":
			source = getattr(link, "message", None)
			if source is not None and getattr(source, "id", None) is not None:
				sSource = self.userNames.get(source.sender, str(source.sender) if source.sender is not None else "Неизвестный отправитель")
				converted.reply = CReply(str(source.id), sSource, source.text or "")
		info = getattr(message, "reaction_info", None)
		if info is not None:
			self.merge_reactions(converted, info)
		return converted

	def _keep_offline(self):
		"""Выключить статус «в сети»: интерактивность сессии off.

		Из-за первого PING, уходящего сразу после handshake, основной флаг
		выставляется заранее (см. _preset_offline); эта страховка закрывает
		случай, когда приватный конфиг pymax недоступен. Если пользователь
		включил показ статуса клавишей F8 (self.bOnlineDesired), выбор не
		отменяется. «Вернуть онлайн»: env MAX_TERM_ONLINE=1.
		"""
		if os.environ.get("MAX_TERM_ONLINE") == "1" or self.bOnlineDesired:
			return
		try:
			self.client.set_presence(online=False)
		except Exception:
			logger.warning("Не удалось выставить оффлайн-присутствие MAX", exc_info=True)

	async def _preset_offline(self):
		"""Заблаговременно выставить interactive=False до LOGIN и первого PING.

		MAX определяет «в сети» по флагу interactive, который шлётся в LOGIN
		и в каждый PING; PING-цикл стартует раньше, чем connect() вернётся,
		поэтому полагаться только на set_presence после входа нельзя. Флаг
		правится в конфиге клиента напрямую (приватное API pymax); при его
		изменении сработает _keep_offline после входа.
		"""
		if os.environ.get("MAX_TERM_ONLINE") == "1":
			return
		try:
			config = getattr(self.client, "_config", None)
			if config is None:
				config = await self.client._prepare_config()
				self.client._config = config
			config.interactive = False
		except Exception:
			logger.warning("Не удалось выставить interactive=False до входа; применю после connect", exc_info=True)

	async def set_online(self, bOnline):
		"""Переключить показ статуса «в сети» (интерактивность сессии).

		Флаг interactive уходит серверу в LOGIN и штатных PING-ах (раз в
		30 с); чтобы статус сменился сразу, после смены флага отправляем
		PING немедленно — как это делает штатный _ping_loop. Выбор
		запоминается и применяется при переподключении (reconnect).
		"""
		bOnline = bool(bOnline)
		self.bOnlineDesired = bOnline
		try:
			self.client.set_presence(online=bOnline)
		except Exception:
			logger.warning("Не удалось сменить интерактивность сессии MAX", exc_info=True)
		app = getattr(self.client, "_app", None)
		if app is not None and getattr(app, "started", False) and app.connection.is_open:
			try:
				from pymax.protocol import Opcode
				await app.invoke(opcode=Opcode.PING, payload={"interactive": bOnline}, timeout=30)
			except Exception:
				# Флаг уже выставлен: сервер увидит его со следующим штатным PING.
				logger.warning("PING статуса не прошёл; статус применится со следующим штатным PING")

	async def connect(self, callback):
		self.callback = callback

		@self.client.on_presence()
		async def on_presence(event, client):
			self.presence[event.user_id] = {"seen": event.presence.seen, "status": event.presence.status}
			self._cap_cache(self.presence, MAX_PRESENCE)
			if self.presenceCallback is not None:
				try:
					self.presenceCallback(event.user_id)
				except Exception:
					logger.warning("Ошибка колбэка присутствия", exc_info=True)

		@self.client.on_typing()
		async def on_typing(event, client):
			# Собеседник печатает. События о своей активности (userId == self.myUserId)
			# пропускаем, чтобы не показывать собственный статус «печатает…».
			if self.typingCallback is None or event.user_id == self.myUserId:
				return
			try:
				self.typingCallback((event.chat_id, event.user_id))
			except Exception:
				logger.warning("Ошибка колбэка «печатает…»", exc_info=True)

		@self.client.on_message_read()
		async def on_message_read(event, client):
			if self.readCallback is None:
				return
			try:
				self.readCallback((event.chat_id, event.user_id))
			except Exception:
				logger.warning("Ошибка колбэка входящего чтения", exc_info=True)

		@self.client.on_message_edit()
		async def on_message_edit(message, client):
			# Редактирование приходит как полный обновлённый Message; не используем
			# deliver (он добавил бы как новое), а обновляем кэш и уведомляем UI.
			converted = self.convert(message, message.chat_id)
			cached = self.cache_message(converted)
			if self.editCallback is None:
				return
			try:
				self.editCallback((cached.chatId, cached))
			except Exception:
				logger.warning("Ошибка колбэка входящего редактирования", exc_info=True)

		@self.client.on_message_delete()
		async def on_message_delete(event, client):
			if self.deleteCallback is None:
				return
			try:
				self.deleteCallback((event.chat_id, list(event.message_ids)))
			except Exception:
				logger.warning("Ошибка колбэка входящего удаления", exc_info=True)

		@self.client.on_message()
		async def on_message(message, client):
			async with self.reactionSyncLock:
				nVersion = self.nReactionVersion
				await self.load_names(list(self.reply_senders([message])))
				converted = await self.hydrate_reactions([message], message.chat_id, nVersion)
				message = self.cache_message(converted[0], nVersion)
			await self.deliver(message)

		@self.client.on_reaction_update()
		async def on_reaction_update(event, client):
			async with self.reactionSyncLock:
				key = (event.chat_id, str(event.message_id))
				if key not in self.reactionMessages:
					return
				async with self.reactionLocks[key]:
					message = self.reactionMessages.get(key)
					if message is None:
						return
					try:
						await self.refresh_reactions(message)
					except Exception:
						logger.exception("Не удалось обновить реакции: chat_id=%s message_id=%s", *key)
						# The event has counters, but no ownership: never guess our reaction.
						self.connection_changed(self.client.is_connected, "Не удалось обновить реакции. F4: перезагрузить историю.")
						return
			await self.callback(message)

		print("Подключение к личному аккаунту MAX. При первом входе подтвердите QR в приложении MAX или введите SMS-код.")
		await self._preset_offline()
		await self.client.connect()
		if not self.client.is_connected or self.client.me is None:
			raise ConnectionError("Вход в MAX не завершён: профиль не получен. Повторите запуск клиента.")
		self._keep_offline()
		self.myUserId = self.client.me.contact.id
		print("Вход в MAX завершён. Открываю переписку…", flush=True)
		self.monitorTask = asyncio.create_task(self.monitor())

	async def monitor(self):
		while not self.bClosing:
			await asyncio.sleep(2)
			if self.client.is_connected:
				continue
			self.connection_changed(False, "Соединение с MAX потеряно. Восстанавливаю связь…")
			dDelay = 1
			while not self.bClosing:
				try:
					await self.reconnect()
				except (ConnectionError, OSError, EOFError, asyncio.TimeoutError) as error:
					logger.warning("Не удалось восстановить соединение с MAX: %s", error)
					self.connection_changed(False, f"MAX недоступен. Повтор подключения через {dDelay} с.")
					await asyncio.sleep(dDelay)
					dDelay = min(dDelay * 2, 30)
					continue
				except Exception:
					logger.exception("Ошибка восстановления сессии MAX")
					self.connection_changed(False, "Не удалось восстановить сессию MAX. Перезапустите клиент для повторного входа.")
					return
				self.connection_changed(True, "Соединение с MAX восстановлено. Обновляю переписку…")
				break

	async def reconnect(self):
		async with self.connectionLock:
			await asyncio.wait_for(self.client.close(), RECONNECT_CLOSE_TIMEOUT)
			await asyncio.wait_for(self.client.connect(), 40)
			if not self.client.is_connected or self.client.me is None:
				raise ConnectionError("MAX не вернул профиль при восстановлении связи.")
			self._keep_offline()
			if self.bOnlineDesired:
				# Пользователь включил показ статуса F8 — вернуть выбор после reconnect.
				try:
					self.client.set_presence(online=True)
				except Exception:
					logger.warning("Не удалось вернуть онлайн-присутствие после reconnect", exc_info=True)
			self.myUserId = self.client.me.contact.id

	def cache_message(self, message, nHistoryVersion=None):
		key = (message.chatId, message.id)
		cached = self.reactionMessages.get(key)
		if cached is not None:
			cached.sender, cached.text = message.sender, message.text
			cached.timestamp, cached.images = message.timestamp, message.images
			if nHistoryVersion is None or self.reactionVersions.get(key, 0) <= nHistoryVersion:
				cached.reactions, cached.ownReaction = message.reactions, message.ownReaction
			message = cached
		self.reactionMessages[key] = message
		if nHistoryVersion is None:
			self.nReactionVersion += 1
			self.reactionVersions[key] = self.nReactionVersion
		while len(self.reactionMessages) > 2000:
			oldKey = next(iter(self.reactionMessages))
			del self.reactionMessages[oldKey]
			self.reactionVersions.pop(oldKey, None)
			lock = self.reactionLocks.get(oldKey)
			if lock is not None and not lock.locked():
				del self.reactionLocks[oldKey]
		return message

	@staticmethod
	def reaction_fields(info):
		if info is None:
			return set()
		return getattr(info, "model_fields_set", {"counters", "your_reaction"})

	def merge_reactions(self, message, info):
		fields = self.reaction_fields(info)
		# Сервер после снятия реакции присылает пустой объект реакций
		# (ReactionInfo.model_validate({}) без модельных полей): это значит
		# «реакций нет», а не «данных нет». Иначе ownReaction залипает после
		# снятия, даже после refresh_reactions.
		if info is not None and not fields:
			message.reactions = {}
			message.ownReaction = None
			return
		if "counters" in fields:
			message.reactions = {item.reaction: item.count for item in info.counters if item.count > 0}
		if "your_reaction" in fields:
			message.ownReaction = info.your_reaction

	@staticmethod
	def empty_reactions():
		from pymax.types.domain.message import ReactionInfo
		return ReactionInfo(counters=[], your_reaction=None)

	async def hydrate_reactions(self, messages, chatId, nVersion=None):
		converted = []
		missing = []
		for source in messages:
			message = self.convert(source, chatId)
			cached = self.reactionMessages.get((message.chatId, message.id))
			if cached is not None:
				message.reactions = dict(cached.reactions)
				message.ownReaction = cached.ownReaction
			info = getattr(source, "reaction_info", None)
			# Устаревшее reaction_info из выборки истории не должно перетирать
			# свежую реакцию пользователя (версия кэша новее обрабатываемой):
			# тогда локальные реакции остаются из кэша, а для новых сообщений
			# (нет в кэше) версия не важна и применяем всегда.
			if info is not None:
				if cached is None or nVersion is None or self.reactionVersions.get((message.chatId, message.id), 0) <= nVersion:
					self.merge_reactions(message, info)
			if not {"counters", "your_reaction"} <= self.reaction_fields(info):
				missing.append(message)
			converted.append(message)
		if missing:
			try:
				result = await self.call_connected(lambda: self.client._app.api.messages.get_reactions(
					chat_id=chatId, message_ids=[int(message.id) for message in missing]))
				if result is None:
					raise RuntimeError("MAX не вернул состояние реакций.")
			except Exception:
				# Missing reaction data must not prevent reading the message itself.
				logger.exception("Не удалось загрузить реакции: chat_id=%s", chatId)
			else:
				for message in missing:
					self.merge_reactions(message, result.get(message.id, self.empty_reactions()))
		return converted

	def update_reactions(self, message, info):
		self.merge_reactions(message, info)
		self.nReactionVersion += 1
		self.reactionVersions[(message.chatId, message.id)] = self.nReactionVersion

	async def refresh_reactions(self, message):
		result = await self.call_connected(lambda: self.client._app.api.messages.get_reactions(
			chat_id=message.chatId, message_ids=[int(message.id)]))
		if result is None:
			raise RuntimeError("MAX не вернул состояние реакций. Обновите историю.")
		self.update_reactions(message, result.get(message.id, self.empty_reactions()))
		return message

	async def resolve_reaction(self, sReaction):
		from pymax.protocol import Opcode
		from pymax.api.response import require_payload_dict
		async with self.reactionCatalogLock:
			if self.reactionCatalog is None:
				# MAX Web resolves reaction strings through the REACTION/ANIMOJI catalog.
				response = await self.call_connected(lambda: self.client._app.invoke(
					Opcode.ASSETS_UPDATE, {"type": "REACTION", "sync": 0}))
				sections = require_payload_dict(response).get("sections", [])
				ids = list(dict.fromkeys(nId for section in sections if section.get("type") == "REACTION"
					for nId in section.get("reactions", [])))
				if not ids:
					raise RuntimeError("MAX не вернул каталог реакций. Повторите попытку.")
				response = await self.call_connected(lambda: self.client._app.invoke(
					Opcode.ASSETS_GET_BY_IDS, {"type": "ANIMOJI", "ids": ids}))
				items = require_payload_dict(response).get("animojis", [])
				catalog = {reaction_key(item["emoji"]): item["emoji"] for item in items
					if item.get("id") in ids and isinstance(item.get("emoji"), str) and item["emoji"]}
				if not catalog:
					raise RuntimeError("MAX не вернул идентификаторы реакций. Повторите попытку.")
				self.reactionCatalog = catalog
			sCanonical = self.reactionCatalog.get(reaction_key(sReaction))
			if sCanonical is None:
				raise ValueError(f"Реакция {sReaction} недоступна в каталоге MAX.")
			return sCanonical

	async def react(self, chatId, messageId, sReaction):
		key = (chatId, messageId)
		async with self.reactionLocks[key]:
			message = self.reactionMessages.get(key)
			if message is None:
				raise ValueError("Обновите историю перед выбором реакции.")
			await self.refresh_reactions(message)
			service = self.client._app.api.messages
			if reaction_key(message.ownReaction) == reaction_key(sReaction):
				info = await self.call_connected(lambda: service.remove_reaction(chat_id=chatId, message_id=int(messageId)))
			else:
				sCanonical = await self.resolve_reaction(sReaction)
				info = await self.call_connected(lambda: service.add_reaction(chat_id=chatId, message_id=int(messageId), reaction=sCanonical))
			if not {"counters", "your_reaction"} <= self.reaction_fields(info):
				await self.refresh_reactions(message)
			else:
				self.update_reactions(message, info)
		# Колбэк (рендер UI) вызываем вне per-message lock: отрисовка не должна
		# блокировать другие операции с реакциями на время работы callback.
		await self.callback(message)

	async def delete_message(self, chatId, messageId, bForSelf):
		# Удаление сообщения: for_me отправляет серверу признак «для себя».
		# Авторство сообщения надёжно проверяется на UI-уровне по sender=="Вы";
		# здесь полагаемся на сервер, который и так отклонит удаление чужого.
		service = self.client._app.api.messages
		await self.call_connected(lambda: service.delete_message(
			chat_id=chatId, message_ids=[int(messageId)], for_me=bForSelf))
		return None

	async def forward_message(self, chatId, messageId, targetChatId):
		# Пересылка сообщения в целевой чат. Сервер возвращает новое сообщение
		# в целевом чате; доставляем его через тот же механизм, что send, чтобы
		# UI добавил пересланное сообщение в историю целевого чата.
		service = self.client._app.api.messages
		message = await self.call_connected(lambda: service.forward_message(
			chat_id=int(targetChatId), message_id=int(messageId), source_chat_id=int(chatId)))
		converted = self.convert(message, int(targetChatId))
		converted.sender = "Вы"
		await self.deliver(converted)
		return converted

	async def mark_read(self, chatId, messageId):
		# Отметка чата прочитанным до указанного сообщения. В pymax 2.4.1 сигнатура
		# read_message(message_id, chat_id) — message_id идёт ПЕРВЫМ, в отличие от
		# delete_message; max-term результат не использует, поэтому возвращаем None.
		service = self.client._app.api.messages
		await self.call_connected(lambda: service.read_message(message_id=int(messageId), chat_id=int(chatId)))
		return None

	async def edit_message(self, chatId, messageId, sText):
		# Редактирование текста своего сообщения. Сервер возвращает обновлённое
		# сообщение, но max-term обновляет текст локально на UI-уровне, поэтому
		# здесь достаточно запросить сервер и вернуть None.
		service = self.client._app.api.messages
		await self.call_connected(lambda: service.edit_message(chat_id=int(chatId), message_id=int(messageId), text=sText))
		return None

	async def video_url(self, image):
		"""Прямой URL видео для просмотра: запрашивается у MAX по клику."""
		if getattr(image, "kind", "image") != "video" or not getattr(image, "videoId", None):
			raise ValueError("Вложение не является видео.")
		if image.chatId is None or image.messageId is None:
			raise ValueError("Для видео вложения нет данных чата. Обновите историю.")
		request = await self.call_connected(lambda: self.client.get_video_by_id(
			chat_id=image.chatId, message_id=int(image.messageId), video_id=image.videoId))
		if request is None or not getattr(request, "url", None):
			# Внешние видео (страницы плеера MAX/встроенные источники) приходят
			# без прямого url; mpv такие ссылки не воспроизводит — ошибка должна
			# объяснять это, а не выглядеть как сбой сети.
			if getattr(request, "external", None):
				raise RuntimeError("Это внешняя ссылка на видео (страница плеера); просмотр поддерживается только для прямых ссылок на файлы.")
			raise RuntimeError("MAX не вернул ссылку на видео. Обновите историю чата.")
		return request.url

	async def file_url(self, file):
		"""Прямой URL файла для скачивания: запрашивается у MAX по клику."""
		if getattr(file, "kind", "image") != "file" or not getattr(file, "fileId", None):
			raise ValueError("Вложение не является файлом.")
		if file.chatId is None or file.messageId is None:
			raise ValueError("Для файлового вложения нет данных чата. Обновите историю.")
		request = await self.call_connected(lambda: self.client.get_file_by_id(
			chat_id=file.chatId, message_id=int(file.messageId), file_id=file.fileId))
		if request is None or not getattr(request, "url", None):
			raise RuntimeError("MAX не вернул ссылку на файл. Обновите историю чата.")
		return request.url

	async def deliver(self, message, nVersion=None):
		message = self.cache_message(message, nVersion)
		key = (message.chatId, message.id)
		if nVersion is not None:
			self.nReactionVersion += 1
			self.reactionVersions[key] = self.nReactionVersion
		if key not in self.seen:
			self.seen.append(key)
			await self.callback(message)

	async def list_chats(self):
		chats = await self.call_connected(lambda: self.client.fetch_chats())
		me = self.client.me
		self.myUserId = me.contact.id if me else None
		self.cache_names(self.client.contacts or [])
		userIds = set()
		for chat in chats:
			if not chat.title and chat.type == "DIALOG":
				userIds.update(userId for userId in chat.participants if userId != self.myUserId and userId not in self.userNames)
		await self.load_names(userIds)
		result = []
		for chat in chats:
			sTitle = chat.title
			nContactId = None
			if not sTitle and chat.type == "DIALOG":
				names = [self.userNames[userId] for userId in chat.participants if userId != self.myUserId and userId in self.userNames]
				sTitle = ", ".join(names)
				if not sTitle and set(chat.participants) == {self.myUserId}:
					sTitle = "Избранное"
				# Кружок присутствия — только личный диалог с человеком: боты и
				# сервисные аккаунты всегда «онлайн», каналы — отдельный тип.
				contacts = [userId for userId in chat.participants if userId != self.myUserId and userId not in self.botIds]
				if len(contacts) == 1:
					nContactId = contacts[0]
			result.append(CChat(chat.id, sTitle or f"Диалог {chat.id}", nContactId, chat.type == "CHANNEL"))
		return result

	async def load_names(self, userIds):
		async with self.nameLock:
			dNow = asyncio.get_running_loop().time()
			missingIds = sorted({userId for userId in userIds if userId is not None and userId > 0
				and userId != self.myUserId and userId not in self.userNames
				and self.nameRetryAfter.get(userId, 0) <= dNow})
			for nOffset in range(0, len(missingIds), 100):
				batch = missingIds[nOffset:nOffset + 100]
				try:
					users = await asyncio.wait_for(self.call_connected(lambda: self.client.fetch_users(batch)), 5)
					self.cache_names(users)
				except Exception as error:
					logger.warning("Не удалось загрузить имена отправителей: %s", error)
				for userId in batch:
					if userId not in self.userNames:
						self.nameRetryAfter[userId] = asyncio.get_running_loop().time() + 60

	async def refresh_presence(self, userIds):
		"""Обновить кэш присутствия контактов запросом CONTACT_PRESENCE.

		MAX отдаёт присутствие точечно: {"contactIds": [...]} → в ответе
		{"presence": {userId: {"seen": ..., "status": ...}}}. Код status 1/2/3
		означает активную сессию, None/0 — контакт не в сети.

		watch_presence и refresh_chats запускают конкурирующие опросы; чтобы
		медленный ответ не перезаписал более свежие данные «последний запуск
		выигрывает» (версия-счётчик): устаревшие ответы отбрасываются.
		"""
		self._presenceVersion += 1
		nVersion = self._presenceVersion
		userIds = sorted({userId for userId in userIds if userId is not None and userId > 0 and userId != self.myUserId})
		if not userIds:
			return
		app = getattr(self.client, "_app", None)
		if app is None or not getattr(app, "started", False):
			return
		from pymax.protocol import Opcode
		for nOffset in range(0, len(userIds), 100):
			batch = userIds[nOffset:nOffset + 100]
			try:
				response = await asyncio.wait_for(app.invoke(opcode=Opcode.CONTACT_PRESENCE, payload={"contactIds": batch}, timeout=15), 15)
				# Ответ устарел: с момента запуска этого опроса уже запущен более
				# новый — его результат имеет приоритет, этот отбрасываем.
				if nVersion != self._presenceVersion:
					return
				presence = (response.payload or {}).get("presence") or {}
				for sUserId, dData in presence.items():
					self.presence[int(sUserId)] = dict(dData)
					self._cap_cache(self.presence, MAX_PRESENCE)
			except Exception as error:
				logger.warning("Не удалось обновить присутствие контактов: %s", error)

	def is_online(self, userId):
		"""Контакт в сети, если сервер сообщил активную сессию (status 1/2/3)."""
		dData = self.presence.get(userId)
		if not dData:
			return False
		return dData.get("status") not in (None, 0)

	@staticmethod
	def _cap_cache(dCache, nMax):
		"""Ограничить кэш сверху, вытесняя записи, вставленные раньше всех.

		Presence и имена пользователей используются только через .get()/in, поэтому
		порядок вставки (OrderedDict) достаточно держать по времени появления, чтобы
		не допустить неограниченного роста в long-running сессии.
		"""
		while len(dCache) > nMax:
			dCache.popitem(last=False)

	def cache_names(self, users):
		for user in users:
			if user is None:
				continue
			options = getattr(user, "options", None) or []
			if "BOT" in options or "SERVICE_ACCOUNT" in options:
				self.botIds.add(user.id)
			for name in user.names:
				sName = (name.name or " ".join(part for part in (name.first_name, name.last_name) if part)).strip()
				if sName:
					self.userNames[user.id] = sName
					self._cap_cache(self.userNames, MAX_USERNAMES)
					break

	def is_bot(self, userId):
		"""Контакт — бот или сервисный аккаунт (не человек)."""
		return userId in self.botIds

	async def contacts(self):
		"""Контакты для пикеров участников: (id, имя), без себя и ботов."""
		items = [(userId, sName) for userId, sName in self.userNames.items()
			if userId != self.myUserId and userId not in self.botIds]
		return sorted(items, key=lambda item: item[1].lower())

	async def create_group(self, sName, participantIds=()):
		"""Создать группу MAX; вернуть id нового чата."""
		sName = (sName or "").strip()
		if not sName:
			raise ValueError("Укажите название группы.")
		userIds = [int(item) for item in participantIds if item not in (None, "")]
		result = await self.call_connected(lambda: self.client.create_group(name=sName, participant_ids=userIds or None))
		if result is None:
			raise RuntimeError("MAX не вернул новую группу.")
		chat = result[0]
		return chat.id

	async def invite_users(self, chatId, userIds):
		"""Пригласить пользователей в группу MAX."""
		userIds = [int(item) for item in userIds if item not in (None, "")]
		if not userIds:
			raise ValueError("Не выбраны участники.")
		await self.call_connected(lambda: self.client.invite_users_to_group(chat_id=int(chatId), user_ids=userIds))
		return int(chatId)

	async def remove_users(self, chatId, userIds):
		"""Удалить пользователей из группы MAX."""
		userIds = [int(item) for item in userIds if item not in (None, "")]
		if not userIds:
			raise ValueError("Не выбраны участники.")
		await self.call_connected(lambda: self.client.remove_users_from_group(chat_id=int(chatId), user_ids=userIds, clean_msg_period=0))
		return int(chatId)

	async def join_group(self, sLink):
		"""Вступить в группу MAX по ссылке-приглашению; вернуть id нового чата."""
		sLink = (sLink or "").strip()
		if not sLink:
			raise ValueError("Укажите ссылку-приглашение.")
		result = await self.call_connected(lambda: self.client.join_group(link=sLink))
		if result is None:
			raise RuntimeError("MAX не вернул группу.")
		return result.id

	async def join_channel(self, sLink):
		"""Вступить в канал MAX по ссылке-приглашению; вернуть id нового чата."""
		sLink = (sLink or "").strip()
		if not sLink:
			raise ValueError("Укажите ссылку-приглашение.")
		result = await self.call_connected(lambda: self.client.join_channel(link=sLink))
		if result is None:
			raise RuntimeError("MAX не вернул канал.")
		return result.id

	async def get_members(self, chatId):
		"""Участники чата (userId, имя) для пикера удаления из группы."""
		items, _marker = await self.call_connected(
			lambda: self.client.get_chat_members(chat_id=int(chatId), count=200))
		members = []
		for member in items:
			userId = getattr(member, "user_id", None) or getattr(member, "id", None)
			if userId is None:
				continue
			sName = self.userNames.get(userId) or getattr(member, "username", None) or f"Участник {userId}"
			members.append((userId, sName))
		return members

	async def history(self, chatId, nCount=30):
		async with self.reactionSyncLock:
			nHistoryVersion = self.nReactionVersion
			messages = await self.call_connected(lambda: self.client.fetch_history(chat_id=chatId, backward=nCount))
			await self.load_names(list(self.reply_senders(messages)))
			converted = await self.hydrate_reactions(messages, chatId, nHistoryVersion)
			return sorted((self.cache_message(message, nHistoryVersion) for message in converted), key=lambda message: message.timestamp)

	@staticmethod
	def reply_senders(messages):
		"""Отправители сообщений и авторы исходников их reply-ответов."""
		for message in messages:
			yield message.sender
			link = getattr(message, "link", None)
			if link is not None and getattr(link, "type", None) == "REPLY" and getattr(link, "message", None) is not None:
				yield link.message.sender

	async def pinned_messages(self, chatId):
		chat = await self.call_connected(lambda: self.client.get_chat(chat_id=chatId))
		message = chat.pinned_message
		return [self.convert(message, chatId)] if message is not None else []

	async def pin_message(self, chatId, messageId):
		await self.call_connected(lambda: self.client.pin_message(
			chat_id=chatId, message_id=int(messageId), notify_pin=False))

	async def unpin_message(self, chatId):
		from pymax.protocol import Opcode

		async def unpin():
			# PyMax требует int; в протоколе CHAT_UPDATE пустая строка снимает закреп.
			await self.client._app.invoke(Opcode.CHAT_UPDATE, {"chatId": chatId, "pinMessageId": ""})
			chat = await self.client.get_chat(chat_id=chatId)
			if chat.pinned_message is not None:
				raise RuntimeError("MAX не подтвердил снятие закрепления.")

		await self.call_connected(unpin)

	async def scheduled_messages(self, chatId):
		from pymax.api.messages.enums import ItemType

		messages = await self.call_connected(lambda: self.client.fetch_history(
			chat_id=chatId, item_type=ItemType.DELAYED, forward=50, backward=50))
		converted = []
		for message in messages:
			item = self.convert(message, chatId)
			delayed = getattr(message, "delayed_attributes", None)
			if delayed is not None:
				item.timestamp = delayed.time_to_fire
			converted.append(item)
		return sorted(converted, key=lambda message: message.timestamp)

	async def send(self, chatId, sText, attachments=(), replyTo=None, sendAt=None):
		options = {}
		if attachments:
			from pymax import File, Photo, Video, VideoNote, Voice
			options["attachments"] = []
			for item in attachments:
				sKind = getattr(item, "kind", "image")
				if sKind == "image":
					options["attachments"].append(Photo(path=str(item.path)))
				elif sKind == "video":
					options["attachments"].append(Video(path=str(item.path)))
				elif sKind in ("voice", "video_note"):
					mediaType = Voice if sKind == "voice" else VideoNote
					media = mediaType(path=str(item.path))
					try:
						media.duration = await media.get_duration()
					except RuntimeError as error:
						raise ValueError("Для голосовых и круглых видео установите max-term[media].") from error
					if media.duration <= 0:
						raise ValueError("Длительность вложения должна быть больше нуля.")
					options["attachments"].append(media)
				else:
					options["attachments"].append(File(path=str(item.path)))
		if replyTo is not None:
			options["reply_to"] = int(replyTo)
		if sendAt is not None:
			options["send_at"] = sendAt
		async def send():
			if attachments:
				from .uploads import CPhotoUploadService
				app = self.client._app
				if not isinstance(app.api.uploads, CPhotoUploadService):
					app.api.uploads = CPhotoUploadService(app.api.uploads)
			return await self.client.send_message(chat_id=chatId, text=sText or None, **options)
		message = await self.call_connected(send)
		if sendAt is not None:
			return
		converted = self.convert(message, chatId)
		converted.sender = "Вы"
		await self.deliver(converted)

	async def close(self):
		self.bClosing = True
		if self.monitorTask:
			self.monitorTask.cancel()
			await asyncio.gather(self.monitorTask, return_exceptions=True)
		await self.client.close()
