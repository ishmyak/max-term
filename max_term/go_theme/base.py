# -*- coding: utf-8 -*-
"""Python-порт Theme API из opencode internal/tui/theme/theme.go.

Структура повторяет Go-интерфейс:
- lipgloss.AdaptiveColor  -> CAdaptiveColor (Dark/Light варианты одного цвета);
- BaseTheme               -> CBaseTheme (поля-роли со значениями по умолчанию);
- конкретные темы         -> max_term/go_theme/<имя>.py (сгенерированы
  tools/go_theme_convert.py из internal/tui/theme/<имя>.go).

Поля CBaseTheme и их порядок совпадают с Go BaseTheme, включая роли для
diff-просмотра, markdown и подсветки синтаксиса, чтобы порт оставался
полным аналогом исходника. Приложение (max_term/themes.py) потребляет
только подмножество ролей через .pick("dark"|"light").
"""


class CAdaptiveColor:
	"""Аналог lipgloss.AdaptiveColor: цвет с вариантами для тёмного и светлого фона."""

	__slots__ = ("Dark", "Light")

	def __init__(self, Dark="", Light=""):
		self.Dark = Dark
		self.Light = Light

	def pick(self, sMode):
		"""Вернуть hex-строку выбранного режима ("dark" или "light")."""
		return self.Dark if sMode == "dark" else self.Light

	def __repr__(self):
		return f"CAdaptiveColor(Dark={self.Dark!r}, Light={self.Light!r})"


class CBaseTheme:
	"""Аналог Go BaseTheme: набор ролей темы с пустыми значениями по умолчанию."""

	ROLES = (
		# Base colors
		"PrimaryColor", "SecondaryColor", "AccentColor",
		# Status colors
		"ErrorColor", "WarningColor", "SuccessColor", "InfoColor",
		# Text colors
		"TextColor", "TextMutedColor", "TextEmphasizedColor",
		# Background colors
		"BackgroundColor", "BackgroundSecondaryColor", "BackgroundDarkerColor",
		# Border colors
		"BorderNormalColor", "BorderFocusedColor", "BorderDimColor",
		# Diff view colors
		"DiffAddedColor", "DiffRemovedColor", "DiffContextColor",
		"DiffHunkHeaderColor", "DiffHighlightAddedColor", "DiffHighlightRemovedColor",
		"DiffAddedBgColor", "DiffRemovedBgColor", "DiffContextBgColor",
		"DiffLineNumberColor", "DiffAddedLineNumberBgColor", "DiffRemovedLineNumberBgColor",
		# Markdown colors
		"MarkdownTextColor", "MarkdownHeadingColor", "MarkdownLinkColor",
		"MarkdownLinkTextColor", "MarkdownCodeColor", "MarkdownBlockQuoteColor",
		"MarkdownEmphColor", "MarkdownStrongColor", "MarkdownHorizontalRuleColor",
		"MarkdownListItemColor", "MarkdownListEnumerationColor", "MarkdownImageColor",
		"MarkdownImageTextColor", "MarkdownCodeBlockColor",
		# Syntax highlighting colors
		"SyntaxCommentColor", "SyntaxKeywordColor", "SyntaxFunctionColor",
		"SyntaxVariableColor", "SyntaxStringColor", "SyntaxNumberColor",
		"SyntaxTypeColor", "SyntaxOperatorColor", "SyntaxPunctuationColor",
	)

	def __init__(self):
		for sRole in self.ROLES:
			setattr(self, sRole, CAdaptiveColor())

	def pick(self, sMode):
		"""Словарь роль → hex-цвет выбранного режима (в порядке ROLES)."""
		return {sRole: getattr(self, sRole).pick(sMode) for sRole in self.ROLES}

	def __repr__(self):
		return f"<{type(self).__name__}: {len(self.ROLES)} ролей>"