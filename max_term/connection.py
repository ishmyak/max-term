from pymax import Client, WebClient
import logging

from pydantic import ValidationError
from pymax.dispatch.enums import EventType
from pymax.dispatch.mapping import EventMapper
from pymax.protocol.tcp import TcpProtocol
from pymax.connection.pending import PendingRequests
from pymax.connection.readers import WSReader
from pymax.transport.websocket import WebSocketTransport
from pymax.types.domain.attachments.keyboards.inline import InlineKeyboardAttachment
from pymax.types.events import ReactionUpdateEvent
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException


class CMaxProtocol(TcpProtocol):
	def decode(self, raw):
		frame = super().decode(raw)
		# Нормализация выполняется на сыром payload ДО валидации PyMax.
		self.normalize_stickers(frame.payload)
		self.drop_incompatible_keyboards(frame.payload)
		return frame

	@classmethod
	def normalize_stickers(cls, value):
		if isinstance(value, dict):
			attachments = value.get("attaches")
			if isinstance(attachments, list):
				for attachment in attachments:
					if isinstance(attachment, dict) and attachment.get("_type") == "STICKER":
						# MAX может опустить версию стикера, обязательную в pymax.
						attachment.setdefault("time", 0)
			for item in value.values():
				cls.normalize_stickers(item)
		elif isinstance(value, list):
			for item in value:
				cls.normalize_stickers(item)

	@classmethod
	def drop_incompatible_keyboards(cls, value):
		"""Сохранить сообщение, если PyMax не может разобрать его клавиатуру."""
		if isinstance(value, dict):
			attachments = value.get("attaches")
			if isinstance(attachments, list):
				kept = []
				for attachment in attachments:
					if isinstance(attachment, dict) and attachment.get("_type") == "INLINE_KEYBOARD":
						try:
							InlineKeyboardAttachment.model_validate(attachment)
						except ValidationError as error:
							logging.getLogger(__name__).debug(
								"Пропущена несовместимая INLINE_KEYBOARD: ошибок валидации %d",
								error.error_count())
							continue
					kept.append(attachment)
				if len(kept) != len(attachments):
					value["attaches"] = kept
			for item in value.values():
				cls.drop_incompatible_keyboards(item)
		elif isinstance(value, list):
			for item in value:
				cls.drop_incompatible_keyboards(item)


class CPhoneClient(Client):
	def _build_connection(self):
		connection = super()._build_connection()
		connection.protocol = CMaxProtocol()
		return connection


class CWebProtocol(CMaxProtocol):
	# MAX WebSocket now carries the same binary v10 frames as the TCP client.
	pass


class CReactionEventMapper(EventMapper):
	# MAX присылает messageId события реакций (opcode 155) как число, а
	# pydantic-модель pymax ожидает строку: без нормализации диспетчеризация
	# падает с ValidationError и событие теряется, реакции других участников
	# не обновляются. Прочие ошибки валидации не скрываем: поведение как у pymax.
	def map(self, event_type, frame):
		if event_type == EventType.REACTION_UPDATE and frame.payload:
			payload = dict(frame.payload)
			nMessageId = payload.get("messageId")
			if isinstance(nMessageId, int):
				payload["messageId"] = str(nMessageId)
				try:
					return ReactionUpdateEvent.model_validate(payload)
				except ValidationError:
					pass
		return super().map(event_type, frame)


class CPendingRequests(PendingRequests):
	def create(self, seq):
		future = super().create(seq)
		# При обрыве во время send() ожидание Future могло ещё не начаться.
		future.add_done_callback(self.consume_exception)
		return future

	@staticmethod
	def consume_exception(future):
		if not future.cancelled():
			future.exception()


class CWebSocketTransport(WebSocketTransport):
	async def connect(self):
		try:
			# PyMax уже проверяет соединение прикладным PING протокола MAX.
			self.ws = await connect(self.url, origin="https://web.max.ru", proxy=self.proxy if self.proxy is not None else True,
				max_size=1024 * 1024 * 10, ping_interval=None, open_timeout=20, close_timeout=5)
		except WebSocketException as error:
			raise ConnectionError("Не удалось установить WebSocket-соединение с MAX.") from error

	async def send(self, data):
		try:
			await super().send(data)
		except WebSocketException as error:
			raise ConnectionError("Соединение с MAX потеряно при отправке запроса.") from error

	async def recv(self, n=None):
		try:
			return await super().recv(n)
		except WebSocketException as error:
			logging.getLogger(__name__).warning("WebSocket MAX закрыт при получении: %s", error)
			raise ConnectionError("Соединение с MAX потеряно при получении ответа.") from error


class CWebClient(WebClient):
	def _build_app(self):
		app = super()._build_app()
		app.dispatcher.mapper = CReactionEventMapper(app)
		return app

	def _build_connection(self):
		connection = super()._build_connection()
		connection.protocol = CWebProtocol()
		transport = CWebSocketTransport(self.extra_config.url, self.extra_config.proxy)
		connection.transport = transport
		connection.reader = WSReader(transport)
		connection.requests = CPendingRequests()
		return connection
