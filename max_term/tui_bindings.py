import re

from prompt_toolkit.filters import Condition, has_focus
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.mouse import load_mouse_bindings
from prompt_toolkit.key_binding.bindings.scroll import scroll_page_down, scroll_page_up
from prompt_toolkit.keys import Keys


class CTerminalBindings:
	"""Клавиатурные привязки CTerminal и диспетчеризация мыши."""

	def key_bindings(self):
		bindings = KeyBindings()

		mouseBinding, = load_mouse_bindings().get_bindings_for_keys((Keys.Vt100MouseEvent,))

		@bindings.add(Keys.Vt100MouseEvent, filter=Condition(lambda: self.bEmojiPickerOpen))
		def dismiss_emoji_on_click(event):
			# SGR left-button release, with optional Shift/Alt/Ctrl modifiers.
			if re.fullmatch(r"\x1b\[<(?:0|4|8|12|16|20|24|28);[0-9]+;[0-9]+m", event.data):
				self.bEmojiPickerOpen = False
				self.app.invalidate()
			# Dispatch to the rendered control. An emoji fragment keeps the palette open.
			return mouseBinding.handler(event)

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
			if self.bScheduledPickerOpen:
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
			if event.app.layout.has_focus(self.history) and self.selectedMessage is not None:
				self.selectedMessage = None
				self.app.invalidate()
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
		def reply_to_message(event):
			self.reply_to_message()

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

		@bindings.add(" ", filter=has_focus(self.history))
		def select_message(event):
			self.select_history_message(self.history.buffer.cursor_position)

		@bindings.add("escape", "d")
		def confirm_delete_message(event):
			self.confirm_delete_message()

		@bindings.add("escape", filter=has_focus(self.deleteControl))
		def cancel_delete_message(event):
			self.close_delete_confirmation()

		@bindings.add("enter", filter=has_focus(self.deleteControl))
		def delete_message(event):
			message = self.close_delete_confirmation()
			if message is not None:
				self.spawn(self.delete_message(message))

		@bindings.add("escape", "f")
		def forward_message(event):
			self.spawn(self.open_forward_picker())

		@bindings.add("escape", "m")
		def mark_open_chat_read(event):
			self.spawn(self.mark_open_chat_read())

		@bindings.add("escape", "e")
		def edit_message(event):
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

		@bindings.add("escape", "l")
		def show_scheduled(event):
			self.spawn(self.show_scheduled_picker())

		@bindings.add("escape", filter=has_focus(self.scheduledView))
		def close_scheduled(event):
			self.close_scheduled_picker()

		@bindings.add("delete", filter=has_focus(self.scheduledView) & Condition(lambda: self.backend.canCancelScheduled))
		def cancel_scheduled(event):
			self.spawn(self.cancel_selected_scheduled_message())

		@bindings.add("pageup", filter=has_focus(self.scheduledView))
		def scheduled_page_up(event):
			scroll_page_up(event)

		@bindings.add("pagedown", filter=has_focus(self.scheduledView))
		def scheduled_page_down(event):
			scroll_page_down(event)

		@bindings.add("c-c")
		def clear_input(event):
			if event.app.current_buffer.selection_state is not None:
				self.copy_selection()
				return
			if self.any_modal_open():
				return
			self.composer.buffer.reset()

		@bindings.add("f6")
		def choose_file(event):
			self.show_file_picker()

		@bindings.add("enter", filter=has_focus(self.filePath))
		def attach_selected_file(event):
			self.spawn(self.attach_file())

		@bindings.add("escape", "a", filter=has_focus(self.filePath))
		def attach_selected_voice(event):
			self.spawn(self.attach_file("voice"))

		@bindings.add("escape", "v", filter=has_focus(self.filePath))
		def attach_selected_video_note(event):
			self.spawn(self.attach_file("video_note"))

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
			self.spawn(self.load_pinned_picker())

		@bindings.add("escape", "b", filter=Condition(lambda: not self.any_modal_open()))
		def pin_message(event):
			self.spawn(self.change_pin(True))

		@bindings.add("escape", "u", filter=Condition(lambda: not self.any_modal_open()))
		def unpin_current_message(event):
			self.spawn(self.change_pin(False))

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

		@bindings.add("pageup", filter=~has_focus(self.scheduledView))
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

		@bindings.add("pagedown", filter=~has_focus(self.scheduledView))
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

		@bindings.add("home", filter=~(has_focus(self.composer) | has_focus(self.scheduledView)))
		def to_start(event):
			event.app.layout.focus(self.history)
			self.scroll_history_start()

		@bindings.add("end", filter=~(has_focus(self.composer) | has_focus(self.scheduledView)))
		def to_end(event):
			event.app.layout.focus(self.history)
			self.scroll_history_end()

		return bindings
