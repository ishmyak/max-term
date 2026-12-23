"""Чистый рендер истории чата в текст и кликабельные диапазоны.

Вынесен из CTerminal.render_history, чтобы хрупкая арифметика позиций
(маркеры картинок/файлов, превью, реакции) жила отдельно от виджета
prompt_toolkit и покрывалась специализированными тестами.
"""
from dataclasses import dataclass, field, replace
from datetime import datetime
import re

from .model import REACTIONS, file_marker, format_message, reaction_key, safe_text
from .thumbnails import THUMBNAIL_INDENT


def single_line(value):
	return safe_text(value).replace("\n", " ").replace("\t", " ")


@dataclass
class CHistoryLayout:
	"""Текст истории и click-диапазоны (индексы символов итогового текста)."""
	text: str
	imageRanges: list = field(default_factory=list)
	thumbnailRanges: list = field(default_factory=list)
	thumbnailRows: list = field(default_factory=list)
	fileRanges: list = field(default_factory=list)
	senderRanges: list = field(default_factory=list)
	linkRanges: list = field(default_factory=list)
	reactionRanges: list = field(default_factory=list)
	ownReactionRanges: list = field(default_factory=list)
	replyLineRanges: list = field(default_factory=list)
	replyButtonRanges: list = field(default_factory=list)
	pinnedRanges: list = field(default_factory=list)
	shareRanges: list = field(default_factory=list)
	searchRanges: list = field(default_factory=list)
	metaRanges: list = field(default_factory=list)
	messageRanges: dict = field(default_factory=dict)
	messageRows: set = field(default_factory=set)
	indentedRows: set = field(default_factory=set)


def build_history(messages, column_width, bThumbnails, bLoading=False, nThumbnailWidth=0, reactionSelector=None, sSearch="", bChannel=False):
	"""Построить layout истории.

	messages — итерируемые CMessage в хронологическом порядке.
	column_width — callable(image) -> ширина превью в колонках (до подготовки
	миниатюры отдаёт дефолт, см. CThumbnailRenderer.columns); вызывается
	только при bThumbnails.
	nThumbnailWidth — допустимая ширина ряда превью в колонках.
	reactionSelector — ключ (chatId, messageId) развёрнутого селектора реакций.
	sSearch — регистронезависимый запрос поиска: вхождения подсвечиваются
	(заполняется layout.searchRanges).
	"""
	layout = CHistoryLayout("")
	lines = []
	nOffset = 0
	nEmbeddedRows = 0
	lastDay = None
	for message in messages:
		day = datetime.fromtimestamp(message.timestamp / 1000).date() if message.timestamp else None
		bDayChanged = day is not None and day != lastDay
		# Пустая строка перед сообщением нужна, только если оно многострочное,
		# содержит ответ или начинается новый день; остальные идут подряд.
		if lines and (bDayChanged or "\n" in (message.text or "") or message.reply is not None):
			lines.append("")
			nOffset += 1
		if bDayChanged:
			sDate = " " * THUMBNAIL_INDENT + day.strftime("── %d.%m.%Y ──")
			lines.extend([sDate, ""])
			nOffset += len(sDate) + 2
			lastDay = day
		nMessageStart = nOffset
		if message.reply is not None:
			sReply = "↩ " + single_line(message.reply.sender) + ": " + single_line(message.reply.text)
			sReply = sReply[:200]
			lines.append(sReply)
			layout.replyLineRanges.append((nOffset, nOffset + len(sReply), message.chatId, message.id))
			nOffset += len(sReply) + 1
		sSender = single_line(message.sender) or "Неизвестный отправитель"
		bShowSender = not (bChannel and sSender in ("Неизвестный отправитель", "?"))
		sLine = format_message(replace(message, sender=sSender, images=[] if bThumbnails else message.images),
			show_sender=bShowSender)
		nSenderEnd = 6 + len(sSender) + 1 if bShowSender else 5
		layout.metaRanges.append((nOffset, nOffset + 5, " class:history.time"))
		if bShowSender:
			layout.metaRanges.append((nOffset + 6, nOffset + nSenderEnd, " class:history.author"))
		layout.senderRanges.append((nOffset + (6 if bShowSender else 0), nOffset + nSenderEnd, message.chatId, message.id))
		if sSearch and sLine:
			sLower = sLine.lower()
			nFrom = 0
			while True:
				nPos = sLower.find(sSearch, nFrom)
				if nPos < 0:
					break
				layout.searchRanges.append((nOffset + nPos, nOffset + nPos + len(sSearch)))
				nFrom = nPos + len(sSearch)
		if reactionSelector == (message.chatId, message.id):
			# A text heart keeps terminal and prompt_toolkit cell widths aligned.
			sControls = "[↩ " + " ".join(reaction_key(item) for item in REACTIONS) + "]"
			sLine = sLine[:nSenderEnd] + " " + sControls + sLine[nSenderEnd:]
			nReplyStart = nOffset + nSenderEnd + 2
			layout.replyLineRanges.append((nReplyStart, nReplyStart + 1, message.chatId, message.id))
			layout.replyButtonRanges.append((nReplyStart, nReplyStart + 1, message.chatId, message.id))
			nStart = nOffset + nSenderEnd + 4
			for sReaction in REACTIONS:
				layout.reactionRanges.append((nStart, nStart + len(reaction_key(sReaction)), message.chatId, message.id, sReaction))
				nStart += len(reaction_key(sReaction)) + 1
		for match in re.finditer(r"https?://[^\s<>\"'«»]+", sLine[nSenderEnd:], re.IGNORECASE):
			sUrl = match.group().rstrip(".,;:!?")
			for sOpen, sClose in (("(", ")"), ("[", "]"), ("{", "}")):
				while sUrl.endswith(sClose) and sUrl.count(sClose) > sUrl.count(sOpen):
					sUrl = sUrl[:-1]
			if sUrl.lower() not in ("http://", "https://"):
				nStart = nOffset + nSenderEnd + match.start()
				layout.linkRanges.append((nStart, nStart + len(sUrl), sUrl))
		fileMarkers = [file_marker(item) for item in message.files]
		sFiles = " ".join(fileMarkers)
		markers = [] if bThumbnails else [f"[{'Видео' if image.kind == 'video' else 'Картинка'} {nIndex + 1} · F2]" for nIndex, image in enumerate(message.images)]
		sImages = " ".join(markers)
		# Маркеры файлов идут после маркеров картинок, поэтому старт
		# картинок — от конца строки за вычетом обоих сегментов.
		nStart = nOffset + len(sLine) - len(sImages) - (len(sFiles) + 1 if sFiles else 0)
		for sMarker, image in zip(markers, message.images):
			layout.imageRanges.append((nStart, nStart + len(sMarker), image))
			nStart += len(sMarker) + 1
		if sFiles:
			nStart = nOffset + len(sLine) - len(sFiles)
			for sMarker, file in zip(fileMarkers, message.files):
				layout.fileRanges.append((nStart, nStart + len(sMarker), file))
				nStart += len(sMarker) + 1
		nRow = len(lines) + nEmbeddedRows
		nContinuationRows = sLine.count("\n")
		layout.messageRows.add(nRow)
		layout.indentedRows.update(range(nRow + 1, nRow + 1 + nContinuationRows))
		lines.append(sLine)
		nEmbeddedRows += nContinuationRows
		nOffset += len(sLine) + 1
		for nPinnedId in message.pins:
			# Ссылка на закреплённое сообщение вместо служебного [CONTROL]:
			# клик прокручивает историю к закреплённому сообщению (если оно
			# загружено) либо сообщает о необходимости подгрузить историю.
			sPinned = "📌 Закреплённое сообщение"
			lines.append(sPinned)
			layout.pinnedRanges.append((nOffset, nOffset + len(sPinned), message.chatId, message.id, nPinnedId))
			nOffset += len(sPinned) + 1
		for share in message.shares:
			# Превью ссылки (SHARE): подчёркнутая кликабельная строка,
			# клик открывает url в браузере (open_link). Без схемы — https.
			if not share.url:
				continue
			sUrl = share.url if re.match(r"^https?://", share.url) else "https://" + share.url
			sShare = "🔗 " + single_line(share.title or share.url)
			lines.append(sShare)
			layout.shareRanges.append((nOffset, nOffset + len(sShare), sUrl))
			nOffset += len(sShare) + 1
		if bThumbnails:
			rows = []
			row = []
			nColumn = THUMBNAIL_INDENT
			for image in message.images:
				nWidth = column_width(image)
				if row and nColumn + nWidth >= nThumbnailWidth:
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
					layout.thumbnailRows.append((nStart, image))
					for nRow in range(2):
						nRowStart = nStart + nRow * (nLineWidth + 1)
						layout.thumbnailRanges.append((nRowStart, nRowStart + nWidth, image))
				lines.extend([" " * nLineWidth] * 2)
				nOffset += (nLineWidth + 1) * 2
		items = [(sReaction, nCount) for sReaction, nCount in message.reactions.items() if nCount > 0]
		if items:
			labels = [single_line(reaction_key(sReaction)) + " " + str(nCount) for sReaction, nCount in items]
			sReactions = " ".join(labels)
			layout.indentedRows.add(len(lines) + nEmbeddedRows)
			lines.append(sReactions)
			layout.metaRanges.append((nOffset, nOffset + len(sReactions), " class:history.reactions"))
			nStart = nOffset
			for (sReaction, nCount), sLabel in zip(items, labels):
				layout.reactionRanges.append((nStart, nStart + len(sLabel), message.chatId, message.id, sReaction))
				if reaction_key(sReaction) == reaction_key(message.ownReaction):
					layout.ownReactionRanges.append((nStart, nStart + len(sLabel)))
				nStart += len(sLabel) + 1
			nOffset += len(sReactions) + 1
		layout.messageRanges[message.chatId, message.id] = (nMessageStart, nOffset - 1)
	sText = "\n".join(lines)
	if not sText:
		sText = ("Загрузка сообщений… нажмите F4, если история задержится"
			if bLoading else "Сообщений пока нет. Напишите первое сообщение (Enter).")
	layout.text = sText
	return layout
