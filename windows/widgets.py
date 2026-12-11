import os
import re
from pathlib import Path

import psutil
from PySide6.QtCore import Qt, Signal, QSize, QTimer, QUrl, QPointF, QRectF
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QLinearGradient, QPainter, QPainterPath,
                           QPalette, QPen, QPixmap, QRadialGradient, QTextCharFormat, QTextCursor, QTextDocument,
                           QTextFrameFormat, QTextTable)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSpinBox,
    QSizePolicy, QTabWidget, QTextBrowser, QTextEdit, QVBoxLayout, QWidget)

from engine import DATA, DEFAULTS, EFFORT
from focus import desktop_apps


# Colors and icons follow the macOS app: system-gray text, hairline borders, Segoe Fluent Icons in
# place of SF Symbols. THEME starts light so widgets work before stylesheet() runs.
# Light values are sampled from the macOS app's own snapshot (QwenLocal --snapshot), including its purple accent.
LIGHT = dict(bg="#ffffff", side="#f0f0f0", ink="#1d1d1f", faint="#808080", tertiary="#b8b8b8", line="#e0e0e0",
             rule="#d9d9d9", soft="#f0f0f0", hover="#d6d6d6", button="#e4e4e4", chip="#f2f2f2",
             accent="#8a4292", danger="#d12f2f", warn="#e08a10", codebg="#f7f7f7", codehead="#ececec",
             tablehead="#f4f4f4", placeholder="#c0c0c0", focus="#c8c8c8")
DARK = dict(bg="#1e1e1e", side="#2a2a2a", ink="#ececec", faint="#9a9a9a", tertiary="#666666", line="#3a3a3a",
            rule="#3f3f3f", soft="#2f2f2f", hover="#454545", button="#363636", chip="#303030",
            accent="#c07fd0", danger="#ff6b6b", warn="#f0a040", codebg="#252525", codehead="#2e2e2e",
            tablehead="#2a2a2a", placeholder="#6a6a6a", focus="#5a5a5a")
THEME = dict(LIGHT)
ICON_FONT = "Segoe Fluent Icons"
GLYPHS = dict(add="\uE710", close="\uE711", settings="\uE713", stop="\uE71A", link="\uE71B", search="\uE721",
              refresh="\uE72C", up="\uE74A", pause="\uE769", chevron="\uE76C", chevron_down="\uE70D",
              globe="\uE774", warning="\uE7BA", doc="\uE8A5", folder="\uE8B7", copy="\uE8C8", edit="\uE70F",
              bolt="\uE945", bulb="\uEA80", shield="\uEA18")


def theme(app):
    dark = app.palette().color(QPalette.Window).lightness() < 128
    THEME.clear()
    THEME.update(DARK if dark else LIGHT)
    palette = app.palette()
    for role in (QPalette.Link, QPalette.LinkVisited):
        palette.setColor(role, QColor(THEME["accent"]))
    palette.setColor(QPalette.PlaceholderText, QColor(THEME["placeholder"]))
    app.setPalette(palette)
    return THEME


def glyph(name, color=None, px=16):
    scale = 2
    pix = QPixmap(px * scale, px * scale)
    pix.fill(Qt.transparent)
    paint = QPainter(pix)
    paint.setRenderHint(QPainter.TextAntialiasing)
    font = QFont(ICON_FONT)
    font.setPixelSize(px * scale)
    paint.setFont(font)
    if name == "pausecircle":  # SF "pause.circle"
        paint.setRenderHint(QPainter.Antialiasing)
        color = QColor(color or THEME["faint"])
        size = px * scale
        paint.setPen(QPen(color, size * .07))
        paint.drawEllipse(QRectF(size * .1, size * .1, size * .8, size * .8))
        paint.setPen(Qt.NoPen)
        paint.setBrush(color)
        for left in (.38, .54):
            paint.drawRoundedRect(QRectF(size * left, size * .32, size * .08, size * .36), 1, 1)
    elif name == "stopfill":  # SF "stop.fill": a solid rounded square
        paint.setRenderHint(QPainter.Antialiasing)
        paint.setPen(Qt.NoPen)
        paint.setBrush(QColor(color or THEME["faint"]))
        side = px * scale * .62
        paint.drawRoundedRect(QRectF((px * scale - side) / 2, (px * scale - side) / 2, side, side), side * .18, side * .18)
    else:
        paint.setPen(QColor(color or THEME["faint"]))
        paint.drawText(pix.rect(), Qt.AlignCenter, GLYPHS[name])
    paint.end()
    pix.setDevicePixelRatio(scale)
    return pix


def sym(name, color=None, px=16):
    return QIcon(glyph(name, color, px))


def glyph_label(name, color=None, px=14):
    label = QLabel()
    label.setPixmap(glyph(name, color, px))
    label.setFixedSize(px + 2, px + 2)
    label.setAlignment(Qt.AlignCenter)
    return label


class Spinner(QWidget):
    """A small circular activity indicator, like the macOS ProgressView."""
    def __init__(self, size=14):
        super().__init__()
        self.setFixedSize(size, size)
        self.angle = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(40)

    def tick(self):
        self.angle = (self.angle + 24) % 360
        self.update()

    def paintEvent(self, event):
        paint = QPainter(self)
        paint.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(THEME["faint"]), 1.6)
        pen.setCapStyle(Qt.RoundCap)
        paint.setPen(pen)
        paint.drawArc(QRectF(1.5, 1.5, self.width() - 3, self.height() - 3), -self.angle * 16, 270 * 16)


class Disclosure(QWidget):
    """A clickable row that shows or hides details: a chevron, an optional icon, a label and a badge."""
    toggled = Signal(bool)

    def __init__(self, text, icon=None, badge=None):
        super().__init__()
        self.opened = False
        self.chevron_color = THEME["tertiary"] if icon else THEME["faint"]
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(6)
        self.chevron = QLabel()
        self.chevron.setFixedSize(12, 12)
        if icon:
            row.addWidget(glyph_label(icon, None, 14))
        else:
            row.addWidget(self.chevron)
        self.label = QLabel(text, objectName="disclosure")
        self.label.setTextFormat(Qt.PlainText)
        row.addWidget(self.label)
        if badge:
            row.addWidget(glyph_label(badge, THEME["warn"], 12))
        if icon:
            row.addWidget(self.chevron)
        self.paint_chevron()

    def paint_chevron(self):
        self.chevron.setPixmap(glyph("chevron_down" if self.opened else "chevron", self.chevron_color, 10))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.opened = not self.opened
            self.paint_chevron()
            self.toggled.emit(self.opened)


def polish(doc):
    """Bring Qt's Markdown rendering closer to the macOS app: lighter headings, airy lines, hairline tables."""
    doc.setIndentWidth(20)
    sizes = {1: 15.5, 2: 13.5}
    block = doc.begin()
    while block.isValid():
        cursor = QTextCursor(block)
        fmt = block.blockFormat()
        level = fmt.headingLevel()
        if not cursor.currentTable():
            fmt.setLineHeight(135, 1)  # proportional
        if level:
            fmt.setTopMargin(10)
            fmt.setBottomMargin(4)
        cursor.setBlockFormat(fmt)
        if level:
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            heading = QTextCharFormat()
            heading.setFontPointSize(sizes.get(level, 11.5))
            heading.setFontWeight(QFont.DemiBold)
            cursor.mergeCharFormat(heading)
        block = block.next()
    for frame in doc.rootFrame().childFrames():
        if isinstance(frame, QTextTable):
            fmt = frame.format()
            fmt.setBorder(0)
            fmt.setBorderCollapse(True)
            fmt.setCellSpacing(0)
            fmt.setCellPadding(0)
            frame.setFormat(fmt)
            outer, rule = QColor(THEME["line"]), QColor(THEME["soft"])
            rows, columns = frame.rows(), frame.columns()
            for r in range(rows):
                for col in range(columns):
                    cell = frame.cellAt(r, col)
                    cf = cell.format().toTableCellFormat()
                    cf.setTopPadding(6)
                    cf.setBottomPadding(6)
                    cf.setLeftPadding(10)
                    cf.setRightPadding(14)
                    for side, width, brush in [("Top", 1 if r == 0 else 0, outer),
                                               ("Bottom", 1, outer if r == rows - 1 else rule),
                                               ("Left", 1 if col == 0 else 0, outer),
                                               ("Right", 1 if col == columns - 1 else 0, outer)]:
                        getattr(cf, f"set{side}Border")(width)
                        getattr(cf, f"set{side}BorderBrush")(brush)
                        getattr(cf, f"set{side}BorderStyle")(QTextFrameFormat.BorderStyle_Solid)
                    if r == 0:
                        cf.setBackground(QColor(THEME["tablehead"]))
                    cell.setFormat(cf)


def icon(size=256):
    p = QPixmap(size, size)
    p.fill(Qt.transparent)
    draw = QPainter(p)
    draw.scale(size/100, size/100)
    draw.setRenderHint(QPainter.Antialiasing)
    draw.setPen(Qt.NoPen)
    gradient = QLinearGradient(0, 0, 0, 100)
    gradient.setColorAt(0, QColor("#1c1c24"))
    gradient.setColorAt(1, QColor("#332b4c"))
    draw.setBrush(gradient)
    draw.drawRoundedRect(QRectF(6, 6, 88, 88), 20, 20)
    glow = QRadialGradient(50, 50, 30)
    glow.setColorAt(0, QColor(140, 115, 255, 140))
    glow.setColorAt(1, Qt.transparent)
    draw.setBrush(glow)
    draw.drawEllipse(QPointF(50, 50), 30, 30)
    star = QPainterPath(QPointF(50, 24))
    for curve in [(56,44,56,44,76,50), (56,56,56,56,50,76),
                  (44,56,44,56,24,50), (44,44,44,44,50,24)]:
        star.cubicTo(*curve)
    draw.setBrush(QColor("#f8f8f8"))
    draw.drawPath(star)
    draw.end()
    return QIcon(p)


def button(text, fn, tip=None):
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(fn)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    return b


class Composer(QTextEdit):
    submit = Signal()
    pasted = Signal(object)  # a QImage pasted from the clipboard

    def canInsertFromMimeData(self, source):
        return source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasImage():
            self.pasted.emit(source.imageData())
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.modifiers() & (Qt.ShiftModifier | Qt.AltModifier):
                self.submit.emit()
                return
        super().keyPressEvent(event)


class ChatDocument(QTextDocument):
    def loadResource(self, kind, url):
        # A Markdown image in a model reply must never fetch a network or local file.
        return None


class Markdown(QTextBrowser):
    def __init__(self):
        super().__init__()
        self.setDocument(ChatDocument(self))
        self.document().setDocumentMargin(0)
        self.setOpenLinks(False)
        self.anchorClicked.connect(self.open_link)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(self.Shape.NoFrame)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        self.setLineWrapMode(QTextEdit.WidgetWidth)

    def show_markdown(self, text):
        self.document().setMarkdown(text, QTextDocument.MarkdownDialectGitHub | QTextDocument.MarkdownNoHTML)
        polish(self.document())

    def open_link(self, url):
        if url.scheme() in {"http", "https"}:
            QDesktopServices.openUrl(url)

    def fit(self, size):
        self.setFixedHeight(max(1, int(size.height()) + 4))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.document().setTextWidth(self.viewport().width())


def muted(text):
    widget = QLabel(text)
    widget.setObjectName("muted")
    widget.setTextFormat(Qt.PlainText)
    return widget


def rendered_reply(text):
    """Render completed code fences with the language and Copy action from the Swift UI."""
    widget = QWidget()
    widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    def prose(value):
        if value.strip():
            view = Markdown()
            view.show_markdown(value)
            layout.addWidget(view)
    offset = 0
    for match in re.finditer(r"(?ms)^ {0,3}(?P<fence>\x60{3,}|~{3,})(?P<lang>[^\n]*)\n(?P<body>.*?)^ {0,3}(?P=fence)[ \t]*$", text):
        prose(text[offset:match.start()])
        code = match["body"].removesuffix("\n")
        frame = QFrame(objectName="codeblock")
        frame.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        box = QVBoxLayout(frame)
        box.setContentsMargins(1, 1, 1, 1)
        box.setSpacing(0)
        bar = QFrame(objectName="codehead")
        head = QHBoxLayout(bar)
        head.setContentsMargins(12, 3, 4, 3)
        lang = muted(match["lang"].strip() or "Code")
        lang.setObjectName("codelang")
        head.addWidget(lang)
        head.addStretch()
        copy = button("Copy", lambda checked=False, s=code: QApplication.clipboard().setText(s), "Copy code")
        copy.setObjectName("subtle")
        copy.setIcon(sym("copy", None, 13))
        head.addWidget(copy)
        box.addWidget(bar)
        body = Markdown()
        body.setObjectName("code")
        body.document().setDocumentMargin(12)
        body.setPlainText(code)
        box.addWidget(body)
        layout.addWidget(frame)
        offset = match.end()
    prose(text[offset:])
    return widget


class Settings(QDialog):
    def __init__(self, parent, values, tab=0):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(550, 485)
        self.values = values.copy()
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        forms = []
        for title in ["General", "Focus", "Model"]:
            page = QWidget()
            form = QFormLayout(page)
            form.setContentsMargins(18, 18, 18, 18)
            form.setVerticalSpacing(12)
            forms.append(form)
            tabs.addTab(page, title)
        general, focus, model = forms
        self.effort = QComboBox()
        for key, value in EFFORT.items():
            self.effort.addItem(value, key)
        self.effort.setCurrentIndex(self.effort.findData(values["effort"]))
        general.addRow("Default thinking", self.effort)
        self.web = QCheckBox("Search the web when a question needs it (queries go to Exa)")
        self.web.setChecked(values["web"])
        general.addRow(self.web)
        self.tor = QCheckBox("Send the model's browser through Tor (hides your IP; slower, some sites block it)")
        self.tor.setChecked(values.get("tor", False))
        general.addRow(self.tor)
        self.compact = QCheckBox("Compact the conversation automatically when the context is nearly full")
        self.compact.setChecked(values["auto_compact"])
        general.addRow(self.compact)
        self.approve = QCheckBox("Let the model change project files without asking")
        self.approve.setChecked(values["auto_approve"])
        general.addRow(self.approve)
        self.prompt = QTextEdit()
        self.prompt.setPlainText(values["prompt"])
        general.addRow("System prompt", self.prompt)
        general.addRow("", button("Reset to default", lambda: self.prompt.setPlainText(DEFAULTS["prompt"])))
        self.mode = QComboBox()
        self.mode.addItems(["Off", "Only while the model is answering", "The whole time Qwen Local is open"])
        self.mode.setCurrentText(values["focus"])
        focus.addRow("Pause other apps", self.mode)
        self.scope = QComboBox()
        self.scope.addItems(["Selected apps", "All other desktop apps"])
        self.scope.setCurrentIndex(int(values["focus_all"]))
        focus.addRow("Apps to pause", self.scope)
        self.apps = QTextEdit()
        self.apps.setPlainText(values["apps"])
        self.excluded = QTextEdit()
        self.excluded.setPlainText(values["excluded"])
        self.apps.setPlaceholderText("One executable name per line")
        self.app_label = QLabel()
        focus.addRow(self.app_label, self.apps)
        focus.addRow("Never pause", self.excluded)
        def update_scope():
            all_apps = bool(self.scope.currentIndex())
            focus.setRowVisible(self.apps, not all_apps)
            focus.setRowVisible(self.excluded, all_apps)
            self.app_label.setText("Selected apps")
        self.scope.currentIndexChanged.connect(update_scope)
        update_scope()
        add = QPushButton("Add a running app")
        menu = QMenu(add)
        def choices():
            menu.clear()
            names = set()
            for proc in desktop_apps().values():
                try:
                    names.add(proc.name())
                except (psutil.Error, OSError):
                    pass
            for name in sorted(names):
                editor = self.excluded if self.scope.currentIndex() else self.apps
                menu.addAction(name, lambda checked=False, n=name, field=editor: field.append(n))
        menu.aboutToShow.connect(choices)
        add.setMenu(menu)
        focus.addRow("", add)
        hint = muted("Switch to a paused app to resume it. Closing Qwen Local resumes all selected apps.")
        hint.setWordWrap(True)
        focus.addRow(hint)
        self.directory = QLineEdit(values["directory"])
        row = QHBoxLayout()
        row.addWidget(self.directory)
        def choose():
            path = QFileDialog.getExistingDirectory(self, "Folder containing both verified GGUF shards", self.directory.text())
            if path:
                self.directory.setText(path)
        row.addWidget(button("Choose…", choose))
        model.addRow("Model folder", row)
        self.context = QComboBox()
        # Measured on an RTX 4060 8 GB with MTP on: 96K keeps full speed; 128K moves layers to the CPU and is
        # about 30% slower (without MTP 128K costs only 3%).
        for n in (8192, 16384, 32768, 65536, 98304, 131072):
            self.context.addItem(f"{n//1024}K tokens" + (" (slower)" if n > 98304 else ""), n)
        self.context.setCurrentIndex(self.context.findData(values["context"]))
        model.addRow("Context length", self.context)
        self.threads = QSpinBox()
        self.threads.setRange(1, os.cpu_count() or 8)
        self.threads.setValue(values["threads"])
        model.addRow("CPU threads", self.threads)
        self.reserve = QSpinBox()
        self.reserve.setRange(256, 16384)
        self.reserve.setSingleStep(256)
        self.reserve.setValue(values["reserve"])
        self.reserve.setSuffix(" MiB")
        model.addRow("GPU memory reserve", self.reserve)
        self.mtp = QCheckBox("Speculative decoding (MTP)")
        self.mtp.setChecked(values["mtp"])
        model.addRow(self.mtp)
        self.extra = QLineEdit(values["extra"])
        model.addRow("Extra engine arguments", self.extra)
        logs = QHBoxLayout()
        logs.addWidget(button("Show engine log", self.show_log))
        logs.addWidget(button("Open log file", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA / "server.log")))))
        model.addRow(logs)
        tabs.setCurrentIndex(tab)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_values(self):
        return dict(prompt=self.prompt.toPlainText(), effort=self.effort.currentData(), context=self.context.currentData(),
                    threads=self.threads.value(), mtp=self.mtp.isChecked(), reserve=self.reserve.value(),
                    auto_approve=self.approve.isChecked(), web=self.web.isChecked(), tor=self.tor.isChecked(),
                    auto_compact=self.compact.isChecked(), focus=self.mode.currentText(), apps=self.apps.toPlainText(),
                    focus_all=bool(self.scope.currentIndex()), excluded=self.excluded.toPlainText(),
                    extra=self.extra.text(), directory=self.directory.text())

    def show_log(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Engine log")
        dialog.resize(720, 460)
        layout = QVBoxLayout(dialog)
        view = QTextEdit()
        view.setReadOnly(True)
        path = DATA / "server.log"
        if path.exists():
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 100_000))
                view.setPlainText(stream.read().decode("utf-8", errors="replace"))
        layout.addWidget(view)
        layout.addWidget(button("Close", dialog.accept), 0, Qt.AlignRight)
        dialog.exec()
