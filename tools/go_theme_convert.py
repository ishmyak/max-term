#!/usr/bin/env python3
"""Конвертация Go-тем OpenCode (internal/tui/theme/*.go) в Python-порт.

Исходники лежат в tools/opencode_theme/ (см. SOURCE.txt, коммит
73ee493265acf15fcd8caab2bc8cd3bd375b63cb). Результат — модули
max_term/go_theme/*.py, повторяющие структуру Go Theme API:

  type BaseTheme struct { PrimaryColor lipgloss.AdaptiveColor; ... }

Здесь каждое поле становится CAdaptiveColor(Dark=..., Light=...), имена
классов соответствуют Go-типам (C+GoType), имя файла — имени регистрации
темы в Go (RegisterTheme). Рабочая копия порта проверяется командой
--check: она регенерирует модули во временный каталог и сравнивает с
фактическими файлами max_term/go_theme/.

Примеры:
  tools/go_theme_convert.py                # сгенерировать порт
  tools/go_theme_convert.py --check        # проверить соответствие порта исходникам
"""
import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GO_DIR = ROOT / "tools" / "opencode_theme"
OUT_DIR = ROOT / "max_term" / "go_theme"
SOURCE_SHA = "73ee493265acf15fcd8caab2bc8cd3bd375b63cb"

# Тема по умолчанию в приложении (как opencode — первая в списке менеджера Go).
DEFAULT_THEME = "opencode"

# Go-файлы-темы; остальные (theme.go, manager.go, theme_test.go) — каркас.
THEME_FILES = (
	"catppuccin", "dracula", "flexoki", "gruvbox", "monokai",
	"onedark", "opencode", "tokyonight", "tron",
)

# Палитра catppuccin/go (github.com/catppuccin/go), из которой берёт цвета
# catppuccin.go через mocha.X().Hex / latte.X().Hex. Значения — официальные
# hex из https://catppuccin.com (Mocha — тёмный вариант, Latte — светлый).
CATPPUCCIN = {
	"Mocha": {
		"rosewater": "#F5E0DC", "flamingo": "#F2CDCD", "pink": "#F5C2E7",
		"mauve": "#CBA6F7", "red": "#F38BA8", "maroon": "#EBA0AC",
		"peach": "#FAB387", "yellow": "#F9E2AF", "green": "#A6E3A1",
		"teal": "#94E2D5", "sky": "#89DCEB", "sapphire": "#74C7EC",
		"blue": "#89B4FA", "lavender": "#B4BEFE", "text": "#CDD6F4",
		"subtext1": "#BAC2DE", "subtext0": "#A6ADC8", "overlay2": "#9399B2",
		"overlay1": "#7F849C", "overlay0": "#6C7086", "surface2": "#585B70",
		"surface1": "#45475A", "surface0": "#313244", "base": "#1E1E2E",
		"mantle": "#181825", "crust": "#11111B",
	},
	"Latte": {
		"rosewater": "#DC8A78", "flamingo": "#DD7878", "pink": "#EA76CB",
		"mauve": "#8839EF", "red": "#D20F39", "maroon": "#E64553",
		"peach": "#FE640B", "yellow": "#DF8E1D", "green": "#40A02B",
		"teal": "#179299", "sky": "#04A5E5", "sapphire": "#209FB5",
		"blue": "#1E66F5", "lavender": "#7287FD", "text": "#4C4F69",
		"subtext1": "#5C5F77", "subtext0": "#6C6F85", "overlay2": "#7C7F93",
		"overlay1": "#8C8FA1", "overlay0": "#9CA0B0", "surface2": "#ACB0BE",
		"surface1": "#BCC0CC", "surface0": "#CCD0DA", "base": "#EFF1F5",
		"mantle": "#E6E9EF", "crust": "#DCE0E8",
	},
}

# Имена цветов в перечислении catppuccin.go: названия методов палитры
# (mocha.Blue().Hex) и имя палитры в файле (mocha/latte).
CATPPUCCIN_ALIASES = {"mocha": "Mocha", "latte": "Latte"}


def base_field_order(source):
	"""Порядок полей BaseTheme из Go-интерфейса (theme.go)."""
	src = source.read_text(encoding="utf-8")
	block = re.search(r"type BaseTheme struct \{(.*?)\n\}", src, re.S).group(1)
	return re.findall(r"\b(\w+Color)\s+lipgloss\.AdaptiveColor", block)


def go_constants(src):
	"""Карта Go-констант/переменных файла: имя → шестнадцатеричный цвет."""
	return dict((sName, sColor) for sName, sColor, _ in
		re.findall(r"^\s*(\w+)\s*(?::=|=)\s*\"(#[0-9a-fA-F]{3,8})\"(\s*//.*)?$", src, re.M))


def resolve_color(sExpression, aConstants):
	"""Привести значение поля AdaptiveColor к строке "#rrggbb"."""
	sExpression = sExpression.strip().strip('"')
	if re.fullmatch(r"#[0-9a-fA-F]{3,8}", sExpression):
		return sExpression
	m = re.fullmatch(r"(mocha|latte)\.(\w+)\(\)\.Hex", sExpression)
	if m:
		return CATPPUCCIN[CATPPUCCIN_ALIASES[m.group(1)]][m.group(2).lower()]
	if sExpression in aConstants:
		return aConstants[sExpression]
	raise SystemExit(f"не удалось разобрать цвет темы: {sExpression!r}")


def theme_assignments(path):
	"""Имя регистрации, Python-имя класса и цвета из Go-файла темы."""
	src = path.read_text(encoding="utf-8")
	aConstants = go_constants(src)
	sName = re.search(r'RegisterTheme\("([^"]+)",', src).group(1)
	sGoType = re.search(r"type (\w+) struct", src).group(1)
	sBody = re.search(r"func New\w+Theme\(\) \*?\w+ \{(.*?)return theme\s*\}", src, re.S).group(1)
	aColors = {}
	for m in re.finditer(r"theme\.(\w+Color)\s*=\s*lipgloss\.AdaptiveColor\s*\{\s*Dark:\s*([^,]+),\s*(?://[^\n]*)?\s*Light:\s*([^,]+),\s*(?://[^\n]*)?\s*\}", sBody, re.S):
		aColors[m.group(1)] = (resolve_color(m.group(2).strip(), aConstants), resolve_color(m.group(3).strip(), aConstants))
	return sName, sGoType, aColors


def render_module(sName, sGoType, aColors, aOrder):
	lines = [
		'# -*- coding: utf-8 -*-',
		'"""Автоматически сгенерировано tools/go_theme_convert.py. Не редактировать.',
		f'Источник: opencode internal/tui/theme/{sName}.go (коммит {SOURCE_SHA})."""',
		'',
		'from .base import CAdaptiveColor, CBaseTheme',
		'',
		'',
		f'class C{sGoType}(CBaseTheme):',
		'\t"""Python-порт Go-темы %s из internal/tui/theme/%s.go."""' % (sName, sName),
		'',
		'\tdef __init__(self):',
		'\t\tsuper().__init__()',
	]
	for sField in aOrder:
		sDark, sLight = aColors.get(sField, ("", ""))
		lines.append('\t\tself.%s = CAdaptiveColor(Dark="%s", Light="%s")' % (sField, sDark, sLight))
	lines.append('')
	return "\n".join(lines)


def build_port():
	"""Сгенерировать dict имя-файла → содержимое модуля."""
	aOrder = base_field_order(GO_DIR / "theme.go")
	result = {}
	for sName in THEME_FILES:
		sReg, sGoType, aColors = theme_assignments(GO_DIR / (sName + ".go"))
		if sReg != sName:
			raise SystemExit(f"{sName}.go: имя регистрации «{sReg}» не совпадает с именем файла")
		result[sName] = render_module(sReg, sGoType, aColors, aOrder)
	return result


def generate():
	OUT_DIR.mkdir(parents=True, exist_ok=True)
	for sName, sContent in build_port().items():
		(OUT_DIR / (sName + ".py")).write_text(sContent.rstrip("\n") + "\n", encoding="utf-8")
	print(f"Сгенерировано {len(THEME_FILES)} модулей тем в {OUT_DIR}")


def check():
	with tempfile.TemporaryDirectory() as directory:
		oDir = Path(directory)
		for sName, sContent in build_port().items():
			oActual = OUT_DIR / (sName + ".py")
			if not oActual.exists():
				print(f"Нет модуля {oActual}")
				return 1
			oFresh = oDir / (sName + ".py")
			oFresh.write_text(sContent.rstrip("\n") + "\n", encoding="utf-8")
			if oFresh.read_bytes() != oActual.read_bytes():
				print(f"Порт {sName}.py расходится с исходником {GO_DIR / (sName + '.go')}")
				print(f"  обновите: tools/go_theme_convert.py")
				return 1
	print("Порт соответствует Go-исходникам")
	return 0


def main():
	oParser = argparse.ArgumentParser(description=__doc__)
	oParser.add_argument("--check", action="store_true", help="сверить порт с Go-исходниками")
	aArgs = oParser.parse_args()
	sys.exit(check() if aArgs.check else (generate() or 0))


if __name__ == "__main__":
	main()