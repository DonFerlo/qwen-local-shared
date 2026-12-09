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

from PySide6.QtCore import QLockFile, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QPalette, QShortcut, QTextDocument
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTextEdit, QVBoxLayout, QWidget)

from engine import DATA, DEFAULTS, EFFORT, HERE, Engine, Stream, project_enabled, read, request_body, save, xml_calls
from project import attachment, run_tool
from web_access import retrieve, supplied_links
from widgets import Composer, Markdown, Settings, button, icon, muted, rendered_reply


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
    dark = app.palette().color(QPalette.Window).lightness() < 128
    bg, side, ink, faint, line, soft, hover = (
        ("#202022", "#29292c", "#efeff1", "#aaaab2", "#454549", "#333336", "#414145") if dark else
        ("#ffffff", "#f4f4f6", "#202023", "#696970", "#dedee3", "#eeeef1", "#e7e7ec"))
    return f"""
        QWidget {{font-family:'Segoe UI'; font-size:14px; color:{ink};}}
        QMainWindow, QWidget#main, QWidget#paper, QScrollArea, QTextBrowser {{background:{bg}; border:0;}}
        QFrame#side, QListWidget {{background:{side}; border:0;}}
        QFrame#side {{border-right:1px solid {line};}}
        QPushButton {{background:transparent; border:0; padding:5px 8px; border-radius:6px;}}
        QPushButton:hover {{background:{hover};}}
        QPushButton#web:checked {{background:{soft}; border:1px solid {faint};}}
        QPushButton:disabled {{color:{faint};}}
        QPushButton#new {{background:{soft}; text-align:left; font-weight:600; padding:8px 10px;}}
        QListWidget::item {{padding:5px 8px; border-radius:6px;}}
        QListWidget::item:selected {{background:{hover}; color:{ink};}}
        QLabel#muted, QPushButton#subtle {{color:{faint}; font-size:12px;}}
        QLabel#heading {{font-size:26px; font-weight:600;}}
        QLabel#star {{font-family:'Segoe UI Symbol'; font-size:42px; color:{faint};}}
        QFrame#composer {{background:{bg}; border:1px solid {line}; border-radius:20px;}}
        QTextEdit#draft {{background:transparent; border:0;}}
        QPushButton#plus {{border-radius:14px; border:1px solid {line}; font-size:19px; padding:0;}}
        QPushButton#send {{border-radius:15px; background:{ink}; color:{bg}; font-weight:600; font-size:18px; padding:0;}}
        QPushButton#send:disabled {{background:{line}; color:{bg};}}
        QPushButton#chip, QLabel#bubble {{background:{soft}; border-radius:12px; padding:7px 12px;}}
        QComboBox#effort {{border:0; background:transparent; color:{faint}; padding:3px;}}
        QFrame#footer {{border-top:1px solid {line};}}
        QFrame#codeblock {{background:{soft}; border:1px solid {line}; border-radius:10px;}}
        QTextBrowser#code {{background:transparent; font-family:Consolas; font-size:13px;}}
        QSplitter::handle {{width:1px; background:{line};}}
        QMenu {{padding:4px;}}
    """


class Window(QMainWindow):
    tool_done = Signal(str, str)
    web_done = Signal(str, object, str)
    focus_state = Signal(object)

    def __init__(self):
        super().__init__()
        self.settings = DEFAULTS | read(DATA / "settings.json", {})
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
        self.focuser = None
        self.paused_apps = {}
        self.focus_state.connect(self.focus_status)
        self.live = None
        self.engine = Engine()
        self.web_cancel = None
        self.web_done.connect(self.web_result)
        self.engine.status.connect(self.model_status)
        self.tool_done.connect(self.tool_result)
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
        new_row.addWidget(QLabel("✎"))
        new_row.addWidget(QLabel("New chat"), 1)
        new_row.addWidget(muted("Ctrl N"))
        left.addWidget(new)
        self.list = QListWidget()
        self.list.itemSelectionChanged.connect(self.choose_chat)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.chat_menu)
        left.addWidget(self.list)
        footer = QFrame(objectName="footer")
        foot = QVBoxLayout(footer)
        foot.setContentsMargins(3, 5, 0, 2)
        foot.setSpacing(0)
        row = horizontal()
        self.dot = QLabel("●")
        self.dot.setFixedWidth(12)
        self.status_label = muted("")
        self.status_label.setWordWrap(True)
        row.addWidget(self.dot)
        row.addWidget(self.status_label, 1)
        options = QPushButton("⚙")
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
        self.focus_btn = button("Ⅱ   Focus mode off", self.focus_menu)
        self.focus_btn.setObjectName("subtle")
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
        self.subtitle = muted("")
        self.subtitle.setWordWrap(True)
        for w in [star, self.heading, self.subtitle]:
            w.setAlignment(Qt.AlignCenter)
            v.addWidget(w)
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
        self.rows.setContentsMargins(4, 14, 8, 8)
        self.rows.setSpacing(16)
        self.scroll.setWidget(paper)
        self.stack.addWidget(self.scroll)
        body.addWidget(self.stack, 1)
        self.card = QFrame()
        self.card_layout = QVBoxLayout(self.card)
        body.addWidget(self.card)
        composer = QFrame(objectName="composer")
        box = QVBoxLayout(composer)
        box.setContentsMargins(14, 10, 12, 10)
        self.chips = horizontal()
        box.addLayout(self.chips)
        self.draft = Composer(objectName="draft")
        self.draft.setAccessibleName("Message Qwen")
        self.draft.setAcceptRichText(False)
        self.draft.setAcceptDrops(False)
        self.draft.submit.connect(self.send)
        self.draft.textChanged.connect(self.draft_changed)
        box.addWidget(self.draft)
        controls = horizontal()
        self.plus = QPushButton("+", objectName="plus")
        self.plus.setFixedSize(28, 28)
        self.plus.setToolTip("Attach files or connect a folder")
        self.plus.setAccessibleName("Attach files or connect a folder")
        self.plus.clicked.connect(self.plus_menu)
        controls.addWidget(self.plus)
        self.effort = QComboBox(objectName="effort")
        self.effort.setAccessibleName("Thinking level")
        for key, value in EFFORT.items():
            self.effort.addItem(value, key)
        self.effort.currentIndexChanged.connect(self.change_effort)
        controls.addWidget(self.effort)
        self.web_btn = QPushButton("Web", objectName="web")
        self.web_btn.setCheckable(True)
        self.web_btn.setToolTip("Read pasted links or send this message's search query to Exa.")
        self.web_btn.clicked.connect(self.toggle_web)
        controls.addWidget(self.web_btn)
        controls.addStretch()
        self.send_btn = button("↑", self.send_or_stop, "Send message")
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
        self.web_btn.setChecked(bool(self.chat.get("web_draft")))
        self.draft.setPlainText(self.chat.get("draft", ""))
        self.effort.setCurrentIndex(self.effort.findData(self.chat["effort"]))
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
                font.setPointSize(9)
                font.setBold(True)
                title.setFont(font)
                self.list.addItem(title)
                last = group
            item = QListWidgetItem(("▱  " if chat["folder"] else "") + chat["title"])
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

    def change_effort(self):
        if self.selected:
            self.chat["effort"] = self.effort.currentData()
            self.persist(self.chat)

    def draft_changed(self):
        if self.selected:
            self.chat["draft"] = self.draft.toPlainText()
        self.draft.setFixedHeight(max(32, min(200, int(self.draft.document().size().height()) + 6)))
        self.buttons()

    def buttons(self):
        if not self.selected:
            return
        own = self.active == self.selected
        self.send_btn.setText("▪" if own else "↑")
        self.send_btn.setAccessibleName("Stop generating" if own else "Send message")
        has_input = self.chat.get("draft", "").strip() or (self.chat["files"] and not self.web_btn.isChecked())
        self.send_btn.setEnabled(own or (not self.active and self.state == "ready" and bool(has_input)))
        self.web_btn.setEnabled(not own)
        self.plus.setEnabled(not own)

    def model_status(self, state, message):
        self.state, self.status_text = state, message
        self.status_label.setText(self.speed if state == "ready" and self.speed else message)
        self.dot.setStyleSheet("color:" + {"ready":"#329957", "loading":"#d18a20", "failed":"#c94747"}[state])
        subtitle = ("Read pasted links or search Exa with this message." if self.web_btn.isChecked()
                    else "Qwen4 35B runs entirely on this PC.")
        self.subtitle.setText(subtitle if state == "ready" else message)
        self.retry.setVisible(state == "failed")
        self.buttons()

    def attachments(self):
        clear(self.chips)
        folder = self.chat["folder"]
        if folder:
            chip = button("▱  " + Path(folder).name + "  ×", lambda: self.set_folder(""))
            chip.setObjectName("chip")
            chip.setEnabled(self.active != self.selected)
            self.chips.addWidget(chip)
        for i, file in enumerate(self.chat["files"]):
            chip = button(file["name"] + "  ×", lambda checked=False, n=i: self.remove_file(n))
            chip.setObjectName("chip")
            chip.setToolTip(file["name"])
            self.chips.addWidget(chip)
        self.chips.addStretch()
        self.draft.setPlaceholderText(f"Ask about {Path(folder).name}, or ask for changes…" if folder else "Message Qwen")
        if self.web_btn.isChecked():
            self.draft.setPlaceholderText("Search the web, or paste a link and ask about it")
        self.heading.setText("Working in " + Path(folder).name if folder else "What can I help with?")

    def remove_file(self, index):
        self.chat["files"].pop(index)
        self.attachments()
        self.buttons()

    def toggle_web(self, checked):
        self.chat["web_draft"] = checked
        self.attachments()
        self.model_status(self.state, self.status_text)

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
        for i, m in enumerate(msgs):
            last = i == len(msgs)-1
            if m["role"] == "user":
                row = horizontal()
                row.addStretch()
                parts = [a["name"] for a in m.get("files", [])]
                if m["content"]:
                    parts.append(m["content"])
                bubble = plain("\n".join(parts))
                preferred = max((bubble.fontMetrics().horizontalAdvance(s[:500]) for s in bubble.text().splitlines()), default=0) + 32
                bubble.setMaximumWidth(min(560, preferred))
                bubble.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Fixed)
                bubble.setObjectName("bubble")
                row.addWidget(bubble, 0, Qt.AlignTop)
                self.rows.addLayout(row)
                for source in m.get("sources", []):
                    link = button(source["title"][:90], lambda checked=False, url=source["url"]:
                                  QDesktopServices.openUrl(QUrl(url)), source["url"])
                    link.setObjectName("subtle")
                    self.rows.addWidget(link, 0, Qt.AlignLeft)
            elif m["role"] == "tool":
                self.disclosure(m.get("name", "Tool result").replace("_", " "), m["content"])
            else:
                thought, reveal = self.disclosure("Thinking", m.get("thought", ""))
                active = last and self.selected == self.active and self.stream is not None
                if active and not m["content"]:
                    reveal.setVisible(bool(m.get("thought")))
                text = Markdown() if active else rendered_reply(m["content"])
                if active:
                    text.document().setMarkdown(m["content"], QTextDocument.MarkdownDialectGitHub | QTextDocument.MarkdownNoHTML)
                text.setVisible(bool(m["content"]))
                self.rows.addWidget(text)
                if active:
                    self.live = (thought, reveal, text)
                if last and not self.active:
                    row = horizontal()
                    if m.get("stats"):
                        row.addWidget(muted(m["stats"]))
                    row.addWidget(button("↻  Regenerate", self.regenerate))
                    row.addWidget(button("Copy", lambda checked=False, s=m["content"]: QApplication.clipboard().setText(s)))
                    row.addStretch()
                    self.rows.addLayout(row)
        self.phase_label = muted(self.phase if self.selected == self.active else "")
        self.phase_label.setVisible(bool(self.phase_label.text()))
        self.rows.addWidget(self.phase_label)
        self.rows.addStretch(1)
        self.approval_card()
        self.model_status(self.state, self.status_text)
        self.scroll_down()

    def disclosure(self, label, content):
        toggle = QPushButton("›   " + label)
        toggle.setObjectName("subtle")
        toggle.setCheckable(True)
        toggle.setVisible(bool(content))
        value = plain(content)
        value.setObjectName("muted")
        value.hide()
        def unfold(opened):
            value.setVisible(opened)
            toggle.setText(("⌄   " if opened else "›   ") + label)
        toggle.toggled.connect(unfold)
        self.rows.addWidget(toggle, 0, Qt.AlignLeft)
        self.rows.addWidget(value)
        return toggle, value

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
        web = self.web_btn.isChecked()
        if not (text or chat["files"]) or (web and not text):
            return
        if not chat["messages"]:
            line = (text or chat["files"][0]["name"]).splitlines()[0]
            chat["title"] = line[:48] + ("…" if len(line) > 48 else "")
        chat["messages"].append(dict(role="user", content=text, files=chat["files"], web=web))
        chat["web_draft"] = False
        self.web_btn.setChecked(False)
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
        user = self.chat["messages"][-1]
        if user.get("web") and not user.get("sources"):
            self.phase = "Reading links…" if supplied_links(user["content"]) else "Searching the web…"
            self.web_cancel = cancelled = threading.Event()
            epoch, text = self.epoch, user["content"]
            def lookup():
                try:
                    self.web_done.emit(epoch, retrieve(text, cancelled), "")
                except Exception as exc:
                    self.web_done.emit(epoch, [], str(exc))
            self.refresh()
            threading.Thread(target=lookup, daemon=True).start()
            return
        self.start_turn()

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
        if event["content"]:
            self.phase = "Writing…"
        elif event["thought"]:
            self.phase = "Thinking…"
        elif event["progress"]:
            pp = event["progress"]
            self.phase = f"Reading {pp.get('processed', 0)} / {pp.get('total', 0)} tokens…"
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
        reveal.setText(msg.get("thought", ""))
        reveal.setVisible(bool(msg.get("thought")) and (thought.isChecked() or not msg["content"]))
        text.setVisible(bool(msg["content"]))
        text.document().setMarkdown(msg["content"], QTextDocument.MarkdownDialectGitHub | QTextDocument.MarkdownNoHTML)
        self.phase_label.setText(self.phase)
        if follow:
            self.scroll_down()

    def stream_end(self, calls, error):
        if self.sender() != self.stream or not self.active:
            return
        self.stream = None
        chat = self.chats[self.active]
        msg = chat["messages"][-1]
        if error:
            if error == "stopped":
                msg["stats"] = "Stopped"
            else:
                msg["content"] += ("\n\n" if msg["content"] else "") + error
                msg["error"] = True
        if project_enabled(chat) and not error and not calls and "<tool_call>" in msg["content"]:
            msg["content"], calls = xml_calls(msg["content"])
        if error or not calls or not project_enabled(chat):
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
        self.phase = "Waiting for your approval…" if self.needs_approval else "Using project tools…"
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
        self.card_layout.addWidget(plain(f"Allow {fn['name'].replace('_', ' ')} · {args.get('path', '')}?"))
        preview = QTextEdit()
        preview.setReadOnly(True)
        preview.setMaximumHeight(160)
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
        def task():
            try:
                output = run_tool(folder, fn["name"], json.loads(fn["arguments"]))
            except Exception as exc:
                output = "Error: " + str(exc)
            self.tool_done.emit(epoch, output[:40000])
        threading.Thread(target=task, daemon=True).start()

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
        self.focus_btn.setText("Ⅱ   " + label)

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
