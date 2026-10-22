from dataclasses import dataclass, field
from datetime import datetime
import unicodedata


def safe_text(value):
	"""Удалить управляющие символы удалённого текста, включая ANSI/OSC."""
	return "".join(c for c in str(value or "") if c in "\n\t" or not unicodedata.category(c).startswith("C"))


@dataclass
class CChat:
	id: int
	title: str


@dataclass
class CImage:
	url: str
	label: str = "Картинка"
	localPath: str = ""


@dataclass
class CMessage:
	id: str
	chatId: int
	sender: str
	text: str
	timestamp: int = 0
	images: list = field(default_factory=list)
	reactions: dict = field(default_factory=dict)
	ownReaction: str | None = None


REACTIONS = ("❤️", "👍", "👎", "😂")


def reaction_key(value):
	return str(value or "").replace("\ufe0f", "")


def apply_reactions(message, info):
	message.reactions = {item.reaction: item.count for item in info.counters if item.count > 0}
	message.ownReaction = info.your_reaction
	return message


def format_message(message):
	sTime = datetime.fromtimestamp(message.timestamp / 1000).strftime("%H:%M") if message.timestamp else "--:--"
	sImages = " ".join(f"[Картинка {nIndex + 1} · F2]" for nIndex in range(len(message.images)))
	sBody = " ".join(part for part in (safe_text(message.text), sImages) if part)
	return f"{sTime} {safe_text(message.sender) or 'Неизвестный отправитель'}: {sBody}"


class CDemoBackend:
	def __init__(self):
		self.chats = [CChat(1, "Избранное (демо)"), CChat(2, "Команда MAX Term (демо)")]
		self.messages = [CMessage("1", 1, "MAX Term", "Добро пожаловать! Слева — ваши чаты. Tab переключает панели, Enter отправляет сообщение."), CMessage("2", 2, "Алексей", "Это автономный деморежим. Сообщения в MAX не отправляются.")]

	async def connect(self, callback):
		self.callback = callback

	async def list_chats(self):
		return self.chats

	async def history(self, chatId, nCount=30):
		return [message for message in self.messages if message.chatId == chatId][-nCount:]

	async def send(self, chatId, sText, attachments=()):
		images = [CImage(item.path.as_uri(), item.name, str(item.path)) for item in attachments]
		message = CMessage(str(len(self.messages) + 1), chatId, "Вы", sText, int(datetime.now().timestamp() * 1000), images)
		self.messages.append(message)
		await self.callback(message)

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

	async def close(self):
		pass
