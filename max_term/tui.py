import asyncio
import base64
import logging
from collections import defaultdict, OrderedDict
from dataclasses import dataclass, replace

logger = logging.getLogger(__name__)


# Частота фонового опроса присутствия контактов (страховка к push-событиям).
PRESENCE_POLL_SECONDS = 120


@dataclass
class CAttachmentChoice:
	"""Вариант пикера вложений: само вложение и строка-метка."""
	attachment: object
	label: str
from datetime import datetime
import os
import re
import shutil
import webbrowser
from pathlib import Path

# Каталог пользовательских скриптов (F9): scripts/ рядом с приложением.
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SCRIPT_TIMEOUT_SECONDS = 30
# Меню скриптов: две колонки, ширина по колонкам + запас, но в пределах,
# чтобы короткий список не растягивал оверлей на весь терминал.
SCRIPT_PICKER_HINT = "↑↓←→: выбор · Enter: запуск · Esc: закрыть"
SCRIPT_PICKER_MIN_WIDTH = 30
SCRIPT_PICKER_MAX_WIDTH = 52
SCRIPT_PICKER_PADDING = 4
SCRIPT_PICKER_COLUMN_GAP = 3
SCRIPT_PICKER_HEIGHT = 10
THEME_MODES = {"dark": "Тёмная", "light": "Светлая"}
# Имя файла в каталоге состояний (--state-dir): последняя выбранная тема и режим.
THEME_CONFIG_NAME = "theme.conf"

# Единый список подсказок футера; каждый элемент кликабелен
# мышью (действие то же, что у клавиши — см. footer_click).
FOOTER_ITEMS = [
	("F2: вложения", "attachments"),
	("F3: панели", "panels"),
	("F4: 100 сообщений", "history"),
	("F5: обновить", "refresh"),
	("F6: файл", "file"),
	("F7: темы", "themes"),
	("F8: статус", "online"),
	("F9: скрипты", "scripts"),
	("F10: выход", "exit"),
]

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_focus
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.layout import ConditionalContainer, Dimension, Float, FloatContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.layout import walk
from prompt_toolkit.layout.margins import Margin
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.styles import DynamicStyle, Style, merge_styles
from prompt_toolkit.layout.processors import Processor, Transformation
from prompt_toolkit.widgets import TextArea

from .history_render import build_history
from .model import CChat, file_marker, format_message, safe_text, REACTIONS, reaction_key
from .outgoing import CClipboard, COutgoingImages
from .logging_setup import get_log_path, get_error_revision
from .themes import DEFAULT_THEME, theme_names, theme_style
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
			" \n") for nRow in range(height)]


class CReactionProcessor(Processor):
	def __init__(self, terminal):
		self.terminal = terminal

	def apply_transformation(self, ti):
		nOffset = ti.document.translate_row_col_to_index(ti.lineno, 0)
		nEnd = nOffset + len(ti.document.lines[ti.lineno])
		ranges = [(nStart, nStop) for nStart, nStop in self.terminal.ownReactionRanges if nStart < nEnd and nStop > nOffset]
		links = [(nStart, nStop) for nStart, nStop, sUrl in self.terminal.linkRanges if nStart < nEnd and nStop > nOffset]
		shares = [(nStart, nStop) for nStart, nStop, sUrl in self.terminal.shareRanges if nStart < nEnd and nStop > nOffset]
		replies = [(nStart, nStop) for nStart, nStop, *_ in self.terminal.replyLineRanges if nStart < nEnd and nStop > nOffset]
		pins = [(nStart, nStop) for nStart, nStop, *_ in self.terminal.pinnedRanges if nStart < nEnd and nStop > nOffset]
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
				fragments.append((sStyle + (" class:reaction.own" if bOwn else "") + (" class:reply" if bReply else "") + (" class:pin" if bPin else "") + (" class:link" if (bLink or bShare) else ""), sDisplay))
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
	def __init__(self, backend, sMode, input=None, output=None, sImageProxy=None, sImageCaFile=None, sStateDir=None):
		self.backend = backend
		self.sStateDir = sStateDir
		self.screenSize = None
		self.bChatsVisible = True
		self.bChromeVisible = True
		self.nLayoutMode = 0
		self.bErrorVisible = False
		self.errorTimer = None
		self.errorTask = None
		self.presenceTask = None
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
		# Стартовый показ статуса «в сети»: по умолчанию скрыт (см. _preset_offline).
		self.bOnlineStatus = os.environ.get("MAX_TERM_ONLINE") == "1"
		self.bWindowFocused = True
		self.bFocusReporting = False
		self.bKittyMapping = False
		self.bWindowFlashing = False
		self.notificationTask = None
		self.bImagePickerOpen = False
		self.bFilePickerOpen = False
		self.bScriptPickerOpen = False
		self.bThemePickerOpen = False
		self.themeNames = theme_names()
		self.nThemeIndex = 0
		self.sTheme, self.sThemeMode = self.load_theme_config()
		self.sThemeModeDraft = self.sThemeMode
		try:
			self.themeStyle = theme_style(self.sTheme, self.sThemeMode)
		except (OSError, ValueError):
			self.themeStyle = None
		self.themePreviousWindow = None
		self.scriptNames = []
		self.nScriptIndex = 0
		self.bEmojiPickerOpen = False
		self.bAttaching = False
		self.attachmentDrafts = defaultdict(list)
		self.outgoing = None
		self.clipboard = CClipboard()
		self.bOpeningImage = False
		self.nImageIndex = 0
		self.imageChoices = []
		self.imageRanges = []
		self.fileRanges = []
		self.reactionRanges = []
		self.senderRanges = []
		self.linkRanges = []
		self.shareRanges = []
		self.reactionSelector = None
		self.ownReactionRanges = []
		self.replyLineRanges = []
		self.replyButtonRanges = []
		self.pinnedRanges = []
		self.replyTarget = None
		self.thumbnailRanges = []
		self.thumbnailRows = []
		self.nThumbnailVersion = -1
		self.nThumbnailWidth = THUMBNAIL_INDENT + THUMBNAIL_COLUMNS + 1
		self.thumbnails = None
		self.imageViewer = None
		self.sImageProxy = sImageProxy
		self.sImageCaFile = sImageCaFile
		self.sStatus = "Загрузка чатов…"
		self.composer = TextArea(
			# Поле ввода растёт по мере набора (preferred из числа строк контента)
			# вплоть до половины высоты окна; после отправки буфер очищается и
			# высота снова сжимается до минимума. Callable раскрывается на каждом
			# рендере, поэтому лимит следует за размером терминала.
			# dont_extend_height: иначе свободное место окна распределялось бы
			# по максимуму (до половины) даже при пустом поле.
			height=lambda: Dimension(min=2, max=max(2, self.app.output.get_size().rows // 2)),
			dont_extend_height=True, multiline=True, wrap_lines=True, focus_on_click=True)
		self.composer.buffer.on_text_changed += self.composer_text_changed
		self.filePath = TextArea(height=1, multiline=False, prompt="Файл: ",
			completer=PathCompleter(expanduser=True), style="class:field")
		self.history = TextArea(read_only=True, scrollbar=True, wrap_lines=True, focusable=True)
		self.history.control = CImageHistoryControl(self.history.buffer, self.click_history, CReactionProcessor(self), self.scroll_history)
		self.history.window.content = self.history.control
		self.history.window.right_margins = [CTransparentScrollbar(self.history.window)]
		self.chatControl = FormattedTextControl(self.chat_fragments, focusable=True, get_cursor_position=lambda: Point(0, self.nHighlighted))
		self.chatWindow = Window(self.chatControl, wrap_lines=False, ignore_content_width=True)
		self.imageControl = FormattedTextControl(self.image_fragments, focusable=True, get_cursor_position=lambda: Point(0, self.nImageIndex))
		imagePicker = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					Window(FormattedTextControl("Вложения открытого чата"), height=1, style="class:panel.title"),
					Window(FormattedTextControl("↑↓: выбрать · Enter: открыть в kitty · Esc: закрыть"), height=1),
					Window(self.imageControl, wrap_lines=False, ignore_content_width=True),
				]),
				Window(width=1),
			]),
			Window(height=1),
		], style="class:picker")
		filePicker = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					Window(FormattedTextControl("Прикрепить изображение"), height=1, style="class:panel.title"),
					self.filePath,
					Window(FormattedTextControl("Enter: прикрепить · Tab: дополнить путь · Esc: отмена"), height=1),
					Window(FormattedTextControl(lambda: single_line(self.sStatus)), height=1),
				]),
				Window(width=1),
			]),
			Window(height=1),
		], style="class:picker", modal=True)
		self.emojiControl = FormattedTextControl(self.emoji_fragments)
		self.emojiWindow = Window(self.emojiControl, height=1, wrap_lines=False)
		self.scriptControl = FormattedTextControl(self.script_fragments, focusable=True,
			get_cursor_position=lambda: Point(self.nScriptIndex % 2, self.nScriptIndex // 2))
		scriptPicker = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					Window(FormattedTextControl("Скрипты"), height=1, style="class:panel.title"),
					Window(FormattedTextControl(SCRIPT_PICKER_HINT), height=1),
					Window(self.scriptControl, wrap_lines=False, ignore_content_width=True),
				]),
				Window(width=1),
			]),
			Window(height=1),
		], style="class:picker")
		self.themeControl = FormattedTextControl(self.theme_fragments, focusable=True,
			get_cursor_position=lambda: Point(0, self.nThemeIndex))
		# Рамка из пустых строк/колонок вокруг содержимого: безрамочный диалог
		# не прилипает к краям экрана.
		themePicker = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					Window(FormattedTextControl("Темы OpenCode"), height=1, style="class:panel.title"),
					Window(FormattedTextControl(self.theme_mode_fragments), height=1),
					Window(FormattedTextControl("↑↓: тема · ←→: режим · Enter: применить"), height=1),
					Window(self.themeControl, wrap_lines=False, ignore_content_width=True),
				]),
				Window(width=1),
			]),
			Window(height=1),
		], style="class:picker", modal=True)
		composerPanel = HSplit([
			# Верхней рамки нет: заголовок «Сообщение ────…» прижат к верхнему
			# краю блока ввода и начинается сразу под перепиской.
			VSplit([
				Window(width=1),
				HSplit([
					ConditionalContainer(Window(FormattedTextControl(self.composer_title_fragments),
						height=1, style="class:panel.title", wrap_lines=False), filter=Condition(self.composer_title_visible)),
					ConditionalContainer(Window(FormattedTextControl(self.reply_banner_text), height=1, style="class:reply.banner"),
						filter=Condition(lambda: self.replyTarget is not None)),
					self.composer,
					ConditionalContainer(self.emojiWindow, filter=Condition(self.emoji_visible)),
				]),
				Window(width=1),
			]),
			# Нижней рамки нет: панель ввода прилегает к строке состояния вровень
			# с левой панелью.
		], style="class:composer")
		self.leftPane = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					ConditionalContainer(Window(FormattedTextControl(self.sidebar_title_fragments),
						height=1, style="class:panel.title", wrap_lines=False), filter=Condition(lambda: self.nLayoutMode != 2)),
					self.chatWindow,
				]),
				Window(width=1),
			]),
			Window(height=1),
		], style="class:sidebar", width=lambda: max(8, self.app.output.get_size().columns // 5))
		self.rightPane = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					Window(FormattedTextControl(self.chat_title_fragments), height=1, style="class:panel.title",
						wrap_lines=False),
					self.history,
					ConditionalContainer(Window(FormattedTextControl(self.attachment_text), height=1),
						filter=Condition(lambda: bool(self.attachmentDrafts.get(self.chatId)))),
				]),
				Window(width=1),
			]),
			Window(height=1),
		], width=Dimension(weight=4), style="class:history")
		self.scriptFloat = Float(left=2, top=6, height=lambda: self.script_picker_height(),
			width=lambda: self.script_picker_width(),
			z_index=2,
			content=ConditionalContainer(scriptPicker, filter=Condition(lambda: self.bScriptPickerOpen)))
		self.clearFloat = Float(left=0, top=0, height=1, width=lambda: self.clear_button_width(),
			content=ConditionalContainer(
				Window(FormattedTextControl(self.clear_button_fragments), height=1, style="class:clear.button"),
				filter=Condition(lambda: bool(self.composer.text))))
		layout = Layout(FloatContainer(content=HSplit([
			VSplit([
				ConditionalContainer(self.leftPane, filter=Condition(lambda: self.bChatsVisible)),
				# Поле ввода лежит на переписке: по бокам панели ввода —
				# «заливка» фоном истории, так что поле выглядит вложенным
				# в окно сообщений. Снизу панель прилегает к статусу вровень
				# с левой панелью.
				HSplit([
					self.rightPane,
					VSplit([
						Window(width=2, style="class:history"),
						composerPanel,
						Window(width=2, style="class:history"),
					]),
				]),
			]),
			ConditionalContainer(HSplit([
				ConditionalContainer(Window(FormattedTextControl(lambda: " " + single_line(self.sStatus)), height=1,
					style="class:status"), filter=Condition(self.status_visible)),
				Window(FormattedTextControl(self.visible_footer_fragments),
					height=self.footer_height, wrap_lines=False),
			], style="class:footer"), filter=Condition(lambda: self.bChromeVisible)),
		]), floats=[Float(left=2, right=2, top=2, bottom=2, z_index=2,
			content=ConditionalContainer(imagePicker, filter=Condition(lambda: self.bImagePickerOpen))),
			self.scriptFloat,
			self.clearFloat,
			Float(left=2, right=2, top=2, height=6, z_index=2,
				content=ConditionalContainer(filePicker, filter=Condition(lambda: self.bFilePickerOpen))),
			Float(width=lambda: min(52, self.app.output.get_size().columns),
				height=lambda: min(len(self.themeNames) + 5, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(themePicker, filter=Condition(lambda: self.bThemePickerOpen))),
			Float(left=0, top=0, width=1, height=1, z_index=100,
				content=ConditionalContainer(Window(FormattedTextControl("●"), style="class:error.indicator"),
					filter=Condition(lambda: self.bErrorVisible)))]), focused_element=self.composer)
		baseStyle = Style.from_dict({})
		self.app = Application(layout=layout, key_bindings=self.key_bindings(), full_screen=True, mouse_support=True,
			input=input, output=output, before_render=self.prepare_render, after_render=self.render_thumbnails,
			style=merge_styles([baseStyle, DynamicStyle(lambda: self.themeStyle)]))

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

	def reply_banner_text(self):
		target = self.replyTarget
		if target is None:
			return ""
		return f"↩ Ответ на сообщение от {single_line(target.sender)}: {single_line(target.text)[:120]} · Esc: отменить"

	def set_reply_target(self, message):
		self.replyTarget = message
		self.reactionSelector = None
		self.focus_composer()
		self.render_history()
		self.app.invalidate()
		self.set_status(f"Ответ на сообщение от {single_line(message.sender)} · Enter: отправить · Esc: отменить")

	def reply_to_last(self):
		messages = self.messages.get(self.chatId, {})
		if self.chatId is None or not messages:
			self.set_status("Нет сообщений для ответа: откройте чат и дождитесь истории")
			return
		message = max(messages.values(), key=lambda item: item.timestamp)
		self.set_reply_target(message)

	def cancel_reply(self):
		if self.replyTarget is None:
			return False
		self.replyTarget = None
		self.reactionSelector = None
		self.render_history()
		self.set_status("Ответ отменён. Enter: отправить обычное сообщение")
		return True

	def _image_viewer(self):
		"""Единая фабрика просмотрщика вложений (картинки/видео/файлы)."""
		if self.imageViewer is None:
			from .images import CImageViewer
			self.imageViewer = CImageViewer(self.sImageProxy, self.sImageCaFile)
		return self.imageViewer

	async def prepare_thumbnail(self, image):
		return await self._image_viewer().thumbnail(image)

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
			self.thumbnails.render(self.history.window, self.history.document, self.thumbnailRows,
				self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen or self.bThemePickerOpen)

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
		return list(self.chats.values())

	def composer_text_changed(self, buffer):
		"""Текст поля ввода изменился: кнопка [X] видна только при непустом тексте."""
		self.app.invalidate()

	def clear_button_fragments(self):
		"""Кнопка [X] в правом верхнем углу поля ввода: очистка всего текста."""
		def on_mouse(event):
			if event.event_type == MouseEventType.MOUSE_UP:
				self.composer.buffer.reset()
				self.app.invalidate()
		return [("", "[X]", on_mouse)]

	def clear_button_width(self):
		"""Ширина кнопки [X] и её позиция в правом верхнем углу поля ввода.

		Позиция читается из render_info композера на каждом рендере (как меню
		скриптов), поэтому кнопка следует за полем при росте и ресайзе.
		"""
		oInfo = self.composer.window.render_info
		if oInfo is not None:
			nLeft = getattr(oInfo, "xpos", getattr(oInfo, "_x_offset", None))
			nTop = getattr(oInfo, "ypos", getattr(oInfo, "_y_offset", None))
			nWidth = getattr(oInfo, "window_width", None)
			if nLeft is not None and nTop is not None and nWidth is not None:
				self.clearFloat.left = max(1, nLeft + nWidth - 4)
				self.clearFloat.top = max(1, nTop)
		return 3

	def footer_fragments(self, nWidth=None):
		"""Кнопки на общей подложке; отступы между кнопками наследуют фон панели.

		С известной шириной окна каждый ряд растягивается на всю ширину:
		первая кнопка у левого края, последняя у правого, промежутки между
		кнопками распределяются поровну. Без ширины — компактная раскладка
		с фиксированными парами пробелов (используют юнит-тесты).
		"""
		buttons = []
		if self.bOnlineStatus:
			buttons.append(("class:footer.online", " ● Онлайн ", self.footer_click("online")))
		buttons.extend(("class:footer.key", " " + sLabel + " ", self.footer_click(sAction))
			for sLabel, sAction in FOOTER_ITEMS)
		if nWidth is None:
			fragments = []
			nColumn = 0
			for nIndex, button in enumerate(buttons):
				nButtonWidth = len(button[1])
				if nIndex > 0:
					fragments.append(("", "  "))
					nColumn += 2
				fragments.append(button)
				nColumn += nButtonWidth
			return fragments
		# Разбиение на ряды: между кнопками резервируем минимум два пробела.
		aRows = []
		aRow = []
		nColumn = 0
		for button in buttons:
			nButtonWidth = len(button[1])
			if aRow and nColumn + 2 + nButtonWidth > nWidth:
				aRows.append(aRow)
				aRow = []
				nColumn = 0
			aRow.append(button)
			nColumn += nButtonWidth
		if aRow:
			aRows.append(aRow)
		# Растягивание рядов: свободная ширина распределяется между кнопками.
		fragments = []
		for nRowIndex, aRow in enumerate(aRows):
			if nRowIndex > 0:
				fragments.append(("", "\n"))
			nButtonsWidth = sum(len(button[1]) for button in aRow)
			nGaps = len(aRow) - 1
			if nGaps:
				nFree = max(0, nWidth - nButtonsWidth)
				aGaps = [nFree // nGaps] * nGaps
				for nIndex in range(nFree % nGaps):
					aGaps[nIndex] += 1
			for nIndex, button in enumerate(aRow):
				fragments.append(button)
				if nIndex < nGaps:
					fragments.append(("", " " * aGaps[nIndex]))
		return fragments

	def visible_footer_fragments(self):
		return self.footer_fragments(self.app.output.get_size().columns)

	def footer_height(self):
		return 1 + sum(fragment[1] == "\n" for fragment in self.visible_footer_fragments())

	def spare_rows(self):
		# Под историей пять фиксированных строк (статус, эмодзи, заголовок,
		# две строки поля ввода); две сверх того — запас, чтобы история
		# оставалась видимой с отступами.
		nDraftRows = bool(self.replyTarget) + bool(self.attachmentDrafts.get(self.chatId))
		nFooterRows = self.footer_height() if self.bChromeVisible else 0
		return self.app.output.get_size().rows - nFooterRows - 7 - nDraftRows

	def status_visible(self):
		return self.spare_rows() >= 2

	def emoji_visible(self):
		# На низких окнах строка эмодзи уступает место верхней строке панелей,
		# иначе раскладка уходит за верхний край терминала.
		return self.spare_rows() >= 5

	def composer_title_visible(self):
		return self.nLayoutMode != 2 and self.spare_rows() >= 1

	def footer_click(self, sAction):
		"""Обработчик клика по элементу нижнего меню — то же, что одноимённая F-клавиша."""
		def on_mouse(event):
			if event.event_type != MouseEventType.MOUSE_UP:
				return
			if sAction == "attachments":
				self.show_image_picker()
			elif sAction == "panels":
				self.toggle_layout_mode()
			elif sAction == "file":
				self.show_file_picker()
			elif sAction == "history":
				if self.chatId is not None:
					self.spawn(self.open_chat(self.chatId, 100))
			elif sAction == "refresh":
				self.spawn(self.refresh_chats())
			elif sAction == "online":
				self.spawn(self.toggle_online())
			elif sAction == "scripts":
				self.show_script_picker()
			elif sAction == "themes":
				self.show_theme_picker()
			elif sAction == "exit":
				self.app.exit()
		return on_mouse

	def toggle_layout_mode(self):
		"""F3/клик «F3: панели»: цикл раскладок (всё видно, …, хром скрыт)."""
		self.nLayoutMode = (self.nLayoutMode + 1) % 3
		self.bChromeVisible = self.nLayoutMode == 0
		self.app.invalidate()

	def chat_title(self):
		chat = self.chats.get(self.chatId)
		return single_line(chat.title) if chat else "Выберите чат слева"

	def chat_title_fragments(self):
		"""Название чата с линией-разделителем до края панели."""
		sTitle = " " + self.chat_title() + " "
		nWidth = self.app.output.get_size().columns
		nContent = nWidth - max(8, nWidth // 5) - 2
		return [("", sTitle, self.toggle_chats), ("", "─" * max(0, nContent - len(sTitle)))]

	def sidebar_title_fragments(self):
		"""Заголовок списка чатов с линией-разделителем до края панели."""
		sTitle = " Чаты "
		nContent = max(8, self.app.output.get_size().columns // 5) - 2
		return [("", sTitle, self.hide_chats), ("", "─" * max(0, nContent - len(sTitle)))]

	def composer_title_fragments(self):
		"""Заголовок поля ввода: «Сообщение», линия и подсказки клавиш справа.

		Поле ввода лежит на переписке с «заливкой» по бокам (2 колонки)
		и снизу (1 строка), поэтому линия-заполнитель считается от ширины
		правой колонки за вычетом подложки и рамок панели.
		"""
		nColumns = self.app.output.get_size().columns
		nContent = max(1, nColumns - max(8, nColumns // 5) - 6)
		sTitle = " Сообщение "
		sHint = " Enter: отправить · Alt+Enter: новая строка"
		nFill = nContent - len(sTitle) - len(sHint)
		if nFill < 2:
			return [("", sTitle), ("", "─" * max(0, nContent - len(sTitle)))]
		return [("", sTitle), ("", "─" * nFill), ("", sHint)]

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
			if chat.nContactId is not None and not self.backend.is_bot(chat.nContactId):
				# Индикатор после имени, чтобы текст всех чатов начинался с одной колонки.
				bOnline = self.backend.is_online(chat.nContactId)
				fragments.append((("class:chat.online" if bOnline else "class:chat.offline"), " ●" if bOnline else " ○", on_mouse))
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

		@bindings.add("f7")
		def show_themes(event):
			self.show_theme_picker()

		@bindings.add("f10")
		@bindings.add("c-q")
		def exit_app(event):
			event.app.exit()

		@bindings.add("f3")
		def toggle_chrome(event):
			self.toggle_layout_mode()

		@bindings.add("tab")
		def next_panel(event):
			if self.bFilePickerOpen and event.app.layout.has_focus(self.filePath):
				if self.filePath.buffer.complete_state:
					self.filePath.buffer.complete_next()
				else:
					self.filePath.buffer.start_completion(select_first=True)
				return
			if self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen or self.bThemePickerOpen:
				return
			if event.app.layout.has_focus(self.composer):
				self.show_chats()
			event.app.layout.focus(self.chatWindow if event.app.layout.has_focus(self.composer) else self.composer)

		@bindings.add("s-tab")
		def previous_panel(event):
			next_panel(event)

		@bindings.add("escape")
		def focus_chats(event):
			if self.bThemePickerOpen:
				self.close_theme_picker()
				return
			if self.cancel_reply():
				return
			if self.bFilePickerOpen:
				self.close_file_picker()
				return
			if self.bImagePickerOpen:
				self.close_image_picker()
				return
			if self.bScriptPickerOpen:
				self.close_script_picker()
				return
			self.show_chats()
			event.app.layout.focus(self.chatWindow)

		@bindings.add("escape", "r", filter=Condition(lambda: not self.bThemePickerOpen))
		def reply_to_last_message(event):
			self.reply_to_last()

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
			if self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen or self.bThemePickerOpen:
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

		@bindings.add("f1", filter=has_focus(self.composer))
		def remove_attachment(event):
			if not self.bSending and self.attachmentDrafts.get(self.chatId):
				self.attachmentDrafts[self.chatId].pop()
				self.set_status("Последнее вложение убрано. F6: файл · Ctrl+V: буфер обмена")

		@bindings.add("f8")
		def toggle_online(event):
			self.spawn(self.toggle_online())

		@bindings.add("f9")
		def show_scripts(event):
			self.show_script_picker()

		@bindings.add("up", filter=has_focus(self.scriptControl))
		def previous_script(event):
			if self.nScriptIndex >= 2:
				self.nScriptIndex -= 2

		@bindings.add("down", filter=has_focus(self.scriptControl))
		def next_script(event):
			if self.nScriptIndex + 2 < len(self.scriptNames):
				self.nScriptIndex += 2

		@bindings.add("left", filter=has_focus(self.scriptControl))
		def previous_script_column(event):
			if self.nScriptIndex % 2:
				self.nScriptIndex -= 1

		@bindings.add("right", filter=has_focus(self.scriptControl))
		def next_script_column(event):
			if self.nScriptIndex % 2 == 0 and self.nScriptIndex + 1 < len(self.scriptNames):
				self.nScriptIndex += 1

		@bindings.add("enter", filter=has_focus(self.scriptControl))
		def run_selected_script(event):
			self.spawn(self.run_script(self.scriptNames[self.nScriptIndex]))

		@bindings.add("up", filter=has_focus(self.themeControl))
		def previous_theme(event):
			self.move_theme_selection(-1)

		@bindings.add("down", filter=has_focus(self.themeControl))
		def next_theme(event):
			self.move_theme_selection(1)

		@bindings.add("left", filter=has_focus(self.themeControl))
		def dark_theme(event):
			self.select_theme_mode("dark")

		@bindings.add("right", filter=has_focus(self.themeControl))
		def light_theme(event):
			self.select_theme_mode("light")

		@bindings.add("enter", filter=has_focus(self.themeControl))
		def select_theme(event):
			self.apply_theme()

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

		@bindings.add("f4", filter=Condition(lambda: not self.bThemePickerOpen))
		def load_history(event):
			if self.chatId is not None:
				self.spawn(self.open_chat(self.chatId, 100))

		@bindings.add("pageup")
		def page_up(event):
			if self.bThemePickerOpen:
				self.move_theme_selection(-10)
				return
			if self.bImagePickerOpen:
				self.nImageIndex = max(0, self.nImageIndex - 10)
				return
			event.app.layout.focus(self.history)
			scroll_page_up(event)

		@bindings.add("pagedown")
		def page_down(event):
			if self.bThemePickerOpen:
				self.move_theme_selection(10)
				return
			if self.bImagePickerOpen:
				self.nImageIndex = min(len(self.imageChoices) - 1, self.nImageIndex + 10)
				return
			event.app.layout.focus(self.history)
			scroll_page_down(event)

		return bindings

	def attachment_text(self):
		items = self.attachmentDrafts.get(self.chatId, [])
		return "Вложения: " + ", ".join(single_line(item.name) for item in items) + " · F1: убрать последнее"

	def show_file_picker(self):
		if self.bImagePickerOpen or self.bThemePickerOpen or self.bAttaching:
			return
		if self.chatId is None:
			self.set_status("Сначала выберите чат")
			return
		self.bFilePickerOpen = True
		self.app.layout.focus(self.filePath)
		self.app.invalidate()

	def close_file_picker(self):
		self.bFilePickerOpen = False
		self.focus_composer()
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
		self.set_status("Изображение прикреплено. Enter: отправить · F6: ещё файл · F1: убрать")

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
		for nIndex, choice in enumerate(self.imageChoices):
			def on_mouse(event, nRow=nIndex):
				if event.event_type == MouseEventType.MOUSE_UP:
					self.nImageIndex = nRow
					self.spawn(self.open_image())
			sStyle = "class:chat.highlight" if nIndex == self.nImageIndex else ""
			fragments.append((sStyle, choice.label, on_mouse))
			if nIndex < len(self.imageChoices) - 1:
				fragments.append(("", "\n"))
		return fragments

	def align_script_picker(self):
		"""Меню скриптов — оверлей ровно над полем ввода, левый край по полю.

		Позиция читается из render_info поля ввода (заполняется при каждой
		отрисовке) и выставляется во Float; метод дёргается из
		script_picker_width на каждом рендере меню, поэтому при изменении
		размера терминала или раскладки меню следует за полем ввода.
		Без данных рендера (например, в тестах) позиция не трогается.
		"""
		oInfo = self.composer.window.render_info
		if oInfo is None:
			return
		nLeft = getattr(oInfo, "xpos", getattr(oInfo, "_x_offset", None))
		nTop = getattr(oInfo, "ypos", getattr(oInfo, "_y_offset", None))
		if nLeft is None or nTop is None:
			return
		nColumns = 80
		try:
			nColumns = self.app.output.get_size().columns
		except Exception:
			pass
		# Зажим у краёв экрана: не уезжать за левую границу и не обрезаться справа.
		nWidthLimit = min(SCRIPT_PICKER_MAX_WIDTH, max(1, nColumns - 2))
		self.scriptFloat.left = max(1, min(nLeft, nColumns - nWidthLimit - 1))
		self.scriptFloat.top = max(1, nTop - self.script_picker_height() - 1)

	def script_picker_width(self):
		"""Ширина меню скриптов: две колонки по самой длинной строке + запас.

		Позиция меню над полем ввода пересчитывается при каждой отрисовке.
		Имена раскладываются по рядам (a b / c d / …), колонки выравниваются
		по своей самой длинной строке, между ними — SCRIPT_PICKER_COLUMN_GAP.
		"""
		self.align_script_picker()
		nRows = (len(self.scriptNames) + 1) // 2
		nColWidths = [0, 0]
		for nIndex, sName in enumerate(self.scriptNames):
			nColWidths[nIndex % 2] = max(nColWidths[nIndex % 2], len(sName))
		nContentWidth = nColWidths[0] + nColWidths[1]
		if nRows and nColWidths[1]:
			nContentWidth += SCRIPT_PICKER_COLUMN_GAP
		nLongest = max(nContentWidth, len(SCRIPT_PICKER_HINT))
		return min(max(1, self.app.output.get_size().columns - 2), max(SCRIPT_PICKER_MIN_WIDTH,
			min(nLongest + SCRIPT_PICKER_PADDING, SCRIPT_PICKER_MAX_WIDTH)))

	def script_picker_height(self):
		"""Высота меню скриптов: рамка + заголовок + подсказка + ряды списка."""
		nRows = (len(self.scriptNames) + 1) // 2
		return min(SCRIPT_PICKER_HEIGHT, nRows + 4, max(1, self.app.output.get_size().rows - 2))

	def script_fragments(self):
		fragments = []
		nRows = (len(self.scriptNames) + 1) // 2
		nColWidths = [0, 0]
		for nIndex, sName in enumerate(self.scriptNames):
			nColWidths[nIndex % 2] = max(nColWidths[nIndex % 2], len(sName))
		for nRow in range(nRows):
			for nColumn in range(2):
				nIndex = nRow * 2 + nColumn
				if nIndex >= len(self.scriptNames):
					continue
				def on_mouse(event, nIndex=nIndex):
					if event.event_type == MouseEventType.MOUSE_UP:
						self.nScriptIndex = nIndex
						self.spawn(self.run_script(self.scriptNames[nIndex]))
				sStyle = "class:chat.highlight" if nIndex == self.nScriptIndex else ""
				sCell = self.scriptNames[nIndex].ljust(nColWidths[nColumn])
				if nColumn == 0 and nIndex + 1 < len(self.scriptNames):
					sCell += " " * SCRIPT_PICKER_COLUMN_GAP
				fragments.append((sStyle, sCell, on_mouse))
			if nRow < nRows - 1:
				fragments.append(("", "\n"))
		return fragments

	def show_script_picker(self):
		"""F9: меню скриптов из scripts/ рядом с приложением (имена без пути и .sh)."""
		if self.bImagePickerOpen or self.bFilePickerOpen or self.bThemePickerOpen:
			return
		if self.bScriptPickerOpen:
			self.close_script_picker()
			return
		scriptsDir = SCRIPTS_DIR
		if not scriptsDir.is_dir():
			self.set_status(f"Каталог скриптов не найден: {scriptsDir}")
			return
		self.scriptNames = sorted(
			path.stem for path in scriptsDir.glob("*.sh")
			if path.is_file() and not path.name.startswith("."))
		if not self.scriptNames:
			self.set_status(f"В каталоге {scriptsDir} нет .sh скриптов")
			return
		self.nScriptIndex = len(self.scriptNames) - 1
		self.bScriptPickerOpen = True
		self.app.layout.focus(self.scriptControl)
		self.app.invalidate()

	def close_script_picker(self):
		self.bScriptPickerOpen = False
		self.focus_composer()
		self.app.invalidate()

	def show_theme_picker(self):
		if self.bThemePickerOpen:
			self.close_theme_picker()
			return
		if not self.themeNames:
			self.set_status("Встроенные темы OpenCode не найдены")
			return
		self.nThemeIndex = self.themeNames.index(self.sTheme) if self.sTheme in self.themeNames else 0
		self.sThemeModeDraft = self.sThemeMode
		self.themePreviousWindow = self.app.layout.current_window
		self.bThemePickerOpen = True
		self.app.layout.focus(self.themeControl)
		self.app.invalidate()

	def close_theme_picker(self):
		self.bThemePickerOpen = False
		self.sThemeModeDraft = self.sThemeMode
		if self.themePreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.themePreviousWindow)
		else:
			self.focus_composer()
		self.themePreviousWindow = None
		self.app.invalidate()

	def focus_composer(self):
		if not self.bThemePickerOpen:
			self.app.layout.focus(self.composer)

	def move_theme_selection(self, nDelta):
		self.nThemeIndex = max(0, min(len(self.themeNames) - 1, self.nThemeIndex + nDelta))
		self.app.invalidate()

	def select_theme_mode(self, sMode):
		self.sThemeModeDraft = sMode
		self.app.invalidate()

	def theme_mode_fragments(self):
		fragments = []
		for sMode, sLabel in THEME_MODES.items():
			def on_mouse(event, sChoice=sMode):
				if event.event_type == MouseEventType.MOUSE_UP and event.button == MouseButton.LEFT:
					self.select_theme_mode(sChoice)
			sStyle = "class:chat.highlight" if sMode == self.sThemeModeDraft else "class:footer.key"
			fragments.append((sStyle, f" {sLabel} ", on_mouse))
			fragments.append(("", " "))
		return fragments

	def theme_fragments(self):
		fragments = []
		for nIndex, sName in enumerate(self.themeNames):
			def on_mouse(event, nRow=nIndex):
				if event.event_type == MouseEventType.SCROLL_UP:
					self.move_theme_selection(-1)
				elif event.event_type == MouseEventType.SCROLL_DOWN:
					self.move_theme_selection(1)
				elif event.event_type == MouseEventType.MOUSE_UP and event.button == MouseButton.LEFT:
					self.nThemeIndex = nRow
					self.apply_theme()
			sStyle = "class:chat.highlight" if nIndex == self.nThemeIndex else ""
			sMarker = "● " if sName == self.sTheme else "  "
			if nIndex > 0:
				fragments.append(("", "\n"))
			fragments.append((sStyle, sMarker + sName, on_mouse))
		return fragments

	def load_theme_config(self):
		"""Тема и режим из theme.conf каталога состояний; по умолчанию — opencode dark.

		Несуществующий или повреждённый файл, неизвестная тема или режим
		не считаются ошибкой: используется значение по умолчанию.
		"""
		sName, sMode = DEFAULT_THEME, "dark"
		if not self.sStateDir:
			return sName, sMode
		try:
			aValues = {}
			for sLine in (Path(self.sStateDir) / THEME_CONFIG_NAME).read_text(encoding="utf-8").splitlines():
				if "=" in sLine:
					sKey, sValue = sLine.split("=", 1)
					aValues[sKey.strip()] = sValue.strip()
		except OSError:
			return sName, sMode
		if aValues.get("theme") in self.themeNames:
			sName = aValues["theme"]
		if aValues.get("mode") in THEME_MODES:
			sMode = aValues["mode"]
		return sName, sMode

	def save_theme_config(self):
		"""Записать текущую тему и режим в theme.conf каталога состояний."""
		if not self.sStateDir:
			return
		oPath = Path(self.sStateDir) / THEME_CONFIG_NAME
		oTemp = oPath.with_name(oPath.name + ".tmp")
		try:
			oPath.parent.mkdir(parents=True, exist_ok=True)
			oTemp.write_text(f"theme={self.sTheme}\nmode={self.sThemeMode}\n", encoding="utf-8")
			os.chmod(oTemp, 0o600)
			os.replace(oTemp, oPath)
		except OSError:
			logging.getLogger(__name__).warning("Не удалось сохранить тему в %s", oPath)

	def apply_theme(self):
		sName = self.themeNames[self.nThemeIndex]
		try:
			self.themeStyle = theme_style(sName, self.sThemeModeDraft)
		except (OSError, ValueError) as error:
			self.close_theme_picker()
			self.set_status(f"Не удалось применить тему: {single_line(str(error))}")
			return
		self.sTheme = sName
		self.sThemeMode = self.sThemeModeDraft
		self.save_theme_config()
		self.close_theme_picker()
		# Цвет фона/текста терминала могли поменяться: сбрасываем кэш цветов и
		# перегенерированные миниатюры, иначе превью под старый фон станут
		# малозаметными после переключения темы (F7).
		if self.imageViewer is not None:
			self.imageViewer.thumbnailColors = None
			self.imageViewer.thumbnails.clear()
			if self.thumbnails:
				self.thumbnails.clear()           # снять старые превью с экрана (a=d)
				self.thumbnails.images.clear()    # base64-данные перерисуются под новую тему
				self.thumbnails.uploaded.clear()
				self.thumbnails.pending.clear()
				self.thumbnails.failed.clear()
				self.thumbnails.nLayoutVersion += 1
		self.set_status(f"Тема: {sName} · {THEME_MODES[self.sThemeMode]}")

	async def run_script(self, sName):
		"""Выполнить выбранный скрипт и вставить его вывод в поле ввода чата."""
		sPath = str(SCRIPTS_DIR / (sName + ".sh"))
		self.close_script_picker()
		self.set_status(f"Выполняю скрипт {sName}…")
		try:
			proc = await asyncio.create_subprocess_exec(
				sPath, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
		except Exception as error:
			self.set_status(f"Не удалось выполнить скрипт {sName}: {single_line(str(error))}")
			return
		try:
			sOut, sErr = await asyncio.wait_for(proc.communicate(), SCRIPT_TIMEOUT_SECONDS)
		except asyncio.TimeoutError:
			proc.kill()
			self.set_status(f"Скрипт {sName} не завершился за {SCRIPT_TIMEOUT_SECONDS} секунд")
			return
		if proc.returncode != 0:
			sErrText = sErr.decode("utf-8", errors="replace").strip()
			sStatus = f"Скрипт {sName} завершился с кодом {proc.returncode}"
			if sErrText:
				sStatus += ": " + single_line(sErrText)[:120]
			self.set_status(sStatus)
			return
		sResult = sOut.decode("utf-8", errors="replace").rstrip("\n")
		if not sResult:
			self.set_status(f"Скрипт {sName} выполнен, вывод пуст")
			return
		if self.chatId is None:
			self.set_status(f"Сначала выберите чат. Результат скрипта {sName} не вставлен")
			return
		if self.composer.text:
			sResult = "\n" + sResult
		self.composer.buffer.insert_text(sResult)
		self.app.invalidate()
		self.set_status(f"Результат скрипта {sName} вставлен в сообщение")

	def _collect_image_choices(self):
		"""Собрать список медиа-вложений открытого чата (пикер F2 и листание).

		Порядок совпадает с порядком кликабельных маркеров в истории; метки
		нужны только пикеру, листание использует сами вложения.
		"""
		self.imageChoices = []
		for message in self.messages.get(self.chatId, {}).values():
			for nIndex, image in enumerate(message.images):
				sKind = "видео" if image.kind == "video" else "картинка"
				sLabel = f"{len(self.imageChoices) + 1}. {format_message(message)[:5]} {single_line(message.sender)}: {single_line(message.text)[:70]} · {sKind} {nIndex + 1}"
				self.imageChoices.append(CAttachmentChoice(image, sLabel))
			for nIndex, file in enumerate(message.files):
				sLabel = f"{len(self.imageChoices) + 1}. {format_message(message)[:5]} {single_line(message.sender)}: {single_line(message.text)[:70]} · файл {nIndex + 1}"
				self.imageChoices.append(CAttachmentChoice(file, sLabel))

	def show_image_picker(self):
		if self.bFilePickerOpen or self.bThemePickerOpen:
			return
		if self.bImagePickerOpen:
			self.close_image_picker()
			return
		if self.bOpeningImage:
			return
		self._collect_image_choices()
		if not self.imageChoices:
			self.set_status("В загруженной истории этого чата нет вложений. F4: загрузить больше сообщений.")
			return
		self.nImageIndex = len(self.imageChoices) - 1
		self.bImagePickerOpen = True
		self.app.layout.focus(self.imageControl)
		self.app.invalidate()

	def close_image_picker(self):
		self.bImagePickerOpen = False
		self.focus_composer()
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

	async def open_link(self, sUrl):
		if not await asyncio.to_thread(webbrowser.open, sUrl, new=2):
			raise RuntimeError("Не удалось открыть ссылку в браузере")
		self.set_status("Ссылка открыта в браузере")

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

	async def toggle_online(self):
		"""F8: показать/скрыть статус «в сети» (только личный аккаунт)."""
		try:
			await self.backend.set_online(not self.bOnlineStatus)
		except NotImplementedError:
			self.set_status("Статус «в сети» переключается только в личном аккаунте.")
			return
		except Exception:
			logger.exception("Не удалось переключить статус «в сети»")
			self.set_status("Не удалось переключить статус «в сети». Проверьте соединение.")
			return
		self.bOnlineStatus = not self.bOnlineStatus
		self.set_status("Статус «в сети»: включён" if self.bOnlineStatus else "Статус «в сети»: выключен")

	def click_history_image(self, nIndex):
		for nStart, nEnd, image in self.imageRanges + self.thumbnailRanges:
			if nStart <= nIndex < nEnd:
				self.spawn(self.open_image(image))
				return True
		return False

	async def open_image(self, image=None):
		if self.bOpeningImage:
			return
		bEnlarged = image is not None
		choices = self.imageChoices
		if not bEnlarged:
			if not self.bImagePickerOpen or not self.imageChoices:
				return
		else:
			# История могла обновиться после открытия прошлого вложения.
			self._collect_image_choices()
			choices = self.imageChoices
			for nIndex, choice in enumerate(choices):
				if choice.attachment is image:
					self.nImageIndex = nIndex
					break
			else:
				# Вложение могло исчезнуть из истории между кликом и запуском задачи.
				choices = [CAttachmentChoice(image, "")]
				self.nImageIndex = 0
		self.close_image_picker()
		self.bOpeningImage = True
		viewOptions = {"bEnlarged": True} if bEnlarged else {}
		try:
			viewer = self._image_viewer()
			while True:
				image = choices[self.nImageIndex].attachment
				if image.kind == "file":
					await self.open_attachment(image)
					return
				if image.kind == "video":
					self.set_status("Получаю ссылку на видео…")
					sUrl = await self.backend.video_url(image)
					self.set_status("Загружаю видео для просмотра…")
					sWhere = await viewer.open_video(sUrl, image, **viewOptions)
					self.set_status(f"Видео открыто {sWhere}. Закройте плеер, чтобы продолжить.")
					return
				self.set_status("Картинка открыта поверх чата: ←/→ листать, щёлкните по ней или нажмите любую клавишу для закрытия.")
				nNav = await viewer.open(image, **viewOptions)
				# Коды выхода оверлея: 0 — закрыто, 1 — листать влево, 2 — вправо.
				if nNav == 1 and self.nImageIndex > 0:
					self.nImageIndex -= 1
				elif nNav == 2 and self.nImageIndex < len(choices) - 1:
					self.nImageIndex += 1
				else:
					return
		finally:
			self.bOpeningImage = False

	async def open_attachment(self, file):
		"""Скачать файловое вложение в папку загрузок."""
		viewer = self._image_viewer()
		self.set_status("Получаю ссылку на файл…")
		sUrl = await self.backend.file_url(file)
		self.set_status(f"Скачиваю {single_line(file.name)}…")
		pSaved = await viewer.download_file(sUrl, file.name)
		self.set_status(f"Файл сохранён: {pSaved}")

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

	async def watch_presence(self):
		"""Периодический опрос присутствия контактов в фоне (не блокирует UI).

		Основное обновление — push-события NOTIF_PRESENCE; опрос страхует
		пропущенные события (например, после переподключения).
		Первое срабатывание — сразу, чтобы список обновился без F5.
		"""
		while True:
			# Разовый сбой опроса (обрыв/глюк сети, временный сбой внутреннего
			# API и т.п.) не должен глушить фоновую задачу навсегда: логируем
			# с трассировкой и продолжаем следующий цикл. Сон вынесен из try,
			# чтобы штатная отмена задачи (CancelledError) всегда пробрасывалась
			# и задача завершалась корректно в finally.
			try:
				userIds = [chat.nContactId for chat in self.chats.values()
					if chat.nContactId is not None and not self.backend.is_bot(chat.nContactId)]
				if userIds:
					await self.backend.refresh_presence(userIds)
					self.app.invalidate()
			except Exception:
				logger.exception("Неожиданная ошибка опроса присутствия контактов")
			await asyncio.sleep(PRESENCE_POLL_SECONDS)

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

	def render_history(self, bScrollToEnd=False, bFollowNew=False):
		messages = self.messages.get(self.chatId, {})
		cell = self.thumbnails.cell_size() if self.thumbnails else None
		layout = build_history(
			messages.values(),
			column_width=lambda image: self.thumbnails.columns(image, cell) if self.thumbnails else 0,
			bThumbnails=bool(self.thumbnails),
			bLoading=self.chatId in self.loading,
			nThumbnailWidth=self.nThumbnailWidth,
			reactionSelector=self.reactionSelector)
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
			self.render_history(bNew, bFollowNew=True)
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
			# Заменяем список целиком: чаты, которых больше нет на сервере
			# (удалены/потерян доступ), убираем из сайдбара. Мерж через
			# .update() оставлял бы их навсегда, а open_chat по такому чату
			# падал бы с «Чат не найден».
			self.chats = {chat.id: chat for chat in chats}
			self.set_status(f"Чатов: {len(self.chats)} · Выберите чат слева")
			userIds = [chat.nContactId for chat in chats if chat.nContactId]
			if userIds:
				async def load_presence():
					await self.backend.refresh_presence(userIds)
					self.app.invalidate()
				self.spawn(load_presence())
		finally:
			self.bRefreshing = False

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
			self.reactionSelector = None
			self.replyTarget = None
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
				self.set_status("Готово · Enter: отправить сообщение")
		finally:
			self.loading.discard(chatId)
			if self.chatId == chatId:
				self.render_history(bScroll)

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
			replyTarget = self.replyTarget
			if attachments:
				await self.backend.send(chatId, sText, attachments=attachments, replyTo=replyTarget.id if replyTarget is not None else None)
			else:
				await self.backend.send(chatId, sText, replyTo=replyTarget.id if replyTarget is not None else None)
			self.attachmentDrafts[chatId] = [item for item in self.attachmentDrafts.get(chatId, []) if item not in attachments]
			if self.chatId == chatId:
				if replyTarget is not None:
					self.replyTarget = None
				self.render_history(True)
			if self.chatId == chatId and self.composer.text == sText:
				self.composer.buffer.reset()
			elif self.drafts.get(chatId) == sText:
				self.drafts[chatId] = ""
			self.set_status("Ответ отправлен" if replyTarget is not None else "Сообщение отправлено")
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
		# После переподключения история перезагружается заново с сервера —
		# это фактически новое открытие чата (self.ready сброшен в
		# connection_changed), поэтому корректно начать чтение со свежих
		# сообщений: явно указываем автопрокрутку вниз.
		if self.chatId in self.chats:
			await self.open_chat(self.chatId, bScrollToEnd=True)
		elif self.chats:
			await self.open_chat(next(iter(self.chats)), bScrollToEnd=True)

	async def run(self):
		self.errorTask = asyncio.create_task(self.watch_errors(get_error_revision()))
		self.presenceTask = asyncio.create_task(self.watch_presence())
		try:
			if hasattr(self.backend, "presenceCallback"):
				self.backend.presenceCallback = lambda userId: self.app.invalidate()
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
			if self.presenceTask:
				self.presenceTask.cancel()
				try:
					await self.presenceTask
				except asyncio.CancelledError:
					pass
				self.presenceTask = None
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
