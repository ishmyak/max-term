import asyncio
import gc
import msgpack
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pymax import ExtraConfig
from pymax.protocol import OutboundFrame, InboundFrame, Opcode
from pymax.api.messages.service import MessageService
from pymax.types.domain.login import LoginResponse
from websockets.exceptions import ConnectionClosedError

from max_term.connection import CPhoneClient, CWebClient, CWebSocketTransport, CPendingRequests, CWebProtocol


class CConnectionTests(unittest.IsolatedAsyncioTestCase):
	async def test_transport_disables_websocket_keepalive_and_preserves_tls_and_proxy(self):
		transport = CWebSocketTransport("wss://api.oneme.ru/websocket", "http://proxy:3128")
		with patch("max_term.connection.connect", new_callable=AsyncMock) as connect:
			await transport.connect()
			self.assertEqual(connect.await_args.args, ("wss://api.oneme.ru/websocket",))
			self.assertIsNone(connect.await_args.kwargs["ping_interval"])
			self.assertEqual(connect.await_args.kwargs["proxy"], "http://proxy:3128")
			self.assertEqual(connect.await_args.kwargs["origin"], "https://web.max.ru")

	async def test_websocket_close_becomes_connection_error(self):
		transport = CWebSocketTransport("wss://api.oneme.ru/websocket", None)
		transport.ws = MagicMock()
		transport.ws.close_code = None
		transport.ws.send = AsyncMock(side_effect=ConnectionClosedError(None, None))
		transport.ws.recv = AsyncMock(side_effect=ConnectionClosedError(None, None))
		with self.assertRaises(ConnectionError):
			await transport.send(b"request")
		with self.assertRaises(ConnectionError):
			await transport.recv()

	async def test_failed_future_still_propagates_to_waiter(self):
		pending = CPendingRequests()
		future = pending.create(1)
		pending.cancel_all(ConnectionError("offline"))
		await asyncio.sleep(0)
		with self.assertRaisesRegex(ConnectionError, "offline"):
			await future

	async def test_disconnect_during_send_has_no_orphan_future_warning(self):
		loop = asyncio.get_running_loop()
		contexts = []
		original = loop.get_exception_handler()
		loop.set_exception_handler(lambda loop, context: contexts.append(context))
		try:
			client = CWebClient(extra_config=ExtraConfig(telemetry=False, log_level="CRITICAL"))
			connection = client._build_connection()
			async def failed_send(data):
				connection.requests.cancel_all(ConnectionError("offline"))
				raise ConnectionError("offline")
			connection.transport.send = failed_send
			with self.assertRaises(ConnectionError):
				await connection.request(OutboundFrame(ver=11, opcode=49, seq=1, payload={}), timeout=1)
			await asyncio.sleep(0)
			gc.collect()
			await asyncio.sleep(0)
			self.assertFalse(contexts)
		finally:
			loop.set_exception_handler(original)

	async def test_cancelled_future_is_safe(self):
		pending = CPendingRequests()
		future = pending.create(1)
		pending.cancel_all()
		await asyncio.sleep(0)
		self.assertTrue(future.cancelled())

	async def test_sdk_reaction_requests_use_binary_frames_with_exact_integer_ids(self):
		protocol = CWebProtocol()
		frames = []
		async def invoke(opcode, payload):
			frame = OutboundFrame(ver=11, opcode=opcode, seq=1, payload=payload)
			wire = protocol.encode(frame)
			self.assertIsInstance(wire, bytes)
			self.assertEqual(wire[0], 10)
			frames.append({"payload": msgpack.unpackb(wire[10:], raw=False)})
			# Serializing must not mutate SDK data, also used by the TCP client.
			if "messageId" in payload:
				self.assertIsInstance(payload["messageId"], int)
			else:
				self.assertTrue(all(isinstance(value, int) for value in payload["messageIds"]))
			return InboundFrame(opcode=opcode, payload={"reactionInfo": {"counters": [], "yourReaction": None}, "messagesReactions": {}})
		service = MessageService(SimpleNamespace(invoke=invoke))
		messageId = 116765779164748382
		for reaction in ("❤️", "👍", "👎", "😂"):
			await service.add_reaction(chat_id=1, message_id=messageId, reaction=reaction)
			self.assertEqual(frames[-1]["payload"]["messageId"], messageId)
			self.assertEqual(frames[-1]["payload"]["reaction"], {"reactionType": "EMOJI", "id": reaction})
		await service.remove_reaction(chat_id=1, message_id=messageId)
		self.assertEqual(frames[-1]["payload"]["messageId"], messageId)
		await service.get_reactions(chat_id=1, message_ids=[messageId, messageId + 1])
		self.assertEqual(frames[-1]["payload"]["messageIds"], [messageId, messageId + 1])
		frame = OutboundFrame(ver=11, opcode=Opcode.CHAT_HISTORY, seq=2, payload={"messageId": messageId})
		self.assertEqual(msgpack.unpackb(protocol.encode(frame)[10:], raw=False)["messageId"], messageId)
		client = CWebClient(extra_config=ExtraConfig(telemetry=False, log_level="CRITICAL"))
		self.assertIsInstance(client._build_connection().protocol, CWebProtocol)

	def test_login_accepts_stickers_without_time(self):
		sticker = {
			"_type": "STICKER", "stickerId": 1, "url": "https://example.com/sticker",
			"width": 32, "height": 32, "stickerType": "STATIC", "audio": False,
		}
		payload = {"chats": [{"id": 1, "type": "DIALOG", "status": "ACTIVE", "owner": 2, "lastMessage": {
			"id": "10", "sender": 2, "time": 100, "type": "USER",
			"attaches": [sticker, dict(sticker, time=42)],
		}}]}
		for client in (CWebClient(), CPhoneClient(phone="+79000000000")):
			with self.subTest(client=type(client).__name__):
				protocol = client._build_connection().protocol
				wire = protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=Opcode.LOGIN, seq=1, payload=payload))
				login = LoginResponse.model_validate(protocol.decode(wire).payload)
				attachments = login.chats[0].last_message.attaches
				self.assertEqual([item.time for item in attachments], [0, 42])

	def _login_payload(self, attaches, sOldText="Текст сообщения"):
		"""LOGIN-payload с чатом, lastMessage с заданными вложениями."""
		return {"chats": [{"id": 1, "type": "DIALOG", "status": "ACTIVE", "owner": 2, "creatorId": 2,
			"lastMessage": {
				"id": "10", "sender": 2, "msgId": 10, "time": 100, "type": "USER",
				"text": sOldText, "chatId": 1, "state": "NORMAL", "uploading": False,
				"attaches": attaches,
			}}]}

	@staticmethod
	def _inline_keyboard(button, bWithCallbackId=True):
		att = {"_type": "INLINE_KEYBOARD", "keyboard": {"buttons": [[button]]}}
		if bWithCallbackId:
			att["callbackId"] = "cb-123"
		return att

	def test_login_drops_incompatible_inline_keyboard_but_keeps_rest(self):
		# pymax 2.5.0 требует у CALLBACK intent, а у вложения callbackId; реальный сервер
		# их не присылает. Несовместимая клавиатура должна выпасть, а текст и другие
		# вложения остаться.
		for client in (CWebClient(), CPhoneClient(phone="+79000000000")):
			with self.subTest(client=type(client).__name__):
				payload = self._login_payload([
					self._inline_keyboard({"text": "Нажми", "payload": "data", "type": "CALLBACK"}),
					{"_type": "STICKER", "stickerId": 1, "url": "https://example.com/st",
						"width": 32, "height": 32, "stickerType": "STATIC", "audio": False},
				])
				protocol = client._build_connection().protocol
				wire = protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=Opcode.LOGIN, seq=1, payload=payload))
				login = LoginResponse.model_validate(protocol.decode(wire).payload)
				message = login.chats[0].last_message
				# Текст и вложение-стикер сохранены; клавиатура отброшена.
				self.assertEqual(message.text, "Текст сообщения")
				self.assertEqual(len(message.attaches), 1)
				self.assertEqual(message.attaches[0].type, "STICKER")

	def test_login_keeps_valid_inline_keyboard(self):
		# Валидная клавиатура (CALLBACK с intent + callbackId) не отбрасывается.
		payload = self._login_payload([
			self._inline_keyboard({"text": "Нажми", "payload": "data", "type": "CALLBACK", "intent": "intent-x"}),
		])
		protocol = CWebClient()._build_connection().protocol
		wire = protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=Opcode.LOGIN, seq=1, payload=payload))
		login = LoginResponse.model_validate(protocol.decode(wire).payload)
		attachments = login.chats[0].last_message.attaches
		self.assertEqual(len(attachments), 1)
		self.assertEqual(attachments[0].type, "INLINE_KEYBOARD")
		self.assertEqual(attachments[0].callback_id, "cb-123")

	async def test_history_keeps_message_and_valid_keyboard_with_other_invalid_keyboards(self):
		callback = {"type": "CALLBACK", "text": "Кнопка", "intent": "DEFAULT", "payload": "data"}
		valid = dict(self._inline_keyboard(callback), callbackId="")
		keyboards = [
			dict(self._inline_keyboard(callback), callbackId=1),
			self._inline_keyboard({"type": "CALLBACK", "text": "Кнопка", "intent": "DEFAULT"}),
			self._inline_keyboard({"type": "UNKNOWN", "text": "Кнопка"}),
			dict(self._inline_keyboard(callback), keyboard={"buttons": 1}),
			valid,
		]
		message = self._login_payload(keyboards)["chats"][0]["lastMessage"]
		client = CWebClient()
		await client._ensure_runtime()
		app = client._app
		protocol = app.connection.protocol
		wire = protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=Opcode.CHAT_HISTORY, seq=1,
			payload={"messages": [message], "metadata": {"attaches": 42}}))
		with patch.object(app, "invoke", new=AsyncMock(return_value=protocol.decode(wire))):
			messages = await app.api.messages.fetch_history(chat_id=1)
		self.assertEqual(len(messages), 1)
		self.assertEqual(messages[0].text, "Текст сообщения")
		self.assertEqual([item.callback_id for item in messages[0].attaches], [""])

	def test_login_drops_keyboard_missing_callback_id_only(self):
		# Даже с валидным intent отсутствие callbackId делает клавиатуру несовместимой
		# с pymax 2.5.0 — она отбрасывается, сообщение остаётся.
		payload = self._login_payload([
			self._inline_keyboard({"text": "Ссылка", "type": "LINK", "url": "https://example.com/"}, bWithCallbackId=False),
		])
		protocol = CWebClient()._build_connection().protocol
		wire = protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=Opcode.LOGIN, seq=1, payload=payload))
		login = LoginResponse.model_validate(protocol.decode(wire).payload)
		message = login.chats[0].last_message
		self.assertEqual(message.text, "Текст сообщения")
		self.assertEqual(message.attaches, [])

	def test_login_drops_keyboard_inside_forward_link(self):
		# Клавиатура может встретиться и в source пересылки (link.message.attaches);
		# рекурсия отбрасывает её там, не ломая само сообщение.
		payload = self._login_payload([
			self._inline_keyboard({"text": "X", "payload": "p", "type": "CALLBACK"}),
		])
		payload["chats"][0]["lastMessage"]["link"] = {
			"type": "FORWARD", "messageId": "9", "chatId": 1,
			"message": {"id": "9", "sender": 2, "time": 90, "type": "USER", "msgId": 9,
				"chatId": 1, "state": "NORMAL", "uploading": False,
				"attaches": [self._inline_keyboard({"text": "Y", "payload": "q", "type": "CALLBACK"})]}}
		protocol = CWebClient()._build_connection().protocol
		wire = protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=Opcode.LOGIN, seq=1, payload=payload))
		login = LoginResponse.model_validate(protocol.decode(wire).payload)
		top = login.chats[0].last_message
		self.assertEqual(top.attaches, [])
		self.assertEqual(top.link.type, "FORWARD")
		self.assertEqual(top.link.message.attaches, [])
		self.assertEqual(top.text, "Текст сообщения")

	async def test_binary_session_init_over_websocket_reader_receives_handshake(self):
		client = CWebClient(extra_config=ExtraConfig(telemetry=False, log_level="CRITICAL"))
		connection = client._build_connection()
		queue = asyncio.Queue()
		ws = MagicMock()
		ws.close_code = None
		ws.close = AsyncMock()
		ws.wait_closed = AsyncMock()
		ws.recv = AsyncMock(side_effect=lambda **kwargs: queue.get())
		async def recv(**kwargs):
			return await queue.get()
		ws.recv.side_effect = recv
		async def send(data):
			self.assertIsInstance(data, bytes)
			self.assertEqual(data[0], 10)
			request = connection.protocol.decode(data)
			self.assertEqual(request.opcode, 6)
			await queue.put(connection.protocol.encode(OutboundFrame(ver=10, cmd=1, opcode=6, seq=request.seq, payload={"phone-auth-enabled": True})))
		ws.send = AsyncMock(side_effect=send)
		connection.transport.ws = ws
		connection.transport.connect = AsyncMock()
		try:
			await connection.open()
			response = await connection.request(OutboundFrame(ver=connection.protocol.version, opcode=6, seq=0, payload={"deviceId": "anonymous-test", "userAgent": {"deviceType": "WEB"}}), timeout=1)
			self.assertEqual(response.cmd, 1)
			self.assertEqual(response.payload, {"phone-auth-enabled": True})
		finally:
			await connection.close()
