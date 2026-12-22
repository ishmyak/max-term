import logging
from pathlib import Path

from prompt_toolkit.layout.layout import walk
from prompt_toolkit.mouse_events import MouseButton, MouseEventType

from .images import image_format
from .model import safe_text, single_line
from .outgoing import COutgoingFile, COutgoingImages


logger = logging.getLogger(__name__)


# Палитра эмодзи для ввода в сообщение (кликабельная строка над композером).
# Расширена до 20 популярных эмодзи (задача 25): первые 10 — прежние, далее
# добавлены по мировой статистике популярности (crying, fire, hearts, sparkles…).
EMOJI_PICKER = ("🙂", "😀", "😂", "😉", "😍", "😢", "👍", "👎", "❤", "🎉",
	"😭", "🔥", "🥰", "😊", "🙏", "😅", "✨", "🤣", "💯", "😬")

VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".mpg", ".mpeg", ".ogv", ".ts"})


class CComposer:
	"""Черновик CTerminal, подготовка вложений и отправка сообщений."""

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

	def open_edit_mode(self):
		"""Alt+E: начать редактирование последнего своего сообщения открытого чата.

		Текст сообщения копируется в композер и включается режим редактирования;
		Enter сохранит изменения, Esc отменит и вернёт прежний черновик.
		"""
		if not self.can_open_composer_mode():
			return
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

	def can_open_composer_mode(self):
		return not (self.bSending or self.bEditing or self.bCreateGroup or self.bJoinGroup
			or self.bScheduleMode or self.any_modal_open())

	def open_schedule_mode(self):
		"""Alt+S: отложить отправку черновика композера на N минут."""
		if self.bScheduleMode:
			self.cancel_schedule_mode()
			return
		if not self.can_open_composer_mode():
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
		self.restore_schedule_draft()
		self.set_status("Отложенная отправка отменена")

	def restore_schedule_draft(self):
		self.bScheduleMode = False
		self.composer.buffer.reset()
		if self.scheduleDraftText:
			self.composer.buffer.insert_text(self.scheduleDraftText)
		self.scheduleDraftText = ""
		self.app.invalidate()

	async def commit_schedule(self):
		"""Enter в режиме отложенной отправки: запланировать отправку черновика."""
		from datetime import timedelta
		if not self.bScheduleMode or self.bSending:
			return
		chatId = self.chatId
		sText = self.scheduleDraftText
		sMinutes = self.composer.text.strip()
		self.restore_schedule_draft()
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
		try:
			sendAt = timedelta(minutes=nMinutes) if nMinutes else None
		except OverflowError:
			self.set_status("Слишком большая задержка")
			return
		self.bSending = True
		self.set_status("Отправка…")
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
			return
		finally:
			self.bSending = False
		if self.chatId == chatId and self.composer.text == sText:
			self.composer.buffer.reset()
		elif self.drafts.get(chatId) == sText:
			self.drafts[chatId] = ""
		self.flash(f"Отложено на {nMinutes} мин." if nMinutes else "Сообщение отправлено")

	def cancel_reply(self):
		if self.replyTarget is None:
			return False
		self.replyTarget = None
		self.reactionSelector = None
		self.render_history()
		self.set_status("Ответ отменён. Enter: отправить обычное сообщение")
		return True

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

	def emoji_visible(self):
		# На низких окнах строка эмодзи уступает место верхней строке панелей,
		# иначе раскладка уходит за верхний край терминала.
		return self.spare_rows() >= 5

	def composer_title_visible(self):
		return self.nLayoutMode != 2 and self.spare_rows() >= 1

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

	def stage_file(self, chatId, sPath, sKind=None):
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
		if sKind is None:
			sKind = "video" if pSource.suffix.lower() in VIDEO_EXTENSIONS else "file"
		attachment = COutgoingFile(pSource, pSource.name, kind=sKind)
		self.attachmentDrafts[chatId].append(attachment)
		sLabel = {"voice": "Голосовое прикреплено", "video_note": "Круглое видео прикреплено",
			"video": "Видео прикреплено"}.get(sKind, "Файл прикреплён")
		self.set_status(f"{sLabel}. Enter: отправить · F6: ещё файл · Alt+X: убрать")

	async def attach_file(self, sKind=None):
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
		if sKind == "voice" and (pSource.suffix.lower() != ".ogg" or not data.startswith(b"OggS")):
			self.flash("Для голосового сообщения выберите файл OGG")
			return
		if sKind == "video_note" and (pSource.suffix.lower() != ".mp4" or data[4:8] != b"ftyp"):
			self.flash("Для круглого видео выберите файл MP4")
			return
		self.bAttaching = True
		try:
			# Изображение прикрепляется как фото, любой другой файл — как вложение-файл.
			if sKind is None and image_format(data[:32]) in ("png", "jpeg", "gif", "bmp", "webp"):
				self.stage_image(self.chatId, sPath=sPath)
			else:
				self.stage_file(self.chatId, sPath, sKind)
			self.filePath.text = ""
			self.close_file_picker()
		finally:
			self.bAttaching = False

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

	def focus_composer(self):
		if not (self.bThemePickerOpen or self.bScheduledPickerOpen):
			self.app.layout.focus(self.composer)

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
