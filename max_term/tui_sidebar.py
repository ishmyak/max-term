import asyncio
from collections import OrderedDict

from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.utils import get_cwidth

from .model import single_line


SIDEBAR_TITLE_MAX_WIDTH = 24
SIDEBAR_MAX_WIDTH = SIDEBAR_TITLE_MAX_WIDTH + 5
SIDEBAR_TITLE_SCROLL_SECONDS = 0.4


def clip_sidebar_text(text, width):
	if width <= 0:
		return ""
	if get_cwidth(text) <= width:
		return text
	cells = 0
	for index, character in enumerate(text):
		cells += get_cwidth(character)
		if cells >= width:
			return text[:index] + "…"


def scroll_sidebar_text(text, width, offset):
	queue = text + "   "
	start = offset % len(queue)
	visible = queue[start:] + queue[:start]
	cells = 0
	for index, character in enumerate(visible):
		char_width = get_cwidth(character)
		if cells + char_width > width:
			return visible[:index] + " " * (width - cells)
		cells += char_width
	return visible


class CSidebar:
	"""Список чатов, фильтр и обновление сайдбара CTerminal."""

	def visible_chats(self):
		sFilter = self.chatFilter.text.strip().lower()
		if sFilter:
			return [chat for chat in self.chats.values()
				if sFilter in chat.title.lower() or (chat.nContactId is not None
					and sFilter in str(chat.nContactId))]
		return list(self.chats.values())

	def sidebar_title_fragments(self):
		return [("", self.focus_marker(self.chatWindow) + "Чаты ", self.hide_chats)]

	def toggle_chats(self, event):
		if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
			if self.bChatsVisible:
				self.hide_chats(event)
			else:
				self.show_chats(event)

	def hide_chats(self, event):
		if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
			self.bChatsVisible = False
			if self.app.layout.has_focus(self.chatWindow):
				self.app.layout.focus(self.composer)
			self.app.invalidate()

	def show_chats(self, event=None):
		if event is None or (event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP):
			self.bChatsVisible = True
			self.app.invalidate()

	def open_chat_filter(self):
		"""`/` в сайдбаре: открыть поле поиска чата по имени; Enter применяет, Esc очищает."""
		if not self.bChatsVisible:
			self.show_chats()
		self.bChatFilterOpen = True
		self.app.layout.focus(self.chatFilter)
		self.chatFilter.buffer.text = ""
		self.nHighlighted = 0
		self.app.invalidate()

	def apply_chat_filter(self):
		"""Enter в поле поиска чата: применить фильтр и вернуться к списку чатов."""
		chats = self.visible_chats()
		self.bChatFilterOpen = False
		if chats:
			self.nHighlighted = min(max(0, self.nHighlighted), len(chats) - 1)
			self.spawn(self.open_chat(chats[self.nHighlighted].id))
		else:
			self.set_status("Чатов по запросу «%s» не найдено. Esc — очистить фильтр" % self.chatFilter.text.strip())
		self.app.layout.focus(self.chatControl)
		self.app.invalidate()

	def clear_chat_filter(self):
		"""Esc в поле поиска чата: сбросить фильтр и закрыть поле."""
		self.chatFilter.buffer.text = ""
		self.bChatFilterOpen = False
		self.nHighlighted = 0
		self.app.layout.focus(self.chatControl)
		self.app.invalidate()

	def sidebar_width(self):
		return min(SIDEBAR_MAX_WIDTH, max(8, self.app.output.get_size().columns // 6) + 1)

	def sidebar_content_width(self):
		return self.sidebar_width() - 2

	async def animate_sidebar_titles(self):
		while True:
			await asyncio.sleep(SIDEBAR_TITLE_SCROLL_SECONDS)
			info = self.chatWindow.render_info
			if (self.bChatsVisible and self.bWindowFocused and not self.bReduceMotion
					and not self.any_modal_open() and info is not None
					and self.sidebarOverflowRows.intersection(info.displayed_lines)):
				self.nSidebarTitleOffset += 1
				self.app.invalidate()
			elif self.nSidebarTitleOffset:
				self.nSidebarTitleOffset = 0
				self.app.invalidate()

	def highlighted_line(self):
		"""Визуальная строка в списке чатов, с которой начинается выделенный чат.

		У каждого чата одна строка. Когда групп две, у каждой есть заголовок.
		Позиция курсора удерживает выделенный чат в видимой области.
		"""
		chats = self.visible_chats()
		if not chats:
			return 0
		self.nHighlighted = min(self.nHighlighted, len(chats) - 1)
		highlightedId = chats[self.nHighlighted].id
		groups = [(sTitle, groupChats) for sTitle, groupChats in self.chat_groups() if groupChats]
		bShowHeaders = len(groups) > 1
		line = 0
		for sTitle, groupChats in groups:
			if bShowHeaders:
				line += 1  # строка-заголовок группы
			for chat in groupChats:
				if chat.id == highlightedId:
					return line
				line += 1  # имя чата
		return 0

	def chat_groups(self):
		"""Разбивает видимые чаты на группы для сайдбара: непрочитанные и остальные."""
		chats = self.visible_chats()
		unreadChats = [chat for chat in chats if self.unread[chat.id]]
		readChats = [chat for chat in chats if not self.unread[chat.id]]
		return (("Непрочитанные", unreadChats), ("Остальные", readChats))

	def chat_fragments(self):
		self.sidebarOverflowRows.clear()
		chats = self.visible_chats()
		if not chats:
			return [("", "Нет чатов")]
		self.nHighlighted = min(self.nHighlighted, len(chats) - 1)
		chatIndexOf = {chat.id: nIndex for nIndex, chat in enumerate(chats)}
		highlightedId = chats[self.nHighlighted].id
		groups = [(sTitle, groupChats) for sTitle, groupChats in self.chat_groups() if groupChats]
		# Заголовки групп показываем только когда есть и непрочитанные, и остальные —
		# в единственной группе шапка была бы лишним шумом.
		bShowHeaders = len(groups) > 1
		fragments = []
		bFirst = True
		nLine = 0
		nAvailable = self.sidebar_content_width() - 2
		for sTitle, groupChats in groups:
			if bShowHeaders:
				if not bFirst:
					fragments.append(("", "\n"))
					nLine += 1
				bFirst = False
				fragments.append(("class:group.header", f"— {sTitle} —"))
			for chat in groupChats:
				if not bFirst:
					fragments.append(("", "\n"))
					nLine += 1
				bFirst = False
				nIndex = chatIndexOf[chat.id]
				sStyle = "class:chat.current" if chat.id == self.chatId else ""
				bSelected = chat.id == highlightedId
				if bSelected:
					sStyle = "class:chat.selected"
				sUnread = f"({self.unread[chat.id]}) " if self.unread[chat.id] else ""
				sMarker = "▏" if bSelected else "›" if chat.id == self.chatId else " "
				sPresence = ""
				if chat.nContactId is not None and not self.backend.is_bot(chat.nContactId):
					bOnline = self.backend.is_online(chat.nContactId)
					sPresence = " ●" if bOnline else " ○"
				def on_mouse(event, chatId=chat.id, nRow=nIndex):
					if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
						self.nHighlighted = nRow
						self.spawn(self.open_chat(chatId))
						return None
					return NotImplemented
				nWidth = min(SIDEBAR_TITLE_MAX_WIDTH, nAvailable - get_cwidth(sUnread + sPresence))
				sTitle = single_line(chat.title)
				if nWidth > 1 and get_cwidth(sTitle) > nWidth:
					self.sidebarOverflowRows.add(nLine)
				if nLine in self.sidebarOverflowRows and self.nSidebarTitleOffset and not self.bReduceMotion:
					sTitle = scroll_sidebar_text(sTitle, nWidth, self.nSidebarTitleOffset)
				else:
					sTitle = clip_sidebar_text(sTitle, nWidth)
				sMarkStyle = "class:chat.selected.mark" if bSelected else sStyle
				fragments.append((sMarkStyle, sMarker, on_mouse))
				fragments.append((sStyle, " " + sUnread + sTitle, on_mouse))
				if sPresence:
					sPresenceStyle = "class:chat.online" if bOnline else "class:chat.offline"
					fragments.append((f"{sStyle} {sPresenceStyle}", sPresence, on_mouse))
		return fragments

	async def refresh_chats(self):
		if self.bRefreshing:
			return
		self.bRefreshing = True
		self.set_status("Обновление списка чатов…")
		try:
			chats = await self.backend.list_chats()
			# Заменяем список целиком: чаты, которых больше нет на сервере
			# (удалены/потерян доступ), убираем из сайдбара. Мерж через
			# .update() оставлял бы их навсегда, а open_chat по такому чату
			# падал бы с «Чат не найден».
			self.chats = OrderedDict((chat.id, chat) for chat in chats)
			self.set_status(f"Чатов: {len(self.chats)} · Выберите чат слева")
			userIds = [chat.nContactId for chat in chats if chat.nContactId]
			if userIds:
				async def load_presence():
					await self.backend.refresh_presence(userIds)
					self.app.invalidate()
				self.spawn(load_presence())
		finally:
			self.bRefreshing = False
