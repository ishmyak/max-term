import asyncio
import base64
import logging
from collections import defaultdict, OrderedDict
from dataclasses import replace
from datetime import datetime
import os
import re
import shutil
import webbrowser

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_focus
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.layout import ConditionalContainer, DynamicContainer, Dimension, Float, FloatContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.margins import Margin
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.styles import Style
from prompt_toolkit.layout.processors import Processor, Transformation
from prompt_toolkit.widgets import Frame, TextArea

from .model import CChat, format_message, safe_text, REACTIONS, reaction_key
from .outgoing import CClipboard, COutgoingImages
from .logging_setup import get_log_path, get_error_revision
from .thumbnails import CThumbnailRenderer, THUMBNAIL_COLUMNS, THUMBNAIL_INDENT


ERROR_INDICATOR_SECONDS = 5


def single_line(value):
	return safe_text(value).replace("\n", " ").replace("\t", " ")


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
			("┃" if nTop <= nRow < nTop + nThumb else "│") + "\n") for nRow in range(height)]


class CReactionProcessor(Processor):
	def __init__(self, terminal):
		self.terminal = terminal

	def apply_transformation(self, ti):
		nOffset = ti.document.translate_row_col_to_index(ti.lineno, 0)
		nEnd = nOffset + len(ti.document.lines[ti.lineno])
		ranges = [(nStart, nStop) for nStart, nStop in self.terminal.ownReactionRanges if nStart < nEnd and nStop > nOffset]
		links = [(nStart, nStop) for nStart, nStop, sUrl in self.terminal.linkRanges if nStart < nEnd and nStop > nOffset]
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
				fragments.append((sStyle + (" class:reaction.own" if bOwn else "") + (" class:link" if bLink else ""), sDisplay))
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
			if bClick and self.onImageClick(nIndex):
				return None
		return super().mouse_handler(event)


class CTerminal:
	def __init__(self, backend, sMode, input=None, output=None, sImageProxy=None, sImageCaFile=None):
		self.backend = backend
		self.sMode = sMode
		self.screenSize = None
		self.bChatsVisible = True
		self.bChromeVisible = True
		self.nLayoutMode = 0
		self.bErrorVisible = False
		self.errorTimer = None
		self.errorTask = None
		self.chatId = None
		self.chats = {}
		self.messages = defaultdict(dict)
		self.seenMessages = OrderedDict()
		self.drafts = {}
		self.unread = defaultdict(int)
		self.loading = set()
		self.ready = set()
		self.nHighlighted = 0
		self.bSending = False
		self.bRefreshing = False
		self.bWindowFocused = True
		self.bFocusReporting = False
		self.bKittyMapping = False
		self.bWindowFlashing = False
		self.notificationTask = None
		self.bImagePickerOpen = False
		self.bFilePickerOpen = False
		self.bEmojiPickerOpen = False
		self.bAttaching = False
		self.attachmentDrafts = defaultdict(list)
		self.outgoing = None
		self.clipboard = CClipboard()
		self.bOpeningImage = False
		self.nImageIndex = 0
		self.imageChoices = []
		self.imageRanges = []
		self.reactionRanges = []
		self.senderRanges = []
		self.linkRanges = []
		self.reactionSelector = None
		self.ownReactionRanges = []
		self.thumbnailRanges = []
		self.thumbnailRows = []
		self.nThumbnailVersion = -1
		self.nThumbnailWidth = THUMBNAIL_INDENT + THUMBNAIL_COLUMNS + 1
		self.thumbnails = None
		self.imageViewer = None
		self.sImageProxy = sImageProxy
		self.sImageCaFile = sImageCaFile
		self.sStatus = "Загрузка чатов…"
		self.search = TextArea(height=1, multiline=False, prompt="Поиск: ")
		self.search.buffer.on_text_changed += self.filter_changed
		self.composer = TextArea(height=2, multiline=True, wrap_lines=True, focus_on_click=True)
		self.filePath = TextArea(height=1, multiline=False, prompt="Файл: ", completer=PathCompleter(expanduser=True))
		self.history = TextArea(read_only=True, scrollbar=True, wrap_lines=True, focusable=True)
		self.history.control = CImageHistoryControl(self.history.buffer, self.click_history, CReactionProcessor(self), self.scroll_history)
		self.history.window.content = self.history.control
		self.history.window.right_margins = [CTransparentScrollbar(self.history.window)]
		self.chatControl = FormattedTextControl(self.chat_fragments, focusable=True, get_cursor_position=lambda: Point(0, self.nHighlighted))
		self.chatWindow = Window(self.chatControl, wrap_lines=False, ignore_content_width=True)
		self.imageControl = FormattedTextControl(self.image_fragments, focusable=True, get_cursor_position=lambda: Point(0, self.nImageIndex))
		imagePicker = Frame(HSplit([
			Window(FormattedTextControl(" ↑↓: выбрать · Enter: открыть в kitty · Esc: закрыть"), height=1),
			Window(self.imageControl, wrap_lines=False, ignore_content_width=True),
		]), title="Картинки открытого чата", style="class:image-picker")
		filePicker = Frame(HSplit([
			self.filePath,
			Window(FormattedTextControl(" Enter: прикрепить · Tab: дополнить путь · Esc: отмена"), height=1),
			Window(FormattedTextControl(lambda: single_line(self.sStatus)), height=1),
		]), title="Прикрепить изображение", style="class:image-picker", modal=True)
		chatBody = HSplit([self.chatWindow, Window(height=1, char="─"), self.search])
		chatFrame = Frame(chatBody, title=[("", "Чаты", self.hide_chats)])
		self.emojiControl = FormattedTextControl(self.emoji_fragments)
		self.emojiWindow = Window(self.emojiControl, height=1, wrap_lines=False)
		composerBody = HSplit([self.composer, self.emojiWindow])
		composerFrame = Frame(composerBody, title="Сообщение · Enter: отправить · Alt+Enter: новая строка")
		self.leftPane = HSplit([DynamicContainer(lambda: chatBody if self.nLayoutMode == 2 else chatFrame)], width=Dimension(weight=1))
		self.rightPane = HSplit([
			Frame(self.history, title=self.chat_title_fragments),
			ConditionalContainer(Window(FormattedTextControl(self.attachment_text), height=1),
				filter=Condition(lambda: bool(self.attachmentDrafts.get(self.chatId)))),
			DynamicContainer(lambda: composerBody if self.nLayoutMode == 2 else composerFrame),
		], width=Dimension(weight=4))
		layout = Layout(FloatContainer(content=HSplit([
			ConditionalContainer(Window(FormattedTextControl(" MAX Term"), height=1, style="class:header"),
				filter=Condition(lambda: self.bChromeVisible)),
			VSplit([ConditionalContainer(self.leftPane, filter=Condition(lambda: self.bChatsVisible)), self.rightPane]),
			ConditionalContainer(HSplit([
				Window(FormattedTextControl(lambda: single_line(self.sStatus)), height=1, style="class:status"),
				Window(FormattedTextControl(" F2: картинки · F3: панели · F6: файл · Ctrl+V: вставить · Tab: панели · ↑↓ Enter: чат · Ctrl+F: поиск · PgUp/PgDn: история · F4: 100 сообщений · F5: обновить · Ctrl+Q: выход"), height=1, style="class:footer"),
			]), filter=Condition(lambda: self.bChromeVisible)),
		]), floats=[Float(left=2, right=2, top=2, bottom=2,
			content=ConditionalContainer(imagePicker, filter=Condition(lambda: self.bImagePickerOpen))),
			Float(left=2, right=2, top=2, height=5,
				content=ConditionalContainer(filePicker, filter=Condition(lambda: self.bFilePickerOpen))),
			Float(left=0, top=0, width=1, height=1, z_index=100,
				content=ConditionalContainer(Window(FormattedTextControl("●"), style="class:error.indicator"),
					filter=Condition(lambda: self.bErrorVisible)))]), focused_element=self.composer)
		self.app = Application(layout=layout, key_bindings=self.key_bindings(), full_screen=True, mouse_support=True, input=input, output=output, before_render=self.prepare_render, after_render=self.render_thumbnails, style=Style.from_dict({
			"header": "bg:#30465f #ffffff bold",
			"status": "bg:#263544 #ffffff",
			"footer": "bg:#30465f #ffffff",
			"chat.current": "#5fd7ff bold",
			"chat.highlight": "bg:#40576f #ffffff bold",
			"frame.label": "#5fd7ff bold",
			"image-picker": "bg:#263544 #ffffff",
			"reaction.own": "bg:#666666 #ffffff",
			"link": "underline",
			"error.indicator": "fg:#ff0000 bg:default bold",
			"scrollbar.track": "bg:default #888888",
			"scrollbar.thumb": "bg:default #888888 bold",
		}))

		self.app.after_render += self.emoji_mouse_handlers

		if os.environ.get("KITTY_WINDOW_ID") and isinstance(self.app.output, Vt100_Output) and shutil.which("convert"):
			self.thumbnails = CThumbnailRenderer(self.app, self.prepare_thumbnail)

	def emoji_fragments(self):
		if not self.bEmojiPickerOpen:
			return [("", "[🙂]", self.toggle_emoji_picker)]
		fragments = [("", "[")]
		for nIndex, sEmoji in enumerate(("🙂", "😀", "😂", "😉", "😍", "😢", "👍", "👎", "❤", "🎉")):
			if nIndex:
				fragments.append(("", " "))
			def insert_emoji(event, sText=sEmoji):
				if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
					self.composer.buffer.insert_text(sText)
					self.app.layout.focus(self.composer)
					self.bEmojiPickerOpen = True
					self.app.invalidate()
			fragments.append(("", sEmoji, insert_emoji))
		fragments.append(("", "]"))
		return fragments

	def toggle_emoji_picker(self, event):
		if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
			self.bEmojiPickerOpen = not self.bEmojiPickerOpen
			self.app.invalidate()

	def emoji_mouse_handlers(self, app):
		if not self.bEmojiPickerOpen:
			return
		# Dismiss before dispatch; an emoji callback keeps the panel open.
		handlers = app.renderer.mouse_handlers.mouse_handlers
		size = app.output.get_size()
		wrapped = {}
		for nY in range(size.rows):
			for nX in range(size.columns):
				handler = handlers[nY][nX]
				if handler not in wrapped:
					def on_mouse(event, original=handler):
						if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
							self.bEmojiPickerOpen = False
							app.invalidate()
						return original(event)
					wrapped[handler] = on_mouse
				handlers[nY][nX] = wrapped[handler]

	async def prepare_thumbnail(self, image):
		if self.imageViewer is None:
			from .images import CImageViewer
			self.imageViewer = CImageViewer(self.sImageProxy, self.sImageCaFile)
		return await self.imageViewer.thumbnail(image)

	def render_thumbnails(self, app):
		info = self.history.window.render_info
		if info is not None and (info.window_width != self.nThumbnailWidth or
				(self.thumbnails and self.nThumbnailVersion != self.thumbnails.nLayoutVersion)):
			self.nThumbnailWidth = info.window_width
			if self.thumbnails:
				self.nThumbnailVersion = self.thumbnails.nLayoutVersion
			self.render_history()
			return
		if self.thumbnails:
			self.thumbnails.render(self.history.window, self.history.document, self.thumbnailRows, self.bImagePickerOpen or self.bFilePickerOpen)

	def prepare_render(self, app):
		if self.thumbnails:
			self.thumbnails.clear()
		size = app.output.get_size()
		if self.screenSize is not None and size != self.screenSize:
			if self.thumbnails:
				self.thumbnails.uploaded.clear()
			# Terminal reflow can move the cursor independently of the renderer.
			app.renderer.reset(leave_alternate_screen=False)
			app.output.reset_attributes()
			app.output.erase_screen()
			app.output.cursor_goto(1, 1)
		self.screenSize = size

	def visible_chats(self):
		sSearch = self.search.text.casefold()
		return [chat for chat in self.chats.values() if sSearch in chat.title.casefold()]

	def filter_changed(self, buffer):
		self.nHighlighted = 0
		self.app.invalidate()

	def chat_title(self):
		chat = self.chats.get(self.chatId)
		return single_line(chat.title) if chat else "Выберите чат слева"

	def chat_title_fragments(self):
		return [("", self.chat_title(), self.toggle_chats)]

	def toggle_chats(self, event):
		if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
			if self.bChatsVisible:
				self.hide_chats(event)
			else:
				self.show_chats(event)

	def hide_chats(self, event):
		if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
			self.bChatsVisible = False
			if self.app.layout.has_focus(self.chatWindow) or self.app.layout.has_focus(self.search):
				self.app.layout.focus(self.composer)
			self.app.invalidate()

	def show_chats(self, event=None):
		if event is None or (event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP):
			self.bChatsVisible = True
			self.app.invalidate()

	def chat_fragments(self):
		chats = self.visible_chats()
		if not chats:
			return [("", "Нет чатов")]
		self.nHighlighted = min(self.nHighlighted, len(chats) - 1)
		fragments = []
		for nIndex, chat in enumerate(chats):
			sStyle = "class:chat.current" if chat.id == self.chatId else ""
			if nIndex == self.nHighlighted:
				sStyle = "class:chat.highlight"
			sUnread = f"({self.unread[chat.id]}) " if self.unread[chat.id] else ""
			sPrefix = "› " if chat.id == self.chatId else "  "
			def on_mouse(event, chatId=chat.id, nRow=nIndex):
				if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
					self.nHighlighted = nRow
					self.spawn(self.open_chat(chatId))
					return None
				return NotImplemented
			fragments.append((sStyle, sPrefix + sUnread + single_line(chat.title), on_mouse))
			if nIndex < len(chats) - 1:
				fragments.append(("", "\n"))
		return fragments

	def key_bindings(self):
		bindings = KeyBindings()

		@bindings.add("escape", "[", "I")
		def window_focused(event):
			self.bWindowFocused = True
			self.stop_notification()

		@bindings.add("escape", "[", "O")
		def window_unfocused(event):
			self.bWindowFocused = False

		@bindings.add("c-q")
		def exit_app(event):
			event.app.exit()

		@bindings.add("f3")
		def toggle_chrome(event):
			self.nLayoutMode = (self.nLayoutMode + 1) % 3
			self.bChromeVisible = self.nLayoutMode == 0
			event.app.invalidate()

		@bindings.add("tab")
		def next_panel(event):
			if self.bFilePickerOpen and event.app.layout.has_focus(self.filePath):
				if self.filePath.buffer.complete_state:
					self.filePath.buffer.complete_next()
				else:
					self.filePath.buffer.start_completion(select_first=True)
				return
			if self.bImagePickerOpen or self.bFilePickerOpen:
				return
			if event.app.layout.has_focus(self.composer):
				self.show_chats()
			event.app.layout.focus(self.chatWindow if event.app.layout.has_focus(self.composer) else self.composer)

		@bindings.add("s-tab")
		def previous_panel(event):
			next_panel(event)

		@bindings.add("c-f")
		def search(event):
			if self.bImagePickerOpen or self.bFilePickerOpen:
				return
			self.show_chats()
			event.app.layout.focus(self.search)

		@bindings.add("escape")
		def focus_chats(event):
			if self.bFilePickerOpen:
				self.close_file_picker()
				return
			if self.bImagePickerOpen:
				self.close_image_picker()
				return
			self.show_chats()
			event.app.layout.focus(self.chatWindow)

		@bindings.add("enter", filter=has_focus(self.search))
		def search_done(event):
			event.app.layout.focus(self.chatWindow)

		@bindings.add("up", filter=has_focus(self.chatControl))
		def previous_chat(event):
			self.nHighlighted = max(0, self.nHighlighted - 1)

		@bindings.add("down", filter=has_focus(self.chatControl))
		def next_chat(event):
			self.nHighlighted = min(max(0, len(self.visible_chats()) - 1), self.nHighlighted + 1)

		@bindings.add("enter", filter=has_focus(self.chatControl))
		def select_chat(event):
			chats = self.visible_chats()
			if chats:
				self.spawn(self.open_chat(chats[self.nHighlighted].id))

		@bindings.add("enter", filter=has_focus(self.composer) | has_focus(self.history))
		def send(event):
			event.app.layout.focus(self.composer)
			self.spawn(self.send_message())

		@bindings.add("escape", "enter", filter=has_focus(self.composer))
		def newline(event):
			self.composer.buffer.insert_text("\n")

		@bindings.add("escape", "[", "9", "9", ";", "6", "u")
		@bindings.add("escape", "[", "6", "7", ";", "6", "u")
		@bindings.add("escape", "[", "2", "7", ";", "6", ";", "9", "9", "~")
		def copy_text(event):
			self.copy_selection()

		@bindings.add("c-c")
		def clear_input(event):
			if event.app.current_buffer.selection_state is not None:
				self.copy_selection()
				return
			if self.bImagePickerOpen or self.bFilePickerOpen:
				return
			self.composer.buffer.reset()

		@bindings.add("f6")
		def choose_file(event):
			self.show_file_picker()

		@bindings.add("enter", filter=has_focus(self.filePath))
		def attach_selected_file(event):
			self.spawn(self.attach_file())

		@bindings.add("c-v", filter=has_focus(self.composer))
		def paste_clipboard(event):
			self.spawn(self.paste_clipboard())

		@bindings.add("f7", filter=has_focus(self.composer))
		def remove_attachment(event):
			if not self.bSending and self.attachmentDrafts.get(self.chatId):
				self.attachmentDrafts[self.chatId].pop()
				self.set_status("Последнее вложение убрано. F6: файл · Ctrl+V: буфер обмена")

		@bindings.add("f2")
		def show_images(event):
			self.show_image_picker()

		@bindings.add("up", filter=has_focus(self.imageControl))
		def previous_image(event):
			self.nImageIndex = max(0, self.nImageIndex - 1)

		@bindings.add("down", filter=has_focus(self.imageControl))
		def next_image(event):
			self.nImageIndex = min(len(self.imageChoices) - 1, self.nImageIndex + 1)

		@bindings.add("enter", filter=has_focus(self.imageControl))
		def view_image(event):
			self.spawn(self.open_image())

		@bindings.add("f5")
		def refresh(event):
			self.spawn(self.refresh_chats())

		@bindings.add("f4")
		def load_history(event):
			if self.chatId is not None:
				self.spawn(self.open_chat(self.chatId, 100))

		@bindings.add("pageup")
		def page_up(event):
			if self.bImagePickerOpen:
				self.nImageIndex = max(0, self.nImageIndex - 10)
				return
			event.app.layout.focus(self.history)
			scroll_page_up(event)

		@bindings.add("pagedown")
		def page_down(event):
			if self.bImagePickerOpen:
				self.nImageIndex = min(len(self.imageChoices) - 1, self.nImageIndex + 10)
				return
			event.app.layout.focus(self.history)
			scroll_page_down(event)

		return bindings

	def attachment_text(self):
		items = self.attachmentDrafts.get(self.chatId, [])
		return " Вложения: " + ", ".join(single_line(item.name) for item in items) + " · F7: убрать последнее"

	def show_file_picker(self):
		if self.bImagePickerOpen or self.bAttaching:
			return
		if self.chatId is None:
			self.set_status("Сначала выберите чат")
			return
		self.bFilePickerOpen = True
		self.app.layout.focus(self.filePath)
		self.app.invalidate()

	def close_file_picker(self):
		self.bFilePickerOpen = False
		self.app.layout.focus(self.composer)
		self.app.invalidate()

	def stage_image(self, chatId, data=None, sPath=None):
		if chatId is None:
			raise ValueError("Сначала выберите чат")
		if len(self.attachmentDrafts[chatId]) >= 10:
			raise ValueError("К одному сообщению можно прикрепить до 10 изображений.")
		if self.outgoing is None:
			self.outgoing = COutgoingImages()
		image = self.outgoing.add_path(sPath) if sPath is not None else self.outgoing.add_bytes(data)
		self.attachmentDrafts[chatId].append(image)
		self.set_status("Изображение прикреплено. Enter: отправить · F6: ещё файл · F7: убрать")

	async def attach_file(self):
		if self.bAttaching:
			return
		self.bAttaching = True
		try:
			self.stage_image(self.chatId, sPath=self.filePath.text.strip())
			self.filePath.text = ""
			self.close_file_picker()
		finally:
			self.bAttaching = False

	def copy_selection(self):
		buffer = self.app.current_buffer
		if buffer.selection_state is None:
			self.set_status("Сначала выделите текст мышью")
			return
		_, data = buffer.document.cut_selection()
		if not data.text:
			return
		sEncoded = base64.b64encode(data.text.encode("utf-8")).decode("ascii")
		self.terminal_sequence("\x1b]52;c;" + sEncoded + "\x07")
		self.app.clipboard.set_data(data)
		self.set_status("Выделенный текст скопирован")

	async def paste_clipboard(self):
		if self.bAttaching:
			return
		chatId = self.chatId
		self.bAttaching = True
		try:
			data, bImage = await self.clipboard.read()
			if bImage:
				self.stage_image(chatId, data=data)
			else:
				sText = safe_text(data.decode("utf-8", errors="replace"))
				if self.chatId == chatId:
					self.composer.buffer.insert_text(sText)
				else:
					self.drafts[chatId] = self.drafts.get(chatId, "") + sText
		finally:
			self.bAttaching = False

	def image_fragments(self):
		fragments = []
		for nIndex, (image, sLabel) in enumerate(self.imageChoices):
			def on_mouse(event, nRow=nIndex):
				if event.event_type == MouseEventType.MOUSE_UP:
					self.nImageIndex = nRow
					self.spawn(self.open_image())
			sStyle = "class:chat.highlight" if nIndex == self.nImageIndex else ""
			fragments.append((sStyle, sLabel, on_mouse))
			if nIndex < len(self.imageChoices) - 1:
				fragments.append(("", "\n"))
		return fragments

	def show_image_picker(self):
		if self.bFilePickerOpen:
			return
		if self.bImagePickerOpen:
			self.close_image_picker()
			return
		if self.bOpeningImage:
			return
		self.imageChoices = []
		for message in self.messages.get(self.chatId, {}).values():
			for nIndex, image in enumerate(message.images):
				sLabel = f"{len(self.imageChoices) + 1}. {format_message(message)[:5]} {single_line(message.sender)}: {single_line(message.text)[:70]} · картинка {nIndex + 1}"
				self.imageChoices.append((image, sLabel))
		if not self.imageChoices:
			self.set_status("В загруженной истории этого чата картинок нет. F4: загрузить больше сообщений.")
			return
		self.nImageIndex = len(self.imageChoices) - 1
		self.bImagePickerOpen = True
		self.app.layout.focus(self.imageControl)
		self.app.invalidate()

	def close_image_picker(self):
		self.bImagePickerOpen = False
		self.app.layout.focus(self.composer)
		self.app.invalidate()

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
		return None

	def click_history(self, nIndex):
		for nStart, nEnd, chatId, messageId in self.senderRanges:
			if nStart <= nIndex < nEnd:
				key = (chatId, messageId)
				self.reactionSelector = None if self.reactionSelector == key else key
				self.render_history()
				return True
		for nStart, nEnd, chatId, messageId, sReaction in self.reactionRanges:
			if nStart <= nIndex < nEnd:
				self.reactionSelector = None
				self.render_history()
				self.spawn(self.react(chatId, messageId, sReaction))
				return True
		for nStart, nEnd, sUrl in self.linkRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_link(sUrl))
				return True
		return self.click_history_image(nIndex)

	async def open_link(self, sUrl):
		if not await asyncio.to_thread(webbrowser.open, sUrl, new=2):
			raise RuntimeError("Не удалось открыть ссылку в браузере")
		self.set_status("Ссылка открыта в браузере")

	async def react(self, chatId, messageId, sReaction):
		if not hasattr(self.backend, "react"):
			raise NotImplementedError("Реакции недоступны в этом режиме.")
		await self.backend.react(chatId, messageId, sReaction)
		self.set_status("Реакции обновлены")

	def click_history_image(self, nIndex):
		for nStart, nEnd, image in self.imageRanges + self.thumbnailRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_image(image))
				return True
		return False

	async def open_image(self, image=None):
		if self.bOpeningImage:
			return
		if image is None:
			if not self.bImagePickerOpen or not self.imageChoices:
				return
			image, sLabel = self.imageChoices[self.nImageIndex]
		self.close_image_picker()
		self.bOpeningImage = True
		self.set_status("Загружаю картинку для просмотра в kitty…")
		try:
			if self.imageViewer is None:
				from .images import CImageViewer
				self.imageViewer = CImageViewer(self.sImageProxy, self.sImageCaFile)
			await self.imageViewer.open(image)
			self.set_status("Картинка открыта поверх чата: щёлкните по ней или нажмите любую клавишу для закрытия.")
		finally:
			self.bOpeningImage = False

	def spawn(self, coroutine):
		async def guarded():
			try:
				await coroutine
			except Exception as error:
				logging.getLogger(__name__).exception("Ошибка фоновой операции %s", getattr(coroutine, "__qualname__", type(coroutine).__name__))
				sLog = f" · Лог: {get_log_path()}" if get_log_path() else ""
				self.set_status(f"Ошибка: {single_line(error)}{sLog}")
		return self.app.create_background_task(guarded())

	def show_error(self):
		if self.errorTimer:
			self.errorTimer.cancel()
		self.bErrorVisible = True
		self.errorTimer = asyncio.get_running_loop().call_later(ERROR_INDICATOR_SECONDS, self.hide_error)
		self.app.invalidate()

	def hide_error(self):
		if self.errorTimer:
			self.errorTimer.cancel()
		self.bErrorVisible = False
		self.errorTimer = None
		self.app.invalidate()

	async def watch_errors(self, revision):
		while True:
			current = get_error_revision()
			if current != revision and current is not None:
				self.show_error()
			revision = current
			await asyncio.sleep(0.25)

	def set_status(self, sText):
		self.sStatus = sText
		self.app.invalidate()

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

	def render_history(self, bScrollToEnd=False):
		messages = self.messages.get(self.chatId, {})
		lines = []
		self.imageRanges = []
		self.thumbnailRanges = []
		self.thumbnailRows = []
		self.senderRanges = []
		self.linkRanges = []
		self.reactionRanges = []
		self.ownReactionRanges = []
		nOffset = 0
		lastDay = None
		cell = self.thumbnails.cell_size() if self.thumbnails else None
		for message in messages.values():
			day = datetime.fromtimestamp(message.timestamp / 1000).date() if message.timestamp else None
			bDayChanged = day is not None and day != lastDay
			# Пустая строка перед сообщением нужна, только если оно многострочное
			# или начинается новый день; однострочные сообщения идут подряд.
			if lines and (bDayChanged or "\n" in (message.text or "")):
				lines.append("")
				nOffset += 1
			if bDayChanged:
				sDate = " " * THUMBNAIL_INDENT + day.strftime("── %d.%m.%Y ──")
				lines.extend([sDate, ""])
				nOffset += len(sDate) + 2
				lastDay = day
			sSender = single_line(message.sender) or "Неизвестный отправитель"
			sLine = format_message(replace(message, sender=sSender, images=[] if self.thumbnails else message.images))
			nSenderEnd = 6 + len(sSender) + 1
			self.senderRanges.append((nOffset + 6, nOffset + nSenderEnd, message.chatId, message.id))
			if self.reactionSelector == (message.chatId, message.id):
				# A text heart keeps terminal and prompt_toolkit cell widths aligned.
				sControls = "[" + " ".join(reaction_key(item) for item in REACTIONS) + "]"
				sLine = sLine[:nSenderEnd] + " " + sControls + sLine[nSenderEnd:]
				nStart = nOffset + nSenderEnd + 2
				for sReaction in REACTIONS:
					self.reactionRanges.append((nStart, nStart + len(reaction_key(sReaction)), message.chatId, message.id, sReaction))
					nStart += len(reaction_key(sReaction)) + 1
			for match in re.finditer(r"https?://[^\s<>\"'«»]+", sLine[nSenderEnd:], re.IGNORECASE):
				sUrl = match.group().rstrip(".,;:!?")
				for sOpen, sClose in (("(", ")"), ("[", "]"), ("{", "}")):
					while sUrl.endswith(sClose) and sUrl.count(sClose) > sUrl.count(sOpen):
						sUrl = sUrl[:-1]
				if sUrl.lower() not in ("http://", "https://"):
					nStart = nOffset + nSenderEnd + match.start()
					self.linkRanges.append((nStart, nStart + len(sUrl), sUrl))
			markers = [] if self.thumbnails else [f"[Картинка {nIndex + 1} · F2]" for nIndex in range(len(message.images))]
			nStart = nOffset + len(sLine) - len(" ".join(markers))
			for sMarker, image in zip(markers, message.images):
				self.imageRanges.append((nStart, nStart + len(sMarker), image))
				nStart += len(sMarker) + 1
			lines.append(sLine)
			nOffset += len(sLine) + 1
			if self.thumbnails:
				rows = []
				row = []
				nColumn = THUMBNAIL_INDENT
				for image in message.images:
					nWidth = self.thumbnails.columns(image, cell)
					if row and nColumn + nWidth >= self.nThumbnailWidth:
						rows.append(row)
						row = []
						nColumn = THUMBNAIL_INDENT
					row.append((image, nColumn, nWidth))
					nColumn += nWidth + 1
				if row:
					rows.append(row)
				for row in rows:
					nLineWidth = row[-1][1] + row[-1][2]
					for image, nColumn, nWidth in row:
						nStart = nOffset + nColumn
						self.thumbnailRows.append((nStart, image))
						for nRow in range(2):
							nRowStart = nStart + nRow * (nLineWidth + 1)
							self.thumbnailRanges.append((nRowStart, nRowStart + nWidth, image))
					lines.extend([" " * nLineWidth] * 2)
					nOffset += (nLineWidth + 1) * 2
			items = [(sReaction, nCount) for sReaction, nCount in message.reactions.items() if nCount > 0]
			if items:
				labels = [single_line(reaction_key(sReaction)) + " " + str(nCount) for sReaction, nCount in items]
				sReactions = " ".join(labels)
				lines.append(sReactions)
				nStart = nOffset
				for (sReaction, nCount), sLabel in zip(items, labels):
					self.reactionRanges.append((nStart, nStart + len(sLabel), message.chatId, message.id, sReaction))
					if reaction_key(sReaction) == reaction_key(message.ownReaction):
						self.ownReactionRanges.append((nStart, nStart + len(sLabel)))
					nStart += len(sLabel) + 1
				nOffset += len(sReactions) + 1
		sText = "\n".join(lines)
		if not sText:
			sText = "Загрузка сообщений…" if self.chatId in self.loading else "Сообщений пока нет."
		nPosition = self.history.buffer.cursor_position
		bAtEnd = nPosition == len(self.history.text)
		nPosition = len(sText) if bScrollToEnd or bAtEnd else min(nPosition, len(sText))
		self.history.buffer.set_document(Document(sText, nPosition), bypass_readonly=True)
		self.app.invalidate()

	def terminal_sequence(self, sSequence):
		self.app.output.write_raw(sSequence)
		self.app.output.flush()

	def start_notifications(self):
		if os.environ.get("KITTY_WINDOW_ID") and isinstance(self.app.output, Vt100_Output):
			self.bKittyMapping = True
			self.terminal_sequence("\x1b]1337;SetUserVar=max_term=MQ==\x07")
		if isinstance(self.app.output, Vt100_Output) and os.environ.get("TERM") != "dumb":
			self.bWindowFocused = True
			self.bFocusReporting = True
			self.terminal_sequence("\x1b[?1004s\x1b[?1004h")
		self.spawn(self.initialize())

	def stop_notification(self):
		if self.notificationTask is not None:
			self.notificationTask.cancel()
			self.notificationTask = None
		if self.bWindowFlashing:
			self.bWindowFlashing = False
			self.terminal_sequence("\x1b[?5r")

	async def flash_window(self):
		try:
			self.bWindowFlashing = True
			# Save DECSCNM so a pre-existing reverse-video mode is restored.
			self.terminal_sequence("\x1b[?5s")
			self.app.output.bell()
			loop = asyncio.get_running_loop()
			dStart = loop.time()
			for nStep in range(8):
				self.terminal_sequence("\x1b[?5h" if nStep % 2 == 0 else "\x1b[?5l")
				await asyncio.sleep(max(0, dStart + (nStep + 1) / 8 - loop.time()))
		finally:
			if self.notificationTask is asyncio.current_task():
				self.notificationTask = None
				if self.bWindowFlashing:
					self.bWindowFlashing = False
					self.terminal_sequence("\x1b[?5r")

	async def receive(self, message):
		bNew = (message.chatId, message.id) not in self.seenMessages and message.id not in self.messages.get(message.chatId, {})
		if bNew and message.sender != "Вы" and self.bFocusReporting and not self.bWindowFocused and self.app.is_running and self.notificationTask is None:
			self.notificationTask = self.app.create_background_task(self.flash_window())
		self.remember(message.chatId, [message])
		self.chats.setdefault(message.chatId, CChat(message.chatId, f"Чат {message.chatId}"))
		if bNew and message.sender != "Вы":
			visible = self.visible_chats()
			highlightedId = visible[self.nHighlighted].id if 0 <= self.nHighlighted < len(visible) else None
			chat = self.chats[message.chatId]
			self.chats = {chat.id: chat, **{key: item for key, item in self.chats.items() if key != chat.id}}
			self.nHighlighted = next((nIndex for nIndex, item in enumerate(self.visible_chats()) if item.id == highlightedId), 0)
		if message.chatId == self.chatId:
			self.render_history(bNew)
		elif bNew:
			self.unread[message.chatId] += 1
		self.app.invalidate()

	async def refresh_chats(self):
		if self.bRefreshing:
			return
		self.bRefreshing = True
		self.set_status("Обновление списка чатов…")
		try:
			chats = await self.backend.list_chats()
			self.chats.update({chat.id: chat for chat in chats})
			self.set_status(f"Чатов: {len(self.chats)} · Выберите чат слева")
		finally:
			self.bRefreshing = False

	async def open_chat(self, chatId, nCount=50):
		if chatId not in self.chats:
			raise ValueError("Чат не найден")
		if self.chatId != chatId:
			self.reactionSelector = None
			if self.chatId is not None:
				self.drafts[self.chatId] = self.composer.text
			self.chatId = chatId
			self.composer.text = self.drafts.get(chatId, "")
			self.composer.buffer.cursor_position = len(self.composer.text)
		if chatId in self.loading:
			self.render_history(True)
			self.app.layout.focus(self.composer)
			return
		self.loading.add(chatId)
		self.render_history(True)
		self.app.layout.focus(self.composer)
		self.set_status("Загрузка истории…")
		try:
			messages = await self.backend.history(chatId, nCount)
			self.remember(chatId, messages)
			self.ready.add(chatId)
			if self.chatId == chatId:
				self.unread[chatId] = 0
				self.set_status("Готово · Enter: отправить сообщение")
		finally:
			self.loading.discard(chatId)
			if self.chatId == chatId:
				self.render_history(True)

	async def send_message(self):
		if self.bAttaching:
			self.set_status("Дождитесь прикрепления изображения и нажмите Enter")
			return
		chatId = self.chatId
		sText = self.composer.text
		attachments = tuple(self.attachmentDrafts.get(chatId, []))
		if (not sText.strip() and not attachments) or self.bSending:
			return
		if chatId is None or chatId not in self.ready or chatId in self.loading:
			self.set_status("Выберите чат и дождитесь загрузки истории")
			return
		self.bSending = True
		self.set_status("Отправка…")
		try:
			if attachments:
				await self.backend.send(chatId, sText, attachments=attachments)
			else:
				await self.backend.send(chatId, sText)
			self.attachmentDrafts[chatId] = [item for item in self.attachmentDrafts.get(chatId, []) if item not in attachments]
			if self.chatId == chatId:
				self.render_history(True)
			if self.chatId == chatId and self.composer.text == sText:
				self.composer.buffer.reset()
			elif self.drafts.get(chatId) == sText:
				self.drafts[chatId] = ""
			self.set_status("Сообщение отправлено")
		finally:
			self.bSending = False

	async def initialize(self):
		await self.refresh_chats()
		if self.chats:
			await self.open_chat(next(iter(self.chats)))

	def connection_changed(self, bConnected, sText):
		self.set_status(sText)
		if not bConnected:
			self.ready.clear()
		elif self.app.is_running:
			self.spawn(self.restore_chat())

	async def restore_chat(self):
		await self.refresh_chats()
		if self.chatId in self.chats:
			await self.open_chat(self.chatId)
		elif self.chats:
			await self.open_chat(next(iter(self.chats)))

	async def run(self):
		self.errorTask = asyncio.create_task(self.watch_errors(get_error_revision()))
		try:
			if hasattr(self.backend, "set_connection_handler"):
				self.backend.set_connection_handler(self.connection_changed)
			await self.backend.connect(self.receive)
			with patch_stdout():
				await self.app.run_async(pre_run=self.start_notifications)
		finally:
			if self.errorTask:
				self.errorTask.cancel()
				try:
					await self.errorTask
				except asyncio.CancelledError:
					pass
				self.errorTask = None
			if self.errorTimer:
				self.errorTimer.cancel()
			self.hide_error()
			self.stop_notification()
			if self.bKittyMapping:
				self.bKittyMapping = False
				self.terminal_sequence("\x1b]1337;SetUserVar=max_term\x07")
			if self.bFocusReporting:
				self.bFocusReporting = False
				self.terminal_sequence("\x1b[?1004r")
			try:
				await self.backend.close()
			finally:
				if self.thumbnails:
					self.thumbnails.close()
				if self.imageViewer:
					self.imageViewer.close()
				if self.outgoing:
					self.outgoing.close()
