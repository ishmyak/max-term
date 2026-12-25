import asyncio
from datetime import datetime, timezone
from urllib.parse import urlsplit
import webbrowser

from prompt_toolkit.application.current import get_app
from prompt_toolkit.document import Document
from prompt_toolkit.layout.controls import BufferControl
from prompt_toolkit.layout.layout import walk
from prompt_toolkit.layout.margins import Margin
from prompt_toolkit.layout.processors import Processor, Transformation
from prompt_toolkit.mouse_events import MouseButton, MouseEventType, MouseModifier

from .history_render import build_history
from .model import CChat, single_line


# Сколько секунд показывать статус «Собеседник печатает…» до автосброса.
TYPING_TIMEOUT_SECONDS = 3.0


def display_character(character):
	# These sequences change terminal grapheme width without changing toolkit cells.
	if character in ("\ufe0f", "\u20e3") or "\U0001f3fb" <= character <= "\U0001f3ff":
		return ""
	if "\U0001f1e6" <= character <= "\U0001f1ff":
		return chr(ord("A") + ord(character) - 0x1f1e6)
	return character


class CTransparentScrollbar(Margin):
	def __init__(self, window):
		self.window = window

	def get_width(self, get_ui_content):
		return 1

	def create_margin(self, info, width, height):
		if not height:
			return []
		heights = [info.get_height_for_line(nLine) for nLine in range(info.ui_content.line_count)]
		nTotal = sum(heights)
		nAbove = sum(heights[:info.vertical_scroll]) + self.window.vertical_scroll_2
		nThumb = min(height, max(1, height * height // max(1, nTotal)))
		nTop = min(height - nThumb, (height - nThumb) * nAbove // max(1, nTotal - height))
		return [("class:scrollbar.thumb" if nTop <= nRow < nTop + nThumb else "class:scrollbar.track",
			" \n") for nRow in range(height)]


class CReactionProcessor(Processor):
	def __init__(self, terminal):
		self.terminal = terminal

	def apply_transformation(self, ti):
		nOffset = ti.document.translate_row_col_to_index(ti.lineno, 0)
		nEnd = nOffset + len(ti.document.lines[ti.lineno])
		nStart, nStop = self.terminal.historyMessageRanges.get(self.terminal.selectedMessage, (0, 0))
		sSelected = " class:history.selected" if nStart < nEnd and nStop > nOffset else ""
		ranges = [(nStart, nStop) for nStart, nStop in self.terminal.ownReactionRanges if nStart < nEnd and nStop > nOffset]
		links = [(nStart, nStop) for nStart, nStop, sUrl in self.terminal.linkRanges if nStart < nEnd and nStop > nOffset]
		shares = [(nStart, nStop) for nStart, nStop, sUrl in self.terminal.shareRanges if nStart < nEnd and nStop > nOffset]
		replies = [(nStart, nStop) for nStart, nStop, *_ in self.terminal.replyLineRanges if nStart < nEnd and nStop > nOffset]
		pins = [(nStart, nStop) for nStart, nStop, *_ in self.terminal.pinnedRanges if nStart < nEnd and nStop > nOffset]
		search = [(nStart, nStop) for nStart, nStop in self.terminal.searchRanges if nStart < nEnd and nStop > nOffset]
		meta = [(nStart, nStop, sClass) for nStart, nStop, sClass in self.terminal.historyMetaRanges
			if nStart < nEnd and nStop > nOffset]
		fragments = []
		sourceToDisplay = []
		displayToSource = []
		nSource = 0
		for sStyle, sText, *rest in ti.fragments:
			for character in sText:
				sourceToDisplay.append(len(displayToSource))
				bOwn = any(nStart <= nOffset < nEnd for nStart, nEnd in ranges)
				sDisplay = display_character(character)
				bLink = any(nStart <= nOffset < nStop for nStart, nStop in links)
				bShare = any(nStart <= nOffset < nStop for nStart, nStop in shares)
				bReply = any(nStart <= nOffset < nStop for nStart, nStop in replies)
				bPin = any(nStart <= nOffset < nStop for nStart, nStop in pins)
				bSearch = any(nStart <= nOffset < nStop for nStart, nStop in search)
				sMeta = next((sClass for nStart, nStop, sClass in meta if nStart <= nOffset < nStop), "")
				fragments.append((sStyle + sSelected + sMeta + (" class:reaction.own" if bOwn else "") + (" class:reply" if bReply else "") + (" class:pin" if bPin else "") + (" class:search.hit" if bSearch else "") + (" class:link" if (bLink or bShare) else ""), sDisplay))
				displayToSource.extend([nSource] * len(sDisplay))
				nSource += 1
				nOffset += 1
		sourceToDisplay.append(len(displayToSource))
		displayToSource.append(nSource)
		return Transformation(fragments,
			source_to_display=lambda nColumn: sourceToDisplay[min(nColumn, len(sourceToDisplay) - 1)],
			display_to_source=lambda nColumn: displayToSource[min(nColumn, len(displayToSource) - 1)])


class CImageHistoryControl(BufferControl):
	def __init__(self, buffer, onImageClick, processor=None, onScroll=None):
		super().__init__(buffer=buffer, focusable=True, focus_on_click=True, input_processors=[processor] if processor else [])
		self.onImageClick = onImageClick
		self.onScroll = onScroll
		self.nMouseDownIndex = None
		self.bDragged = False

	def mouse_handler(self, event):
		if event.event_type in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
			return self.onScroll(event) if self.onScroll else NotImplemented
		nColumn = event.position.x
		if self._last_get_processed_line:
			nColumn = self._last_get_processed_line(event.position.y).display_to_source(nColumn)
		nIndex = self.buffer.document.translate_row_col_to_index(event.position.y, nColumn)
		if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_DOWN:
			get_app().layout.focus(self)
			self.nMouseDownIndex = nIndex
			self.bDragged = False
		elif event.event_type == MouseEventType.MOUSE_MOVE and self.nMouseDownIndex is not None:
			self.bDragged = True
		elif event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
			bClick = not self.bDragged and self.nMouseDownIndex in (None, nIndex)
			self.nMouseDownIndex = None
			self.bDragged = False
			if bClick and self.onImageClick(nIndex, MouseModifier.CONTROL in event.modifiers):
				return None
		return super().mouse_handler(event)


class CHistory:
	"""История CTerminal, события сообщений, поиск и навигация."""

	def new_messages_fragments(self):
		"""Плашка «↓ Новые сообщения»: появляется, когда история прокручена вверх от конца."""
		def on_mouse(event):
			if event.event_type == MouseEventType.MOUSE_UP:
				self.scroll_to_latest()
		return [("class:new.messages", " ↓ Новые сообщения — Enter/клик ", on_mouse)]

	def new_messages_width(self):
		"""Ширина плашки «↓ Новые сообщения» в колонках."""
		return min(max(1, self.conversation_width() - 1), len(" ↓ Новые сообщения — Enter/клик ") + 1)

	def scroll_to_latest(self):
		"""Прокрутить историю к самому последнему сообщению (клик по плашке)."""
		self.history.window.vertical_scroll = self.history.document.line_count
		self.history.window.vertical_scroll_2 = 0
		self.history.buffer.cursor_position = len(self.history.text)
		self.bAtHistoryEnd = True
		self.app.invalidate()

	def scroll_history_start(self):
		"""Home: прокрутить историю к самому началу."""
		self.history.window.vertical_scroll = 0
		self.history.window.vertical_scroll_2 = 0
		self.history.buffer.cursor_position = 0
		self.bAtHistoryEnd = False
		self.app.invalidate()

	def scroll_history_end(self):
		"""End: прокрутить историю к концу (то же, что клик по плашке)."""
		self.scroll_to_latest()

	def chat_title(self):
		chat = self.chats.get(self.chatId)
		return single_line(chat.title) if chat else "Выберите чат слева"

	def chat_title_fragments(self):
		"""Название активного чата, щелчок переключает видимость списка."""
		sTitle = self.focus_marker(self.history) + self.chat_title() + " "
		return [("", sTitle, self.toggle_chats)]

	def history_search_changed(self, buffer):
		"""Текст поиска по истории изменился: перерисовать историю с фильтром."""
		self.render_history(bFollowNew=True)

	def open_history_search(self):
		"""`/` в истории: открыть поле поиска сообщений; фильтр применяется по мере ввода."""
		self.bHistorySearchOpen = True
		self.historySearch.buffer.text = ""
		self.app.layout.focus(self.historySearch)
		self.app.invalidate()

	def close_history_search(self):
		"""Esc/Enter в поле поиска истории: закрыть поле и вернуть фокус в историю."""
		self.bHistorySearchOpen = False
		self.historySearch.buffer.text = ""
		self.app.layout.focus(self.history)
		self.render_history(bFollowNew=True)

	def goto_search_match(self, nDirection):
		"""Перейти к следующему (1) / предыдущему (-1) совпадению поиска в истории."""
		aRanges = sorted(self.searchRanges)
		if not aRanges:
			self.set_status("Совпадений нет")
			return
		nCursor = self.history.buffer.document.cursor_position
		nTarget = None
		if nDirection > 0:
			for nStart, nStop in aRanges:
				if nStart > nCursor:
					nTarget = nStart
					break
			if nTarget is None:
				nTarget = aRanges[0][0]
		else:
			aPrev = [nStart for nStart, _ in aRanges if nStart < nCursor]
			nTarget = aPrev[-1] if aPrev else aRanges[-1][0]
		self.history.buffer.cursor_position = nTarget
		nRow, _ = self.history.document.translate_index_to_position(nTarget)
		self.history.window.vertical_scroll, self.history.window.vertical_scroll_2 = nRow, 0
		self.bAtHistoryEnd = nRow == self.history.document.line_count - 1
		self.app.invalidate()

	def open_date_filter(self):
		"""Ctrl+G: открыть поле ввода даты для перехода по истории."""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		self.bDateFilterOpen = True
		self.dateFilter.buffer.text = ""
		self.app.layout.focus(self.dateFilter)
		self.app.invalidate()

	def close_date_filter(self):
		"""Esc: отменить переход по дате и вернуть фокус в историю."""
		self.bDateFilterOpen = False
		self.dateFilter.buffer.text = ""
		self.app.layout.focus(self.history)
		self.app.invalidate()

	def _date_to_ts(self, sValue):
		"""Разобрать дату ДД.ММ.ГГГГ в мс-таймстамп начала дня; None при ошибке."""
		sChars = [sChar for sChar in sValue if sChar.isdigit()]
		if len(sChars) != 8:
			return None
		nDay = int("".join(sChars[0:2]))
		nMonth = int("".join(sChars[2:4]))
		nYear = int("".join(sChars[4:8]))
		try:
			dt = datetime(nYear, nMonth, nDay)
		except ValueError:
			return None
		nTs = int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)
		return nTs

	async def goto_date(self):
		"""Enter в поле даты: прокрутить к сообщению не раньше даты; если оно старше
		загруженной истории — догрузить более ранние сообщения и повторить."""
		nTarget = self._date_to_ts(self.dateFilter.text)
		if nTarget is None:
			self.set_status("Дата введена неверно. Формат: ДД.ММ.ГГГГ")
			return
		chatId = self.chatId
		def find():
			# Первое сообщение, чей день (или время) не раньше целевой даты.
			for message in sorted(self.messages.get(chatId, {}).values(), key=lambda item: item.timestamp or 0):
				if message.timestamp and message.timestamp >= nTarget:
					return message
			return None
		targetMsg = find()
		nAttempt = 0
		while targetMsg is None and nAttempt < 4 and chatId in self.ready:
			nAttempt += 1
			self.set_status("Загружаю более ранние сообщения…")
			await self.open_chat(chatId, 50 + nAttempt * 50)
			if self.chatId != chatId:
				return
			targetMsg = find()
		if targetMsg is None:
			self.set_status("В загруженной истории нет сообщений с этой даты. F4: загрузить больше.")
			self.close_date_filter()
			return
		self.close_date_filter()
		self.scroll_to_message(chatId, targetMsg.id)
		self.set_status(f"Перешёл к {targetMsg.sender or 'сообщению'}")

	def scroll_to_message(self, chatId, messageId):
		"""Прокрутить историю так, чтобы сообщение messageId оказалось вверху."""
		sKey = str(messageId)
		for nStart, nEnd, sChatId, sMessageId in self.senderRanges:
			if sChatId == chatId and sMessageId == sKey:
				nRow, _ = self.history.document.translate_index_to_position(nStart)
				self.history.window.vertical_scroll, self.history.window.vertical_scroll_2 = nRow, 0
				self.history.buffer.cursor_position = self.history.document.translate_row_col_to_index(nRow, 0)
				self.bAtHistoryEnd = False
				self.app.invalidate()
				return True
		self.set_status("Сообщение уже убрано из видимой истории. F4: загрузить больше сообщений.")
		return False

	def scroll_history(self, event):
		window = self.history.window
		info = window.render_info
		if info is None:
			return NotImplemented
		nLine, nPart = window.vertical_scroll, window.vertical_scroll_2
		nHeight = info.get_height_for_line(nLine)
		if event.event_type == MouseEventType.SCROLL_UP:
			if nPart:
				nPart -= 1
			elif nLine:
				nLine -= 1
				nPart = max(0, info.get_height_for_line(nLine) - info.window_height)
		else:
			if nPart < max(0, nHeight - info.window_height):
				nPart += 1
			elif nLine < info.ui_content.line_count - 1:
				nLine += 1
				nPart = 0
		# Find the start of this wrapped row using the renderer's width calculation.
		nLow, nHigh = 0, len(self.history.document.lines[nLine])
		while nLow < nHigh:
			nMiddle = (nLow + nHigh) // 2
			nDisplayColumn = self.history.control._last_get_processed_line(nLine).source_to_display(nMiddle)
			if info.ui_content.get_height_for_line(nLine, info.window_width, window.get_line_prefix, slice_stop=nDisplayColumn) <= nPart:
				nLow = nMiddle + 1
			else:
				nHigh = nMiddle
		self.history.buffer.cursor_position = self.history.document.translate_row_col_to_index(nLine, nLow)
		window.vertical_scroll, window.vertical_scroll_2 = nLine, nPart
		self.bAtHistoryEnd = nLine >= self.history.document.line_count - 1
		self.app.invalidate()
		return None

	def click_history(self, nIndex, bSelect=False):
		if bSelect:
			return self.select_history_message(nIndex)
		for nStart, nEnd, chatId, messageId in self.senderRanges:
			if nStart <= nIndex < nEnd:
				key = (chatId, messageId)
				self.reactionSelector = None if self.reactionSelector == key else key
				self.render_history()
				return True
		for nStart, nEnd, chatId, messageId in self.replyButtonRanges:
			if nStart <= nIndex < nEnd:
				message = self.messages.get(chatId, {}).get(messageId)
				if message is not None:
					self.set_reply_target(message)
				return True
		for nStart, nEnd, chatId, messageId, sReaction in self.reactionRanges:
			if nStart <= nIndex < nEnd:
				self.reactionSelector = None
				self.render_history()
				self.spawn(self.react(chatId, messageId, sReaction))
				return True
		for nStart, nEnd, chatId, messageId, nPinnedId in self.pinnedRanges:
			if nStart <= nIndex < nEnd:
				self.open_pinned(chatId, nPinnedId)
				return True
		for nStart, nEnd, sUrl in self.shareRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_link(sUrl))
				return True
		for nStart, nEnd, sUrl in self.linkRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_link(sUrl))
				return True
		for nStart, nEnd, file in self.fileRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_attachment(file))
				return True
		return self.click_history_image(nIndex)

	def select_history_message(self, nIndex):
		for key, (nStart, nEnd) in self.historyMessageRanges.items():
			if nStart <= nIndex <= nEnd:
				self.selectedMessage = key
				self.app.invalidate()
				return True
		return False

	def action_message(self):
		messages = self.messages.get(self.chatId, {})
		if self.selectedMessage is not None:
			chatId, messageId = self.selectedMessage
			return messages.get(messageId) if chatId == self.chatId else None
		return max(messages.values(), key=lambda item: item.timestamp, default=None)

	async def open_link(self, sUrl):
		# URL приходит из недоверенного сообщения (текст/SHARE). Допускаем только
		# http/https с реальным хостом: javascript: и нестандартные схемы не должны
		# передаваться браузеру/системному обработчику.
		try:
			parts = urlsplit(sUrl)
			bSafe = parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
		except ValueError:
			bSafe = False
		if not bSafe:
			self.set_status("Ссылка отброшена: не поддерживаемая схема")
			return
		if not await asyncio.to_thread(webbrowser.open, sUrl, new=2):
			raise RuntimeError("Не удалось открыть ссылку в браузере")
		self.set_status("Ссылка открыта в браузере")

	def collect_pinned(self):
		"""Собрать закреплённые сообщения открытого чата (по ссылкам pins)."""
		messages = self.messages.get(self.chatId, {})
		sOrdered = []
		for message in messages.values():
			for nId in message.pins:
				if str(nId) not in sOrdered:
					sOrdered.append(str(nId))
		items = []
		for sId in sOrdered:
			oMessage = messages.get(sId)
			if oMessage is not None:
				items.append(oMessage)
		return items

	async def show_scheduled_picker(self):
		if self.bScheduledPickerOpen:
			self.close_scheduled_picker()
			return
		if self.bScheduledLoading or self.any_modal_open():
			return
		chatId = self.chatId
		if chatId is None:
			self.set_status("Сначала выберите чат")
			return
		self.bScheduledLoading = True
		try:
			messages = await self.backend.scheduled_messages(chatId)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		finally:
			self.bScheduledLoading = False
		if chatId != self.chatId or self.any_modal_open():
			return
		self.scheduledList = messages
		self.render_scheduled_picker()
		self.bScheduledPickerOpen = True
		self.pickerPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.scheduledView)
		self.app.invalidate()

	def render_scheduled_picker(self, nRow=0):
		rows = []
		for message in self.scheduledList:
			sTime = datetime.fromtimestamp(message.timestamp / 1000).strftime("%d.%m.%Y %H:%M")
			sPreview = single_line(message.text) or "Вложение"
			rows.append(f"{sTime}  {sPreview}")
		self.scheduledView.text = "\n".join(rows) or "В этом чате нет отложенных сообщений."
		self.scheduledView.buffer.cursor_position = self.scheduledView.document.translate_row_col_to_index(
			min(nRow, max(0, len(rows) - 1)), 0)

	async def cancel_selected_scheduled_message(self):
		if not self.bScheduledPickerOpen or self.bScheduledCancelling:
			return
		messages = self.scheduledList
		nRow = self.scheduledView.document.cursor_position_row
		if nRow >= len(messages):
			return
		self.bScheduledCancelling = True
		try:
			await self.backend.cancel_scheduled_message(messages[nRow].id)
		finally:
			self.bScheduledCancelling = False
		if self.bScheduledPickerOpen and self.scheduledList is messages:
			messages.pop(nRow)
			self.render_scheduled_picker(nRow)
			self.set_status("Отправка сообщения отменена")

	def close_scheduled_picker(self):
		self.bScheduledPickerOpen = False
		if self.pickerPreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.pickerPreviousWindow)
		else:
			self.focus_composer()
		self.pickerPreviousWindow = None
		self.app.invalidate()

	def pinned_fragments(self):
		"""Список закреплённых сообщений для панели (выделение текущей строки)."""
		fragments = []
		for nIndex, message in enumerate(self.pinnedList):
			sText = single_line(message.text) if message.text else "(вложение)"
			sSender = single_line(message.sender) or "Неизвестный отправитель"
			sStyle = "class:chat.highlight" if nIndex == self.nPinnedIndex else ""
			fragments.append((sStyle, f"{sSender}: {sText}"))
		return fragments

	async def load_pinned_picker(self):
		if self.bPinnedPickerOpen:
			self.close_pinned_picker()
			return
		chatId = self.chatId
		if chatId is None:
			self.show_pinned_picker()
			return
		items = await self.backend.pinned_messages(chatId)
		if self.chatId == chatId and not self.any_modal_open():
			self.show_pinned_picker(items)

	async def change_pin(self, bPin):
		chatId = self.chatId
		if chatId is None:
			self.set_status("Сначала откройте чат")
			return
		try:
			if bPin:
				message = self.action_message()
				if message is None:
					self.set_status("Сообщение для закрепления недоступно")
					return
				await self.backend.pin_message(chatId, message.id)
			else:
				await self.backend.unpin_message(chatId)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		if self.chatId == chatId:
			self.set_status("Сообщение закреплено" if bPin else "Сообщение откреплено")

	def show_pinned_picker(self, items=None):
		"""Alt+P: открыть панель закреплённых сообщений открытого чата."""
		if self.bPinnedPickerOpen:
			self.close_pinned_picker()
			return
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		self.pinnedList = self.collect_pinned() if items is None else items
		if not self.pinnedList:
			self.set_status("В чате нет закреплённых сообщений" if items is not None else
				"В загруженной истории этого чата нет закреплённых сообщений")
			return
		self.nPinnedIndex = 0
		self.bPinnedPickerOpen = True
		self.pinnedPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.pinnedControl)
		self.app.invalidate()

	def close_pinned_picker(self):
		"""Закрыть панель закреплённых и вернуть фокус."""
		self.bPinnedPickerOpen = False
		if getattr(self, "pinnedPreviousWindow", None) in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.pinnedPreviousWindow)
		else:
			self.focus_composer()
		self.app.invalidate()

	def move_pinned_selection(self, nDelta):
		self.nPinnedIndex = max(0, min(len(self.pinnedList) - 1, self.nPinnedIndex + nDelta))
		self.app.invalidate()

	def apply_pinned(self):
		"""Enter в панели закреплённых: перейти к выбранному и закрыть панель."""
		if not self.pinnedList:
			return
		message = self.pinnedList[self.nPinnedIndex]
		self.close_pinned_picker()
		self.open_pinned(self.chatId, message.id)

	def open_pinned(self, chatId, nPinnedId):
		"""Перейти к закреплённому сообщению по клику на строку-ссылку."""
		sPinnedKey = str(nPinnedId)
		message = self.messages.get(chatId, {}).get(sPinnedKey)
		if message is None:
			self.set_status("Закреплённое сообщение не загружено. F4: загрузить больше сообщений.")
			return
		for nStart, nEnd, sChatId, sMessageId in self.senderRanges:
			if sChatId == chatId and sMessageId == sPinnedKey:
				nRow, _ = self.history.document.translate_index_to_position(nStart)
				window = self.history.window
				window.vertical_scroll, window.vertical_scroll_2 = nRow, 0
				self.history.buffer.cursor_position = self.history.document.translate_row_col_to_index(nRow, 0)
				self.set_status(f"Закреплённое сообщение от {single_line(message.sender)}")
				self.app.invalidate()
				return
		# Сообщение есть в истории, но отрендерено не было — это не должно
		# случаться (рендер покрывает всю историю), но оставляем статус.
		self.set_status("Закреплённое сообщение не найдено. F4: загрузить больше сообщений.")

	async def react(self, chatId, messageId, sReaction):
		await self.backend.react(chatId, messageId, sReaction)
		self.set_status("Реакции обновлены")

	def click_history_image(self, nIndex):
		for nStart, nEnd, image in self.imageRanges + self.thumbnailRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_image(image))
				return True
		return False

	def remember(self, chatId, messages):
		for message in messages:
			self.messages[chatId][message.id] = message
			key = (chatId, message.id)
			self.seenMessages[key] = None
			self.seenMessages.move_to_end(key)
			while len(self.seenMessages) > 2000:
				self.seenMessages.popitem(last=False)
		ordered = sorted(self.messages[chatId].values(), key=lambda message: message.timestamp)
		self.messages[chatId] = {message.id: message for message in ordered[-500:]}

	def history_line_prefix(self, nRow, nWrap):
		if self.nLayoutMode != 2 or (self.screenSize is not None and self.screenSize.columns < 20):
			return ""
		if nRow in self.historyIndentedRows or (nWrap and nRow in self.historyMessageRows):
			return " " * 6
		return ""

	def render_history(self, bScrollToEnd=False, bFollowNew=False):
		messages = self.messages.get(self.chatId, {})
		cell = self.thumbnails.cell_size() if self.thumbnails else None
		# Поиск по истории: показывать только сообщения, содержащие запрос.
		sSearch = self.historySearch.text.strip() if self.bHistorySearchOpen else ""
		messagesView = messages.values()
		if sSearch:
			sQuery = sSearch.lower()
			messagesView = [message for message in messagesView
				if message.text and sQuery in message.text.lower()]
		layout = build_history(
			messagesView,
			column_width=lambda image: self.thumbnails.columns(image, cell) if self.thumbnails else 0,
			bThumbnails=bool(self.thumbnails),
			bLoading=self.chatId in self.loading,
			nThumbnailWidth=self.nThumbnailWidth,
			reactionSelector=self.reactionSelector,
			sSearch=sSearch.lower() if sSearch else "",
			bChannel=bool(getattr(self.chats.get(self.chatId), "bChannel", False)))
		self.historyMetaRanges = layout.metaRanges
		self.historyMessageRanges = layout.messageRanges
		self.historyMessageRows = layout.messageRows
		self.historyIndentedRows = layout.indentedRows
		self.imageRanges = layout.imageRanges
		self.thumbnailRanges = layout.thumbnailRanges
		self.thumbnailRows = layout.thumbnailRows
		self.fileRanges = layout.fileRanges
		self.senderRanges = layout.senderRanges
		self.linkRanges = layout.linkRanges
		self.shareRanges = layout.shareRanges
		self.reactionRanges = layout.reactionRanges
		self.ownReactionRanges = layout.ownReactionRanges
		self.replyLineRanges = layout.replyLineRanges
		self.replyButtonRanges = layout.replyButtonRanges
		self.pinnedRanges = layout.pinnedRanges
		self.searchRanges = layout.searchRanges
		sText = layout.text
		nPosition = self.history.buffer.cursor_position
		bAtEnd = nPosition == len(self.history.text)
		# При принудительном скролле (send/первое открытие) всегда идём в конец.
		# При новом сообщении (bFollowNew) вниз — только если пользователь уже
		# внизу: если он прокрутил историю вверх, не вырываем строку из-под
		# чтения (задача 12); иначе сохраняем позицию.
		if bAtEnd or (bScrollToEnd and not bFollowNew):
			nPosition = len(sText)
		else:
			nPosition = min(nPosition, len(sText))
		# Плашка «↓ Новые сообщения» видна, когда пользователь прокрутил
		# историю вверх от конца (задача 23).
		self.bAtHistoryEnd = nPosition == len(sText)
		self.history.buffer.set_document(Document(sText, nPosition), bypass_readonly=True)
		self.app.invalidate()

	def on_peer_typing(self, pair):
		"""Собеседник печатает: показать в статусной строке для открытого чата.

		«печатает…» — временный статус: сбрасывается по таймауту или при своей
		активности (собственный статус печатания показывать незачем).
		"""
		chatId, userId = pair
		if chatId != self.chatId:
			return
		if userId == self.myUserId:
			# Своя активность — снимаем индикатор «Собеседник печатает…».
			self.typingStatusGen += 1
			if self.typingStatusTask is not None:
				self.typingStatusTask.cancel()
				self.typingStatusTask = None
			if self.sStatus == "Собеседник печатает…":
				self.set_status("")
			return
		self.set_status("Собеседник печатает…")
		self.typingStatusGen += 1
		nGeneration = self.typingStatusGen
		if self.typingStatusTask is not None:
			self.typingStatusTask.cancel()
		self.typingStatusTask = self.app.create_background_task(self._clear_typing_status(nGeneration))

	async def _clear_typing_status(self, nGeneration):
		"""Через короткую задержку снимает статус «печатает…», если поколение не устарело."""
		await asyncio.sleep(TYPING_TIMEOUT_SECONDS)
		if nGeneration != self.typingStatusGen:
			return  # появилось более новое «печатает…» — не сбиваем
		self.typingStatusTask = None
		self.set_status("")

	def on_peer_read(self, pair):
		"""Входящее чтение: мы прочитали открытый чат — снять непрочитанность."""
		chatId, userId = pair
		if userId == self.myUserId and chatId == self.chatId and self.unread.get(chatId):
			self.unread[chatId] = 0
			self.app.invalidate()

	def on_peer_edit(self, pair):
		"""Входящее редактирование: обновить текст сообщения в кэше."""
		chatId, message = pair
		messages = self.messages.get(chatId)
		if messages is not None and message.id in messages:
			messages[message.id] = message
		if chatId == self.chatId:
			self.render_history()
		else:
			self.app.invalidate()

	def on_peer_delete(self, pair):
		"""Входящее удаление: убрать удалённые сообщения из кэша."""
		chatId, messageIds = pair
		messages = self.messages.get(chatId)
		for messageId in messageIds:
			if messages is not None:
				messages.pop(str(messageId), None)
		if chatId == self.chatId:
			self.render_history()
		else:
			self.app.invalidate()

	async def receive(self, message):
		bNew = (message.chatId, message.id) not in self.seenMessages and message.id not in self.messages.get(message.chatId, {})
		if bNew and message.sender != "Вы" and self.bFocusReporting and not self.bWindowFocused and self.app.is_running and self.notificationTask is None:
			self.notificationTask = self.app.create_background_task(self.flash_window())
			# Системный уведомитель: короткая строка о входящем сообщении.
			chat = self.chats.get(message.chatId)
			sChat = single_line(chat.title if chat else f"Чат {message.chatId}")
			sTitle = f"max-term · {sChat}"
			sBody = single_line(f"{message.sender}: {(message.text or '').strip()}")[:120] or "Новое сообщение"
			self.app.create_background_task(self.system_notify(sTitle, sBody))
		self.remember(message.chatId, [message])
		self.chats.setdefault(message.chatId, CChat(message.chatId, f"Чат {message.chatId}"))
		if bNew and message.sender != "Вы":
			visible = self.visible_chats()
			highlightedId = visible[self.nHighlighted].id if 0 <= self.nHighlighted < len(visible) else None
			chat = self.chats[message.chatId]
			# Переупорядочиваем in-place (move_to_end), а не пересоздаём dict
			# целиком: итерирующие self.chats сопрограммы между await не должны
			# увидеть разрывную картину старой/новой вставки.
			self.chats.move_to_end(message.chatId, last=False)
			self.nHighlighted = next((nIndex for nIndex, item in enumerate(self.visible_chats()) if item.id == highlightedId), 0)
		if message.chatId == self.chatId:
			self.render_history(bNew, bFollowNew=True)
		elif bNew:
			self.unread[message.chatId] += 1
		self.app.invalidate()

	async def open_chat(self, chatId, nCount=50, bScrollToEnd=None):
		if chatId not in self.chats:
			raise ValueError("Чат не найден")
		# Первым открытием считаем переключение на другой чат. Повторный вызов
		# на уже открытый чат (например F4 — догрузка истории) происходит при
		# том же chatId, и тогда автопрокрутку вниз включать нельзя: пользователь
		# мог прокрутить историю вверх и позиция чтения не должна сбрасываться.
		# Параметр bScrollToEnd=None — авто (вниз только при первом открытии);
		# True/False задают принудительно.
		bFirstOpen = self.chatId != chatId
		bScroll = bFirstOpen if bScrollToEnd is None else bScrollToEnd
		if bFirstOpen:
			if self.bScheduledPickerOpen:
				self.close_scheduled_picker()
			self.reactionSelector = None
			self.selectedMessage = None
			self.replyTarget = None
			# Режим редактирования привязан к чату: при переключении сбрасываем,
			# чтобы не «залип» редактирование сообщения другого чата.
			self.bEditing = False
			self.editChatId = None
			self.editMessageId = None
			self.editClearedDraft = ""
			if self.bScheduleMode:
				self.restore_schedule_draft()
			# Режим вступления по ссылке и пикер участников — тоже привязаны к превью-состоянию.
			if self.bCreateGroup:
				self.restore_create_group_draft()
			if self.bJoinGroup:
				self.restore_join_group_draft()
			if self.bRemovePickerOpen:
				self.close_remove_picker()
			if self.chatId is not None:
				self.drafts[self.chatId] = self.composer.text
			self.chatId = chatId
			self.composer.text = self.drafts.get(chatId, "")
			self.composer.buffer.cursor_position = len(self.composer.text)
		if chatId in self.loading:
			self.render_history(bScroll)
			self.focus_composer()
			return
		self.loading.add(chatId)
		self.render_history(bScroll)
		self.focus_composer()
		self.set_status("Загрузка истории…")
		try:
			messages = await self.backend.history(chatId, nCount)
			self.remember(chatId, messages)
			self.ready.add(chatId)
			if self.chatId == chatId:
				self.unread[chatId] = 0
				self.set_status("")
		finally:
			self.loading.discard(chatId)
			if self.chatId == chatId:
				self.render_history(bScroll)
