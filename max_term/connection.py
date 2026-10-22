from pymax import WebClient
import logging

from pymax.protocol.tcp import TcpProtocol
from pymax.connection.pending import PendingRequests
from pymax.connection.readers import WSReader
from pymax.transport.websocket import WebSocketTransport
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException


class CWebProtocol(TcpProtocol):
	# MAX WebSocket now carries the same binary v10 frames as the TCP client.
	pass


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
			logging.getLogger(__name__).warning("WebSocket MAX закрыт при получении: %s", error, exc_info=True)
			raise ConnectionError("Соединение с MAX потеряно при получении ответа.") from error


class CWebClient(WebClient):
	def _build_connection(self):
		connection = super()._build_connection()
		connection.protocol = CWebProtocol()
		transport = CWebSocketTransport(self.extra_config.url, self.extra_config.proxy)
		connection.transport = transport
		connection.reader = WSReader(transport)
		connection.requests = CPendingRequests()
		return connection
