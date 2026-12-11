import base64
import datetime as dt
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QLockFile, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPalette, QPixmap, QShortcut,
                           QTextDocument)
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QPlainTextEdit, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTextEdit, QVBoxLayout, QWidget)

from engine import (COMPACT_AT, DATA, DEFAULTS, EFFORT, HERE, OLD_MODEL_DIRS, OLD_PROMPTS, Engine, Stream, compact_body,
    estimate_tokens, needs_compaction, read, request_body, save, tools, xml_calls)
from images import image_data
from project import attachment, run_tool
from web_access import NAMES as WEB_TOOLS, read_links, run_web_tool, supplied_links
from browser import NAMES as BROWSER_TOOLS, run_browser_tool
from engine_core import fit_tokens
from urllib.parse import urlsplit

from widgets import (THEME, Composer, Disclosure, Markdown, Settings, Spinner, button, glyph, glyph_label, icon,
    muted, rendered_reply, sym, theme)


def clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())


def plain(text=""):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def horizontal():
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    return row


def stylesheet(app):
    c = theme(app)
    return """
        QWidget {{font-family:'Segoe UI'; font-size:14px; color:{ink};}}
        QMainWindow, QWidget#main, QWidget#paper, QScrollArea, QTextBrowser {{background:{bg}; border:0;}}
        QFrame#side, QListWidget {{background:{side}; border:0;}}
        QFrame#side {{border-right:1px solid {rule};}}
        QPushButton {{background:transparent; border:0; padding:5px 8px; border-radius:6px;}}
        QPushButton:hover {{background:{hover};}}
        QPushButton:disabled {{color:{faint};}}
        QPushButton#new {{background:{button}; text-align:left; padding:8px 10px; border-radius:8px;}}
        QPushButton#new:hover {{background:{hover};}}
        QListWidget {{outline:0;}}
        QListWidget::item {{padding:6px 8px; border-radius:6px;}}
        QListWidget::item:selected {{background:{hover}; color:{ink};}}
        QLabel#muted, QPushButton#subtle {{color:{faint}; font-size:12px;}}
        QPushButton#subtle {{padding:3px 6px;}}
        QLabel#tertiary {{color:{tertiary}; font-size:12px;}}
        QLabel#disclosure, QLabel#phase {{color:{faint}; font-size:13px;}}
        QLabel#reasoning {{color:{faint}; font-size:13px; border-left:2px solid {line}; padding-left:12px;}}
        QLabel#error {{color:{danger};}}
        QLabel#heading {{font-size:26px; font-weight:600;}}
        QLabel#star {{font-family:'Segoe UI Symbol'; font-size:38px; color:{faint};}}
        QLabel#subtitle {{color:{faint}; font-size:14px;}}
        QLabel#failed {{color:{danger}; font-size:13px;}}
        QFrame#composer {{background:{bg}; border:1px solid {line}; border-radius:20px;}}
        QFrame#composer[focused="true"] {{border-color:{focus};}}
        QTextEdit#draft {{background:transparent; border:0;}}
        QPushButton#plus {{border-radius:14px; padding:0;}}
        QPushButton#send {{border-radius:15px; background:{ink}; padding:0;}}
        QPushButton#send:disabled {{background:{soft};}}
        QPushButton#effort {{padding:0;}}
        QPushButton#chip {{background:{chip}; border-radius:12px; padding:4px 10px; font-size:12px;}}
        QLabel#bubble {{background:{soft}; border-radius:18px; padding:10px 14px;}}
        QFrame#footer {{border-top:1px solid {rule};}}
        QFrame#codeblock {{background:{codebg}; border:1px solid {line}; border-radius:10px;}}
        QFrame#codehead {{background:{codehead}; border-top-left-radius:9px; border-top-right-radius:9px;}}
        QLabel#codelang {{color:{faint}; font-size:12px; font-weight:600;}}
        QTextBrowser#code {{background:transparent; font-family:Consolas; font-size:13px;}}
        QPlainTextEdit#toolout {{background:{codebg}; border:0; border-radius:8px; font-family:Consolas;
                                font-size:12px; padding:4px;}}
        QFrame#approval {{background:{bg}; border:1px solid {warn}; border-radius:14px;}}
        QLabel#approvaltitle {{font-weight:600;}}
        QSplitter::handle {{width:1px; background:{line};}}
        QScrollBar:vertical {{background:transparent; width:10px; margin:0;}}
        QScrollBar::handle:vertical {{background:{line}; border-radius:3px; min-height:30px; margin:2px;}}
        QScrollBar::handle:vertical:hover {{background:{tertiary};}}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height:0;}}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{background:transparent;}}
        QMenu {{padding:4px;}}
    """.format(**c)


EFFORT_ICON = {"off": "bolt", "low": "bulb", "high": "bulb", "xhigh": "bulb"}
TOOL_ICON = dict(list_directory="folder", read_file="doc", search_files="search", write_file="edit",
                 edit_file="edit", web_search="globe", read_page="link", browser_open="globe",
                 browser_act="globe", browser_snapshot="globe", browser_devtools="settings")


def tool_label(name, args):
    path = args.get("path") or "."
    if name == "read_page":
        url = urlsplit(str(args.get("url", "")))
        return "Read " + ((url.netloc + url.path.rstrip("/")) or str(args.get("url", "page")))[:70]
    if name == "browser_open":
        url = urlsplit(str(args.get("url", "")))
        return "Opened " + ((url.netloc + url.path.rstrip("/")) or str(args.get("url", "page")))[:70] + " in the browser"
    if name == "browser_act":
        return ("Browser: " + " ".join(str(args[k]) for k in ("action", "ref") if args.get(k))
                + (f" “{str(args['text'])[:40]}”" if args.get("text") else ""))
    if name == "browser_snapshot":
        return f"Looked for “{args['find']}” on the page" if args.get("find") else "Looked at the page"
    if name == "browser_devtools":
        return f"DevTools: {args.get('panel', '')}"
    return {"list_directory": f"Listed {path}", "read_file": f"Read {path}",
            "search_files": f"Searched for “{args.get('query', '')}”",
            "write_file": f"Wrote {path}", "edit_file": f"Edited {path}",
            "web_search": f"Searched the web for “{args.get('query', '')}”"}.get(name, name.replace("_", " "))


def thinking_label(m, streaming):
    seconds = m.get("thinking_seconds")
    if seconds is not None and not (streaming and not m["content"]):
        return "Thought briefly" if seconds < 1 else f"Thought for {round(seconds)}s"
    return "Thinking…" if streaming else "Thoughts"



def file_icon(file):
    """A thumbnail for an attached image, else the document symbol."""
    if file.get("image"):
        pix = QPixmap()
        if pix.loadFromData(base64.b64decode(file["image"].split(",", 1)[1])):
            return QIcon(pix.scaled(28, 28, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    return sym("doc", None, 13)

class Window(QMainWindow):
    tool_done = Signal(str, str)
    tool_status = Signal(str, str)
    web_done = Signal(str, object, str)
    focus_state = Signal(object)

    def __init__(self):
        super().__init__()
        self.settings = DEFAULTS | read(DATA / "settings.json", {})
        if self.settings["prompt"] in OLD_PROMPTS:
            self.settings["prompt"] = DEFAULTS["prompt"]
        if self.settings["directory"] in OLD_MODEL_DIRS:
            self.settings["directory"] = DEFAULTS["directory"]
        self.history = DATA / "conversations"
        self.history.mkdir(exist_ok=True)
        self.chats = {}
        for path in self.history.glob("*.json"):
            chat = read(path, {})
            self.chats[chat["id"]] = chat
        self.selected = None
        self.active = None
        self.stream = None
        self.state, self.status_text = "loading", "Checking model files…"
        self.phase, self.speed = "", ""
        self.pending, self.allowed = [], set()
        self.working = False
        self.epoch = ""
        self.compaction = None
        self.think_start = None
        self.focuser = None
        self.paused_apps = {}
        self.focus_state.connect(self.focus_status)
        self.live = None
        self.engine = Engine()
        self.web_cancel = None
        self.tool_cancel = threading.Event()
        self.web_done.connect(self.web_result)
        self.engine.status.connect(self.model_status)
        self.tool_done.connect(self.tool_result)
        self.tool_status.connect(self.tool_phase)
        self.setWindowTitle("Qwen Local")
        self.setWindowIcon(icon())
        self.resize(1060, 740)
        self.setMinimumSize(760, 520)
        self.setAcceptDrops(True)
        self.make_layout()
        for key, fn in [("Ctrl+N", self.new_chat), ("Ctrl+,", self.preferences), ("Ctrl+.", self.stop)]:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(fn)
        self.paint_timer = QTimer(self)
        self.paint_timer.setSingleShot(True)
        self.paint_timer.timeout.connect(self.update_live)
        self.new_chat()
        self.apply_focus()
        self.engine.start(self.settings)

    def make_layout(self):
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)
        side = QFrame(objectName="side")
        side.setMinimumWidth(210)
        side.setMaximumWidth(340)
        left = QVBoxLayout(side)
        left.setContentsMargins(10, 10, 10, 6)
        new = button("", self.new_chat, "New chat (Ctrl+N)")
        new.setObjectName("new")
        new_row = QHBoxLayout(new)
        new_row.setContentsMargins(10, 5, 10, 5)
        new_row.setSpacing(8)
        new_row.addWidget(glyph_label("edit", THEME["ink"], 15))
        new_row.addWidget(QLabel("New chat"), 1)
        shortcut = muted("Ctrl N")
        shortcut.setObjectName("tertiary")
        new_row.addWidget(shortcut)
        left.addWidget(new)
        self.list = QListWidget()
        self.list.setIconSize(QSize(14, 14))
        self.list.itemSelectionChanged.connect(self.choose_chat)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.chat_menu)
        left.addWidget(self.list)
        footer = QFrame(objectName="footer")
        foot = QVBoxLayout(footer)
        foot.setContentsMargins(6, 8, 0, 2)
        foot.setSpacing(2)
        row = horizontal()
        row.setSpacing(8)
        self.dot = QLabel()
        self.dot.setFixedSize(7, 7)
        self.status_label = muted("")
        self.status_label.setWordWrap(True)
        row.addWidget(self.dot)
        row.addWidget(self.status_label, 1)
        options = QPushButton()
        options.setIcon(sym("settings", None, 15))
        options.setFixedSize(28, 26)
        options.setAccessibleName("Settings and model controls")
        options.setToolTip("Settings and model controls")
        menu = QMenu(options)
        menu.addAction("Settings…     Ctrl+,", self.preferences)
        menu.addAction("Restart model", self.restart)
        menu.addAction("Pause apps now", lambda: self.apply_focus(manual=True))
        menu.addAction("Resume paused apps", lambda: self.focus_command([]))
        options.clicked.connect(lambda: menu.exec(options.mapToGlobal(QPoint(0, -menu.sizeHint().height()))))
        row.addWidget(options)
        foot.addLayout(row)
        self.focus_btn = button("Focus mode off", self.focus_menu)
        self.focus_btn.setObjectName("subtle")
        self.focus_btn.setIcon(sym("pausecircle", None, 15))
        foot.addWidget(self.focus_btn, 0, Qt.AlignLeft)
        left.addWidget(footer)
        split.addWidget(side)
        main = QWidget(objectName="main")
        outer = QVBoxLayout(main)
        outer.setContentsMargins(24, 10, 24, 16)
        middle = QWidget(objectName="paper")
        middle.setMaximumWidth(820)
        middle.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        centered = horizontal()
        centered.addStretch()
        centered.addWidget(middle, 1000)
        centered.addStretch()
        outer.addLayout(centered)
        body = QVBoxLayout(middle)
        body.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        empty = QWidget(objectName="paper")
        v = QVBoxLayout(empty)
        v.setSpacing(10)
        v.addStretch()
        star = QLabel("✦", objectName="star")
        self.heading = plain()
        self.heading.setObjectName("heading")
        self.subtitle = plain()
        self.subtitle.setObjectName("subtitle")
        for w in [star, self.heading]:
            w.setAlignment(Qt.AlignCenter)
            v.addWidget(w)
        status = horizontal()
        status.setSpacing(8)
        status.addStretch()
        self.loading_spinner = Spinner()
        status.addWidget(self.loading_spinner)
        status.addWidget(self.subtitle)
        status.addStretch()
        v.addLayout(status)
        self.hint = muted("The first load reads about 24 GB from disk and can take a minute.")
        self.hint.setObjectName("tertiary")
        self.hint.setAlignment(Qt.AlignCenter)
        v.addWidget(self.hint)
        self.retry = button("Try again", self.restart)
        v.addWidget(self.retry, 0, Qt.AlignCenter)
        v.addStretch()
        self.stack.addWidget(empty)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        paper = QWidget(objectName="paper")
        self.rows = QVBoxLayout(paper)
        self.rows.setAlignment(Qt.AlignTop)
        self.rows.setContentsMargins(4, 20, 14, 12)
        self.rows.setSpacing(0)
        self.scroll.setWidget(paper)
        self.stack.addWidget(self.scroll)
        body.addWidget(self.stack, 1)
        body.setSpacing(8)
        self.card = QFrame(objectName="approval")
        self.card_layout = QVBoxLayout(self.card)
        self.card_layout.setContentsMargins(14, 12, 14, 12)
        self.card_layout.setSpacing(10)
        body.addWidget(self.card)
        self.composer = composer = QFrame(objectName="composer")
        box = QVBoxLayout(composer)
        box.setContentsMargins(14, 12, 12, 10)
        self.chips = horizontal()
        box.addLayout(self.chips)
        self.draft = Composer(objectName="draft")
        self.draft.setAccessibleName("Message Qwen")
        self.draft.setAcceptRichText(False)
        self.draft.setAcceptDrops(False)
        self.draft.submit.connect(self.send)
        self.draft.pasted.connect(self.paste_image)
        self.draft.textChanged.connect(self.draft_changed)
        self.draft.installEventFilter(self)
        box.addWidget(self.draft)
        controls = horizontal()
        controls.setSpacing(8)
        self.plus = QPushButton(objectName="plus")
        self.plus.setIcon(sym("add", THEME["ink"], 13))
        self.plus.setFixedSize(28, 28)
        self.plus.setToolTip("Attach files or connect a folder")
        self.plus.setAccessibleName("Attach files or connect a folder")
        self.plus.clicked.connect(self.plus_menu)
        controls.addWidget(self.plus)
        # Icon, label and a small chevron, like the SwiftUI menu label.
        self.effort = button("", self.effort_menu, "How much the model thinks before answering. Instant is fastest.")
        self.effort.setObjectName("effort")
        self.effort.setAccessibleName("Thinking level")
        effort_row = QHBoxLayout(self.effort)
        effort_row.setContentsMargins(6, 0, 6, 0)
        effort_row.setSpacing(5)
        self.effort_icon = QLabel()
        self.effort_text = QLabel()
        effort_row.addWidget(self.effort_icon)
        effort_row.addWidget(self.effort_text)
        effort_row.addWidget(glyph_label("chevron_down", THEME["ink"], 9))
        self.effort.setFixedHeight(28)
        controls.addWidget(self.effort)
        self.meter = button("", self.context_menu)
        self.meter.setObjectName("subtle")
        self.meter.setAccessibleName("Context used")
        controls.addWidget(self.meter)
        controls.addStretch()
        self.send_btn = button("", self.send_or_stop, "Send message")
        self.send_btn.setObjectName("send")
        self.send_btn.setFixedSize(30, 30)
        controls.addWidget(self.send_btn)
        box.addLayout(controls)
        body.addWidget(composer)
        split.addWidget(main)
        split.setSizes([250, 810])
        split.setStretchFactor(1, 1)

    @property
    def chat(self):
        return self.chats[self.selected]

    def persist(self, chat):
        path = self.history / (chat["id"] + ".json")
        if chat["messages"] or chat["folder"] or chat.get("draft") or chat.get("files"):
            save(path, chat)
        else:
            path.unlink(missing_ok=True)

    def new_chat(self):
        blank = next((c for c in self.chats.values() if not any(c.get(k) for k in ("messages","draft","files","folder"))), None)
        if not blank:
            cid = uuid.uuid4().hex
            blank = dict(id=cid, title="New chat", updated=time.time(), messages=[], folder="",
                         files=[], draft="", effort=self.settings["effort"])
            self.chats[cid] = blank
        self.select(blank["id"])

    def select(self, cid):
        if self.selected:
            self.persist(self.chat)
        self.selected = cid
        self.draft.setPlainText(self.chat.get("draft", ""))
        self.show_effort()
        self.sidebar()
        self.refresh()
        self.draft.setFocus()

    def sidebar(self):
        self.list.blockSignals(True)
        self.list.clear()
        last = ""
        today = dt.date.today()
        for chat in sorted(self.chats.values(), key=lambda c: -c["updated"]):
            if chat["id"] != self.selected and not any(chat.get(k) for k in ("messages","draft","files","folder")):
                continue
            age = (today - dt.date.fromtimestamp(chat["updated"])).days
            group = "Today" if age <= 0 else "Yesterday" if age == 1 else "Previous 7 days" if age < 7 else "Older"
            if group != last:
                title = QListWidgetItem(group)
                title.setFlags(Qt.NoItemFlags)
                font = QFont(self.font())
                font.setPointSize(8)
                font.setBold(True)
                title.setFont(font)
                title.setForeground(QColor(THEME["faint"]))
                self.list.addItem(title)
                last = group
            item = QListWidgetItem(chat["title"] if chat["messages"] else "New chat")
            if chat["folder"]:
                item.setIcon(sym("folder", None, 14))
            item.setData(Qt.UserRole, chat["id"])
            self.list.addItem(item)
            if chat["id"] == self.selected:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)

    def choose_chat(self):
        item = self.list.currentItem()
        if item and item.data(Qt.UserRole) and item.data(Qt.UserRole) != self.selected:
            self.select(item.data(Qt.UserRole))

    def chat_menu(self, pos):
        item = self.list.itemAt(pos)
        if not item or not item.data(Qt.UserRole):
            return
        cid = item.data(Qt.UserRole)
        chat = self.chats[cid]
        menu = QMenu(self)
        rename = menu.addAction("Rename…")
        show = menu.addAction("Show folder in Explorer") if chat["folder"] else None
        delete = menu.addAction("Delete")
        delete.setEnabled(self.active != cid)
        action = menu.exec(self.list.viewport().mapToGlobal(pos))
        if action == rename:
            title, ok = QInputDialog.getText(self, "Rename chat", "Title", text=chat["title"])
            if ok and title.strip():
                chat["title"] = title.strip()
                self.persist(chat)
        elif action and action == show:
            os.startfile(chat["folder"])
        elif action == delete and QMessageBox.question(self, "Delete chat", f"Delete “{chat['title']}”?") == QMessageBox.Yes:
            (self.history / (cid + ".json")).unlink(missing_ok=True)
            del self.chats[cid]
            if self.selected == cid:
                self.selected = None
                self.new_chat()
        self.sidebar()

    def show_effort(self):
        key = self.chat["effort"]
        self.effort_text.setText(EFFORT[key])
        self.effort_icon.setPixmap(glyph(EFFORT_ICON[key], THEME["ink"], 15))
        self.effort.setFixedWidth(self.effort.layout().sizeHint().width())

    def effort_menu(self):
        menu = QMenu(self)
        for key, label in EFFORT.items():
            action = menu.addAction(label, lambda k=key: self.change_effort(k))
            action.setCheckable(True)
            action.setChecked(key == self.chat["effort"])
        menu.exec(self.effort.mapToGlobal(QPoint(0, -menu.sizeHint().height())))

    def change_effort(self, key):
        if self.selected:
            self.chat["effort"] = key
            self.persist(self.chat)
            self.show_effort()

    def eventFilter(self, watched, event):
        if watched is self.draft and event.type() in (event.Type.FocusIn, event.Type.FocusOut):
            self.composer.setProperty("focused", event.type() == event.Type.FocusIn)
            self.composer.style().unpolish(self.composer)
            self.composer.style().polish(self.composer)
        return super().eventFilter(watched, event)

    def draft_changed(self):
        if self.selected:
            self.chat["draft"] = self.draft.toPlainText()
        self.draft.setFixedHeight(max(32, min(200, int(self.draft.document().size().height()) + 6)))
        self.buttons()

    def buttons(self):
        if not self.selected:
            return
        own = self.active == self.selected
        self.send_btn.setIcon(sym("stopfill", THEME["bg"], 14) if own else sym("up", THEME["bg"], 14))
        self.send_btn.setAccessibleName("Stop generating" if own else "Send message")
        has_input = self.chat.get("draft", "").strip() or self.chat["files"]
        self.send_btn.setEnabled(own or (not self.active and self.state == "ready" and bool(has_input)))
        self.plus.setEnabled(not own)

    def model_status(self, state, message):
        self.state, self.status_text = state, message
        self.status_label.setText(self.speed if state == "ready" and self.speed else
                                  "Model failed to start" if state == "failed" else message)
        self.status_label.setToolTip(message)
        color = {"ready":"#34c759", "loading":"#ff9f0a", "failed":"#ff3b30"}[state]
        self.dot.setStyleSheet(f"background:{color}; border-radius:3px;")
        subtitle = ("Qwen4 35B runs on this PC and searches the web when a question needs it."
                    if self.settings["web"] else "Private and offline. Qwen4 35B runs entirely on this PC.")
        self.subtitle.setText(subtitle if state == "ready" else message)
        self.subtitle.setObjectName("failed" if state == "failed" else "subtitle")
        self.subtitle.setWordWrap(state == "failed")
        self.subtitle.setFixedWidth(min(520, self.subtitle.fontMetrics().horizontalAdvance(self.subtitle.text()) + 8)
                                    if state == "failed" else self.subtitle.sizeHint().width())
        self.subtitle.style().unpolish(self.subtitle)
        self.subtitle.style().polish(self.subtitle)
        self.loading_spinner.setVisible(state == "loading")
        self.hint.setVisible(state == "loading")
        self.retry.setVisible(state == "failed")
        self.buttons()

    def attachments(self):
        clear(self.chips)
        folder = self.chat["folder"]
        if folder:
            chip = button(" " + Path(folder).name + "  ×", lambda: self.set_folder(""), folder)
            chip.setObjectName("chip")
            chip.setIcon(sym("folder", THEME["accent"], 13))
            chip.setEnabled(self.active != self.selected)
            self.chips.addWidget(chip)
        for i, file in enumerate(self.chat["files"]):
            chip = button(" " + file["name"] + "  ×", lambda checked=False, n=i: self.remove_file(n))
            chip.setObjectName("chip")
            chip.setIcon(file_icon(file))
            chip.setToolTip(file["name"])
            self.chips.addWidget(chip)
        self.chips.addStretch()
        self.draft.setPlaceholderText(f"Ask about {Path(folder).name}, or ask for changes…" if folder else "Message Qwen")
        self.heading.setText("Working in " + Path(folder).name if folder else "What can I help with?")

    def remove_file(self, index):
        self.chat["files"].pop(index)
        self.attachments()
        self.buttons()

    def plus_menu(self):
        menu = QMenu(self)
        menu.addAction("Attach files…", lambda: self.add_files(QFileDialog.getOpenFileNames(self, "Attach files")[0]))
        def folder():
            path = QFileDialog.getExistingDirectory(self, "Connect a project folder")
            if path:
                self.set_folder(path)
        menu.addAction("Connect a folder…", folder)
        if self.chat["folder"]:
            menu.addAction("Disconnect folder", lambda: self.set_folder(""))
        menu.exec(self.plus.mapToGlobal(self.plus.rect().topLeft()))

    def set_folder(self, path):
        if self.selected == self.active:
            return
        self.chat["folder"] = path
        self.allowed.discard(self.selected)
        self.persist(self.chat)
        self.sidebar()
        self.attachments()

    def add_files(self, paths):
        for path in paths:
            try:
                self.chat["files"].append(attachment(path))
            except Exception as exc:
                QMessageBox.warning(self, "Attach file", f"{Path(path).name}\n{exc}")
        self.persist(self.chat)
        self.attachments()
        self.buttons()

    def paste_image(self, image):
        if self.selected == self.active:
            return
        try:
            count = sum(1 for f in self.chat["files"] if f.get("image")) + 1
            self.chat["files"].append({"name": f"Pasted image {count}.png", "content": "", "truncated": False,
                                       "image": image_data(image)})
        except Exception as exc:
            QMessageBox.warning(self, "Paste image", str(exc))
            return
        self.persist(self.chat)
        self.attachments()
        self.buttons()

    def dragEnterEvent(self, event):
        if self.selected != self.active and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.selected == self.active:
            return
        files = []
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                if path.is_dir() and path.suffix.lower() != ".rtfd":
                    self.set_folder(str(path))
                else:
                    files.append(path)
        self.add_files(files)
        event.acceptProposedAction()

    def refresh(self):
        msgs = self.chat["messages"]
        self.stack.setCurrentIndex(1 if msgs else 0)
        self.setWindowTitle(f"{self.chat['title']} — Qwen Local" if msgs else "Qwen Local")
        self.attachments()
        clear(self.rows)
        self.live = None
        calls = {c["id"]: c for m in msgs for c in m.get("tool_calls", [])}
        previous = None
        boundary = self.chat.get("compacted", 0) if self.chat.get("summary") else 0
        for i, m in enumerate(msgs):
            last = i == len(msgs)-1
            if i == boundary and i:
                self.rows.addSpacing(18)
                self.summary_row()
                previous = "user"
            if previous:
                # Messages sit 18 px apart; tool steps tuck in 6 px from their neighbours, as on the Mac.
                self.rows.addSpacing(18 if "user" in (previous, m["role"]) else 6)
            previous = m["role"]
            if m["role"] == "user":
                self.user_row(m)
            elif m["role"] == "tool":
                self.tool_row(m, calls.get(m.get("tool_call_id")))
            else:
                active = last and self.selected == self.active and self.stream is not None
                self.assistant_row(m, active)
                if last and not self.active:
                    self.rows.addSpacing(6)
                    row = horizontal()
                    row.setSpacing(6)
                    if m.get("stats"):
                        stats = muted(m["stats"])
                        stats.setObjectName("tertiary")
                        row.addWidget(stats)
                        row.addSpacing(6)
                    for label, glyph_name, fn in [
                            ("Regenerate", "refresh", self.regenerate),
                            ("Copy", "copy", lambda checked=False, s=m["content"]: QApplication.clipboard().setText(s))]:
                        action = button(label, fn)
                        action.setObjectName("subtle")
                        action.setIcon(sym(glyph_name, None, 13))
                        row.addWidget(action)
                    row.addStretch()
                    self.rows.addLayout(row)
        if boundary and boundary == len(msgs):
            self.rows.addSpacing(18)
            self.summary_row()
        phase = QWidget()
        row = QHBoxLayout(phase)
        row.setContentsMargins(2, 14, 0, 0)
        row.setSpacing(8)
        row.addWidget(Spinner())
        self.phase_label = plain(self.phase if self.selected == self.active else "")
        self.phase_label.setObjectName("phase")
        row.addWidget(self.phase_label, 1)
        phase.setVisible(bool(self.phase_label.text()))
        self.phase_row = phase
        self.rows.addWidget(phase)
        self.rows.addStretch(1)
        self.approval_card()
        self.model_status(self.state, self.status_text)
        self.update_meter()
        self.scroll_down()

    def summary_row(self):
        toggle = Disclosure("Earlier messages were summarized to free up context", "doc")
        self.details(toggle, self.chat["summary"])

    def user_row(self, m):
        column = QVBoxLayout()
        column.setSpacing(6)
        files = m.get("files", [])
        if files:
            chips = horizontal()
            chips.setSpacing(6)
            chips.addStretch()
            for a in files:
                chip = QPushButton(" " + a["name"], objectName="chip")
                chip.setIcon(file_icon(a))
                chips.addWidget(chip)
            column.addLayout(chips)
        if m["content"]:
            row = horizontal()
            row.addStretch()
            bubble = plain(m["content"])
            bubble.setObjectName("bubble")
            bubble.ensurePolished()
            preferred = max((bubble.fontMetrics().horizontalAdvance(s[:500]) for s in m["content"].splitlines()), default=0) + 32
            bubble.setMaximumWidth(min(560, preferred))
            bubble.setWordWrap(preferred > 560)  # a wrapping label reserves a second line even for short text
            bubble.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Fixed)
            bubble.setObjectName("bubble")
            row.addWidget(bubble, 0, Qt.AlignTop)
            column.addLayout(row)
        for source in m.get("sources", []):
            row = horizontal()
            row.addStretch()
            title = source["title"] if len(source["title"]) <= 60 else source["title"][:59] + "…"
            link = button(" " + title, lambda checked=False, url=source["url"]: QDesktopServices.openUrl(QUrl(url)), source["url"])
            link.setObjectName("chip")
            link.setIcon(sym("warning" if source["kind"] == "Unread page" else "link", None, 13))
            row.addWidget(link)
            column.addLayout(row)
        self.rows.addLayout(column)

    def details(self, toggle, content):
        """Add a disclosure row and the monospaced box it opens, capped at 260 px like the Mac app."""
        self.rows.addWidget(toggle, 0, Qt.AlignLeft)
        box = QPlainTextEdit(objectName="toolout")
        box.setReadOnly(True)
        box.setPlainText(content)
        lines = min(content.count("\n") + 2, 30)
        box.setFixedHeight(min(260, box.fontMetrics().lineSpacing() * lines + 16))
        box.hide()
        toggle.toggled.connect(box.setVisible)
        self.rows.addSpacing(4)
        self.rows.addWidget(box)

    def tool_row(self, m, call):
        name = m.get("name", "")
        try:
            args = json.loads(call["function"]["arguments"]) if call else {}
        except ValueError:
            args = {}
        failed = m["content"].startswith(("Error", "The user declined", "Cancelled"))
        toggle = Disclosure(tool_label(name, args), TOOL_ICON.get(name, "settings"), "warning" if failed else None)
        self.details(toggle, m["content"])

    def assistant_row(self, m, active):
        block = QWidget()
        column = QVBoxLayout(block)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        thought = Disclosure(thinking_label(m, active))
        thought.setVisible(bool(m.get("thought")))
        reveal = plain(m.get("thought", ""))
        reveal.setObjectName("reasoning")
        reveal.setVisible(active and bool(m.get("thought")) and not m["content"])
        # While a reply is thinking, its reasoning stays open until the answer starts, as on the Mac.
        thought.toggled.connect(lambda opened: reveal.setVisible(opened or (active and not m["content"])))
        thinking = QVBoxLayout()
        thinking.setSpacing(6)
        thinking.addWidget(thought, 0, Qt.AlignLeft)
        thinking.addWidget(reveal)
        column.addLayout(thinking)
        if m.get("error") and not active:
            row = horizontal()
            row.setSpacing(8)
            row.addWidget(glyph_label("warning", THEME["danger"], 14), 0, Qt.AlignTop)
            error = plain(m["content"])
            error.setObjectName("error")
            row.addWidget(error, 1)
            column.addLayout(row)
            text = None
        elif active:
            text = Markdown()
            text.show_markdown(m["content"])
            text.setVisible(bool(m["content"]))
            column.addWidget(text)
        else:
            text = rendered_reply(m["content"])
            text.setVisible(bool(m["content"]))
            column.addWidget(text)
        self.rows.addWidget(block)
        if active:
            self.live = (thought, reveal, text)

    def scroll_down(self):
        bar = self.scroll.verticalScrollBar()
        QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

    def send_or_stop(self):
        if self.selected == self.active:
            self.stop()
        else:
            self.send()

    def send(self):
        if self.active or self.state != "ready":
            return
        chat = self.chat
        text = self.draft.toPlainText().strip()
        if not (text or chat["files"]):
            return
        if text.casefold() == "/compact":
            self.draft.clear()
            self.compact()
            return
        if not chat["messages"]:
            line = (text or chat["files"][0]["name"]).splitlines()[0]
            chat["title"] = line[:48] + ("…" if len(line) > 48 else "")
        chat["messages"].append(dict(role="user", content=text, files=chat["files"]))
        chat["files"] = []
        self.draft.clear()
        self.begin()

    def regenerate(self):
        if self.active or self.state != "ready":
            return
        while self.chat["messages"] and self.chat["messages"][-1]["role"] != "user":
            self.chat["messages"].pop()
        if self.chat["messages"]:
            self.begin()

    def begin(self):
        self.active = self.selected
        self.epoch = uuid.uuid4().hex
        self.turns = 0
        self.chat["updated"] = time.time()
        self.persist(self.chat)
        self.sidebar()
        if self.settings["focus"].startswith("Only while"):
            self.apply_focus()
        chat = self.chat
        upto = len(chat["messages"]) - 1  # everything before the new message
        if (self.settings["auto_compact"] and upto - chat.get("compacted", 0) >= 2
                and needs_compaction(chat, self.settings)):
            self.run_compaction(upto, resume=True)
            return
        self.prepare()

    def prepare(self):
        user = self.chats[self.active]["messages"][-1]
        # Pasted links are read before the model answers. Searches are the model's own tool calls.
        if self.settings["web"] and "sources" not in user and supplied_links(user["content"]):
            self.phase = "Reading links…"
            self.web_cancel = cancelled = threading.Event()
            epoch, text = self.epoch, user["content"]
            def lookup():
                try:
                    self.web_done.emit(epoch, read_links(text, cancelled), "")
                except Exception as exc:
                    self.web_done.emit(epoch, [], str(exc))
            self.refresh()
            threading.Thread(target=lookup, daemon=True).start()
            return
        self.start_turn()

    def can_compact(self):
        return (not self.active and self.state == "ready" and
                len(self.chat["messages"]) - self.chat.get("compacted", 0) >= 2)

    def compact(self):
        """Summarize the whole conversation; later requests send the summary instead of the old messages."""
        if not self.can_compact():
            return
        self.active = self.selected
        self.epoch = uuid.uuid4().hex
        self.turns = 0
        self.run_compaction(len(self.chat["messages"]), resume=False)

    def run_compaction(self, upto, resume):
        chat = self.chats[self.active]
        self.phase = "Compacting the conversation…"
        self.compaction = dict(upto=upto, resume=resume, parts=[])
        stream = Stream(self.engine, compact_body(chat, self.settings, upto))
        self.stream = stream
        stream.delta.connect(self.compact_delta)
        stream.finished.connect(self.compact_end)
        self.refresh()
        threading.Thread(target=stream.run, daemon=True).start()

    def compact_delta(self, event):
        if self.sender() == self.stream and self.compaction:
            self.compaction["parts"].append(event["content"])

    def compact_end(self, calls, error):
        if self.sender() != self.stream or not self.compaction:
            return
        job, self.compaction, self.stream = self.compaction, None, None
        chat = self.chats[self.active]
        summary = "".join(job["parts"]).strip()
        if error == "stopped":
            chat["messages"].append(dict(role="assistant", error=True, content="Stopped while compacting the conversation."))
            self.finish()
        elif error or not summary:
            if job["resume"]:
                self.prepare()  # answer anyway; the oldest turns are dropped to fit, as before
                return
            chat["messages"].append(dict(role="assistant", error=True,
                                         content="Could not compact the conversation. " + (error or "The summary was empty.")))
            self.finish()
        else:
            chat["summary"] = summary
            chat["compacted"] = job["upto"]
            self.persist(chat)
            if job["resume"]:
                self.prepare()
            else:
                self.finish()

    def update_meter(self):
        chat = self.chat
        used, total = estimate_tokens(chat, self.settings), self.settings["context"]
        self.meter.setText(f"{used / 1000:.1f}k / {total // 1024}k")
        self.meter.setToolTip(f"About {used:,} of {total:,} tokens of context used. Click to compact the conversation.")
        self.meter.setStyleSheet(f"color:{THEME['warn']};" if used > COMPACT_AT * total else "")
        self.meter.setVisible(bool(chat["messages"]))

    def context_menu(self):
        menu = QMenu(self)
        used, total = estimate_tokens(self.chat, self.settings), self.settings["context"]
        menu.addAction(f"About {used:,} of {total:,} tokens used").setEnabled(False)
        menu.addAction("Compact conversation   /compact", self.compact).setEnabled(self.can_compact())
        menu.exec(self.meter.mapToGlobal(QPoint(0, -menu.sizeHint().height())))

    def web_result(self, epoch, sources, error):
        if not self.active or self.epoch != epoch or self.web_cancel is None:
            return
        self.web_cancel = None
        chat = self.chats[self.active]
        if error:
            chat["messages"].append(dict(role="assistant", error=True, content="Web lookup failed. " + error))
            self.finish()
            return
        chat["messages"][-1]["sources"] = sources
        self.persist(chat)
        self.start_turn()

    def start_turn(self):
        chat = self.chats[self.active]
        self.turns += 1
        if self.turns > 30:
            chat["messages"].append(dict(role="assistant", error=True, content="Reached the limit of 30 tool rounds."))
            self.finish()
            return
        self.pending = []
        self.think_start = None
        self.phase = "Reading…"
        stream = Stream(self.engine, request_body(chat, self.settings))
        self.stream = stream
        chat["messages"].append(dict(role="assistant", content="", thought=""))
        stream.delta.connect(self.receive)
        stream.finished.connect(self.stream_end)
        self.refresh()
        threading.Thread(target=stream.run, daemon=True).start()

    def receive(self, event):
        if not self.stream or self.sender() != self.stream:
            return
        msg = self.chats[self.active]["messages"][-1]
        msg["content"] += event["content"]
        msg["thought"] += event["thought"]
        now = time.monotonic()
        if event["thought"] and self.think_start is None and "thinking_seconds" not in msg:
            self.think_start = now
        if event["content"] and self.think_start is not None:
            msg["thinking_seconds"] = now - self.think_start
            self.think_start = None
        if event["content"]:
            self.phase = "Writing…"
        elif event["thought"]:
            self.phase = "Thinking…"
        elif event["progress"]:
            pp = event["progress"]
            self.phase = f"Reading {pp.get('processed', 0)} / {pp.get('total', 0)} tokens…"
        usage = event.get("usage") or {}
        if usage.get("total_tokens"):
            msg["context_tokens"] = usage["total_tokens"]
        timing = event["timings"] or {}
        if timing.get("predicted_per_second"):
            rate = f"{timing['predicted_per_second']:.1f} tok/s"
            self.speed = "Qwen4 35B · " + rate
            msg["stats"] = f"{rate} · {timing.get('predicted_n', 0)} tokens"
        if not self.paint_timer.isActive():
            self.paint_timer.start(70)

    def update_live(self):
        if not self.active or self.active != self.selected or not self.live:
            return
        bar = self.scroll.verticalScrollBar()
        follow = bar.maximum() - bar.value() < 80
        msg = self.chat["messages"][-1]
        thought, reveal, text = self.live
        thought.setVisible(bool(msg.get("thought")))
        thought.label.setText(thinking_label(msg, True))
        reveal.setText(msg.get("thought", ""))
        reveal.setVisible(bool(msg.get("thought")) and (thought.opened or not msg["content"]))
        text.setVisible(bool(msg["content"]))
        text.show_markdown(msg["content"])
        self.phase_label.setText(self.phase)
        self.phase_row.setVisible(bool(self.phase))
        if follow:
            self.scroll_down()

    def stream_end(self, calls, error):
        if self.sender() != self.stream or not self.active:
            return
        self.stream = None
        chat = self.chats[self.active]
        msg = chat["messages"][-1]
        if self.think_start is not None:
            msg["thinking_seconds"] = time.monotonic() - self.think_start
            self.think_start = None
        if error:
            if error == "stopped":
                msg["stats"] = "Stopped"
            else:
                msg["content"] += ("\n\n" if msg["content"] else "") + error
                msg["error"] = True
        if tools(chat, self.settings) and not error and not calls and "<tool_call>" in msg["content"]:
            msg["content"], calls = xml_calls(msg["content"])
        if error or not calls:
            self.finish()
            return
        msg["tool_calls"] = calls
        self.pending = calls.copy()
        self.next_tool()

    def next_tool(self):
        if not self.pending:
            self.start_turn()
            return
        fn = self.pending[0]["function"]
        try:
            args = json.loads(fn["arguments"])
            if not isinstance(args, dict):
                raise ValueError("Expected an object for tool arguments.")
        except ValueError as exc:
            self.tool_result(self.epoch, "Error: " + str(exc))
            return
        write = fn["name"] in ("write_file", "edit_file")
        self.needs_approval = write and not self.settings["auto_approve"] and self.active not in self.allowed
        self.phase = ("Waiting for your approval…" if self.needs_approval else "Searching the web…"
                      if fn["name"] == "web_search" else "Reading a web page…" if fn["name"] == "read_page"
                      else "Using the browser…" if fn["name"] in BROWSER_TOOLS
                      else "Using project tools…")
        self.refresh()
        if not self.needs_approval:
            self.execute_tool()

    def approval_card(self):
        clear(self.card_layout)
        show = bool(self.active == self.selected and self.pending and getattr(self, "needs_approval", False))
        self.card.setVisible(show)
        if not show:
            return
        fn = self.pending[0]["function"]
        args = json.loads(fn["arguments"])
        title = horizontal()
        title.setSpacing(8)
        title.addWidget(glyph_label("shield", THEME["warn"], 16))
        summary = plain(f"Allow {fn['name'].replace('_', ' ')} · {args.get('path', '')}?")
        summary.setObjectName("approvaltitle")
        title.addWidget(summary, 1)
        self.card_layout.addLayout(title)
        preview = QPlainTextEdit(objectName="toolout")
        preview.setReadOnly(True)
        preview.setMaximumHeight(200)
        preview.setPlainText(args.get("content", "") if fn["name"] == "write_file" else
                             f"Remove\n{args.get('old_text', '')}\n\nReplace with\n{args.get('new_text', '')}")
        self.card_layout.addWidget(preview)
        row = horizontal()
        row.addWidget(button("Deny", lambda: self.tool_result(self.epoch, "The user declined this change. Do not retry it.")))
        row.addStretch()
        row.addWidget(button("Allow all in this chat", self.allow_chat))
        row.addWidget(button("Allow", self.execute_tool))
        self.card_layout.addLayout(row)

    def allow_chat(self):
        self.allowed.add(self.active)
        self.execute_tool()

    def execute_tool(self):
        if self.working or not self.pending:
            return
        self.needs_approval = False
        self.working = True
        self.card.hide()
        fn = self.pending[0]["function"]
        folder = self.chats[self.active]["folder"]
        epoch = self.epoch
        self.tool_cancel = cancelled = threading.Event()
        # Pages share the context with the conversation, so one page gets at most half of it.
        limit = self.settings["context"] // 2
        def task():
            try:
                args = json.loads(fn["arguments"])
                if fn["name"] in WEB_TOOLS:
                    output = run_web_tool(fn["name"], args, cancelled, limit)
                elif fn["name"] in BROWSER_TOOLS:
                    def tick():
                        if cancelled.is_set():
                            raise InterruptedError("Stopped")
                    output = run_browser_tool(fn["name"], args, tor=bool(self.settings.get("tor")),
                                              limit=min(limit, 40000), tick=tick,
                                              status=lambda text: self.tool_status.emit(epoch, text))
                elif not folder:
                    raise ValueError("No project folder is connected.")
                else:
                    output = run_tool(folder, fn["name"], args)
            except Exception as exc:
                output = "Error: " + str(exc)
            # Counted in tokens, not characters: dense JSON is about one character a token.
            self.tool_done.emit(epoch, fit_tokens(output[:400000], max(2000, self.settings["context"] // 8),
                                                  "Ask for less: a filter, a narrower selector or expression."))
        threading.Thread(target=task, daemon=True).start()

    def tool_phase(self, epoch, text):
        if epoch == self.epoch and self.working:
            self.phase = text
            self.refresh()

    def tool_result(self, epoch, result):
        if epoch != self.epoch or not self.active or not self.pending:
            return
        self.working = False
        call = self.pending.pop(0)
        chat = self.chats[self.active]
        chat["messages"].append(dict(role="tool", content=result, name=call["function"]["name"],
                                     tool_call_id=call["id"]))
        self.persist(chat)
        if self.phase == "Stopping…":
            self.stop()
        else:
            self.next_tool()

    def stop(self):
        if self.web_cancel is not None:
            self.web_cancel.set()
            self.web_cancel = None
            self.chats[self.active]["messages"].append(dict(role="assistant", content="Web lookup stopped.", error=True))
            self.finish()
        elif self.stream:
            self.stream.stop()
        elif self.active:
            if self.working:
                self.tool_cancel.set()
                self.phase = "Stopping…"
                return
            for call in self.pending:
                self.chats[self.active]["messages"].append(dict(role="tool", content="Cancelled by the user.",
                    name=call["function"]["name"], tool_call_id=call["id"]))
            self.finish()

    def finish(self):
        self.persist(self.chats[self.active])
        self.active = None
        self.phase = ""
        self.pending = []
        self.working = False
        if self.settings["focus"].startswith("Only while"):
            self.apply_focus()
        self.refresh()

    def restart(self):
        if self.active:
            QMessageBox.information(self, "Restart model", "Stop the current answer before restarting the model.")
            return
        self.speed = ""
        self.engine.start(self.settings)

    def preferences(self, tab=0):
        dialog = Settings(self, self.settings, tab)
        if dialog.exec() == QDialog.Accepted:
            values = dialog.result_values()
            engine_changed = any(values[k] != self.settings[k] for k in ("directory", "context","threads","mtp","reserve","extra"))
            self.settings = values
            save(DATA / "settings.json", self.settings)
            self.apply_focus()
            if engine_changed:
                self.restart()

    def focus_command(self, apps):
        if apps and (not self.focuser or self.focuser.poll() is not None):
            self.focuser = subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), str(HERE / "focus.py")],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
            def receive(pipe):
                for line in pipe:
                    self.focus_state.emit(json.loads(line))
                self.focus_state.emit({})
            threading.Thread(target=receive, args=(self.focuser.stdout,), daemon=True).start()
        if self.focuser and self.focuser.poll() is None:
            self.focuser.stdin.write(json.dumps(apps) + "\n")
            self.focuser.stdin.flush()

    def apply_focus(self, manual=False):
        mode = self.settings["focus"]
        enabled = manual or mode.startswith("The whole") or (self.active and mode.startswith("Only while"))
        targets = [s.strip().casefold() for s in self.settings["apps"].splitlines() if s.strip()]
        excluded = [s.strip().casefold() for s in self.settings["excluded"].splitlines() if s.strip()]
        all_apps = self.settings["focus_all"]
        active = enabled and (targets or all_apps)
        self.focus_command(dict(all=all_apps, apps=targets, excluded=excluded if all_apps else []) if active else [])
        self.focus_status(self.paused_apps)

    def focus_status(self, paused):
        self.paused_apps = paused
        count = len(paused)
        if count:
            label = f"Focus on · {count} app{'s' if count != 1 else ''} paused"
        elif self.settings["focus"] == "Off":
            label = "Focus mode off"
        elif self.settings["focus"].startswith("Only while"):
            label = "Focus: pauses apps while answering"
        else:
            label = "Focus: no other apps paused"
        self.focus_btn.setText(label)
        self.focus_btn.setIcon(sym("pausecircle", THEME["accent"] if count else None, 15))

    def focus_menu(self):
        menu = QMenu(self)
        menu.addSection("Focus mode")
        for mode in ("Off", "Only while the model is answering", "The whole time Qwen Local is open"):
            action = menu.addAction(mode)
            action.setCheckable(True)
            action.setChecked(self.settings["focus"] == mode)
            def apply(checked=False, value=mode):
                self.settings["focus"] = value
                save(DATA / "settings.json", self.settings)
                self.apply_focus()
            action.triggered.connect(apply)
        if self.paused_apps:
            menu.addSeparator()
            for pid, name in self.paused_apps.items():
                menu.addAction("Resume " + name, lambda checked=False, p=pid: self.focus_command({"resume":int(p)}))
        menu.addSeparator()
        menu.addAction("Pause others now", lambda: self.apply_focus(manual=True))
        menu.addAction("Resume all", lambda: self.focus_command([])).setEnabled(bool(self.paused_apps))
        menu.addAction("Focus settings…", lambda: self.preferences(1))
        menu.exec(self.focus_btn.mapToGlobal(QPoint(0, -menu.sizeHint().height())))

    def closeEvent(self, event):
        self.stop()
        self.engine.stop()
        if self.focuser and self.focuser.stdin:
            self.focuser.stdin.close()
        if self.selected:
            self.persist(self.chat)
        if self.active and self.active != self.selected:
            self.persist(self.chats[self.active])
        event.accept()


def main():
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("QwenLocal.Desktop")
    app = QApplication(sys.argv)
    app.setApplicationName("Qwen Local")
    app.setStyle("Fusion")
    app.setStyleSheet(stylesheet(app))
    app.setWindowIcon(icon())
    if "--make-icon" in sys.argv:
        if not icon().pixmap(256, 256).save(str(DATA / "QwenLocal.ico"), "ICO"):
            raise RuntimeError("Could not save icon")
        return 0
    lock = QLockFile(str(DATA / "app.lock"))
    if not lock.tryLock(0):
        import win32gui
        import win32con
        import win32process
        info = lock.getLockInfo()
        pid = info[0] if info else None
        def activate(hwnd, _):
            if pid and win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
        win32gui.EnumWindows(activate, None)
        return 0
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
