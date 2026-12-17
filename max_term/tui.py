import asyncio
import base64
import logging
from collections import defaultdict, OrderedDict
from dataclasses import dataclass, replace
import importlib.metadata as _metadata

logger = logging.getLogger(__name__)

# Действующая версия приложения. Читаем из установленного пакета; если проект
# запущен из исходников без установки — подставляем актуальную литеральную.
# Версионирование: «номер года. номер месяца. день. номер по порядку» (ГГГГ.ММ.ДД.Н).
try:
	APP_VERSION = _metadata.version("max-term")
except _metadata.PackageNotFoundError:
	APP_VERSION = "2026.12.17.3"

# Заголовок попапа справки (F1) с выведенной версией приложения.
HELP_TITLE = f"Справка: горячие клавиши · v{APP_VERSION}"


# Частота фонового опроса присутствия контактов (страховка к push-событиям).
PRESENCE_POLL_SECONDS = 120


@dataclass
class CAttachmentChoice:
	"""Вариант пикера вложений: само вложение и строка-метка."""
	attachment: object
	label: str
from datetime import datetime, timezone
import os
import re
import shutil
from urllib.parse import urlsplit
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
# Расширения медиа, прикрепляемых как видео-сообщение (pymax Video), а не документ.
VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".mpg", ".mpeg", ".ogv", ".ts"})
# Единый максимум ширины центрированных попапов-списков (темы/справка/закреплённые),
# чтобы списки не прыгали по ширине между командами.
POPUP_MAX_WIDTH = 62
# Максимальная высота попапа справки (F1): чтобы он не растягивался на весь экран,
# когда список хоткеев длиннее окна (остальное доступно прокруткой ↑↓/PgUp/PgDn).
HELP_PICKER_MAX_HEIGHT = 24
# Минимальная высота попапа справки на маленьких терминалах (запас по краям).
HELP_PICKER_MIN_HEIGHT = 8
# Максимальная ширина пикера вложений (изображения/файлы) и скриптов: эти попапы
# содержат поля ввода и списки, на весь экран они растягиваться не должны.
ATTACH_PICKER_MAX_WIDTH = 80
THEME_MODES = {"dark": "Тёмная", "light": "Светлая"}
# Имя файла в каталоге состояний (--state-dir): последняя выбранная тема и режим.
THEME_CONFIG_NAME = "theme.conf"

# Единый список подсказок футера; каждый элемент кликабелен
# мышью (действие то же, что у клавиши — см. footer_click).
FOOTER_ITEMS = [
	("F1: справка", "help"),
	("F2: архив", "attachments"),
	("F3: панели", "panels"),
	("F4: 100 сообщений", "history"),
	("F5: обновить", "refresh"),
	("F6: файл", "file"),
	("F7: темы", "themes"),
	("F8: статус", "online"),
	("F9: скрипты", "scripts"),
	("F10: выход", "exit"),
	("F11: движ.", "reduce_motion"),
]

# Индексы в FOOTER_ITEMS, после которых футер разбивается на группы разделителем
# «|». Группы: «окно» (F1–F3), «контент/история» (F4–F6), «система» (F7–F11).
FOOTER_GROUP_AFTER = (2, 5)

# Краткая справка по хоткеям (показывается по F1): пары (клавиша, действие).
HELP_ROWS = (
	("F1", "Справка"),
	("F2", "Вложения открытого чата"),
	("F3", "Панели / раскладка окна"),
	("F4", "Загрузить 100 сообщений"),
	("F5", "Обновить чаты"),
	("F6", "Прикрепить файл"),
	("F7", "Темы"),
	("F8", "Статус «в сети»"),
	("F9", "Запустить скрипт"),
	("F10 / Ctrl+Q", "Выход"),
	("F11", "Меньше движения"),
	("", ""),
	("Enter", "Отправить / выбрать чат"),
	("Tab / Shift+Tab", "Переключить панель"),
	("Esc", "Назад / закрыть попап"),
	("Esc+Enter", "Новая строка в поле ввода"),
	("Ctrl+C", "Копировать выделенное / очистить ввод"),
	("Ctrl+V", "Вставить из буфера"),
	("Alt+C", "Копировать текст последнего сообщения"),
	("Esc+R", "Ответить на последнее сообщение"),
	("↑/↓", "Навигация (чаты, попапы)"),
	("PgUp/PgDn", "Пролистать историю"),
	("Home/End", "В начало / в конец истории"),
	("Alt+X", "Убрать последнее вложение"),
	("Alt+P", "Закреплённые сообщения"),
	("Alt+F", "Переслать последнее сообщение в чат"),
	("Alt+M", "Отметить прочитанным до последнего сообщения"),
	("Alt+E", "Редактировать последнее своё сообщение"),
	("Alt+G", "Создать группу"),
	("Alt+J", "Вступить по ссылке"),
	("Alt+I", "Пригласить в открытую группу"),
	("Alt+K", "Удалить участника из группы"),
	("Alt+S", "Отложить отправку"),
	("/", "Поиск чата"),
	("Ctrl+F", "Поиск по истории"),
	("Ctrl+N/P", "Следующее/предыдущее совпадение поиска"),
	("Ctrl+G", "Перейти к дате (ДД.ММ.ГГГГ)"),
	("Ctrl+S", "Сохранить копию вложения (в пикере F2)"),
)

# Палитра эмодзи для ввода в сообщение (кликабельная строка над композером).
# Расширена до 20 популярных эмодзи (задача 25): первые 10 — прежние, далее
# добавлены по мировой статистике популярности (crying, fire, hearts, sparkles…).
EMOJI_PICKER = ("🙂", "😀", "😂", "😉", "😍", "😢", "👍", "👎", "❤", "🎉",
	"😭", "🔥", "🥰", "😊", "🙏", "😅", "✨", "🤣", "💯", "😬")

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.clipboard import ClipboardData
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_focus
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.layout import ConditionalContainer, Dimension, Float, FloatContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.containers import ScrollOffsets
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
from .outgoing import CClipboard, COutgoingFile, COutgoingImages
from .images import image_format
from .logging_setup import get_log_path, get_error_revision, get_error_text
from .themes import DEFAULT_THEME, theme_names, theme_style
from .thumbnails import CThumbnailRenderer, THUMBNAIL_COLUMNS, THUMBNAIL_INDENT


ERROR_INDICATOR_SECONDS = 5
# Период опроса маркера ошибок (.error-файла). Раньше был жёсткий 0.25 с — избыточный
# I/O (stat файла) в критичной по энергии и событийной задаче; 1 с достаточно для
# индикатора ошибок.
ERROR_POLL_SECONDS = 1.0

# Сколько секунд показывать статус «Собеседник печатает…» до автосброса.
TYPING_TIMEOUT_SECONDS = 3.0

# Сколько секунд держать транзиентное сообщение статуса (flash) до авто-гашения.
STATUS_FLASH_SECONDS = 5.0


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
		search = [(nStart, nStop) for nStart, nStop in self.terminal.searchRanges if nStart < nEnd and nStop > nOffset]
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
				fragments.append((sStyle + (" class:reaction.own" if bOwn else "") + (" class:reply" if bReply else "") + (" class:pin" if bPin else "") + (" class:search.hit" if bSearch else "") + (" class:link" if (bLink or bShare) else ""), sDisplay))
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
		self.bChatFilterOpen = False
		self.bHistorySearchOpen = False
		self.bDateFilterOpen = False
		self.bAtHistoryEnd = True
		self.bPinnedPickerOpen = False
		self.nPinnedIndex = 0
		self.pinnedList = []
		self.bChromeVisible = True
		self.nLayoutMode = 0
		self.bErrorVisible = False
		self.sErrorText = ""
		self.errorTimer = None
		self.errorTask = None
		self.presenceTask = None
		self.chatId = None
		self.myUserId = None
		self.typingStatusTask = None   # фоновая задача сброса «печатает…»
		self.typingStatusGen = 0       # поколение: устаревший таймер не сбросит новее
		self.chats = OrderedDict()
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
		self.nFlashGeneration = 0
		self.bImagePickerOpen = False
		self.bFilePickerOpen = False
		self.bScriptPickerOpen = False
		self.bThemePickerOpen = False
		self.bHelpPickerOpen = False
		self.bChatPickerOpen = False
		self.bEditing = False
		self.editChatId = None
		self.editMessageId = None
		self.editClearedDraft = False
		self.chatPickPreviousWindow = None
		self.chatList = []
		self.nChatPickIndex = 0
		self.bCreateGroup = False
		self.createGroupDraft = ""
		self.bScheduleMode = False
		self.scheduleDraftText = ""
		self.bInvitePickerOpen = False
		self.inviteList = []
		self.nInviteIndex = 0
		self.invitePreviousWindow = None
		self.bJoinGroup = False
		self.joinGroupDraft = ""
		self.bRemovePickerOpen = False
		self.removeList = []
		self.nRemoveIndex = 0
		self.removePreviousWindow = None
		self.nHelpScroll = 0
		self.themeNames = theme_names()
		self.nThemeIndex = 0
		self.sTheme, self.sThemeMode, self.bReduceMotion, self.nLayoutMode = self.load_theme_config()
		self.bChromeVisible = self.nLayoutMode == 0
		self.sThemeModeDraft = self.sThemeMode
		try:
			self.themeStyle = theme_style(self.sTheme, self.sThemeMode)
		except (OSError, ValueError):
			self.themeStyle = None
		self.themePreviousWindow = None
		self.pickerPreviousWindow = None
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
		self.searchRanges = []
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
		self.sTransient = ""
		self.transientTimer = None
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
		self.chatFilter = TextArea(height=1, multiline=False, prompt="Найти чат: ",
			style="class:field", focus_on_click=True)
		self.historySearch = TextArea(height=1, multiline=False, prompt="/ ",
			style="class:field", focus_on_click=True)
		self.historySearch.buffer.on_text_changed += self.history_search_changed
		self.dateFilter = TextArea(height=1, multiline=False, prompt="Дата (ДД.ММ.ГГГГ): ",
			style="class:field", focus_on_click=True)
		self.history = TextArea(read_only=True, scrollbar=True, wrap_lines=True, focusable=True)
		self.history.control = CImageHistoryControl(self.history.buffer, self.click_history, CReactionProcessor(self), self.scroll_history)
		self.history.window.content = self.history.control
		self.history.window.right_margins = [CTransparentScrollbar(self.history.window)]
		self.chatControl = FormattedTextControl(self.chat_fragments, focusable=True, get_cursor_position=lambda: Point(0, self.highlighted_line()))
		# Скроллируемый сайдбар: строку выделения держим в видимой области через
		# позицию курсора (highlighted_line) и scroll_offsets с запасом по краям,
		# чтобы выделенный чат не прилипал к верхней/нижней кромке окна.
		self.chatWindow = Window(self.chatControl, wrap_lines=False, ignore_content_width=True,
			scroll_offsets=ScrollOffsets(top=1, bottom=1), always_hide_cursor=True)
		self.imageControl = FormattedTextControl(self.image_fragments, focusable=True, get_cursor_position=lambda: Point(0, self.nImageIndex))
		imagePicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Вложения открытого чата"), height=1, style="class:panel.title"),
					Window(FormattedTextControl("↑↓: выбрать · Enter: открыть в kitty · Esc: закрыть"), height=1),
					Window(self.imageControl, wrap_lines=False, ignore_content_width=True),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		filePicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Прикрепить изображение"), height=1, style="class:panel.title"),
					self.filePath,
					Window(FormattedTextControl("Enter: прикрепить · Tab: дополнить путь · Esc: отмена"), height=1),
					Window(FormattedTextControl(lambda: single_line(self.sStatus)), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.emojiControl = FormattedTextControl(self.emoji_fragments)
		self.emojiWindow = Window(self.emojiControl, height=1, wrap_lines=False)
		self.scriptControl = FormattedTextControl(self.script_fragments, focusable=True,
			get_cursor_position=lambda: Point(self.nScriptIndex % 2, self.nScriptIndex // 2))
		scriptPicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Скрипты"), height=1, style="class:panel.title"),
					Window(FormattedTextControl(SCRIPT_PICKER_HINT), height=1),
					Window(self.scriptControl, wrap_lines=False, ignore_content_width=True),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.themeControl = FormattedTextControl(self.theme_fragments, focusable=True,
			get_cursor_position=lambda: Point(0, self.nThemeIndex))
		# Рамка из пустых строк/колонок вокруг содержимого: безрамочный диалог
		# не прилипает к краям экрана.
		themePicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Темы OpenCode"), height=1, style="class:panel.title"),
					Window(FormattedTextControl(self.theme_mode_fragments), height=1),
					Window(FormattedTextControl("↑↓: тема · ←→: режим · Enter: применить"), height=1),
					Window(self.themeControl, wrap_lines=False, ignore_content_width=True),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.helpControl = FormattedTextControl(self.help_fragments, focusable=True)
		self.helpWindow = Window(self.helpControl, wrap_lines=False, ignore_content_width=True,
			scroll_offsets=ScrollOffsets(top=1, bottom=1), always_hide_cursor=True)
		helpPicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl(HELP_TITLE), height=1, style="class:panel.title"),
					self.helpWindow,
					Window(FormattedTextControl("F1 / Esc: закрыть · ↑↓/PgUp/PgDn: прокрутка"), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.pinnedControl = FormattedTextControl(self.pinned_fragments, focusable=True,
			get_cursor_position=lambda: Point(0, self.nPinnedIndex))
		pinnedPicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Закреплённые сообщения"), height=1, style="class:panel.title"),
					Window(self.pinnedControl, wrap_lines=False, ignore_content_width=True),
					Window(FormattedTextControl("↑↓: выбор · Enter: перейти · Esc: закрыть"), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.chatPickControl = FormattedTextControl(self.chat_pick_fragments, focusable=True,
			get_cursor_position=lambda: Point(0, self.nChatPickIndex))
		chatPicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Переслать последнее сообщение"), height=1, style="class:panel.title"),
					Window(self.chatPickControl, wrap_lines=False, ignore_content_width=True),
					Window(FormattedTextControl("↑↓: выбор · Enter: переслать · Esc: закрыть"), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.inviteControl = FormattedTextControl(self.invite_fragments, focusable=True,
			get_cursor_position=lambda: Point(0, self.nInviteIndex))
		invitePicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Пригласить в группу"), height=1, style="class:panel.title"),
					Window(self.inviteControl, wrap_lines=False, ignore_content_width=True),
					Window(FormattedTextControl("↑↓: выбор · Enter: пригласить · Esc: закрыть"), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.removeControl = FormattedTextControl(self.remove_fragments, focusable=True,
			get_cursor_position=lambda: Point(0, self.nRemoveIndex))
		removePicker = HSplit([
			Window(char="─", height=1, style="class:picker.border"),
			VSplit([
				Window(char="│", width=1, style="class:picker.border"),
				HSplit([
					Window(FormattedTextControl("Удалить участника"), height=1, style="class:panel.title"),
					Window(self.removeControl, wrap_lines=False, ignore_content_width=True),
					Window(FormattedTextControl("↑↓: выбор · Enter: удалить · Esc: закрыть"), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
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
					ConditionalContainer(self.chatFilter, filter=Condition(lambda: self.bChatFilterOpen)),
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
					ConditionalContainer(self.historySearch, filter=Condition(lambda: self.bHistorySearchOpen)),
					ConditionalContainer(self.dateFilter, filter=Condition(lambda: self.bDateFilterOpen)),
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
		self.newMessagesFloat = Float(right=2, bottom=2, height=1, width=lambda: self.new_messages_width(),
			content=ConditionalContainer(
				Window(FormattedTextControl(self.new_messages_fragments), height=1, style="class:new.messages"),
				filter=Condition(lambda: self.bAtHistoryEnd is False and self.chatId is not None)))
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
				ConditionalContainer(Window(FormattedTextControl(self.status_fragments), height=1,
					style="class:status"), filter=Condition(self.status_visible)),
				Window(FormattedTextControl(self.visible_footer_fragments),
					height=self.footer_height, wrap_lines=False),
			], style="class:footer"), filter=Condition(lambda: self.bChromeVisible)),
		]), floats=[Float(left=0, right=0, top=0, bottom=0, z_index=1,
			transparent=Condition(lambda: self.bReduceMotion),
			content=ConditionalContainer(Window(style="class:dim.overlay"),
				filter=Condition(lambda: self.any_modal_open()))),
			Float(width=lambda: min(ATTACH_PICKER_MAX_WIDTH, self.app.output.get_size().columns),
			top=2, bottom=2, z_index=2,
			content=ConditionalContainer(imagePicker, filter=Condition(lambda: self.bImagePickerOpen))),
			self.scriptFloat,
			self.clearFloat,
			self.newMessagesFloat,
			Float(width=lambda: min(ATTACH_PICKER_MAX_WIDTH, self.app.output.get_size().columns),
				top=2, height=6, z_index=2,
				content=ConditionalContainer(filePicker, filter=Condition(lambda: self.bFilePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.themeNames) + 5, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(themePicker, filter=Condition(lambda: self.bThemePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(HELP_ROWS) + 4, HELP_PICKER_MAX_HEIGHT,
					max(HELP_PICKER_MIN_HEIGHT, self.app.output.get_size().rows - 6)),
				z_index=3, content=ConditionalContainer(helpPicker, filter=Condition(lambda: self.bHelpPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.pinnedList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(pinnedPicker, filter=Condition(lambda: self.bPinnedPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.chatList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(chatPicker, filter=Condition(lambda: self.bChatPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.inviteList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(invitePicker, filter=Condition(lambda: self.bInvitePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.removeList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(removePicker, filter=Condition(lambda: self.bRemovePickerOpen))),
			Float(left=0, top=0, width=lambda: min(max(6, len(self.sErrorText) + 2), self.app.output.get_size().columns),
				height=1, z_index=100,
				content=ConditionalContainer(Window(FormattedTextControl(lambda: "⚠ " + single_line(self.sErrorText)),
					style="class:error.indicator", wrap_lines=False),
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
		for nIndex, sEmoji in enumerate(EMOJI_PICKER):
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

	def copy_message_text(self):
		"""Скопировать текст последнего сообщения открытого чата в буфер обмена."""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		messages = self.messages.get(self.chatId, {})
		if not messages:
			self.set_status("Нет сообщений для копирования: дождитесь истории")
			return
		message = max(messages.values(), key=lambda item: item.timestamp)
		sText = (message.text or "").strip()
		if not sText:
			self.set_status("У последнего сообщения нет текста для копирования")
			return
		self.copy_to_clipboard(sText)
		self.flash("Текст последнего сообщения скопирован")

	async def delete_message(self):
		"""Удалить последнее сообщение открытого чата (Alt+D).

		Своё сообщение удаляется «для всех», чужое — только «для себя».
		"""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		messages = self.messages.get(self.chatId, {})
		if not messages:
			self.set_status("Нет сообщений для удаления: дождитесь истории")
			return
		message = max(messages.values(), key=lambda item: item.timestamp)
		# «Для всех» допустимо только для своих (sender=="Вы"); чужое — «для себя».
		bForSelf = message.sender != "Вы"
		try:
			await self.backend.delete_message(message.chatId, message.id, bForSelf)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось удалить сообщение")
			self.set_status("Не удалось удалить сообщение. Проверьте соединение.")
			return
		# Убираем сообщение из локального кэша и перерисовываем историю.
		self.messages[message.chatId].pop(message.id, None)
		key = (message.chatId, message.id)
		self.seenMessages.pop(key, None)
		if self.replyTarget is not None and (self.replyTarget.chatId, self.replyTarget.id) == key:
			self.replyTarget = None
		self.render_history()
		self.app.invalidate()
		self.flash("Сообщение удалено" + (" (для себя)" if bForSelf else ""))

	async def mark_open_chat_read(self):
		"""Alt+M: отметить открытый чат прочитанным до последнего сообщения."""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		messages = self.messages.get(self.chatId, {})
		if not messages:
			self.set_status("Нет сообщений для отметки прочитанным")
			return
		message = max(messages.values(), key=lambda item: item.timestamp)
		try:
			await self.backend.mark_read(message.chatId, message.id)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось отметить прочитанным")
			self.set_status("Не удалось отметить прочитанным. Проверьте соединение.")
			return
		self.unread[message.chatId] = 0
		self.app.invalidate()
		self.flash("Отмечено прочитанным")

	def open_edit_mode(self):
		"""Alt+E: начать редактирование последнего своего сообщения открытого чата.

		Текст сообщения копируется в композер и включается режим редактирования;
		Enter сохранит изменения, Esc отменит и вернёт прежний черновик.
		"""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		messages = self.messages.get(self.chatId, {})
		if not messages:
			self.set_status("Нет сообщений для редактирования")
			return
		message = max(messages.values(), key=lambda item: item.timestamp)
		if message.sender != "Вы":
			self.set_status("Редактировать можно только своё сообщение")
			return
		# Сохраняем текущий черновик, чтобы вернуть его при отмене.
		self.editClearedDraft = self.composer.text
		self.composer.buffer.reset()
		self.composer.buffer.insert_text(message.text or "")
		self.bEditing = True
		self.editChatId = message.chatId
		self.editMessageId = message.id
		self.app.invalidate()
		self.set_status("Редактирование: Enter — сохранить · Esc — отменить")

	async def edit_current_message(self):
		"""Enter в режиме редактирования: сохранить изменения последнего своего сообщения."""
		chatId = self.editChatId
		messageId = self.editMessageId
		sText = self.composer.text
		if not sText.strip():
			self.set_status("Нельзя оставить сообщение пустым")
			return
		try:
			await self.backend.edit_message(chatId, messageId, sText)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось отредактировать сообщение")
			self.set_status("Не удалось отредактировать сообщение. Проверьте соединение.")
			return
		# Обновляем текст сообщения в локальном кэше и сбрасываем режим.
		message = self.messages.get(chatId, {}).get(messageId)
		if message is not None:
			message.text = sText
		self.bEditing = False
		self.editChatId = None
		self.editMessageId = None
		self.editClearedDraft = ""
		self.composer.buffer.reset()
		self.render_history()
		self.app.invalidate()
		self.flash("Сообщение изменено")

	def cancel_edit_mode(self):
		"""Esc в режиме редактирования: отменить и вернуть прежний черновик композера."""
		sDraft = self.editClearedDraft
		self.bEditing = False
		self.editChatId = None
		self.editMessageId = None
		self.editClearedDraft = ""
		# Всегда сбрасываем композер: в нём сейчас текст редактируемого сообщения,
		# а в editClearedDraft лежит черновик пользователя на момент входа в режим
		# (пустой — если черновика не было, тогда композер просто очищается).
		self.composer.buffer.reset()
		if sDraft:
			self.composer.buffer.insert_text(sDraft)
		self.app.invalidate()
		self.set_status("Редактирование отменено")

	def open_create_group(self):
		"""Alt+G: начать ввод названия новой группы в композере."""
		if self.bCreateGroup:
			self.cancel_create_group()
			return
		self.createGroupDraft = self.composer.text
		self.composer.buffer.reset()
		self.bCreateGroup = True
		self.app.layout.focus(self.composer)
		self.app.invalidate()
		self.set_status("Название группы: Enter — создать · Esc — отменить")

	def cancel_create_group(self):
		"""Esc в режиме создания группы: вернуть прежний черновик композера."""
		self.bCreateGroup = False
		self.composer.buffer.reset()
		if self.createGroupDraft:
			self.composer.buffer.insert_text(self.createGroupDraft)
		self.createGroupDraft = ""
		self.app.invalidate()
		self.set_status("Создание группы отменено")

	async def commit_create_group(self):
		"""Enter в режиме создания группы: создать группу и открыть её."""
		sName = self.composer.text.strip()
		if not sName:
			self.set_status("Укажите название группы")
			return
		self.bCreateGroup = False
		self.createGroupDraft = ""
		self.composer.buffer.reset()
		self.set_status("Создаю группу…")
		try:
			nChatId = await self.backend.create_group(sName)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось создать группу")
			self.set_status("Не удалось создать группу. Проверьте соединение.")
			return
		await self.refresh_chats()
		if nChatId in self.chats:
			self.spawn(self.open_chat(nChatId))
		self.flash(f"Группа «{single_line(sName)}» создана")

	async def show_invite_picker(self):
		"""Alt+I: открыть пикер контактов для приглашения в открытую группу."""
		if self.chatId is None:
			self.set_status("Сначала откройте группу")
			return
		if self.bInvitePickerOpen:
			self.close_invite_picker()
			return
		try:
			self.inviteList = await self.backend.contacts()
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		if not self.inviteList:
			self.set_status("Нет доступных контактов для приглашения")
			return
		self.nInviteIndex = 0
		self.bInvitePickerOpen = True
		self.invitePreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.inviteControl)
		self.app.invalidate()

	def close_invite_picker(self):
		"""Esc/Alt+I: закрыть пикер контактов."""
		self.bInvitePickerOpen = False
		if self.invitePreviousWindow in walk(self.app.layout.container):
			self.app.layout.focus(self.invitePreviousWindow)
		self.invitePreviousWindow = None
		self.app.invalidate()

	def move_invite_selection(self, nDelta):
		self.nInviteIndex = max(0, min(len(self.inviteList) - 1, self.nInviteIndex + nDelta))

	def invite_fragments(self):
		"""Список контактов для приглашения (пикер Alt+I): выделение текущей строки."""
		fragments = []
		for nIndex, (nUserId, sName) in enumerate(self.inviteList):
			def on_mouse(event, nRow=nIndex):
				if event.event_type == MouseEventType.SCROLL_UP:
					self.move_invite_selection(-1)
				elif event.event_type == MouseEventType.SCROLL_DOWN:
					self.move_invite_selection(1)
				elif event.event_type == MouseEventType.MOUSE_UP and event.button == MouseButton.LEFT:
					self.nInviteIndex = nRow
					self.spawn(self.invite_selected())
			sStyle = "class:chat.highlight" if nIndex == self.nInviteIndex else ""
			if nIndex > 0:
				fragments.append(("", "\n"))
			sRowText = f" {sName}"
			fragments.append((sStyle, sRowText, on_mouse))
		return fragments

	async def invite_selected(self):
		"""Enter в пикере контактов: пригласить выбранного пользователя в группу."""
		chatId = self.chatId
		if not self.inviteList or chatId is None:
			self.close_invite_picker()
			return
		nUserId, sName = self.inviteList[self.nInviteIndex]
		self.close_invite_picker()
		self.set_status("Приглашаю…")
		try:
			await self.backend.invite_users(chatId, [nUserId])
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось пригласить участника")
			self.set_status("Не удалось пригласить участника. Проверьте соединение.")
			return
		self.flash(f"Приглашён {single_line(sName)}")

	def open_join_group(self):
		"""Alt+J: начать ввод ссылки-приглашения для вступления в группу/канал."""
		if self.bJoinGroup:
			self.cancel_join_group()
			return
		self.joinGroupDraft = self.composer.text
		self.composer.buffer.reset()
		self.bJoinGroup = True
		self.app.layout.focus(self.composer)
		self.app.invalidate()
		self.set_status("Ссылка-приглашение: Enter — вступить · Esc — отменить")

	def cancel_join_group(self):
		"""Esc в режиме вступления: вернуть прежний черновик композера."""
		self.bJoinGroup = False
		self.composer.buffer.reset()
		if self.joinGroupDraft:
			self.composer.buffer.insert_text(self.joinGroupDraft)
		self.joinGroupDraft = ""
		self.app.invalidate()
		self.set_status("Вступление отменено")

	async def commit_join_group(self):
		"""Enter в режиме вступления: вступить в группу/канал по ссылке."""
		sLink = self.composer.text.strip()
		if not sLink:
			self.set_status("Укажите ссылку-приглашение")
			return
		self.bJoinGroup = False
		self.joinGroupDraft = ""
		self.composer.buffer.reset()
		self.set_status("Вступаю…")
		try:
			nChatId = await self.backend.join_group(sLink)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось вступить по ссылке")
			self.set_status("Не удалось вступить по ссылке. Проверьте ссылку и соединение.")
			return
		await self.refresh_chats()
		if nChatId in self.chats:
			self.spawn(self.open_chat(nChatId))
		self.flash("Вы вступили в группу/канал")

	async def show_remove_picker(self):
		"""Alt+K: открыть пикер участников открытой группы для удаления."""
		if self.chatId is None:
			self.set_status("Сначала откройте группу")
			return
		if self.bRemovePickerOpen:
			self.close_remove_picker()
			return
		try:
			members = await self.backend.get_members(self.chatId)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		# Не предлагаем удалить самого себя; оставляем только человека-участников.
		self.removeList = [(nUserId, sName) for nUserId, sName in members
			if nUserId != self.myUserId]
		if not self.removeList:
			self.set_status("Нет доступных участников для удаления")
			return
		self.nRemoveIndex = 0
		self.bRemovePickerOpen = True
		self.removePreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.removeControl)
		self.app.invalidate()

	def close_remove_picker(self):
		"""Esc/Alt+K: закрыть пикер участников."""
		self.bRemovePickerOpen = False
		if self.removePreviousWindow in walk(self.app.layout.container):
			self.app.layout.focus(self.removePreviousWindow)
		self.removePreviousWindow = None
		self.app.invalidate()

	def move_remove_selection(self, nDelta):
		self.nRemoveIndex = max(0, min(len(self.removeList) - 1, self.nRemoveIndex + nDelta))

	def remove_fragments(self):
		"""Список участников (пикер Alt+K): выделение текущей строки."""
		fragments = []
		for nIndex, (nUserId, sName) in enumerate(self.removeList):
			def on_mouse(event, nRow=nIndex):
				if event.event_type == MouseEventType.SCROLL_UP:
					self.move_remove_selection(-1)
				elif event.event_type == MouseEventType.SCROLL_DOWN:
					self.move_remove_selection(1)
				elif event.event_type == MouseEventType.MOUSE_UP and event.button == MouseButton.LEFT:
					self.nRemoveIndex = nRow
					self.spawn(self.remove_selected())
			sStyle = "class:chat.highlight" if nIndex == self.nRemoveIndex else ""
			if nIndex > 0:
				fragments.append(("", "\n"))
			fragments.append((sStyle, f" {sName}", on_mouse))
		return fragments

	async def remove_selected(self):
		"""Enter в пикере участников: удалить выбранного из открытой группы."""
		chatId = self.chatId
		if not self.removeList or chatId is None:
			self.close_remove_picker()
			return
		nUserId, sName = self.removeList[self.nRemoveIndex]
		self.close_remove_picker()
		self.set_status("Удаляю…")
		try:
			await self.backend.remove_users(chatId, [nUserId])
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось удалить участника")
			self.set_status("Не удалось удалить участника. Проверьте соединение.")
			return
		self.flash(f"Участник {single_line(sName)} удалён")

	def open_schedule_mode(self):
		"""Alt+S: отложить отправку черновика композера на N минут."""
		if self.bScheduleMode:
			self.cancel_schedule_mode()
			return
		if not self.composer.text.strip():
			self.set_status("Сначала напечатайте сообщение")
			return
		if self.chatId is None or self.chatId not in self.ready:
			self.set_status("Выберите чат и дождитесь загрузки истории")
			return
		self.scheduleDraftText = self.composer.text
		self.composer.buffer.reset()
		self.bScheduleMode = True
		self.app.layout.focus(self.composer)
		self.app.invalidate()
		self.set_status("Задержка (минут): Enter: отправить отложенно · Esc: отмена")

	def cancel_schedule_mode(self):
		"""Esc в режиме отложенной отправки: вернуть черновик."""
		self.bScheduleMode = False
		self.composer.buffer.reset()
		if self.scheduleDraftText:
			self.composer.buffer.insert_text(self.scheduleDraftText)
		self.scheduleDraftText = ""
		self.app.invalidate()
		self.set_status("Отложенная отправка отменена")

	async def commit_schedule(self):
		"""Enter в режиме отложенной отправки: запланировать отправку черновика."""
		from datetime import timedelta
		chatId = self.chatId
		sText = self.scheduleDraftText
		sMinutes = self.composer.text.strip()
		self.bScheduleMode = False
		self.scheduleDraftText = ""
		self.composer.buffer.reset()
		if chatId is None or chatId not in self.ready:
			self.set_status("Выберите чат и дождитесь загрузки истории")
			return
		nMinutes = 0
		if sMinutes:
			try:
				nMinutes = int(sMinutes)
			except ValueError:
				self.set_status("Задержка должна быть целым числом минут")
				return
			if nMinutes <= 0:
				self.set_status("Задержка должна быть больше нуля минут")
				return
		self.flash(f"Отложено на {nMinutes} мин." if nMinutes else "Сообщение отправлено")
		sendAt = timedelta(minutes=nMinutes) if nMinutes else None
		try:
			await self.backend.send(chatId, sText, sendAt=sendAt)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось отправить отложенно")
			self.set_status("Не удалось отправить отложенно. Проверьте соединение.")

	def chat_pick_fragments(self):
		"""Список чатов для пересылки (пикер Alt+F): выделение текущей строки."""
		fragments = []
		for nIndex, chat in enumerate(self.chatList):
			def on_mouse(event, nRow=nIndex):
				if event.event_type == MouseEventType.SCROLL_UP:
					self.move_chat_pick_selection(-1)
				elif event.event_type == MouseEventType.SCROLL_DOWN:
					self.move_chat_pick_selection(1)
				elif event.event_type == MouseEventType.MOUSE_UP and event.button == MouseButton.LEFT:
					self.nChatPickIndex = nRow
					self.choose_forward_target()
			sStyle = "class:chat.highlight" if nIndex == self.nChatPickIndex else ""
			if nIndex > 0:
				fragments.append(("", "\n"))
			fragments.append((sStyle, single_line(chat.title), on_mouse))
		return fragments

	def show_forward_picker(self):
		"""Открыть пикер выбора целевого чата для пересылки последнего сообщения."""
		if self.bChatPickerOpen:
			self.close_forward_picker()
			return
		if not self.chats:
			self.set_status("Нет чатов для пересылки")
			return
		self.chatList = list(self.chats.values())
		self.nChatPickIndex = 0
		self.bChatPickerOpen = True
		self.chatPickPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.chatPickControl)
		self.app.invalidate()

	def close_forward_picker(self):
		"""Закрыть пикер пересылки и вернуть фокус."""
		self.bChatPickerOpen = False
		if getattr(self, "chatPickPreviousWindow", None) in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.chatPickPreviousWindow)
		else:
			self.focus_composer()
		self.app.invalidate()

	def move_chat_pick_selection(self, nDelta):
		self.nChatPickIndex = max(0, min(len(self.chatList) - 1, self.nChatPickIndex + nDelta))
		self.app.invalidate()

	def choose_forward_target(self):
		"""Enter в пикере: переслать последнее сообщение открытого чата в выбранный чат."""
		if not self.chatList:
			self.close_forward_picker()
			return
		target = self.chatList[self.nChatPickIndex]
		self.spawn(self.forward_to_chat(target))

	async def forward_last_message(self):
		"""Alt+F: открыть пикер целевого чата для пересылки последнего сообщения."""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		messages = self.messages.get(self.chatId, {})
		if not messages:
			self.set_status("Нет сообщений для пересылки: дождитесь истории")
			return
		if not self.chats:
			self.set_status("Нет чатов для пересылки")
			return
		self.show_forward_picker()

	async def forward_to_chat(self, targetChat):
		"""Переслать последнее сообщение открытого чата в выбранный целевой чат."""
		self.close_forward_picker()
		messages = self.messages.get(self.chatId, {})
		if not messages:
			self.set_status("Нет сообщений для пересылки: дождитесь истории")
			return
		message = max(messages.values(), key=lambda item: item.timestamp)
		sName = single_line(getattr(targetChat, "title", "") or "")
		try:
			await self.backend.forward_message(message.chatId, message.id, targetChat.id)
		except NotImplementedError as error:
			self.set_status(single_line(error))
			return
		except ValueError as error:
			self.set_status(single_line(error))
			return
		except Exception:
			logger.exception("Не удалось переслать сообщение")
			self.set_status("Не удалось переслать сообщение. Проверьте соединение.")
			return
		self.flash(f"Сообщение перенесено в чат {sName}")
		self.app.invalidate()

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

	def any_modal_open(self):
		return (self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen
			or self.bThemePickerOpen or self.bHelpPickerOpen or self.bPinnedPickerOpen
			or self.bChatPickerOpen or self.bInvitePickerOpen or self.bRemovePickerOpen)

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
		sFilter = self.chatFilter.text.strip().lower()
		if sFilter:
			return [chat for chat in self.chats.values()
				if sFilter in chat.title.lower() or (chat.nContactId is not None
					and sFilter in str(chat.nContactId))]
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

	def new_messages_fragments(self):
		"""Плашка «↓ Новые сообщения»: появляется, когда история прокручена вверх от конца."""
		def on_mouse(event):
			if event.event_type == MouseEventType.MOUSE_UP:
				self.scroll_to_latest()
		return [("class:new.messages", " ↓ Новые сообщения — Enter/клик ", on_mouse)]

	def new_messages_width(self):
		"""Ширина плашки «↓ Новые сообщения» в колонках."""
		return len(" ↓ Новые сообщения — Enter/клик ") + 1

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

	def _footer_label(self, sAction):
		"""Контекстно-зависимая подпись кнопки футера.

		F3 показывает текущий режим раскладки, F11 — включён/выключен ли режим
		«меньше движения»; для остальных действий подпись статична (FOOTER_ITEMS).
		"""
		if sAction == "panels":
			return ("F3: панели", "F3: без чатов", "F3: только ввод")[self.nLayoutMode % 3]
		if sAction == "reduce_motion":
			return "F11: без миганий" if self.bReduceMotion else "F11: движ."
		return next((sLabel for sLabel, sAction2 in FOOTER_ITEMS if sAction2 == sAction), sAction)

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
		else:
			# Постоянный индикатор состояния «в сети»: при выключенном режиме
			# показываем приглушённый «авто», чтобы состояние не пропадало.
			buttons.append(("class:footer.key", " ○ Авто ", self.footer_click("online")))
		buttons.extend(("class:footer.key", " " + self._footer_label(sAction) + " ", self.footer_click(sAction))
			for sLabel, sAction in FOOTER_ITEMS)
		# Вставляем приглушённые разделители «|» между логическими группами клавиш.
		# Индексы FOOTER_GROUP_AFTER заданы по FOOTER_ITEMS; в buttons перед ними
		# стоит кнопка статуса, поэтому сдвиг на +2.
		for nBoundary in sorted(FOOTER_GROUP_AFTER, reverse=True):
			buttons.insert(nBoundary + 2, ("class:footer.sep", " | "))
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

	def pending_media_status(self):
		"""Индикатор фоновой нагрузки вложений: строка или None, когда нечего показать."""
		if self.thumbnails and self.thumbnails.pending:
			return f"Загрузка вложений… ({len(self.thumbnails.pending)})"
		return None

	def background_status(self):
		"""Невытесняющий индикатор фоновых задач (суффикс поверх основного статуса).

		Основной статус (set_status) перезаписывается пользовательскими действиями,
		а фоновые операции — загрузка вложений/истории, отправка, обновление — не
		должны теряться: показываются как постоянный суффикс.
		"""
		parts = []
		sPending = self.pending_media_status()
		if sPending:
			parts.append(sPending)
		if getattr(self, "loading", None):
			parts.append(f"Загрузка истории… ({len(self.loading)})")
		if getattr(self, "bSending", False):
			parts.append("Отправка…")
		if getattr(self, "bRefreshing", False):
			parts.append("Обновление…")
		return " · ".join(parts) or None

	def _truncate(self, sText, nWidth):
		"""Обрезает строку до nWidth колонок, добавляя «…» вместо жёсткого обрыва."""
		if nWidth <= 0:
			return ""
		if len(sText) <= nWidth:
			return sText
		if nWidth == 1:
			return "…"
		return sText[: nWidth - 1] + "…"

	def total_unread(self):
		"""Суммарное число непрочитанных сообщений по всем чатам."""
		return sum(self.unread.values())

	def status_fragments(self):
		"""Статусная строка: глобальный счётчик непрочитанных + транзиентное/основное
		сообщение + невытесняющий индикатор фоновых задач. Текст усекается по ширине
		терминала «…» вместо обрыва; индикатор фоновых задач сохраняется приоритетнее
		хвоста основного сообщения."""
		sMsg = self.sTransient if self.sTransient else self.sStatus
		sBackground = self.background_status()
		nWidth = self.app.output.get_size().columns
		nUnread = self.total_unread()
		# Глобальный счётчик непрочитанных — короткий приоритетный префикс.
		sBadge = f"🔵{nUnread} " if nUnread else ""
		nMain = max(12, nWidth - 1 - len(sBadge) - (len(sBackground) + 3 if sBackground else 0))
		fragments = [("class:status.unread", sBadge)] if sBadge else []
		fragments.append(("", " " + self._truncate(single_line(sMsg), nMain)))
		if sBackground:
			fragments.append(("class:status.loading", " · " + sBackground))
		return fragments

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
			elif sAction == "help":
				self.toggle_help()
			elif sAction == "reduce_motion":
				self.toggle_reduce_motion()
			elif sAction == "exit":
				self.app.exit()
		return on_mouse

	def toggle_layout_mode(self):
		"""F3/клик «F3: панели»: цикл раскладок (всё видно, …, хром скрыт)."""
		self.nLayoutMode = (self.nLayoutMode + 1) % 3
		self.bChromeVisible = self.nLayoutMode == 0
		self.save_theme_config()
		self.app.invalidate()

	def chat_title(self):
		chat = self.chats.get(self.chatId)
		return single_line(chat.title) if chat else "Выберите чат слева"

	def focus_marker(self, oTarget):
		"""Глиф перед заголовком панели, если она сейчас в фокусе (индикатор фокусной панели)."""
		return "▸ " if self.app.layout.has_focus(oTarget) else ""

	def chat_title_fragments(self):
		"""Название чата с линией-разделителем до края панели."""
		sTitle = self.focus_marker(self.history) + self.chat_title() + " "
		nWidth = self.app.output.get_size().columns
		nContent = nWidth - max(8, nWidth // 5) - 2
		return [("", sTitle, self.toggle_chats), ("", "─" * max(0, nContent - len(sTitle)))]

	def sidebar_title_fragments(self):
		"""Заголовок списка чатов с линией-разделителем до края панели."""
		sTitle = self.focus_marker(self.chatWindow) + "Чаты "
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
		sTitle = self.focus_marker(self.composer) + "Сообщение "
		sHint = " Enter: отправить · Esc+Enter: новая строка"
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

		@bindings.add("f11")
		def toggle_reduce_motion(event):
			self.toggle_reduce_motion()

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
			if self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen or self.bThemePickerOpen or self.bChatPickerOpen or self.bInvitePickerOpen or self.bRemovePickerOpen:
				return
			# Цикл панелей: композер → сайдбар → история → композер.
			if event.app.layout.has_focus(self.composer):
				self.show_chats()
				event.app.layout.focus(self.chatWindow)
			elif event.app.layout.has_focus(self.chatWindow):
				event.app.layout.focus(self.history)
			else:
				event.app.layout.focus(self.composer)

		@bindings.add("s-tab")
		def previous_panel(event):
			next_panel(event)

		@bindings.add("escape")
		def focus_chats(event):
			if self.bHelpPickerOpen:
				self.close_help()
				return
			if self.bThemePickerOpen:
				self.close_theme_picker()
				return
			if self.bChatPickerOpen:
				self.close_forward_picker()
				return
			if self.bInvitePickerOpen:
				self.close_invite_picker()
				return
			if self.bCreateGroup:
				self.cancel_create_group()
				return
			if self.bJoinGroup:
				self.cancel_join_group()
				return
			if self.bScheduleMode:
				self.cancel_schedule_mode()
				return
			if self.bEditing:
				self.cancel_edit_mode()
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
			if self.bPinnedPickerOpen and self.app.layout.has_focus(self.pinnedControl):
				self.close_pinned_picker()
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

		@bindings.add("/", filter=has_focus(self.chatControl))
		@bindings.add("c-f", filter=has_focus(self.chatControl))
		def open_chat_filter(event):
			self.open_chat_filter()

		@bindings.add("enter", filter=has_focus(self.chatFilter))
		def apply_chat_filter(event):
			self.apply_chat_filter()

		@bindings.add("escape", filter=has_focus(self.chatFilter))
		def clear_chat_filter(event):
			self.clear_chat_filter()

		@bindings.add("<any>", filter=has_focus(self.chatControl))
		def quick_filter_chats(event):
			# Авто-quick-filter как в fzf/ranger: печать символа на списке чатов
			# открывает фильтр и вставляет этот символ. Enter/Esc/стрелки/«/»
			# перехватываются своими более специфичными биндингами выше и сюда
			# не доходят, поэтому управляющие клавиши здесь не обрабатываем.
			keys = getattr(event, "key_sequence", None)
			if not keys:
				return
			s = keys[-1].key
			if len(s) != 1 or not s.isprintable():
				return
			if not self.bChatFilterOpen:
				self.bChatFilterOpen = True
				self.app.layout.focus(self.chatFilter)
				self.nHighlighted = 0
			self.chatFilter.buffer.insert_text(s)
			self.app.invalidate()

		@bindings.add("/", filter=has_focus(self.history))
		@bindings.add("c-f", filter=has_focus(self.history))
		def open_history_search(event):
			self.open_history_search()

		@bindings.add("enter", filter=has_focus(self.historySearch))
		@bindings.add("escape", filter=has_focus(self.historySearch))
		def close_history_search(event):
			self.close_history_search()

		@bindings.add("c-n", filter=has_focus(self.historySearch))
		def search_next_match(event):
			self.goto_search_match(1)

		@bindings.add("c-p", filter=has_focus(self.historySearch))
		def search_prev_match(event):
			self.goto_search_match(-1)

		@bindings.add("c-g")
		def open_date_goto(event):
			self.open_date_filter()

		@bindings.add("enter", filter=has_focus(self.dateFilter))
		def apply_date(event):
			self.spawn(self.goto_date())

		@bindings.add("escape", filter=has_focus(self.dateFilter))
		def cancel_date(event):
			self.close_date_filter()

		@bindings.add("enter", filter=has_focus(self.composer) | has_focus(self.history))
		def send(event):
			self._enter_send_or_scroll(event)

		@bindings.add("escape", "enter", filter=has_focus(self.composer))
		def newline(event):
			self.composer.buffer.insert_text("\n")

		@bindings.add("escape", "[", "9", "9", ";", "6", "u")
		@bindings.add("escape", "[", "6", "7", ";", "6", "u")
		@bindings.add("escape", "[", "2", "7", ";", "6", ";", "9", "9", "~")
		def copy_text(event):
			self.copy_selection()

		@bindings.add("escape", "c")
		def copy_last_message_text(event):
			self.copy_message_text()

		@bindings.add("escape", "d")
		def delete_last_message(event):
			self.spawn(self.delete_message())

		@bindings.add("escape", "f")
		def forward_last_message(event):
			self.spawn(self.forward_last_message())

		@bindings.add("escape", "m")
		def mark_open_chat_read(event):
			self.spawn(self.mark_open_chat_read())

		@bindings.add("escape", "e")
		def edit_last_message(event):
			self.open_edit_mode()

		@bindings.add("escape", "g")
		def create_group(event):
			self.open_create_group()

		@bindings.add("escape", "j")
		def join_group(event):
			self.open_join_group()

		@bindings.add("escape", "i")
		def invite_user(event):
			self.spawn(self.show_invite_picker())

		@bindings.add("escape", "k")
		def remove_member(event):
			self.spawn(self.show_remove_picker())

		@bindings.add("escape", "s")
		def schedule_send(event):
			self.open_schedule_mode()

		@bindings.add("c-c")
		def clear_input(event):
			if event.app.current_buffer.selection_state is not None:
				self.copy_selection()
				return
			if self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen or self.bThemePickerOpen or self.bChatPickerOpen or self.bInvitePickerOpen or self.bRemovePickerOpen:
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

		@bindings.add("f1")
		def show_help(event):
			self.toggle_help()

		@bindings.add("escape", "x", filter=has_focus(self.composer))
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

		@bindings.add("escape", filter=has_focus(self.scriptControl))
		def close_script_on_escape(event):
			self.close_script_picker()

		@bindings.add("escape", filter=has_focus(self.helpControl))
		def close_help_on_escape(event):
			self.close_help()

		@bindings.add("up", filter=has_focus(self.helpControl))
		def help_scroll_up(event):
			self.scroll_help(-1)

		@bindings.add("down", filter=has_focus(self.helpControl))
		def help_scroll_down(event):
			self.scroll_help(1)

		@bindings.add("pageup", filter=has_focus(self.helpControl))
		def help_scroll_page_up(event):
			self.scroll_help(-max(1, self.help_picker_content_height()))

		@bindings.add("pagedown", filter=has_focus(self.helpControl))
		def help_scroll_page_down(event):
			self.scroll_help(max(1, self.help_picker_content_height()))

		@bindings.add("escape", "p")
		def open_pinned_picker(event):
			self.show_pinned_picker()

		@bindings.add("up", filter=has_focus(self.pinnedControl))
		def previous_pinned(event):
			self.move_pinned_selection(-1)

		@bindings.add("down", filter=has_focus(self.pinnedControl))
		def next_pinned(event):
			self.move_pinned_selection(1)

		@bindings.add("enter", filter=has_focus(self.pinnedControl))
		def choose_pinned(event):
			self.apply_pinned()

		@bindings.add("escape", filter=has_focus(self.pinnedControl))
		def close_pinned_on_escape(event):
			self.close_pinned_picker()

		@bindings.add("up", filter=has_focus(self.chatPickControl))
		def previous_forward_chat(event):
			self.move_chat_pick_selection(-1)

		@bindings.add("down", filter=has_focus(self.chatPickControl))
		def next_forward_chat(event):
			self.move_chat_pick_selection(1)

		@bindings.add("enter", filter=has_focus(self.chatPickControl))
		def choose_forward_chat(event):
			self.choose_forward_target()

		@bindings.add("escape", filter=has_focus(self.chatPickControl))
		def close_forward_on_escape(event):
			self.close_forward_picker()

		@bindings.add("up", filter=has_focus(self.inviteControl))
		def previous_invite_contact(event):
			self.move_invite_selection(-1)

		@bindings.add("down", filter=has_focus(self.inviteControl))
		def next_invite_contact(event):
			self.move_invite_selection(1)

		@bindings.add("enter", filter=has_focus(self.inviteControl))
		def choose_invite_contact(event):
			self.spawn(self.invite_selected())

		@bindings.add("escape", filter=has_focus(self.inviteControl))
		def close_invite_on_escape(event):
			self.close_invite_picker()

		@bindings.add("up", filter=has_focus(self.removeControl))
		def previous_remove_member(event):
			self.move_remove_selection(-1)

		@bindings.add("down", filter=has_focus(self.removeControl))
		def next_remove_member(event):
			self.move_remove_selection(1)

		@bindings.add("enter", filter=has_focus(self.removeControl))
		def choose_remove_member(event):
			self.spawn(self.remove_selected())

		@bindings.add("escape", filter=has_focus(self.removeControl))
		def close_remove_on_escape(event):
			self.close_remove_picker()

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

		# Ctrl+P/Ctrl+N — навигация в пикерах (вверх/вниз как у стрелок).
		pickersFocus = (has_focus(self.themeControl) | has_focus(self.scriptControl)
			| has_focus(self.pinnedControl) | has_focus(self.chatPickControl) | has_focus(self.imageControl)
			| has_focus(self.inviteControl) | has_focus(self.removeControl))
		@bindings.add("c-p", filter=pickersFocus)
		def picker_prev_ctrl_p(event):
			if event.app.layout.has_focus(self.themeControl):
				self.move_theme_selection(-1)
			elif event.app.layout.has_focus(self.scriptControl):
				if self.nScriptIndex >= 2:
					self.nScriptIndex -= 2
			elif event.app.layout.has_focus(self.pinnedControl):
				self.move_pinned_selection(-1)
			elif event.app.layout.has_focus(self.chatPickControl):
				self.nChatPickIndex = max(0, self.nChatPickIndex - 1)
			elif event.app.layout.has_focus(self.imageControl):
				self.nImageIndex = max(0, self.nImageIndex - 1)
			elif event.app.layout.has_focus(self.inviteControl):
				self.move_invite_selection(-1)
			elif event.app.layout.has_focus(self.removeControl):
				self.move_remove_selection(-1)

		@bindings.add("c-n", filter=pickersFocus)
		def picker_next_ctrl_n(event):
			if event.app.layout.has_focus(self.themeControl):
				self.move_theme_selection(1)
			elif event.app.layout.has_focus(self.scriptControl):
				if self.nScriptIndex + 2 < len(self.scriptNames):
					self.nScriptIndex += 2
			elif event.app.layout.has_focus(self.pinnedControl):
				self.move_pinned_selection(1)
			elif event.app.layout.has_focus(self.chatPickControl):
				self.nChatPickIndex = min(max(0, len(self.chatList) - 1), self.nChatPickIndex + 1)
			elif event.app.layout.has_focus(self.imageControl):
				self.nImageIndex = min(len(self.imageChoices) - 1, self.nImageIndex + 1)
			elif event.app.layout.has_focus(self.inviteControl):
				self.move_invite_selection(1)
			elif event.app.layout.has_focus(self.removeControl):
				self.move_remove_selection(1)

		@bindings.add("enter", filter=has_focus(self.imageControl))
		def view_image(event):
			self.spawn(self.open_image())

		@bindings.add("c-s", filter=has_focus(self.imageControl))
		def save_image_copy(event):
			self.spawn(self.save_current_attachment())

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
			if event.app.layout.has_focus(self.chatControl):
				self.nHighlighted = max(0, self.nHighlighted - 10)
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
			if event.app.layout.has_focus(self.chatControl):
				self.nHighlighted = min(max(0, len(self.visible_chats()) - 1), self.nHighlighted + 10)
				return
			event.app.layout.focus(self.history)
			scroll_page_down(event)

		@bindings.add("home", filter=~has_focus(self.composer))
		def to_start(event):
			event.app.layout.focus(self.history)
			self.scroll_history_start()

		@bindings.add("end", filter=~has_focus(self.composer))
		def to_end(event):
			event.app.layout.focus(self.history)
			self.scroll_history_end()

		return bindings

	def attachment_text(self):
		items = self.attachmentDrafts.get(self.chatId, [])
		return "Вложения: " + ", ".join(single_line(item.name) for item in items) + " · Alt+X: убрать последнее"

	def show_file_picker(self):
		if self.bImagePickerOpen or self.bThemePickerOpen or self.bAttaching:
			return
		if self.chatId is None:
			self.set_status("Сначала выберите чат")
			return
		self.bFilePickerOpen = True
		self.pickerPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.filePath)
		self.app.invalidate()

	def close_file_picker(self):
		self.bFilePickerOpen = False
		if self.pickerPreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.pickerPreviousWindow)
		else:
			self.focus_composer()
		self.pickerPreviousWindow = None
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
		self.set_status("Изображение прикреплено. Enter: отправить · F6: ещё файл · Alt+X: убрать")

	def stage_file(self, chatId, sPath):
		"""Прикрепить не-изображение (видео, документ, архив и т.п.) к сообщению."""
		if chatId is None:
			raise ValueError("Сначала выберите чат")
		if len(self.attachmentDrafts[chatId]) >= 10:
			raise ValueError("К одному сообщению можно прикрепить до 10 вложений.")
		pSource = Path(sPath).expanduser().resolve(strict=True)
		if not pSource.is_file():
			raise ValueError("Выберите файл.")
		with pSource.open("rb") as stream:
			if len(stream.read(1)) == 0:
				raise ValueError("Файл пуст.")
		# Видео отправляется как видео-сообщение (pymax Video), остальное — документ.
		sKind = "video" if pSource.suffix.lower() in VIDEO_EXTENSIONS else "file"
		attachment = COutgoingFile(pSource, pSource.name, kind=sKind)
		self.attachmentDrafts[chatId].append(attachment)
		self.set_status("Видео прикреплено. Enter: отправить · F6: ещё файл · Alt+X: убрать" if sKind == "video"
			else "Файл прикреплён. Enter: отправить · F6: ещё файл · Alt+X: убрать")

	async def attach_file(self):
		if self.bAttaching:
			return
		sPath = self.filePath.text.strip()
		# Валидация пути до вложения: сообщаем причину, попап не закрываем.
		try:
			pSource = Path(sPath).expanduser().resolve(strict=True)
			if not pSource.is_file():
				raise ValueError("Выберите файл.")
			with pSource.open("rb") as stream:
				data = stream.read(64)
		except (ValueError, OSError):
			self.flash(f"Файл не найден: {sPath}")
			return
		if not data:
			self.flash("Файл пуст")
			return
		self.bAttaching = True
		try:
			# Изображение прикрепляется как фото, любой другой файл — как вложение-файл.
			if image_format(data[:32]) in ("png", "jpeg", "gif", "bmp", "webp"):
				self.stage_image(self.chatId, sPath=sPath)
			else:
				self.stage_file(self.chatId, sPath)
			self.filePath.text = ""
			self.close_file_picker()
		finally:
			self.bAttaching = False

	def copy_to_clipboard(self, sText):
		"""Скопировать текст в системный буфер (OSC52) и в prompt_toolkit clipboard."""
		sEncoded = base64.b64encode(sText.encode("utf-8")).decode("ascii")
		self.terminal_sequence("\x1b]52;c;" + sEncoded + "\x07")
		self.app.clipboard.set_data(ClipboardData(sText))

	def copy_selection(self):
		buffer = self.app.current_buffer
		if buffer.selection_state is None:
			self.set_status("Сначала выделите текст мышью")
			return
		_, data = buffer.document.cut_selection()
		if not data.text:
			return
		self.copy_to_clipboard(data.text)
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
		self.pickerPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.scriptControl)
		self.app.invalidate()

	def close_script_picker(self):
		self.bScriptPickerOpen = False
		if self.pickerPreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.pickerPreviousWindow)
		else:
			self.focus_composer()
		self.pickerPreviousWindow = None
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

	def help_fragments(self):
		"""Таблица горячих клавиш для попапа справки (F1): клавиша выровнена, действие — справа."""
		nKeyWidest = max((len(sKey) for sKey, _ in HELP_ROWS), default=0)
		fragments = []
		for nRow, sAction in enumerate(HELP_ROWS):
			sKey = sAction[0]
			sDesc = sAction[1]
			if sKey or sDesc:
				sLine = (" " + sKey.ljust(nKeyWidest) + "  " + sDesc) if sDesc else (sKey or "")
				fragments.append(("class:footer.key" if sKey else "", sLine))
			elif len(HELP_ROWS) != nRow + 1:
				# Пустая строка — разделитель секций таблицы.
				fragments.append(("", ""))
			if nRow < len(HELP_ROWS) - 1:
				fragments.append(("", "\n"))
		return fragments

	def open_help(self):
		if self.bHelpPickerOpen:
			self.close_help()
			return
		self.nHelpScroll = 0
		self.helpWindow.vertical_scroll = 0
		self.helpWindow.vertical_scroll_2 = 0
		self.bHelpPickerOpen = True
		self.pickerPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.helpControl)
		self.app.invalidate()

	def close_help(self):
		self.bHelpPickerOpen = False
		if self.pickerPreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.pickerPreviousWindow)
		else:
			self.focus_composer()
		self.pickerPreviousWindow = None
		self.app.invalidate()

	def help_picker_content_height(self):
		"""Число строк содержимого справки (без рамок/заголовка/подсказки)."""
		nTotal = len(HELP_ROWS)
		nViewport = getattr(self.helpWindow, "render_info", None)
		nVisible = (nViewport.window_height if nViewport is not None else HELP_PICKER_MAX_HEIGHT) - 3
		return max(1, min(nTotal, nVisible))

	def scroll_help(self, nDelta):
		"""Прокрутка списка справки в пределах содержимого (↑↓/PgUp/PgDn)."""
		nTotal = len(HELP_ROWS)
		nViewport = getattr(self.helpWindow, "render_info", None)
		nVisible = (nViewport.window_height if nViewport is not None else HELP_PICKER_MAX_HEIGHT) - 3
		nMax = max(0, nTotal - nVisible)
		self.nHelpScroll = max(0, min(nMax, self.nHelpScroll + nDelta))
		self.helpWindow.vertical_scroll = self.nHelpScroll
		self.helpWindow.vertical_scroll_2 = 0
		self.app.invalidate()

	def toggle_help(self):
		if self.bHelpPickerOpen:
			self.close_help()
		else:
			self.open_help()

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
		"""Тема, режим, reduce_motion и лейаут (F3) из theme.conf.

		Несуществующий или повреждённый файл, неизвестная тема или режим
		не считаются ошибкой: используется значение по умолчанию.
		"""
		sName, sMode, bReduce, nLayout = DEFAULT_THEME, "dark", os.environ.get("MAX_TERM_REDUCE_MOTION") == "1", 0
		if not self.sStateDir:
			return sName, sMode, bReduce, nLayout
		try:
			aValues = {}
			for sLine in (Path(self.sStateDir) / THEME_CONFIG_NAME).read_text(encoding="utf-8").splitlines():
				if "=" in sLine:
					sKey, sValue = sLine.split("=", 1)
					aValues[sKey.strip()] = sValue.strip()
		except OSError:
			return sName, sMode, bReduce, nLayout
		if aValues.get("theme") in self.themeNames:
			sName = aValues["theme"]
		if aValues.get("mode") in THEME_MODES:
			sMode = aValues["mode"]
		if aValues.get("reduce_motion") in ("1", "true", "yes"):
			bReduce = True
		try:
			nLayout = min(max(0, int(aValues["layout"])), 2)
		except (KeyError, ValueError):
			pass
		return sName, sMode, bReduce, nLayout

	def save_theme_config(self):
		"""Записать текущую тему, режим, reduce_motion и лейаут в theme.conf."""
		if not self.sStateDir:
			return
		oPath = Path(self.sStateDir) / THEME_CONFIG_NAME
		oTemp = oPath.with_name(oPath.name + ".tmp")
		try:
			oPath.parent.mkdir(parents=True, exist_ok=True)
			oTemp.write_text(f"theme={self.sTheme}\nmode={self.sThemeMode}\nreduce_motion={'1' if self.bReduceMotion else '0'}\nlayout={self.nLayoutMode}\n", encoding="utf-8")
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
		# Защита от подмены: если каталог scripts/ доступен на запись другому
		# пользователю, скрипт может быть вредоносным. Запускаем только файлы,
		# принадлежащие текущему пользователю (или root) и не доступные на запись
		# группе/остальным.
		try:
			st = os.stat(sPath)
		except OSError as error:
			self.set_status(f"Не удалось выполнить скрипт {sName}: {single_line(str(error))}")
			return
		if not (os.path.isfile(sPath) and (st.st_uid == os.getuid() or st.st_uid == 0)
				and not st.st_mode & 0o022):
			self.set_status(f"Скрипт {sName} не запущен: файл изменён или имеет чужие права")
			return
		try:
			proc = await asyncio.create_subprocess_exec(
				sPath, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
		except Exception as error:
			self.set_status(f"Не удалось выполнить скрипт {sName}: {single_line(str(error))}")
			return
		try:
			sOut, sErr = await asyncio.wait_for(proc.communicate(), SCRIPT_TIMEOUT_SECONDS)
		except asyncio.TimeoutError:
			# Убиваем и обязательно дочитываем процесс, иначе он останется живым
			# (зомби) и, продолжая писать в stdout, заблокируется на заполненном pipe.
			proc.kill()
			await proc.communicate()
			self.set_status(f"Скрипт {sName} не завершился за {SCRIPT_TIMEOUT_SECONDS} секунд")
			return
		except asyncio.CancelledError:
			# Отмена задачи (например, закрытие приложения): тоже убиваем и
			# дочитываем процесс, затем перебрасываем отмену наверх.
			proc.kill()
			await proc.wait()
			raise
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
		self.pickerPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.imageControl)
		self.app.invalidate()

	def close_image_picker(self):
		self.bImagePickerOpen = False
		if self.pickerPreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.pickerPreviousWindow)
		else:
			self.focus_composer()
		self.pickerPreviousWindow = None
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
		self.bAtHistoryEnd = nLine >= self.history.document.line_count - 1
		self.app.invalidate()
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

	def pinned_fragments(self):
		"""Список закреплённых сообщений для панели (выделение текущей строки)."""
		fragments = []
		for nIndex, message in enumerate(self.pinnedList):
			sText = single_line(message.text) if message.text else "(вложение)"
			sSender = single_line(message.sender) or "Неизвестный отправитель"
			sStyle = "class:chat.highlight" if nIndex == self.nPinnedIndex else ""
			fragments.append((sStyle, f"{sSender}: {sText}"))
		return fragments

	def show_pinned_picker(self):
		"""Alt+P: открыть панель закреплённых сообщений открытого чата."""
		if self.bPinnedPickerOpen:
			self.close_pinned_picker()
			return
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		self.pinnedList = self.collect_pinned()
		if not self.pinnedList:
			self.set_status("В загруженной истории этого чата нет закреплённых сообщений")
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

	async def save_current_attachment(self):
		"""Сохранить копию выбранного вложения пикера (Ctrl+S) в папку загрузок."""
		if not self.imageChoices or not (0 <= self.nImageIndex < len(self.imageChoices)):
			return
		item = self.imageChoices[self.nImageIndex].attachment
		viewer = self._image_viewer()
		# Уже скачанный локальный файл (например, изображение с локальным путём)
		# копируем напрямую, без повторного сетевого скачивания.
		if getattr(item, "localPath", ""):
			pSource = Path(item.localPath)
			import shutil
			pDest = await viewer.download_file("", pSource.name)
			shutil.copyfile(pSource, pDest)
			self.set_status(f"Сохранено: {pDest}")
			return
		if item.kind == "video":
			self.set_status("Получаю ссылку на видео…")
			sUrl = await self.backend.video_url(item)
		elif item.kind == "file":
			self.set_status("Получаю ссылку на файл…")
			sUrl = await self.backend.file_url(item)
			pSaved = await viewer.download_file(sUrl, item.name)
			self.set_status(f"Сохранено: {pSaved}")
			return
		else:
			sUrl = item.url
		sName = Path(urlsplit(sUrl).path).name or "вложение"
		self.set_status("Скачиваю копию…")
		pSaved = await viewer.download_file(sUrl, sName)
		self.set_status(f"Сохранено: {pSaved}")

	def spawn(self, coroutine):
		async def guarded():
			try:
				await coroutine
			except Exception as error:
				logging.getLogger(__name__).exception("Ошибка фоновой операции %s", getattr(coroutine, "__qualname__", type(coroutine).__name__))
				sLog = f" · Лог: {get_log_path()}" if get_log_path() else ""
				self.set_status(f"Ошибка: {single_line(error)}{sLog}")
		return self.app.create_background_task(guarded())

	def show_error(self, sText=""):
		if self.errorTimer:
			self.errorTimer.cancel()
		if sText:
			self.sErrorText = sText
		self.bErrorVisible = True
		self.errorTimer = asyncio.get_running_loop().call_later(ERROR_INDICATOR_SECONDS, self.hide_error)
		self.app.invalidate()

	def hide_error(self):
		if self.errorTimer:
			self.errorTimer.cancel()
		self.bErrorVisible = False
		self.sErrorText = ""
		self.errorTimer = None
		self.app.invalidate()

	async def watch_errors(self, revision):
		while True:
			current = get_error_revision()
			if current != revision and current is not None:
				self.show_error(get_error_text())
			revision = current
			await asyncio.sleep(ERROR_POLL_SECONDS)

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

	def flash(self, sText):
		"""Показывает транзиентное сообщение статуса на STATUS_FLASH_SECONDS секунд.

		Выше приоритетом основного статуса (пока активно), затем авто-гасится.
		Вне asyncio-контекста (нет запущенного loop-а) ведёт себя как set_status.
		"""
		try:
			loop = asyncio.get_running_loop()
		except RuntimeError:
			loop = None
		if loop is None:
			self.sTransient = ""
			self.set_status(sText)
			return
		if self.transientTimer:
			self.transientTimer.cancel()
		self.sTransient = sText
		self.transientTimer = loop.call_later(STATUS_FLASH_SECONDS, self.hide_transient)
		self.app.invalidate()

	def hide_transient(self):
		if self.transientTimer:
			self.transientTimer.cancel()
			self.transientTimer = None
		self.sTransient = ""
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
			sSearch=sSearch.lower() if sSearch else "")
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
		# Инвалидируем все незавершённые поколения мигания: устаревшие задачи в finally
		# не должны писать \x1b[?5r (сброс) после того, как мы вернули обычный экран.
		self.nFlashGeneration += 1
		if self.bWindowFlashing:
			self.bWindowFlashing = False
			self.terminal_sequence("\x1b[?5r")

	def toggle_reduce_motion(self):
		"""Переключить режим «меньше движения» (F11): уменьшение миганий/анимаций."""
		self.bReduceMotion = not self.bReduceMotion
		self.save_theme_config()
		self.set_status("Режим «меньше движения» включён (мигание окна отключено)" if self.bReduceMotion
			else "Режим «меньше движения» выключен (мигание окна включено)")

	async def system_notify(self, sTitle, sBody):
		"""Десктоп-уведомление через notify-send (в фоне, не блокирует UI)."""
		if not shutil.which("notify-send"):
			return
		try:
			proc = await asyncio.create_subprocess_exec(
				"notify-send", "--app-name", "max-term", sTitle, sBody,
				stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
				stderr=asyncio.subprocess.DEVNULL)
			await asyncio.wait_for(proc.wait(), 5)
		except (asyncio.TimeoutError, OSError):
			# Нехватка notify-send/демона не должна ломать приём сообщений.
			pass

	async def flash_window(self):
		# Версия-счётчик запуска: при каждом старте мигания увеличиваем и запоминаем
		# свой номер. Устаревшие задачи (отменённые/перезапущенные) в finally не пишут
		# сброс реверс-видео \x1b[?5r после старта нового мигания — иначе может
		# залипнуть реверс-видео (гонка при быстрой смене фокуса).
		self.nFlashGeneration += 1
		nGen = self.nFlashGeneration
		try:
			self.bWindowFlashing = True
			if not self.bReduceMotion:
				# Save DECSCNM so a pre-existing reverse-video mode is restored.
				self.terminal_sequence("\x1b[?5s")
			self.app.output.bell()
			if self.bReduceMotion:
				# Режим «меньше движения»: только звонок, без мигания экрана.
				return
			loop = asyncio.get_running_loop()
			dStart = loop.time()
			for nStep in range(8):
				if nGen != self.nFlashGeneration:
					return   # запущено более новое мигание — не пишем управляющие коды
				self.terminal_sequence("\x1b[?5h" if nStep % 2 == 0 else "\x1b[?5l")
				await asyncio.sleep(max(0, dStart + (nStep + 1) / 8 - loop.time()))
		finally:
			# Сбрасываем реверс-видео, только если это последнее запущенное мигание:
			# устаревшая (отменённая) задача не должна перебивать новое мигание.
			if nGen == self.nFlashGeneration:
				if self.notificationTask is asyncio.current_task():
					self.notificationTask = None
				if self.bWindowFlashing:
					self.bWindowFlashing = False
					if not self.bReduceMotion:
						self.terminal_sequence("\x1b[?5r")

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
			# Режим редактирования привязан к чату: при переключении сбрасываем,
			# чтобы не «залип» редактирование сообщения другого чата.
			self.bEditing = False
			self.editChatId = None
			self.editMessageId = None
			self.editClearedDraft = ""
			# Режим отложенной отправки тоже привязан к чату — сбрасываем при переключении.
			self.bScheduleMode = False
			self.scheduleDraftText = ""
			# Режим вступления по ссылке и пикер участников — тоже привязаны к превью-состоянию.
			if self.bJoinGroup:
				self.cancel_join_group()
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
				self.set_status("Готово · Enter: отправить сообщение")
		finally:
			self.loading.discard(chatId)
			if self.chatId == chatId:
				self.render_history(bScroll)

	def _enter_send_or_scroll(self, event):
		"""Enter из композера отправляет; из прокрученной вверх истории —
		сначала сбрасывает прокрутку к последним сообщениям (защита от
		случайной отправки при чтении старых сообщений)."""
		if not self.bAtHistoryEnd and event.app.layout.has_focus(self.history):
			self.scroll_history_end()
			event.app.layout.focus(self.composer)
			return
		event.app.layout.focus(self.composer)
		if self.bEditing:
			self.spawn(self.edit_current_message())
		elif self.bCreateGroup:
			self.spawn(self.commit_create_group())
		elif self.bJoinGroup:
			self.spawn(self.commit_join_group())
		elif self.bScheduleMode:
			self.spawn(self.commit_schedule())
		else:
			self.spawn(self.send_message())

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
			if hasattr(self.backend, "typingCallback"):
				self.backend.typingCallback = self.on_peer_typing
			if hasattr(self.backend, "readCallback"):
				self.backend.readCallback = self.on_peer_read
			if hasattr(self.backend, "editCallback"):
				self.backend.editCallback = self.on_peer_edit
			if hasattr(self.backend, "deleteCallback"):
				self.backend.deleteCallback = self.on_peer_delete
			if hasattr(self.backend, "set_connection_handler"):
				self.backend.set_connection_handler(self.connection_changed)
			await self.backend.connect(self.receive)
			self.myUserId = getattr(self.backend, "myUserId", None)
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
			if self.transientTimer:
				self.transientTimer.cancel()
				self.transientTimer = None
			self.sTransient = ""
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
