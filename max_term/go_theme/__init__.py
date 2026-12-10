# -*- coding: utf-8 -*-
"""Реестр тем — Python-порт Go-менеджера internal/tui/theme/manager.go.

Темы зарегистрированы именами RegisterTheme из Go-исходников; порядок
AvailableThemes сохранён: "opencode" первой (тема по умолчанию), остальные
по алфавиту. Модули тем сгенерированы tools/go_theme_convert.py.
"""
from .base import CAdaptiveColor, CBaseTheme
from .catppuccin import CCatppuccinTheme
from .dracula import CDraculaTheme
from .flexoki import CFlexokiTheme
from .gruvbox import CGruvboxTheme
from .monokai import CMonokaiProTheme
from .onedark import COneDarkTheme
from .opencode import COpenCodeTheme
from .tokyonight import CTokyoNightTheme
from .tron import CTronTheme

# Имя темы → класс порта (имена как RegisterTheme в Go).
THEMES = {
	"catppuccin": CCatppuccinTheme,
	"dracula": CDraculaTheme,
	"flexoki": CFlexokiTheme,
	"gruvbox": CGruvboxTheme,
	"monokai": CMonokaiProTheme,
	"onedark": COneDarkTheme,
	"opencode": COpenCodeTheme,
	"tokyonight": CTokyoNightTheme,
	"tron": CTronTheme,
}

DEFAULT_THEME = "opencode"


def theme_names():
	"""Имена тем в порядке Go AvailableThemes: opencode первой, затем алфавит."""
	return ["opencode"] + sorted(name for name in THEMES if name != "opencode")


def get_theme(name):
	"""Новый экземпляр порта темы или None, если имя не зарегистрировано."""
	aClass = THEMES.get(name)
	return aClass() if aClass is not None else None


__all__ = [
	"CAdaptiveColor", "CBaseTheme", "THEMES", "DEFAULT_THEME",
	"theme_names", "get_theme",
]