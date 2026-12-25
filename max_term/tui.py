import asyncio
import base64
import logging
from collections import defaultdict, OrderedDict
from dataclasses import dataclass
from . import __version__ as APP_VERSION

logger = logging.getLogger(__name__)

# Заголовок попапа справки (F1) с выведенной версией приложения.
HELP_TITLE = f"Справка: горячие клавиши · v{APP_VERSION}"


@dataclass
class CAttachmentChoice:
	"""Вариант пикера вложений: само вложение и строка-метка."""
	attachment: object
	label: str
import os
import shutil
from urllib.parse import urlsplit
from pathlib import Path

# Штатные скрипты (F9) в рабочей копии проекта.
PROJECT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_DIR / "scripts" if (PROJECT_DIR / "max-term").is_file() else None


def scripts_directory():
	if SCRIPTS_DIR is not None and SCRIPTS_DIR.is_dir():
		return SCRIPTS_DIR
	sConfigHome = os.environ.get("XDG_CONFIG_HOME")
	configHome = Path(sConfigHome) if sConfigHome else Path.home() / ".config"
	if not configHome.is_absolute():
		configHome = Path.home() / ".config"
	return configHome / "max-term" / "scripts"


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
	("F2: вложения", "attachments"),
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
	("Space (история)", "Выбрать сообщение"),
	("Esc+R", "Ответить на сообщение"),
	("Alt+D", "Удалить сообщение с подтверждением"),
	("↑/↓", "Навигация (чаты, попапы)"),
	("PgUp/PgDn", "Пролистать историю"),
	("Home/End", "В начало / в конец истории"),
	("Alt+X", "Убрать последнее вложение"),
	("Alt+P", "Закреплённые сообщения"),
	("Alt+B", "Закрепить сообщение"),
	("Alt+U", "Открепить сообщение чата"),
	("Alt+F", "Переслать сообщение в чат"),
	("Alt+M", "Отметить прочитанным до последнего сообщения"),
	("Alt+E", "Редактировать своё сообщение"),
	("Alt+G", "Создать группу"),
	("Alt+J", "Вступить по ссылке"),
	("Alt+I", "Пригласить в открытую группу"),
	("Alt+K", "Удалить участника из группы"),
	("Alt+S", "Отложить отправку"),
	("Alt+L", "Отложенные сообщения открытого чата"),
	("/", "Поиск чата"),
	("Ctrl+F", "Поиск по истории"),
	("Ctrl+N/P", "Следующее/предыдущее совпадение поиска"),
	("Ctrl+G", "Перейти к дате (ДД.ММ.ГГГГ)"),
	("Ctrl+S", "Сохранить копию вложения (в пикере F2)"),
)

from prompt_toolkit.application import Application
from prompt_toolkit.clipboard import ClipboardData
from prompt_toolkit.completion import PathCompleter
from prompt_toolkit.cursor_shapes import CursorShape
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.layout import ConditionalContainer, Dimension, Float, FloatContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.containers import ScrollOffsets
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.layout import walk
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.styles import DynamicStyle, Style, merge_styles
from prompt_toolkit.widgets import TextArea

from .accessibility import CFocusSpeech
from .model import format_message, single_line
from .outgoing import CClipboard
from .themes import DEFAULT_THEME, theme_names, theme_style
from .thumbnails import CThumbnailRenderer, THUMBNAIL_COLUMNS, THUMBNAIL_INDENT
from .tui_bindings import CTerminalBindings
from .tui_composer import CComposer, EMOJI_PICKER as EMOJI_PICKER
from .tui_history import CHistory, CImageHistoryControl, CReactionProcessor, CTransparentScrollbar
from .tui_sidebar import CSidebar
from .tui_tasks import CTerminalTasks


ERROR_INDICATOR_SECONDS = 5
# Сколько секунд держать транзиентное сообщение статуса (flash) до авто-гашения.
STATUS_FLASH_SECONDS = 5.0


class CTerminal(CSidebar, CHistory, CComposer, CTerminalTasks, CTerminalBindings):
	def __init__(self, backend, sMode, input=None, output=None, sImageProxy=None, sImageCaFile=None, sStateDir=None):
		self.backend = backend
		self.sStateDir = sStateDir
		self.screenSize = None
		self.bChatsVisible = True
		self.nSidebarTitleOffset = 0
		self.sidebarOverflowRows = set()
		self.bChatFilterOpen = False
		self.bHistorySearchOpen = False
		self.bDateFilterOpen = False
		self.bAtHistoryEnd = True
		self.bPinnedPickerOpen = False
		self.bScheduledPickerOpen = False
		self.bScheduledLoading = False
		self.bScheduledCancelling = False
		self.scheduledList = []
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
		self.historyMessageRanges = {}
		self.selectedMessage = None
		self.forwardMessage = None
		self.deleteConfirmation = None
		self.historyMetaRanges = []
		self.historyMessageRows = set()
		self.historyIndentedRows = set()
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
		self.bComposerCursorHidden = False
		self.composer = TextArea(
			# Поле ввода растёт по мере набора (preferred из числа строк контента)
			# вплоть до половины высоты окна; после отправки буфер очищается и
			# высота снова сжимается до минимума. Callable раскрывается на каждом
			# рендере, поэтому лимит следует за размером терминала.
			# dont_extend_height: иначе свободное место окна распределялось бы
			# по максимуму (до половины) даже при пустом поле.
			height=self.composer_dimensions,
			dont_extend_height=True, multiline=True, wrap_lines=True, focus_on_click=True)
		self.composer.window.always_hide_cursor = Condition(lambda: self.bComposerCursorHidden)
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
		self.history = TextArea(read_only=True, scrollbar=True, wrap_lines=True, focusable=True,
			get_line_prefix=self.history_line_prefix)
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
					Window(FormattedTextControl("Прикрепить файл"), height=1, style="class:panel.title"),
					self.filePath,
					Window(FormattedTextControl("Enter: прикрепить · Tab: дополнить путь · Esc: отмена"), height=1),
					Window(FormattedTextControl("Alt+A: голосовое OGG · Alt+V: круглое видео MP4"), height=1),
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
					Window(FormattedTextControl("Переслать сообщение"), height=1, style="class:panel.title"),
					Window(self.chatPickControl, wrap_lines=False, ignore_content_width=True),
					Window(FormattedTextControl("↑↓: выбор · Enter: переслать · Esc: закрыть"), height=1),
				]),
				Window(char="│", width=1, style="class:picker.border"),
			]),
			Window(char="─", height=1, style="class:picker.border"),
		], style="class:picker", modal=True)
		self.scheduledView = TextArea(read_only=True, scrollbar=True, wrap_lines=True)
		scheduledPicker = HSplit([
			Window(FormattedTextControl("Отложенные сообщения"), height=1, style="class:panel.title"),
			self.scheduledView,
			Window(FormattedTextControl(lambda: "↑↓: прокрутить · Esc: закрыть"
				+ (" · Delete: отменить отправку" if self.backend.canCancelScheduled else "")), height=1),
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
		self.deleteControl = FormattedTextControl(self.delete_confirmation_text, focusable=True)
		deletePanel = HSplit([
			Window(FormattedTextControl("Удалить сообщение?"), height=1, style="class:panel.title"),
			Window(self.deleteControl, wrap_lines=True),
			Window(FormattedTextControl("Enter: удалить · Esc: отменить"), height=1),
		], style="class:picker", modal=True)
		composerPanel = VSplit([
			Window(width=1, style=self.composer_rail_style),
			Window(width=1),
			HSplit([
				ConditionalContainer(Window(FormattedTextControl(self.reply_banner_text), height=1, style="class:reply.banner"),
					filter=Condition(lambda: self.replyTarget is not None)),
				Window(height=1),
				self.composer,
				ConditionalContainer(self.emojiWindow, filter=Condition(self.emoji_visible)),
			]),
			Window(width=1),
		], style="class:composer")
		self.leftPane = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					ConditionalContainer(Window(FormattedTextControl(self.sidebar_title_fragments),
						height=1, style="class:sidebar.title", wrap_lines=False), filter=Condition(lambda: self.nLayoutMode != 2)),
					ConditionalContainer(self.chatFilter, filter=Condition(lambda: self.bChatFilterOpen)),
					self.chatWindow,
				]),
				Window(width=1),
			]),
			Window(height=1),
		], style="class:sidebar", width=self.sidebar_width)
		self.newMessagesFloat = Float(right=1, bottom=0, height=1, width=self.new_messages_width,
			content=ConditionalContainer(
				Window(FormattedTextControl(self.new_messages_fragments), height=1, style="class:new.messages"),
				filter=Condition(lambda: not self.bAtHistoryEnd and self.chatId is not None)))
		conversationFooter = ConditionalContainer(HSplit([
			ConditionalContainer(Window(FormattedTextControl(self.status_fragments), height=1,
				style="class:status", wrap_lines=False), filter=Condition(self.status_visible)),
			Window(FormattedTextControl(self.visible_footer_fragments), height=self.footer_height, wrap_lines=False),
		], style="class:footer"), filter=Condition(lambda: self.bChromeVisible))
		self.rightPane = HSplit([
			Window(height=1),
			VSplit([
				Window(width=1),
				HSplit([
					Window(FormattedTextControl(self.chat_title_fragments), height=1, style="class:conversation.title",
						wrap_lines=False),
					ConditionalContainer(self.historySearch, filter=Condition(lambda: self.bHistorySearchOpen)),
					ConditionalContainer(self.dateFilter, filter=Condition(lambda: self.bDateFilterOpen)),
					FloatContainer(content=self.history, floats=[self.newMessagesFloat]),
					ConditionalContainer(Window(FormattedTextControl(self.attachment_text), height=1),
						filter=Condition(lambda: bool(self.attachmentDrafts.get(self.chatId)))),
					Window(height=1),
					composerPanel,
					conversationFooter,
				]),
				Window(width=1),
			]),
			Window(height=1),
		], width=Dimension(weight=4), style="class:history")
		self.popupMarginWindows = []
		self.scriptFloat = Float(left=1, top=5, height=lambda: self.script_picker_height() + 2,
			width=lambda: min(self.app.output.get_size().columns, self.script_picker_width() + 2),
			z_index=2,
			content=ConditionalContainer(self.with_popup_margin(scriptPicker), filter=Condition(lambda: self.bScriptPickerOpen)))
		self.clearFloat = Float(left=0, top=0, height=1, width=lambda: self.clear_button_width(),
			content=ConditionalContainer(
				Window(FormattedTextControl(self.clear_button_fragments), height=1, style="class:clear.button"),
				filter=Condition(lambda: bool(self.composer.text))))
		layout = Layout(FloatContainer(content=VSplit([
			ConditionalContainer(self.leftPane, filter=Condition(lambda: self.bChatsVisible)),
			self.rightPane,
		]), floats=[Float(left=0, right=0, top=0, bottom=0, z_index=1,
			transparent=Condition(lambda: self.bReduceMotion),
			content=ConditionalContainer(Window(style="class:dim.overlay"),
				filter=Condition(lambda: self.any_modal_open() and not self.local_popup_open()))),
			Float(width=lambda: min(ATTACH_PICKER_MAX_WIDTH, self.app.output.get_size().columns),
			top=2, bottom=2, z_index=2,
			content=ConditionalContainer(imagePicker, filter=Condition(lambda: self.bImagePickerOpen))),
			self.scriptFloat,
			self.clearFloat,
			Float(width=lambda: min(ATTACH_PICKER_MAX_WIDTH, self.app.output.get_size().columns),
				top=2, height=7, z_index=2,
				content=ConditionalContainer(filePicker, filter=Condition(lambda: self.bFilePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH + 2, self.app.output.get_size().columns),
				height=lambda: min(len(self.themeNames) + 7, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(self.with_popup_margin(themePicker), filter=Condition(lambda: self.bThemePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH + 2, self.app.output.get_size().columns),
				height=lambda: min(min(len(HELP_ROWS) + 4, HELP_PICKER_MAX_HEIGHT,
					max(HELP_PICKER_MIN_HEIGHT, self.app.output.get_size().rows - 6)) + 2,
					self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(self.with_popup_margin(helpPicker), filter=Condition(lambda: self.bHelpPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.pinnedList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(pinnedPicker, filter=Condition(lambda: self.bPinnedPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(16, self.app.output.get_size().rows), z_index=3,
				content=ConditionalContainer(scheduledPicker, filter=Condition(lambda: self.bScheduledPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.chatList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(chatPicker, filter=Condition(lambda: self.bChatPickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.inviteList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(invitePicker, filter=Condition(lambda: self.bInvitePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH, self.app.output.get_size().columns),
				height=lambda: min(len(self.removeList) + 4, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(removePicker, filter=Condition(lambda: self.bRemovePickerOpen))),
			Float(width=lambda: min(POPUP_MAX_WIDTH + 2, self.app.output.get_size().columns),
				height=lambda: min(8, self.app.output.get_size().rows),
				z_index=3, content=ConditionalContainer(self.with_popup_margin(deletePanel),
					filter=Condition(lambda: self.deleteConfirmation is not None))),
			Float(left=0, top=0, width=lambda: min(max(6, len(self.sErrorText) + 2), self.app.output.get_size().columns),
				height=1, z_index=100,
				content=ConditionalContainer(Window(FormattedTextControl(lambda: "⚠ " + single_line(self.sErrorText)),
					style="class:error.indicator", wrap_lines=False),
					filter=Condition(lambda: self.bErrorVisible)))]), focused_element=self.composer)
		baseStyle = Style.from_dict({})
		self.focusSpeech = CFocusSpeech({
			self.chatControl: "Список чатов",
			self.history.control: "История сообщений",
			self.composer.control: "Поле сообщения",
			self.chatFilter.control: "Поиск чата",
			self.historySearch.control: "Поиск по истории",
			self.dateFilter.control: "Переход к дате",
			self.filePath.control: "Путь к вложению",
			self.imageControl: "Вложения чата",
			self.scriptControl: "Скрипты",
			self.themeControl: "Темы",
			self.helpControl: "Справка",
			self.pinnedControl: "Закреплённые сообщения",
			self.scheduledView.control: "Отложенные сообщения",
			self.chatPickControl: "Выбор чата для пересылки",
			self.inviteControl: "Приглашение участника",
			self.removeControl: "Удаление участника",
			self.deleteControl: "Подтверждение удаления сообщения",
		})
		self.app = Application(layout=layout, key_bindings=self.key_bindings(), full_screen=True, mouse_support=True,
			input=input, output=output, before_render=self.prepare_render, after_render=self.render_thumbnails,
			cursor=CursorShape.BLOCK,
			style=merge_styles([baseStyle, DynamicStyle(lambda: self.themeStyle)]))

		if os.environ.get("KITTY_WINDOW_ID") and isinstance(self.app.output, Vt100_Output) and shutil.which("convert"):
			self.thumbnails = CThumbnailRenderer(self.app, self.prepare_thumbnail)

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

	def confirm_delete_message(self):
		if self.any_modal_open():
			return
		message = self.action_message()
		if message is None:
			self.set_status("Сообщение для удаления недоступно")
			return
		self.deleteConfirmation = message
		self.deletePreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.deleteControl)
		self.app.invalidate()

	def delete_confirmation_text(self):
		message = self.deleteConfirmation
		if message is None:
			return ""
		sScope = "для всех" if message.sender == "Вы" else "для себя"
		sText = single_line(message.text or "") or "Сообщение без текста"
		if len(sText) > 240:
			sText = sText[:239] + "…"
		return f"Область удаления: {sScope}\n{sText}"

	def close_delete_confirmation(self):
		message = self.deleteConfirmation
		self.deleteConfirmation = None
		if self.deletePreviousWindow in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.deletePreviousWindow)
		else:
			self.focus_composer()
		self.app.invalidate()
		return message

	async def delete_message(self, message):
		if message.id not in self.messages.get(message.chatId, {}):
			self.set_status("Сообщение для удаления недоступно")
			return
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
		self.messages.get(message.chatId, {}).pop(message.id, None)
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

	def open_create_group(self):
		"""Alt+G: начать ввод названия новой группы в композере."""
		if self.bCreateGroup:
			self.cancel_create_group()
			return
		if not self.can_open_composer_mode():
			return
		self.createGroupDraft = self.composer.text
		self.composer.buffer.reset()
		self.bCreateGroup = True
		self.app.layout.focus(self.composer)
		self.app.invalidate()
		self.set_status("Название группы: Enter — создать · Esc — отменить")

	def cancel_create_group(self):
		"""Esc в режиме создания группы: вернуть прежний черновик композера."""
		self.restore_create_group_draft()
		self.set_status("Создание группы отменено")

	def restore_create_group_draft(self):
		self.bCreateGroup = False
		self.composer.buffer.reset()
		if self.createGroupDraft:
			self.composer.buffer.insert_text(self.createGroupDraft)
		self.createGroupDraft = ""
		self.app.invalidate()

	async def commit_create_group(self):
		"""Enter в режиме создания группы: создать группу и открыть её."""
		if not self.bCreateGroup:
			return
		sName = self.composer.text.strip()
		if not sName:
			self.set_status("Укажите название группы")
			return
		self.restore_create_group_draft()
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
		if not self.can_open_composer_mode():
			return
		self.joinGroupDraft = self.composer.text
		self.composer.buffer.reset()
		self.bJoinGroup = True
		self.app.layout.focus(self.composer)
		self.app.invalidate()
		self.set_status("Ссылка-приглашение: Enter — вступить · Esc — отменить")

	def cancel_join_group(self):
		"""Esc в режиме вступления: вернуть прежний черновик композера."""
		self.restore_join_group_draft()
		self.set_status("Вступление отменено")

	def restore_join_group_draft(self):
		self.bJoinGroup = False
		self.composer.buffer.reset()
		if self.joinGroupDraft:
			self.composer.buffer.insert_text(self.joinGroupDraft)
		self.joinGroupDraft = ""
		self.app.invalidate()

	async def commit_join_group(self):
		"""Enter в режиме вступления: вступить в группу/канал по ссылке."""
		if not self.bJoinGroup:
			return
		sLink = self.composer.text.strip()
		if not sLink:
			self.set_status("Укажите ссылку-приглашение")
			return
		self.restore_join_group_draft()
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

	def show_forward_picker(self, message):
		"""Открыть пикер выбора целевого чата для пересылки сообщения."""
		if self.bChatPickerOpen:
			self.close_forward_picker()
			return
		if not self.chats:
			self.set_status("Нет чатов для пересылки")
			return
		self.forwardMessage = message
		self.chatList = list(self.chats.values())
		self.nChatPickIndex = 0
		self.bChatPickerOpen = True
		self.chatPickPreviousWindow = self.app.layout.current_window
		self.app.layout.focus(self.chatPickControl)
		self.app.invalidate()

	def close_forward_picker(self):
		"""Закрыть пикер пересылки и вернуть фокус."""
		self.bChatPickerOpen = False
		self.forwardMessage = None
		if getattr(self, "chatPickPreviousWindow", None) in walk(self.app.layout.container, skip_hidden=True):
			self.app.layout.focus(self.chatPickPreviousWindow)
		else:
			self.focus_composer()
		self.app.invalidate()

	def move_chat_pick_selection(self, nDelta):
		self.nChatPickIndex = max(0, min(len(self.chatList) - 1, self.nChatPickIndex + nDelta))
		self.app.invalidate()

	def choose_forward_target(self):
		"""Enter в пикере: переслать выбранное сообщение в выбранный чат."""
		if not self.chatList:
			self.close_forward_picker()
			return
		target = self.chatList[self.nChatPickIndex]
		message = self.forwardMessage
		self.close_forward_picker()
		if message is not None:
			self.spawn(self.forward_to_chat(target, message))

	async def open_forward_picker(self):
		"""Alt+F: открыть пикер целевого чата для пересылки сообщения."""
		if self.chatId is None:
			self.set_status("Сначала откройте чат")
			return
		message = self.action_message()
		if message is None:
			self.set_status("Сообщение для пересылки недоступно")
			return
		if not self.chats:
			self.set_status("Нет чатов для пересылки")
			return
		self.show_forward_picker(message)

	async def forward_to_chat(self, targetChat, message):
		if message.id not in self.messages.get(message.chatId, {}):
			self.set_status("Сообщение для пересылки недоступно")
			return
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
				self.bImagePickerOpen or self.bFilePickerOpen or self.bScheduledPickerOpen,
				obscured_regions=self.popup_regions())

	def with_popup_margin(self, content):
		top = Window(height=1, char=" ")
		bottom = Window(height=1, char=" ")
		self.popupMarginWindows.append((top, bottom))
		return HSplit([
			top,
			VSplit([Window(width=1, char=" "), content, Window(width=1, char=" ")]),
			bottom,
		], style="class:dim.overlay")

	def popup_regions(self):
		screen = self.app.renderer.last_rendered_screen
		if screen is None:
			return []
		positions = screen.visible_windows_to_write_positions
		return [(positions[top].xpos, positions[top].ypos,
			positions[top].xpos + positions[top].width, positions[bottom].ypos + 1)
			for top, bottom in self.popupMarginWindows if top in positions and bottom in positions]

	def local_popup_open(self):
		return (self.bScriptPickerOpen or self.bThemePickerOpen or self.bHelpPickerOpen
			or self.deleteConfirmation is not None)

	def any_modal_open(self):
		return (self.bImagePickerOpen or self.bFilePickerOpen or self.bScriptPickerOpen
			or self.bThemePickerOpen or self.bHelpPickerOpen or self.bPinnedPickerOpen or self.bScheduledPickerOpen
			or self.bChatPickerOpen or self.bInvitePickerOpen or self.bRemovePickerOpen
			or self.deleteConfirmation is not None)

	def prepare_render(self, app):
		if not app.layout.has_focus(self.composer) or not self.bWindowFocused:
			self.bComposerCursorHidden = False
		self.focusSpeech.update(app, self.bWindowFocused)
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
		if nWidth is not None and sum(len(item[1]) + 2 for item in buttons) - 2 > nWidth:
			online = buttons[0]
			buttons = [("class:footer.key", " " + self._footer_label(action) + " ", self.footer_click(action))
				for action in ("help", "attachments", "file", "scripts")]
			if sum(len(item[1]) + 2 for item in buttons) - 2 > nWidth:
				buttons = [(style, " " + label.split(":")[0].strip() + " ", callback)
					for style, label, callback in buttons]
			exitButton = ("class:footer.key", " " + self._footer_label("exit") + " ", self.footer_click("exit"))
			if sum(len(item[1]) + 2 for item in buttons) + len(exitButton[1]) <= nWidth:
				buttons.append(exitButton)
			if sum(len(item[1]) + 2 for item in buttons) + len(online[1]) <= nWidth:
				buttons.insert(0, online)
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
		return self.footer_fragments(self.conversation_width())

	def conversation_width(self):
		return max(1, self.app.output.get_size().columns - (self.sidebar_width() if self.bChatsVisible else 0) - 2)

	def footer_height(self):
		return 1 + sum(fragment[1] == "\n" for fragment in self.visible_footer_fragments())

	def composer_dimensions(self):
		nMax = max(1, self.app.output.get_size().rows // 2)
		return Dimension(min=min(2, nMax), max=nMax)

	def spare_rows(self):
		# Отступы и строки поля ввода, заголовка, статуса и палитры.
		nDraftRows = bool(self.replyTarget) + bool(self.attachmentDrafts.get(self.chatId))
		nFooterRows = self.footer_height() if self.bChromeVisible else 0
		return self.app.output.get_size().rows - nFooterRows - 7 - self.composer_dimensions().min - nDraftRows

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
		nWidth = self.conversation_width()
		nUnread = self.total_unread()
		# Глобальный счётчик непрочитанных — короткий приоритетный префикс.
		sBadge = f"🔵{nUnread} " if nUnread else ""
		nMain = max(12, nWidth - 1 - len(sBadge) - (len(sBackground) + 3 if sBackground else 0))
		fragments = [("class:status.unread", sBadge)] if sBadge else []
		fragments.append(("", " " + self._truncate(single_line(sMsg), nMain)))
		if sBackground:
			fragments.append(("class:status.loading", (" · " if sMsg else "") + sBackground))
		return fragments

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

	def focus_marker(self, oTarget):
		"""Глиф перед заголовком панели, если она сейчас в фокусе (индикатор фокусной панели)."""
		return "▸ " if self.app.layout.has_focus(oTarget) else ""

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
		self.scriptFloat.left = max(0, min(nLeft - 1, nColumns - nWidthLimit - 2))
		self.scriptFloat.top = max(0, nTop - self.script_picker_height() - 2)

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
		"""F9: меню скриптов (имена без пути и .sh)."""
		if self.bImagePickerOpen or self.bFilePickerOpen or self.bThemePickerOpen:
			return
		if self.bScriptPickerOpen:
			self.close_script_picker()
			return
		scriptsDir = scripts_directory()
		if not scriptsDir.is_dir():
			self.set_status(f"Каталог скриптов не найден. Поместите исполняемые .sh в {scriptsDir}")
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
		sPath = str(scripts_directory() / (sName + ".sh"))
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
