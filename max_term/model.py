from dataclasses import dataclass, field
from datetime import datetime
import unicodedata


def safe_text(value):
	"""Удалить управляющие символы удалённого текста, включая ANSI/OSC."""
	return "".join(c for c in str(value or "") if c in "\n\t" or not unicodedata.category(c).startswith("C"))


def single_line(value):
	return safe_text(value).replace("\n", " ").replace("\t", " ")


@dataclass
class CChat:
	id: int
	title: str
	nContactId: int | None = None
	bChannel: bool = False


@dataclass
class CImage:
	url: str
	label: str = "Картинка"
	localPath: str = ""
	kind: str = "image"
	videoId: int | None = None
	chatId: int | None = None
	messageId: str | None = None


@dataclass
class CFileAttachment:
	"""Файловое вложение сообщения (AttachmentType.FILE).

	В режиме личного аккаунта ссылка для скачивания запрашивается по клику
	(``fileId``/``chatId``/``messageId``); в Bot API приходит сразу (``url``).
	"""
	name: str
	size: int = 0
	fileId: int | None = None
	chatId: int | None = None
	messageId: str | None = None
	url: str = ""
	kind: str = "file"


@dataclass
class CReply:
	"""Исходное сообщение, на которое отвечает текущее."""
	id: str
	sender: str
	text: str


@dataclass
class CSharePreview:
	"""Превью ссылки (AttachmentType.SHARE): клик открывает url в браузере."""
	url: str
	title: str = ""


@dataclass
class CMessage:
	id: str
	chatId: int
	sender: str
	text: str
	timestamp: int = 0
	images: list = field(default_factory=list)
	files: list = field(default_factory=list)
	reactions: dict = field(default_factory=dict)
	ownReaction: str | None = None
	reply: CReply | None = None
	# Id закреплённых сообщений из CONTROL-вложений (event="pin"):
	# в чате рисуются кликабельной строкой-ссылкой на закреплённое.
	pins: list = field(default_factory=list)
	# Превью ссылок (SHARE): рисуются подчёркнутыми кликабельными строками.
	shares: list = field(default_factory=list)


# Реакции, доступные в селекторе под сообщением. Расширены до 7 самыми
# популярными эмодзи (задача 24); реакция идентифицируется по reaction_key
# (без вариационного селектора U+FE0F), поэтому новые эмодзи заданы без него.
REACTIONS = ("❤️", "👍", "👎", "🤣", "😂", "🔥", "😭")


class CBackendBase:
	"""Единый контракт бэкенда для CTerminal.

	Каждый режим (личный аккаунт, Bot API, демо) реализует общие методы;
	опциональные возможности объявлены здесь заглушками с понятными
	сообщениями, чтобы вызывающий код не зависел от hasattr-проверок.
	"""
	canCancelScheduled = False

	def __init__(self):
		# Колбэки входящих событий «жизни» чата: UI подписывается в run(),
		# режимы (личный аккаунт, бот, демо) инициализируют их None, чтобы
		# подписка через hasattr всегда работала, а вызовы были безопасны.
		self.typingCallback = None       # "печатает…": callable((chatId, userId)) -> None
		self.readCallback = None         # входящее чтение: callable((chatId, userId)) -> None
		self.editCallback = None         # входящее редактирование: callable((chatId, message)) -> None
		self.deleteCallback = None       # входящее удаление: callable((chatId, messageIds)) -> None

	async def connect(self, callback):
		raise NotImplementedError("Подключение недоступно в этом режиме.")

	async def list_chats(self):
		raise NotImplementedError("Список чатов недоступен в этом режиме.")

	async def history(self, chatId, nCount=30):
		raise NotImplementedError("История недоступна в этом режиме.")

	async def scheduled_messages(self, chatId):
		raise NotImplementedError("Просмотр отложенных сообщений недоступен в этом режиме.")

	async def cancel_scheduled_message(self, messageId):
		raise NotImplementedError("Отмена отложенных сообщений недоступна в этом режиме.")

	async def pinned_messages(self, chatId):
		return None

	async def pin_message(self, chatId, messageId):
		raise NotImplementedError("Закрепление недоступно в этом режиме.")

	async def unpin_message(self, chatId):
		raise NotImplementedError("Открепление недоступно в этом режиме.")

	async def send(self, chatId, sText, attachments=(), replyTo=None, sendAt=None):
		raise NotImplementedError("Отправка недоступна в этом режиме.")

	async def close(self):
		pass

	async def react(self, chatId, messageId, sReaction):
		raise NotImplementedError("Реакции недоступны в этом режиме.")

	async def video_url(self, image):
		raise NotImplementedError("Просмотр видео доступен в режиме личного аккаунта.")

	async def file_url(self, file):
		raise NotImplementedError("Скачивание файлов доступно в режиме личного аккаунта и бота.")

	async def set_online(self, bOnline):
		raise NotImplementedError("Статус «в сети» переключается только в личном аккаунте.")

	def is_online(self, userId):
		return False

	def is_bot(self, userId):
		return False

	async def delete_message(self, chatId, messageId, bForSelf):
		raise NotImplementedError("Удаление сообщений недоступно в этом режиме.")

	async def forward_message(self, chatId, messageId, targetChatId):
		raise NotImplementedError("Пересылка сообщений недоступна в этом режиме.")

	async def mark_read(self, chatId, messageId):
		raise NotImplementedError("Отметка прочитанным недоступна в этом режиме.")

	async def edit_message(self, chatId, messageId, sText):
		raise NotImplementedError("Редактирование сообщений недоступно в этом режиме.")

	async def create_group(self, sName, participantIds=()):
		"""Создать группу; вернуть id нового чата."""
		raise NotImplementedError("Создание групп недоступно в этом режиме.")

	async def invite_users(self, chatId, userIds):
		"""Пригласить пользователей в группу."""
		raise NotImplementedError("Приглашение участников недоступно в этом режиме.")

	async def remove_users(self, chatId, userIds):
		"""Удалить пользователей из группы."""
		raise NotImplementedError("Удаление участников недоступно в этом режиме.")

	async def join_group(self, sLink):
		"""Вступить в группу/канал по ссылке-приглашению; вернуть id нового чата."""
		raise NotImplementedError("Вступление по ссылке недоступно в этом режиме.")

	async def join_channel(self, sLink):
		"""Вступить в канал по ссылке-приглашению; вернуть id нового чата."""
		raise NotImplementedError("Вступление по ссылке недоступно в этом режиме.")

	async def get_members(self, chatId):
		"""Участники чата (id, имя) для пикера удаления из группы."""
		return []

	async def contacts(self):
		"""Список доступных контактов (id, имя) для пикеров участников."""
		return []

	async def refresh_presence(self, userIds):
		"""Обновить кэш присутствия контактов (личный аккаунт)."""
		pass


def reaction_key(value):
	return str(value or "").replace("\ufe0f", "")


def apply_reactions(message, info):
	message.reactions = {item.reaction: item.count for item in info.counters if item.count > 0}
	message.ownReaction = info.your_reaction
	return message


def file_size_label(nBytes):
	"""Человекочитаемый размер файла: 512 Б, 12.3 КБ, 2.1 МБ."""
	nBytes = max(0, int(nBytes or 0))
	if nBytes < 1024:
		return f"{nBytes} Б"
	nValue = float(nBytes)
	for sUnit in ("КБ", "МБ", "ГБ", "ТБ"):
		nValue /= 1024
		if nValue < 1024 or sUnit == "ТБ":
			return f"{nValue:.1f} {sUnit}".replace(".0 ", " ")
	return f"{nBytes} Б"


def file_marker(file):
	"""Кликабельный маркер файлового вложения: [📎 имя (размер) · F2]."""
	sName = safe_text(file.name).strip() or "файл"
	if len(sName) > 36:
		sName = sName[:35] + "…"
	sSize = file_size_label(file.size) if getattr(file, "size", 0) else ""
	return f"[📎 {sName} ({sSize}) · F2]" if sSize else f"[📎 {sName} · F2]"


def format_message(message, *, show_sender=True):
	sTime = datetime.fromtimestamp(message.timestamp / 1000).strftime("%H:%M") if message.timestamp else "--:--"
	sImages = " ".join(f"[{'Видео' if image.kind == 'video' else 'Картинка'} {nIndex + 1} · F2]" for nIndex, image in enumerate(message.images))
	sFiles = " ".join(file_marker(item) for item in message.files)
	sBody = " ".join(part for part in (safe_text(message.text), sImages, sFiles) if part)
	if not show_sender:
		return f"{sTime} {sBody}"
	return f"{sTime} {safe_text(message.sender) or 'Неизвестный отправитель'}: {sBody}"


class CDemoBackend(CBackendBase):
	def __init__(self):
		super().__init__()
		self.chats = [CChat(1, "Избранное (демо)"), CChat(2, "Команда MAX Term (демо)")]
		# Участники демо-чатов (userId, имя), чтобы пикер удаления из группы работал автономно.
		self.members = {1: [(1, "Вы"), (2, "Алексей")], 2: [(1, "Вы"), (2, "Алексей")]}
		self.messages = [CMessage("1", 1, "MAX Term", "Добро пожаловать! Слева — ваши чаты. Tab переключает панели, Enter отправляет сообщение."), CMessage("2", 2, "Алексей", "Это автономный деморежим. Сообщения в MAX не отправляются.")]

	async def connect(self, callback):
		self.callback = callback

	async def list_chats(self):
		return self.chats

	async def history(self, chatId, nCount=30):
		return [message for message in self.messages if message.chatId == chatId][-nCount:]

	async def scheduled_messages(self, chatId):
		nNow = int(datetime.now().timestamp() * 1000)
		return sorted((message for message in self.messages
			if message.chatId == chatId and message.timestamp > nNow), key=lambda message: message.timestamp)

	async def send(self, chatId, sText, attachments=(), replyTo=None, sendAt=None):
		images = [CImage(item.path.as_uri(), item.name, str(item.path)) for item in attachments]
		reply = None
		if replyTo is not None:
			source = next((item for item in self.messages if item.chatId == chatId and item.id == replyTo), None)
			reply = CReply(source.id, source.sender, source.text) if source is not None else None
		nNow = int(datetime.now().timestamp() * 1000)
		nTimestamp = nNow if sendAt is None else self._resolve_send_at_ms(sendAt)
		message = CMessage(str(len(self.messages) + 1), chatId, "Вы", sText, nTimestamp, images, reply=reply)
		self.messages.append(message)
		await self.callback(message)

	def _resolve_send_at_ms(self, sendAt):
		"""Преобразовать sendAt (datetime/timedelta/int-сек) в мс; для демо-режима."""
		from datetime import datetime as dt, timezone, timedelta
		if isinstance(sendAt, dt):
			return int(sendAt.timestamp() * 1000)
		if isinstance(sendAt, timedelta):
			return int((dt.now(timezone.utc) + sendAt).timestamp() * 1000)
		return int(sendAt) * 1000

	async def react(self, chatId, messageId, sReaction):
		message = next(item for item in self.messages if item.chatId == chatId and item.id == messageId)
		sOld = message.ownReaction
		if sOld:
			message.reactions[sOld] -= 1
			if not message.reactions[sOld]:
				del message.reactions[sOld]
		message.ownReaction = None if reaction_key(sOld) == reaction_key(sReaction) else sReaction
		if message.ownReaction:
			message.reactions[sReaction] = message.reactions.get(sReaction, 0) + 1
		await self.callback(message)

	async def delete_message(self, chatId, messageId, bForSelf):
		message = next((item for item in self.messages if item.chatId == chatId and item.id == messageId), None)
		if message is None:
			raise ValueError("Сообщение не найдено.")
		if not bForSelf and message.sender != "Вы":
			raise ValueError("Можно удалить для всех только своё сообщение")
		# Удаляем из списка. Callback не вызываем: иначе receive добавил бы удалённое
		# сообщение обратно; перерисовку истории выполняет UI-уровень (см. tui).
		self.messages = [item for item in self.messages if item is not message]

	async def forward_message(self, chatId, messageId, targetChatId):
		source = next((item for item in self.messages if item.chatId == chatId and item.id == str(messageId)), None)
		if source is None:
			raise ValueError("Сообщение не найдено.")
		# Копируем текст и вложения исходного сообщения в целевой чат; sender —
		# «Вы», как у собственного отправленного сообщения. Callback нужен, чтобы
		# пересланное сообщение сразу появилось в истории целевого чата.
		newMessage = CMessage(str(len(self.messages) + 1), targetChatId, "Вы", source.text,
			int(datetime.now().timestamp() * 1000), list(source.images), list(source.files),
			reply=source.reply, pins=list(source.pins), shares=list(source.shares))
		self.messages.append(newMessage)
		await self.callback(newMessage)
		return newMessage

	async def mark_read(self, chatId, messageId):
		# В демо серверной отметки нет: лишь проверяем, что сообщение существует.
		# Callback не вызываем — перерисовку выполняет UI-уровень; возвращаем None.
		message = next((item for item in self.messages if item.chatId == chatId and item.id == str(messageId)), None)
		if message is None:
			raise ValueError("Сообщение не найдено.")

	async def edit_message(self, chatId, messageId, sText):
		# Локальное редактирование текста сообщения. Callback не вызываем:
		# перерисовку выполняет UI-уровень; возвращаем None.
		message = next((item for item in self.messages if item.chatId == chatId and item.id == str(messageId)), None)
		if message is None:
			raise ValueError("Сообщение не найдено.")
		message.text = sText

	async def list_contacts_demo(self):
		# Имена участников демо-чатов для пикера приглашений.
		return sorted({message.sender for message in self.messages if message.sender != "Вы"})

	async def create_group(self, sName, participantIds=()):
		nId = max((chat.id for chat in self.chats), default=0) + 1
		self.chats.append(CChat(nId, sName))
		self.members[nId] = [(1, "Вы")]
		for nUserId in participantIds:
			sContactName = next((name for cid, name in await self.contacts() if cid == nUserId), None)
			self.members[nId].append((nUserId, sContactName or f"Контакт {nUserId}"))
		return nId

	async def invite_users(self, chatId, userIds):
		chat = next((item for item in self.chats if item.id == chatId), None)
		if chat is None:
			raise ValueError("Чат не найден.")
		known = dict(await self.contacts())
		for nUserId in userIds:
			if all(nUserId != member[0] for member in self.members[chatId]):
				self.members[chatId].append((nUserId, known.get(nUserId, f"Контакт {nUserId}")))
		return chatId

	async def remove_users(self, chatId, userIds):
		chat = next((item for item in self.chats if item.id == chatId), None)
		if chat is None:
			raise ValueError("Чат не найден.")
		for nUserId in userIds:
			self.members[chatId] = [member for member in self.members[chatId] if member[0] != nUserId]
		return chatId

	async def join_group(self, sLink):
		"""Вступить по ссылке: в демо ссылка вида demo:<название>."""
		sLink = (sLink or "").strip()
		prefix, _, sName = sLink.partition(":")
		if prefix != "demo" or not sName:
			raise ValueError("Укажите ссылку-приглашение (в демо — demo:<название>).")
		sName = sName.strip()
		for chat in self.chats:
			if chat.title.lower() == sName.lower():
				raise ValueError("Вы уже состоите в этой группе.")
		nNewId = max((chat.id for chat in self.chats), default=0) + 1
		self.chats.append(CChat(nNewId, sName))
		self.members[nNewId] = [(1, "Вы"), (2, "Алексей")]
		return nNewId

	async def join_channel(self, sLink):
		return await self.join_group(sLink)

	async def get_members(self, chatId):
		return list(self.members.get(chatId, []))

	async def contacts(self):
		names = await self.list_contacts_demo()
		return [(nIndex, sName) for nIndex, sName in enumerate(names, start=2)]

	async def close(self):
		pass
