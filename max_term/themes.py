# -*- coding: utf-8 -*-
"""Стили приложения из тем OpenCode, портированных с Go internal/tui/theme/*.

Темы — Python-порт Go-файлов (max_term/go_theme/, инструмент
tools/go_theme_convert.py). Каждая роль темы (CBaseTheme) содержит Dark и
Light варианты, поэтому theme_style(name, mode) строит стили и для тёмного,
и для светлого оформления.

Панели приложения раскрашиваются ролями темы напрямую; там, где интерфейсу
нужна дополнительная поверхность (поле ввода, футер, диалоги), используются
50/50-смеси двух ролей — смешанные фоны всегда отличны от исходных ролей.
"""
import re

from prompt_toolkit.styles import Style

from .go_theme import DEFAULT_THEME, get_theme, theme_names


def _expand(value):
	"""Привести hex к 6-значному виду (#abc -> #aabbcc)."""
	if len(value) == 4:
		return "#" + "".join(character * 2 for character in value[1:])
	return value


def mix(left, right, weight=0.5):
	"""Линейная смесь двух цветов в sRGB (по умолчанию 50/50)."""
	aL = bytes.fromhex(left[1:])
	aR = bytes.fromhex(right[1:])
	return "#" + bytes(round(a * weight + b * (1 - weight)) for a, b in zip(aL, aR)).hex()


def ansi_rgb(rgb):
	"""RGB ближайшего цвета ANSI256, как его выбирает prompt_toolkit."""
	levels = (0, 95, 135, 175, 215, 255)
	cube = tuple(min(levels, key=lambda level: abs(level - value)) for value in rgb)
	gray = min(range(8, 239, 10), key=lambda level: abs(3 * level - sum(rgb)))
	return min((cube, (gray,) * 3), key=lambda color: sum((a - b) ** 2 for a, b in zip(color, rgb)))


def luminance(rgb):
	channels = [value / 255 for value in rgb]
	linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
		for value in channels]
	return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))


def contrast(left, right):
	dark, light = sorted((luminance(left), luminance(right)))
	return (light + 0.05) / (dark + 0.05)


def readable_color(preferred, background, text, min_ratio=4.5):
	"""Читаемый цвет на заданном фоне (учёт ANSI256-приближения).

	min_ratio — порог контраста; декоративные элементы (акцент заголовков,
	индикатор ошибки) используют 3.0, иначе их цвет скатывается к базовому
	тексту из-за грубости ANSI256-палитры.
	"""
	back = tuple(bytes.fromhex(background[1:]))
	backAnsi = ansi_rgb(back)
	best, bestRatio = preferred, 0
	for color in (preferred, text, "#ffffff", "#000000"):
		fore = tuple(bytes.fromhex(color[1:]))
		ratio = min(contrast(fore, back), contrast(ansi_rgb(fore), backAnsi))
		if ratio >= min_ratio:
			return color
		if ratio > bestRatio:
			best, bestRatio = color, ratio
	return best


def theme_style(name, mode="dark"):
	"""Style prompt_toolkit для темы name в режиме dark/light."""
	theme = get_theme(name)
	if theme is None:
		raise ValueError(f"неизвестная тема «{name}»")

	def role(sRole):
		return _expand(theme.pick(mode)[sRole])

	background = role("BackgroundColor")
	secondary = role("BackgroundSecondaryColor")
	darker = role("BackgroundDarkerColor")
	border = role("BorderNormalColor")
	borderDim = role("BorderDimColor")
	focused = role("BorderFocusedColor")
	text = role("TextColor")
	muted = role("TextMutedColor")
	accent = role("AccentColor")
	success = role("SuccessColor")
	info = role("InfoColor")
	error = role("ErrorColor")

	# Поверхности интерфейса: роли темы и их смеси. Рецепты подобраны так,
	# чтобы сайдбар, переписка, композер и диалоги различались и в ANSI256.
	# Футер продолжает фон истории. mix(A, B, w) —
	# доля w цвета A и (1-w) цвета B.
	history = mix(background, darker, 0.28)
	sidebar = mix(secondary, history, 0.58)
	header = mix(border, darker, 0.4)
	composer = mix(border, sidebar, 0.57)
	footer = history
	picker = mix(background, border, 0.25)
	field = mix(background, darker, 0.15)
	status = mix(background, secondary, 0.45)
	key = mix(background, secondary, 0.3)
	online = mix(background, success, 0.8)
	selection = focused
	chatSelection = mix(focused, sidebar, 0.24)
	reaction = mix(focused, background)
	thumb = mix(muted, border, 0.45)

	def on(sSurface, sColor):
		return readable_color(sColor, sSurface, text)

	return Style.from_dict({
		"header": f"bg:{header} {readable_color(text, header, text)} bold",
		"sidebar": f"bg:{sidebar} {readable_color(text, sidebar, text)}",
		"sidebar.title": "bold",
		"field": f"bg:{field} {readable_color(text, field, text)}",
		"history": f"bg:{history} {readable_color(text, history, text)}",
		"history.time": readable_color(mix(muted, text, 0.7), history, text),
		"history.selected": f"bg:{chatSelection}",
		"history.author": f"{on(history, text)} bold",
		"history.reactions": readable_color(mix(muted, text, 0.7), history, text),
		"conversation.title": f"{on(history, text)} bold",
		"composer": f"bg:{composer} {readable_color(text, composer, text)}",
		"composer.placeholder": on(composer, muted),
		"composer.rail": f"bg:{borderDim}",
		"composer.rail.focus": f"bg:{accent}",
		"panel.title": f"bg:{header} {readable_color(accent, header, text, 3.0)} bold",
		"status": f"bg:{status} {readable_color(text, status, text)}",
		"footer": f"bg:{footer} {readable_color(text, footer, text)}",
		"footer.key": f"bg:{key} {readable_color(text, key, text)}",
		"clear.button": f"bg:{key} {readable_color(text, key, text)} bold",
		"footer.online": f"bg:{online} {readable_color(success, online, text)} bold",
		"footer.sep": readable_color(muted, footer, text),
		"new.messages": f"bg:{accent} {readable_color(text, accent, text)} bold",
		"status.loading": readable_color(info, status, text),
		"status.unread": readable_color(success, status, text),
		"chat.current": f"{readable_color(accent, sidebar, text)} bold",
		"chat.highlight": f"bg:{selection} {readable_color(text, selection, text)} bold",
		"chat.selected": f"bg:{chatSelection} {on(chatSelection, text)}",
		"chat.selected.mark": f"bg:{chatSelection} {on(chatSelection, accent)}",
		"chat.online": readable_color(success, sidebar, text),
		"chat.offline": readable_color(text, sidebar, text),
		"group.header": f"{readable_color(muted, sidebar, text)} italic",
		"picker": f"bg:{picker} {readable_color(text, picker, text)}",
		"picker.border": f"bg:{picker} {readable_color(border, picker, text)}",
		"dim.overlay": f"bg:{darker}",
		"reaction.own": f"bg:{reaction} {readable_color(text, reaction, text)}",
		"search.hit": f"bg:{selection} {readable_color(text, selection, text)} bold",
		"reply": readable_color(info, history, text),
		"pin": readable_color(accent, history, text),
		"reply.banner": f"bg:{sidebar} {readable_color(info, sidebar, text)}",
		"link": f"{readable_color(info, history, text)} underline",
		"error.indicator": f"{readable_color(error, header, text, 3.0)} bg:{header} bold",
		"scrollbar.track": f"bg:{history}",
		"scrollbar.thumb": f"bg:{thumb}",
	})


__all__ = ["DEFAULT_THEME", "theme_names", "theme_style", "get_theme"]
