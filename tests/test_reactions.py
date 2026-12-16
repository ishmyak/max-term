import asyncio
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from prompt_toolkit.input import create_pipe_input
from pymax.protocol import InboundFrame, Opcode
from pymax.exceptions import ApiError
from pymax.types.domain.message import ReactionInfo
from pymax.api.messages.service import MessageService

from max_term.account import CAccountBackend
from max_term.bot import CBotBackend
from max_term.model import REACTIONS, CChat, CImage, CMessage, CDemoBackend, reaction_key
from max_term.tui import CTerminal
from test_tui import CScreenOutput


def info(counters=None, own=None):
	return ReactionInfo.model_validate({"counters": [{"reaction": key, "count": value} for key, value in (counters or {}).items()], "yourReaction": own})


def catalog_frames():
	return [InboundFrame(opcode=27, cmd=0, seq=1, payload={"sections": [
		{"type": "STICKER", "reactions": [999]},
		{"type": "REACTION", "reactions": [1, 125, 7, 6, 1]}]}),
		InboundFrame(opcode=28, cmd=0, seq=2, payload={"animojis": [
			{"id": 1, "emoji": "👍"}, {"id": 125, "emoji": "❤️"},
			{"id": 7, "emoji": "🤣"}, {"id": 6, "emoji": "👎"},
			{"id": 999, "emoji": "🔥"}]})]


def wire(text="Текст", reactions=None):
	return SimpleNamespace(id=7, chat_id=1, sender=42, text=text, time=1000, attaches=[], reaction_info=reactions)


class CReactionSetTests(unittest.TestCase):
	def test_reactions_have_expected_count_and_include_popular_emoji(self):
		# Задача 24: 4 → 7 реакций; добавлены популярные 😂 🎉 🔥 😭 как joy/fire/loudly crying.
		self.assertEqual(len(REACTIONS), 7)
		for sEmoji in ("❤️", "👍", "👎", "🤣", "😂", "🔥", "😭"):
			self.assertIn(sEmoji, REACTIONS)
		# Ключи реакций должны быть уникальны после нормализации (без U+FE0F),
		# иначе клик отправит/сравнит одинаковый reaction_key дважды.
		keys = [reaction_key(sEmoji) for sEmoji in REACTIONS]
		self.assertEqual(len(keys), len(set(keys)))


class CAccountReactionTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.temp = tempfile.TemporaryDirectory()
		nMask = os.umask(0o077)
		try:
			self.backend = CAccountBackend(self.temp.name)
		finally:
			os.umask(nMask)
		self.backend.client = MagicMock()
		self.backend.client.is_connected = True
		self.backend.callback = AsyncMock()
		self.backend.client._app.invoke = AsyncMock(side_effect=catalog_frames())
		self.service = self.backend.client._app.api.messages
		self.service.get_reactions = AsyncMock(return_value={})
		self.service.add_reaction = AsyncMock(return_value=info({"👍": 1}, "👍"))
		self.service.remove_reaction = AsyncMock(return_value=info())
		self.message = self.backend.cache_message(CMessage("7", 1, "Иван", "Текст"))

	def tearDown(self):
		self.temp.cleanup()

	async def test_real_sdk_serializes_canonical_catalog_emoji_and_caches_catalog(self):
		app = self.backend.client._app
		service = MessageService(app)
		service.get_reactions = self.service.get_reactions
		app.api.messages = service
		response = InboundFrame(opcode=178, cmd=0, seq=3, payload={"reactionInfo": {
			"counters": [{"reaction": "❤️", "count": 1}], "yourReaction": "❤️"}})
		app.invoke.side_effect = catalog_frames() + [response, response]
		await self.backend.react(1, "7", "❤️")
		self.assertEqual(self.message.ownReaction, "❤️")
		self.message.ownReaction = None
		await self.backend.react(1, "7", "❤")
		self.assertEqual([call.args for call in app.invoke.await_args_list], [
			(27, {"type": "REACTION", "sync": 0}),
			(28, {"type": "ANIMOJI", "ids": [1, 125, 7, 6]}),
			(178, {"chatId": 1, "messageId": 7, "reaction": {"reactionType": "EMOJI", "id": "❤️"}}),
			(178, {"chatId": 1, "messageId": 7, "reaction": {"reactionType": "EMOJI", "id": "❤️"}})])

	async def test_concurrent_catalog_requests_share_single_successful_load(self):
		entered, release = asyncio.Event(), asyncio.Event()
		frames = iter(catalog_frames())
		async def invoke(*args):
			if args[0] == 27:
				entered.set()
				await release.wait()
			return next(frames)
		self.backend.client._app.invoke.side_effect = invoke
		first = asyncio.create_task(self.backend.resolve_reaction("❤️"))
		await asyncio.wait_for(entered.wait(), 1)
		second = asyncio.create_task(self.backend.resolve_reaction("👍"))
		try:
			await asyncio.sleep(0)
			self.assertEqual(self.backend.client._app.invoke.await_count, 1)
		finally:
			release.set()
		self.assertEqual(await asyncio.wait_for(asyncio.gather(first, second), 1), ["❤️", "👍"])
		self.assertEqual(self.backend.client._app.invoke.await_count, 2)

	async def test_catalog_failure_is_not_cached_and_next_attempt_reloads(self):
		for nStage in (0, 1):
			with self.subTest(stage=nStage):
				self.backend.reactionCatalog = None
				invoke = self.backend.client._app.invoke
				invoke.side_effect = catalog_frames()[:nStage] + [ConnectionError("offline")]
				with self.assertRaises(ConnectionError):
					await self.backend.react(1, "7", "❤️")
				self.assertIsNone(self.backend.reactionCatalog)
				self.service.add_reaction.assert_not_awaited()
				self.backend.callback.assert_not_awaited()
				invoke.reset_mock(side_effect=True)
				invoke.side_effect = catalog_frames()
				self.assertEqual(await self.backend.resolve_reaction("❤️"), "❤️")
				self.assertEqual(invoke.await_count, 2)

	async def test_empty_catalogs_report_actionable_error_without_mutation(self):
		for frames in ([InboundFrame(opcode=27, cmd=0, seq=1, payload={"sections": []})],
			catalog_frames()[:1] + [InboundFrame(opcode=28, cmd=0, seq=2, payload={"animojis": []})]):
			with self.subTest(frames=frames):
				self.backend.client._app.invoke.side_effect = frames
				with self.assertRaisesRegex(RuntimeError, "Повторите попытку"):
					await self.backend.react(1, "7", "❤️")
				self.assertIsNone(self.backend.reactionCatalog)
		self.service.add_reaction.assert_not_awaited()
		self.backend.callback.assert_not_awaited()

	async def test_unsupported_emoji_does_not_send_or_invalidate_successful_catalog(self):
		with self.assertRaisesRegex(ValueError, "недоступна в каталоге MAX"):
			await self.backend.react(1, "7", "🔥")
		self.service.add_reaction.assert_not_awaited()
		self.backend.callback.assert_not_awaited()
		self.assertEqual(await self.backend.resolve_reaction("👍"), "👍")
		self.assertEqual(self.backend.client._app.invoke.await_count, 2)

	async def test_removal_normalizes_variation_selector_without_loading_catalog(self):
		self.service.get_reactions.return_value = {"7": info({"❤": 1}, "❤")}
		await self.backend.react(1, "7", "❤️")
		self.service.remove_reaction.assert_awaited_once_with(chat_id=1, message_id=7)
		self.backend.client._app.invoke.assert_not_awaited()
		self.service.add_reaction.assert_not_awaited()

	async def test_server_rejection_is_reported_without_callback_or_retry(self):
		self.service.add_reaction.side_effect = ApiError(opcode=178, error="error.message.length", localized_message="Неверный идентификатор сообщения")
		with self.assertRaisesRegex(RuntimeError, "MAX отклонил изменение реакции:.*error.message.length"):
			await self.backend.react(1, "7", "🤣")
		self.service.add_reaction.assert_awaited_once()
		self.backend.callback.assert_not_awaited()
		self.assertIsNone(self.message.ownReaction)


	async def test_add_switch_remove_use_server_ownership_and_real_sdk_models(self):
		self.service.get_reactions.return_value = {"7": info({"❤️": 2}, "❤️")}
		await self.backend.react(1, "7", "👍")
		self.service.get_reactions.assert_awaited_once_with(chat_id=1, message_ids=[7])
		self.service.add_reaction.assert_awaited_once_with(chat_id=1, message_id=7, reaction="👍")
		self.assertEqual((self.message.reactions, self.message.ownReaction), ({"👍": 1}, "👍"))
		self.backend.callback.assert_awaited_once_with(self.message)
		self.service.get_reactions.return_value = {"7": info({"❤️": 2}, "❤")}
		await self.backend.react(1, "7", "❤️")
		self.service.remove_reaction.assert_awaited_once_with(chat_id=1, message_id=7)
		self.assertEqual((self.message.reactions, self.message.ownReaction), ({}, None))

	async def test_empty_mutation_response_refreshes_and_missing_message_clears_counters(self):
		self.service.add_reaction.return_value = None
		self.service.get_reactions.side_effect = [{"7": info()}, {"7": info({"👍": 4}, "👍")}, {}]
		await self.backend.react(1, "7", "👍")
		self.assertEqual((self.message.reactions, self.message.ownReaction), ({"👍": 4}, "👍"))
		await self.backend.refresh_reactions(self.message)
		self.assertEqual((self.message.reactions, self.message.ownReaction), ({}, None))

	async def test_empty_server_reaction_object_clears_cached_reaction_after_refresh(self):
		# Реальный ответ сервера после снятия реакции: messagesReactions = {id: {}}.
		# pymax превращает его в ReactionInfo.model_validate({}) с пустым
		# model_fields_set — это «реакций нет», а не «нет данных»: кэш обязан
		# очиститься, иначе ownReaction залипает после снятия.
		self.message.reactions = {"🤣": 1}
		self.message.ownReaction = "🤣"
		self.service.get_reactions.return_value = {"7": ReactionInfo.model_validate({})}
		await self.backend.refresh_reactions(self.message)
		self.assertEqual((self.message.reactions, self.message.ownReaction), ({}, None))
		self.assertEqual(self.message.reactions, {})

	async def test_failed_refresh_and_unknown_message_do_not_mutate_or_publish(self):
		self.service.get_reactions.return_value = None
		with self.assertRaises(RuntimeError):
			await self.backend.react(1, "7", "👍")
		with self.assertRaises(ValueError):
			await self.backend.react(1, "missing", "👍")
		self.service.add_reaction.assert_not_awaited()
		self.backend.callback.assert_not_awaited()

	async def test_stale_history_preserves_new_reaction_then_fresh_history_clears_it(self):
		entered, release = asyncio.Event(), asyncio.Event()
		async def load_names(ids):
			entered.set()
			await release.wait()
		self.backend.load_names = load_names
		self.backend.client.fetch_history = AsyncMock(return_value=[wire(reactions=info())])
		task = asyncio.create_task(self.backend.history(1))
		try:
			await asyncio.wait_for(entered.wait(), 1)
			await self.backend.react(1, "7", "👍")
		finally:
			release.set()
		messages = await asyncio.wait_for(task, 1)
		self.assertIs(messages[0], self.message)
		self.assertEqual((messages[0].reactions, messages[0].ownReaction), ({"👍": 1}, "👍"))
		messages = await self.backend.history(1)
		self.assertIs(messages[0], self.message)
		self.assertEqual((messages[0].reactions, messages[0].ownReaction), ({}, None))

	async def test_history_during_reaction_preserves_identity_new_text_and_callback(self):
		entered, release = asyncio.Event(), asyncio.Event()
		async def add(**options):
			entered.set()
			await release.wait()
			return info({"👍": 1}, "👍")
		self.service.add_reaction.side_effect = add
		task = asyncio.create_task(self.backend.react(1, "7", "👍"))
		try:
			await asyncio.wait_for(entered.wait(), 1)
			updated = self.backend.cache_message(self.backend.convert(wire("Новый текст", info())), self.backend.nReactionVersion)
			self.assertIs(updated, self.message)
		finally:
			release.set()
		await asyncio.wait_for(task, 1)
		self.assertEqual((updated.text, updated.reactions, updated.ownReaction), ("Новый текст", {"👍": 1}, "👍"))
		self.backend.callback.assert_awaited_once_with(updated)

	async def test_repeated_clicks_are_serialized_and_toggle_against_fresh_server_state(self):
		entered, release = asyncio.Event(), asyncio.Event()
		async def add(**options):
			entered.set()
			await release.wait()
			return info({"👍": 1}, "👍")
		self.service.add_reaction.side_effect = add
		self.service.get_reactions.side_effect = [{}, {"7": info({"👍": 1}, "👍")}]
		first = asyncio.create_task(self.backend.react(1, "7", "👍"))
		await asyncio.wait_for(entered.wait(), 1)
		second = asyncio.create_task(self.backend.react(1, "7", "👍"))
		try:
			await asyncio.sleep(0)
			self.assertEqual(self.service.get_reactions.await_count, 1)
		finally:
			release.set()
		await asyncio.wait_for(asyncio.gather(first, second), 1)
		self.service.add_reaction.assert_awaited_once()
		self.service.remove_reaction.assert_awaited_once()
		self.assertEqual(self.message.reactions, {})

	async def test_real_dispatcher_updates_cached_reactions_without_new_message(self):
		with tempfile.TemporaryDirectory() as directory:
			backend = CAccountBackend(directory)
			client = backend.client
			await client._ensure_runtime()
			client._app.connection._is_open = True
			client._app.me = SimpleNamespace(contact=SimpleNamespace(id=1))
			client.connect = AsyncMock()
			client._app.api.messages.get_reactions = AsyncMock(return_value={"7": info({"👎": 3}, "👎")})
			message = backend.cache_message(CMessage("7", 1, "Иван", "Текст"))
			callback = AsyncMock()
			try:
				await backend.connect(callback)
				await client._app.on_event(InboundFrame(opcode=Opcode.NOTIF_MSG_REACTIONS_CHANGED, cmd=0, seq=1, payload={"messageId": "7", "chatId": 1, "counters": [{"reaction": "👎", "count": 3}], "totalCount": 3}))
				callback.assert_awaited_once_with(message)
				self.assertEqual((message.reactions, message.ownReaction), ({"👎": 3}, "👎"))
			finally:
				await backend.close()

	async def test_real_dispatcher_accepts_integer_message_id_from_server(self):
		# MAX присылает messageId как число. Раньше pymax-маппер падал с
		# ValidationError и событие opcode=155 терялось. CReactionEventMapper
		# приводит id к строке до валидации.
		with tempfile.TemporaryDirectory() as directory:
			backend = CAccountBackend(directory)
			client = backend.client
			await client._ensure_runtime()
			client._app.connection._is_open = True
			client._app.me = SimpleNamespace(contact=SimpleNamespace(id=1))
			client.connect = AsyncMock()
			client._app.api.messages.get_reactions = AsyncMock(return_value={"7": info({"👎": 3}, "👎")})
			message = backend.cache_message(CMessage("7", 1, "Иван", "Текст"))
			callback = AsyncMock()
			try:
				await backend.connect(callback)
				await client._app.on_event(InboundFrame(opcode=Opcode.NOTIF_MSG_REACTIONS_CHANGED, cmd=0, seq=1, payload={"messageId": 7, "chatId": 1, "counters": [{"reaction": "👎", "count": 3}], "totalCount": 3}))
				callback.assert_awaited_once_with(message)
				self.assertEqual((message.reactions, message.ownReaction), ({"👎": 3}, "👎"))
			finally:
				await backend.close()

	async def test_sdk_history_missing_reaction_info_batches_reads_and_displays_counters(self):
		from prompt_toolkit.input import DummyInput
		from prompt_toolkit.output import DummyOutput
		from pymax.types.domain.message import Message
		messages = [Message.model_validate({"id": messageId, "chatId": 1, "sender": 42, "text": f"Текст {messageId}", "time": 1000, "type": "TEXT"}) for messageId in (7, 8)]
		self.assertTrue(all(item.reaction_info is None for item in messages))
		self.backend.load_names = AsyncMock()
		self.backend.client.fetch_history = AsyncMock(return_value=messages)
		self.service.get_reactions.return_value = {"7": info({"👍": 2}, "👍"), "8": info({"❤️": 3})}
		terminal = CTerminal(self.backend, "test", input=DummyInput(), output=DummyOutput())
		terminal.chats[1] = CChat(1, "Тест")
		await terminal.open_chat(1)
		self.service.get_reactions.assert_awaited_once_with(chat_id=1, message_ids=[7, 8])
		self.assertIn("Текст 7\n👍 2", terminal.history.text)
		self.assertTrue(terminal.history.text.endswith("Текст 8\n❤ 3"))
		self.assertEqual(terminal.messages[1]["7"].ownReaction, "👍")

	async def test_sparse_sdk_mutation_response_triggers_postread_for_add_and_remove(self):
		sparse = ReactionInfo.model_validate({"totalCount": 1})
		self.assertEqual(sparse.model_fields_set, {"total_count"})
		for bRemove in (False, True):
			with self.subTest(remove=bRemove):
				self.service.get_reactions.reset_mock()
				before = info({"👍": 2}, "👍") if bRemove else info()
				after = info({"👍": 1}) if bRemove else info({"👍": 1}, "👍")
				self.service.get_reactions.side_effect = [{"7": before}, {"7": after}]
				operation = self.service.remove_reaction if bRemove else self.service.add_reaction
				operation.return_value = sparse
				await self.backend.react(1, "7", "👍")
				self.assertEqual(self.service.get_reactions.await_count, 2)
				self.assertEqual(self.message.reactions, {"👍": 1})
				self.assertEqual(self.message.ownReaction, None if bRemove else "👍")

	async def test_failed_history_hydration_preserves_new_text_cached_counts_and_logs(self):
		from pymax.types.domain.message import Message
		from unittest.mock import patch
		self.backend.load_names = AsyncMock()
		self.backend.client.fetch_history = AsyncMock(return_value=[Message.model_validate({"id": 7, "chatId": 1, "sender": 42, "text": "Новый текст", "time": 1000, "type": "TEXT"})])
		for failure in (None, ConnectionError("offline")):
			with self.subTest(failure=failure):
				self.message.reactions, self.message.ownReaction = {"👍": 4}, "👍"
				self.service.get_reactions.side_effect = failure if isinstance(failure, Exception) else None
				self.service.get_reactions.return_value = None
				with self.assertLogs("max_term.account", level="ERROR") as output:
					messages = await self.backend.history(1)
				self.assertIs(messages[0], self.message)
				self.assertEqual((messages[0].text, messages[0].reactions, messages[0].ownReaction), ("Новый текст", {"👍": 4}, "👍"))
				self.assertTrue(any("Не удалось загрузить реакции" in str(call) for call in output.output))
		# An empty successful mapping is authoritative, unlike a failed read.
		self.service.get_reactions.side_effect = None
		self.service.get_reactions.return_value = {}
		messages = await self.backend.history(1)
		self.assertEqual((messages[0].text, messages[0].reactions, messages[0].ownReaction), ("Новый текст", {}, None))

	async def test_sdk_partial_fields_preserve_absent_values_and_clear_explicit_empty_or_null(self):
		from pymax.types.domain.message import Message
		self.backend.load_names = AsyncMock()
		self.backend.client.fetch_history = AsyncMock(return_value=[Message.model_validate({"id": 7, "chatId": 1, "sender": 42, "text": "Текст", "time": 1000, "type": "TEXT"})])
		cases = [({"totalCount": 9}, {"total_count"}, {"👍": 4}, "👍"),
			({"counters": []}, {"counters"}, {}, "👍"),
			({"yourReaction": None}, {"your_reaction"}, {"👍": 4}, None),
			({"counters": [], "yourReaction": None}, {"counters", "your_reaction"}, {}, None)]
		for payload, fields, counters, own in cases:
			with self.subTest(payload=payload):
				self.message.reactions, self.message.ownReaction = {"👍": 4}, "👍"
				partial = ReactionInfo.model_validate(payload)
				self.assertEqual(partial.model_fields_set, fields)
				self.service.get_reactions.return_value = {"7": partial}
				messages = await self.backend.history(1)
				self.assertEqual((messages[0].reactions, messages[0].ownReaction), (counters, own))

	async def run_sdk_incoming_hydration(self, *, race=False, history=False):
		from pymax.types.domain.message import Message
		backend = CAccountBackend(self.temp.name + "/incoming")
		client = backend.client
		await client._ensure_runtime()
		client._app.connection._is_open = True
		client._app.me = SimpleNamespace(contact=SimpleNamespace(id=1))
		client.connect = AsyncMock()
		backend.userNames[42] = "Иван"
		payload = {"id": 17, "chatId": 1, "sender": 42, "text": "Входящий текст", "time": 1000, "type": "TEXT"}
		client.fetch_history = AsyncMock(return_value=[Message.model_validate(payload)])
		service = client._app.api.messages
		entered, release = asyncio.Event(), asyncio.Event()
		async def read(**options):
			if service.get_reactions.await_count == 1 and race:
				entered.set()
				await release.wait()
				return {}
			return {"17": info({"👍": 1}, "👍")}
		service.get_reactions = AsyncMock(side_effect=read)
		callback = AsyncMock()
		tasks = []
		try:
			await backend.connect(callback)
			if history:
				initial = asyncio.create_task(backend.history(1))
			else:
				initial = asyncio.create_task(client._app.on_event(InboundFrame(opcode=Opcode.NOTIF_MESSAGE, cmd=0, seq=1, payload=payload)))
			tasks.append(initial)
			if race:
				await asyncio.wait_for(entered.wait(), 1)
				self.assertNotIn((1, "17"), backend.reactionMessages)
				update = asyncio.create_task(client._app.on_event(InboundFrame(opcode=Opcode.NOTIF_MSG_REACTIONS_CHANGED, cmd=0, seq=2, payload={"messageId": "17", "chatId": 1, "counters": [{"reaction": "👍", "count": 1}], "totalCount": 1})))
				tasks.append(update)
				await asyncio.sleep(0)
				self.assertFalse(update.done(), "Reaction event was discarded before the new message was cached")
				release.set()
			await asyncio.wait_for(asyncio.gather(*tasks), 1)
			message = backend.reactionMessages[(1, "17")]
			self.assertEqual((message.text, message.reactions, message.ownReaction), ("Входящий текст", {"👍": 1}, "👍"))
			self.assertEqual(service.get_reactions.await_count, 2 if race else 1)
			for call in service.get_reactions.await_args_list:
				self.assertEqual(call.kwargs, {"chat_id": 1, "message_ids": [17]})
			self.assertIs(callback.await_args.args[0], message)
			if history:
				self.assertIs(initial.result()[0], message)
		finally:
			release.set()
			for task in tasks:
				if not task.done():
					task.cancel()
			await asyncio.gather(*tasks, return_exceptions=True)
			await backend.close()

	async def test_sdk_dispatcher_hydrates_missing_incoming_reactions(self):
		await self.run_sdk_incoming_hydration()

	async def test_sdk_reaction_event_waits_for_unknown_incoming_hydration_and_refreshes(self):
		await self.run_sdk_incoming_hydration(race=True)

	async def test_sdk_reaction_event_waits_for_unknown_history_hydration_and_refreshes(self):
		await self.run_sdk_incoming_hydration(race=True, history=True)

	async def test_hydrate_ignores_stale_info_when_cached_reaction_is_newer(self):
		# Прогоняем hydrate с версией истории, которая DREВНЕЕ кэшевой реакции
		# пользователя (react уже инкрементил версию). Устаревший reaction_info
		# из выборки не должен перетирать свежую реакцию, хранящуюся в кэше.
		self.message.reactions, self.message.ownReaction = {"👍": 1}, "👍"
		self.backend.reactionVersions[(1, "7")] = self.backend.nReactionVersion + 1
		old = self.backend.nReactionVersion
		converted = await self.backend.hydrate_reactions(
			[wire("Текст", info({"👍": 2}, "❤️"))], 1, old)
		self.assertEqual(converted[0].reactions, {"👍": 1})
		self.assertEqual(converted[0].ownReaction, "👍")
		# Для не кэшированного сообщения (нет в кэше) устаревший info применяется
		# как раньше, версия не блокирует счётчики.
		morning = SimpleNamespace(id=9, chat_id=1, sender=42, text="Другое",
			time=1001, attaches=[], reaction_info=info({"🐶": 3}))
		fresh = await self.backend.hydrate_reactions([morning], 1, old)
		self.assertEqual(fresh[0].reactions, {"🐶": 3})


class CReactionUITests(unittest.IsolatedAsyncioTestCase):
	async def test_demo_add_switch_remove_and_bot_reports_unsupported(self):
		backend = CDemoBackend()
		callback = AsyncMock()
		await backend.connect(callback)
		message = backend.messages[0]
		for reaction, expected, own in (("❤️", {"❤️": 1}, "❤️"), ("👍", {"👍": 1}, "👍"), ("👍", {}, None)):
			await backend.react(1, "1", reaction)
			self.assertEqual((message.reactions, message.ownReaction), (expected, own))
		self.assertEqual(callback.await_count, 3)
		with self.assertRaises(NotImplementedError):
			await CBotBackend("unused").react(1, "7", "👍")

	async def test_demo_delete_message_removes_and_raises_on_missing(self):
		backend = CDemoBackend()
		callback = AsyncMock()
		await backend.connect(callback)
		self.assertEqual(len(backend.messages), 2)
		# Чужое сообщение «для всех» запрещено.
		with self.assertRaisesRegex(ValueError, "своё сообщение"):
			await backend.delete_message(1, "1", False)
		# Чужое сообщение «для себя» допустимо.
		await backend.delete_message(1, "1", True)
		self.assertEqual([message.id for message in backend.messages], ["2"])
		self.assertEqual(callback.await_count, 0)  # callback не вызывается: перерисовку делает UI
		# Своё «для всех» удаляется, а отсутствующее — ошибка.
		backend.messages.append(CMessage("9", 2, "Вы", "Своё"))
		await backend.delete_message(2, "9", False)
		self.assertEqual([message.id for message in backend.messages], ["2"])
		with self.assertRaisesRegex(ValueError, "не найдено"):
			await backend.delete_message(1, "no-such", True)

	async def test_demo_forward_message_copies_to_target_chat_and_keeps_original(self):
		backend = CDemoBackend()
		callback = AsyncMock()
		await backend.connect(callback)
		# Пересылаем первое сообщение чата 1 в чат 2: копия появляется в целевом чате.
		message = await backend.forward_message(1, "1", 2)
		self.assertEqual(message.chatId, 2)
		self.assertEqual(message.sender, "Вы")
		self.assertEqual(message.text, backend.messages[0].text)
		self.assertEqual(len(backend.messages), 3)
		self.assertEqual([item.id for item in backend.messages if item.chatId == 2], ["2", "3"])
		# Оригинал в чате 1 не тронут.
		self.assertEqual(backend.messages[0].chatId, 1)
		callback.assert_awaited_once_with(message)
		# Отсутствующее исходное сообщение — ошибка.
		with self.assertRaisesRegex(ValueError, "не найдено"):
			await backend.forward_message(2, "no-such", 1)

	async def test_demo_forward_message_into_same_chat_is_allowed(self):
		backend = CDemoBackend()
		callback = AsyncMock()
		await backend.connect(callback)
		message = await backend.forward_message(1, "1", 1)
		self.assertEqual(message.chatId, 1)
		self.assertEqual(len([item for item in backend.messages if item.chatId == 1]), 2)
		callback.assert_awaited_once_with(message)

	async def test_demo_mark_read_marks_and_raises_on_missing(self):
		backend = CDemoBackend()
		callback = AsyncMock()
		await backend.connect(callback)
		# Отметка существующего сообщения проходит, callback не вызывается.
		self.assertIsNone(await backend.mark_read(1, "1"))
		self.assertEqual(callback.await_count, 0)
		# Отсутствующее сообщение — ошибка.
		with self.assertRaisesRegex(ValueError, "не найдено"):
			await backend.mark_read(2, "no-such")

	async def test_demo_edit_message_updates_text_and_raises_on_missing(self):
		backend = CDemoBackend()
		callback = AsyncMock()
		await backend.connect(callback)
		# Редактирование существующего сообщения меняет его текст, callback не вызывается.
		self.assertIsNone(await backend.edit_message(1, "1", "Новый текст"))
		message = next(item for item in backend.messages if item.chatId == 1 and item.id == "1")
		self.assertEqual(message.text, "Новый текст")
		self.assertEqual(callback.await_count, 0)
		# Отсутствующее сообщение — ошибка.
		with self.assertRaisesRegex(ValueError, "не найдено"):
			await backend.edit_message(2, "no-such", "Текст")

	async def test_inline_selector_mouse_coordinates_wrap_resize_counters_and_images(self):
		with create_pipe_input() as input:
			backend = CDemoBackend()
			image = CImage("https://cdn.example/photo.png")
			message = CMessage("7", 1, "界Иван", "Текст с картинкой\nВторая строка", images=[image], reactions={"❤️": 2, "👍": 3}, ownReaction="👍")
			backend.messages = [CMessage("8", 1, "Пётр", "Без реакций"), message, CMessage("7", 2, "Другой", "Другой чат")]
			backend.react = AsyncMock(wraps=backend.react)
			output = CScreenOutput()
			terminal = CTerminal(backend, "test", input=input, output=output)
			terminal.imageViewer = MagicMock()
			terminal.history.control.onImageClick = MagicMock(wraps=terminal.history.control.onImageClick)
			terminal.imageViewer.open = AsyncMock()
			task = asyncio.create_task(terminal.run())
			async def wait_until(predicate):
				for attempt in range(150):
					if predicate():
						return
					await asyncio.sleep(0.01)
				self.fail("Terminal did not reach expected render/click state")
			async def click_index(index, secondCell=False):
				row, column = terminal.history.document.translate_index_to_position(index)
				await wait_until(lambda: (row, column) in terminal.history.window.render_info._rowcol_to_yx)
				y, x = terminal.history.window.render_info._rowcol_to_yx[row, column]
				x += int(secondCell)
				nCalls = terminal.history.control.onImageClick.call_count
				nRender = terminal.app.render_counter
				input.send_text(f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m")
				await wait_until(lambda: terminal.history.control.onImageClick.call_count > nCalls and terminal.app.render_counter > nRender)
			async def click_sender(messageId, secondCell=False):
				start = next(item[0] for item in terminal.senderRanges if item[3] == messageId)
				await click_index(start, secondCell)
			try:
				await wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.composer.text = "Черновик"
				self.assertIsNone(terminal.reactionSelector)
				self.assertNotIn("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]", terminal.history.text)
				self.assertTrue(terminal.history.text.startswith("--:-- Пётр: Без реакций\n\n--:-- 界Иван: Текст с картинкой"))
				self.assertEqual(terminal.history.document.lines[-1], "❤ 2 👍 3")
				self.assertEqual(len(terminal.reactionRanges), 2)
				# Sender clicks toggle, and opening another message replaces the panel.
				await click_sender("8")
				self.assertEqual(terminal.reactionSelector, (1, "8"))
				self.assertIn("Пётр: [↩ ❤ 👍 👎 🤣 😂 🔥 😭] Без реакций", terminal.history.text)
				# The colon itself belongs to the sender hit area.
				await click_index(terminal.senderRanges[0][1] - 1)
				self.assertIsNone(terminal.reactionSelector)
				await click_sender("8")
				await click_sender("7", secondCell=True)
				self.assertEqual(terminal.reactionSelector, (1, "7"))
				self.assertEqual(terminal.history.text.count("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]"), 1)
				self.assertIn("Пётр: Без реакций", terminal.history.text)
				# Selection hides the panel before the backend operation completes.
				entered, release = asyncio.Event(), asyncio.Event()
				async def delayed_react(*args):
					entered.set()
					await release.wait()
					await CDemoBackend.react(backend, *args)
				backend.react.side_effect = delayed_react
				try:
					await click_index(terminal.reactionRanges[1][0], secondCell=True)
					await asyncio.wait_for(entered.wait(), 1)
					self.assertIsNone(terminal.reactionSelector)
					self.assertNotIn("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]", terminal.history.text)
					self.assertFalse(release.is_set())
				finally:
					release.set()
				await wait_until(lambda: terminal.sStatus == "Реакции обновлены")
				backend.react.side_effect = None
				for columns, reaction in ((100, "🤣"), (100, "👍"), (40, "❤️"), (20, "👍"), (60, "👎")):
					if terminal.reactionSelector is None:
						await click_sender("7", secondCell=True)
					output.nColumns = columns
					nRender = terminal.app.render_counter
					terminal.app._on_resize()
					await wait_until(lambda: terminal.app.render_counter > nRender and terminal.history.window.render_info.window_width == terminal.nThumbnailWidth)
					self.assertEqual(terminal.reactionSelector, (1, "7"))
					self.assertIn("界Иван: [↩ ❤ 👍 👎 🤣 😂 🔥 😭] Текст с картинкой\nВторая строка", terminal.history.text)
					controls = [item for item in terminal.reactionRanges if item[4] in REACTIONS]
					self.assertTrue(all(item[2:4] == (1, "7") for item in controls))
					# Inter-emoji space must not trigger an action or close the panel.
					nBefore = backend.react.await_count
					await click_index(controls[0][1])
					self.assertEqual(backend.react.await_count, nBefore)
					self.assertEqual(terminal.reactionSelector, (1, "7"))
					start = next(item[0] for item in controls if item[4] == reaction)
					await click_index(start, secondCell=reaction != "❤️")
					await wait_until(lambda: backend.react.await_count == nBefore + 1 and terminal.sStatus == "Реакции обновлены")
					self.assertEqual(backend.react.await_args.args, (1, "7", reaction))
					self.assertIsNone(terminal.reactionSelector)
					self.assertNotIn("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]", terminal.history.text)
					self.assertEqual(terminal.composer.text, "Черновик")
					for start, stop, chatId, messageId, key in terminal.reactionRanges:
						row, column = terminal.history.document.translate_index_to_position(start)
						self.assertEqual(terminal.history.document.lines[row], " ".join(terminal.history.text[item[0]:item[1]] for item in terminal.reactionRanges))
					self.assertEqual(terminal.history.document.translate_index_to_position(terminal.reactionRanges[0][0])[1], 0)
				# Counter hit offsets also stay correct with the inline panel open.
				await click_sender("7", secondCell=True)
				# Own counter has the selection color on the actual screen.
				start, stop = terminal.ownReactionRanges[0]
				row, column = terminal.history.document.translate_index_to_position(start)
				await wait_until(lambda: (row, column) in terminal.history.window.render_info._rowcol_to_yx)
				y, x = terminal.history.window.render_info._rowcol_to_yx[row, column]
				cell = terminal.app.renderer._last_screen.data_buffer[y][x]
				self.assertIn("class:reaction.own", cell.style)
				self.assertEqual(terminal.app._merged_style.get_attrs_for_style_str(cell.style).bgcolor, "8e6a52")
				self.assertEqual(terminal.history.text[start:stop], "👎 1")
				await click_index(start, secondCell=True)
				await wait_until(lambda: message.ownReaction is None)
				self.assertNotIn("👎", message.reactions)
				self.assertIsNone(terminal.reactionSelector)
				# Marker offsets stay correct both with and without an inline panel.
				await click_sender("7", secondCell=True)
				await click_index(terminal.imageRanges[0][0] + 2)
				await wait_until(lambda: terminal.imageViewer.open.await_count == 1)
				terminal.imageViewer.open.assert_awaited_once_with(image, bEnlarged=True)
				# Same message ID in another chat never inherits the open panel.
				await terminal.open_chat(2)
				self.assertIsNone(terminal.reactionSelector)
				self.assertEqual(terminal.history.text, "--:-- Другой: Другой чат")
				await terminal.open_chat(1)
				self.assertIsNone(terminal.reactionSelector)
				self.assertNotIn("[↩ ❤ 👍 👎 🤣 😂 🔥 😭]", terminal.history.text)
				self.assertEqual(terminal.composer.text, "Черновик")
			finally:
				input.send_text("\x11")
				await asyncio.wait_for(task, 2)


class CBotUploadBudgetTests(unittest.IsolatedAsyncioTestCase):
	async def test_upload_tokens_budget_evicts_oldest(self):
		import tempfile
		from pathlib import Path
		from types import SimpleNamespace
		from unittest.mock import Mock
		bot = CBotBackend("token")
		bot.request = AsyncMock(return_value={"url": "https://upload.example/put"})
		response = SimpleNamespace(status=200, json=AsyncMock(return_value={"token": "tok"}))
		response_context = Mock()
		response_context.__aenter__ = AsyncMock(return_value=response)
		response_context.__aexit__ = AsyncMock(return_value=False)
		bot.session = Mock()
		bot.session.post.return_value = response_context

		def image(name):
			with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp:
				pPath = Path(temp.name)
			return SimpleNamespace(path=pPath, name=name, suffix=".png")

		first = image("x.png")
		try:
			with patch("max_term.bot.UPLOAD_TOKENS_MAX", 2):
				await bot.upload_image(first)
				await bot.upload_image(image("y.png"))
				await bot.upload_image(image("z.png"))
			# Сверх лимита вытеснен самый старый путь.
			self.assertEqual(len(bot.uploadTokens), 2)
			self.assertNotIn(str(first.path), bot.uploadTokens)
		finally:
			import os
			for sName in bot.uploadTokens:
				Path(sName).unlink(missing_ok=True)
			first.path.unlink(missing_ok=True)
