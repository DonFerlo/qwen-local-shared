import os
import re
from pathlib import Path

import psutil
from PySide6.QtCore import Qt, Signal, QSize, QTimer, QUrl, QPointF, QRectF
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPixmap, QRadialGradient, QTextDocument)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSpinBox,
    QSizePolicy, QTabWidget, QTextBrowser, QTextEdit, QVBoxLayout, QWidget)

from engine import DATA, DEFAULTS, EFFORT
from focus import desktop_apps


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
    def prose(value):
        if value.strip():
            view = Markdown()
            view.document().setMarkdown(value, QTextDocument.MarkdownDialectGitHub | QTextDocument.MarkdownNoHTML)
            layout.addWidget(view)
    offset = 0
    for match in re.finditer(r"(?ms)^ {0,3}(?P<fence>\x60{3,}|~{3,})(?P<lang>[^\n]*)\n(?P<body>.*?)^ {0,3}(?P=fence)[ \t]*$", text):
        prose(text[offset:match.start()])
        code = match["body"].removesuffix("\n")
        frame = QFrame(objectName="codeblock")
        frame.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        box = QVBoxLayout(frame)
        head = QHBoxLayout()
        head.addWidget(muted(match["lang"].strip() or "Code"))
        head.addStretch()
        head.addWidget(button("Copy", lambda checked=False, s=code: QApplication.clipboard().setText(s), "Copy code"))
        box.addLayout(head)
        body = Markdown()
        body.setObjectName("code")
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
        self.resize(550, 455)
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
        for n in (8192, 16384, 32768, 65536):
            self.context.addItem(f"{n//1024}K tokens", n)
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
                    auto_approve=self.approve.isChecked(), web=self.web.isChecked(), focus=self.mode.currentText(), apps=self.apps.toPlainText(),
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
