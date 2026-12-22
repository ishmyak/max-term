from collections import OrderedDict

from prompt_toolkit.mouse_events import MouseButton, MouseEventType

from .model import single_line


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
		"""Заголовок списка чатов с линией-разделителем до края панели."""
		sTitle = self.focus_marker(self.chatWindow) + "Чаты "
		nContent = max(8, self.app.output.get_size().columns // 5) - 2
		return [("", sTitle, self.hide_chats), ("", "─" * max(0, nContent - len(sTitle)))]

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

	def chat_preview(self, chat):
		"""Превью последнего сообщения чата (одна строка, усечённая по ширине сайдбара)."""
		sPreview = ""
		dMessages = self.messages.get(chat.id, {})
		if dMessages:
			last = max(dMessages.values(), key=lambda message: message.timestamp)
			# Сообщение без текста (только вложение) — показываем маркер по типу.
			sText = last.text or ""
			if not sText and (last.images or last.files):
				sPreview = "📎 Вложение"
			elif getattr(last, "sender", "") and last.sender != "Вы":
				sPreview = f"{last.sender}: {sText}"
			else:
				sPreview = sText
		sPreview = single_line(sPreview)
		nMax = max(8, self.app.output.get_size().columns // 5) - 2
		if len(sPreview) > nMax:
			sPreview = sPreview[:max(1, nMax - 1)] + "…"
		return sPreview

	def highlighted_line(self):
		"""Визуальная строка в списке чатов, с которой начинается выделенный чат.

		Совпадает с раскладкой chat_fragments (тех же групп и шапок): каждый чат —
		строка имени плюс при наличии превью ещё одна; при двух группах между ними
		идёт строка-заголовок. Служит позицией курсора, чтобы скролл сайдбара
		удерживал выделенный чат в видимой области.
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
				if self.chat_preview(chat):
					line += 1  # строка превью
		return 0

	def chat_groups(self):
		"""Разбивает видимые чаты на группы для сайдбара: непрочитанные и остальные."""
		chats = self.visible_chats()
		unreadChats = [chat for chat in chats if self.unread[chat.id]]
		readChats = [chat for chat in chats if not self.unread[chat.id]]
		return (("Непрочитанные", unreadChats), ("Остальные", readChats))

	def chat_fragments(self):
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
		for sTitle, groupChats in groups:
			if bShowHeaders:
				if not bFirst:
					fragments.append(("", "\n"))
				bFirst = False
				fragments.append(("class:group.header", f"— {sTitle} —"))
			for chat in groupChats:
				if not bFirst:
					fragments.append(("", "\n"))
				bFirst = False
				nIndex = chatIndexOf[chat.id]
				sStyle = "class:chat.current" if chat.id == self.chatId else ""
				if chat.id == highlightedId:
					sStyle = "class:chat.highlight"
				sUnread = f"({self.unread[chat.id]}) " if self.unread[chat.id] else ""
				nAttachments = self.chat_attachment_count(chat.id)
				sAttachments = f" [📎{nAttachments}]" if nAttachments else ""
				sPrefix = "› " if chat.id == self.chatId else "  "
				def on_mouse(event, chatId=chat.id, nRow=nIndex):
					if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
						self.nHighlighted = nRow
						self.spawn(self.open_chat(chatId))
						return None
					return NotImplemented
				fragments.append((sStyle, sPrefix + sUnread + single_line(chat.title) + sAttachments, on_mouse))
				if chat.nContactId is not None and not self.backend.is_bot(chat.nContactId):
					# Индикатор после имени, чтобы текст всех чатов начинался с одной колонки.
					bOnline = self.backend.is_online(chat.nContactId)
					fragments.append((("class:chat.online" if bOnline else "class:chat.offline"), " ●" if bOnline else " ○", on_mouse))
				# Превью последнего сообщения — вторая строка чата. Стиль повторяет
				# строку имени, чтобы выделение/текущий чат охватывал обе строки;
				# у обычного чата превью приглушено через class:chat.preview.
				sPreview = self.chat_preview(chat)
				if sPreview:
					sPreviewStyle = sStyle if sStyle else "class:chat.preview"
					# Превью — вторая строка чата: отступ глубже строки имени (имя начинается
					# с колонки 2), плюс димированный маркер-стрелка, чтобы визуально
					# отделить текст последнего сообщения от наименования группы/контакта.
					fragments.append((sPreviewStyle, "\n   » " + sPreview, on_mouse))
		return fragments

	def chat_attachment_count(self, chatId):
		"""Число вложений среди сообщений чата (изображения и файлы)."""
		nCount = 0
		for message in self.messages.get(chatId, {}).values():
			nCount += len(getattr(message, "images", ()) or ())
			nCount += len(getattr(message, "files", ()) or ())
		return nCount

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
