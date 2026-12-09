import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ChatView: View {
    let conversationID: UUID
    @EnvironmentObject var store: ConversationStore
    @EnvironmentObject var engine: ChatEngine
    @EnvironmentObject var server: ServerManager
    @EnvironmentObject var settings: AppSettings

    @State private var draft = ""
    @State private var attachments: [Attachment] = []
    @State private var dropTargeted = false

    private var convo: Conversation? { store.conversation(conversationID) }

    var body: some View {
        VStack(spacing: 0) {
            if let convo, !convo.messages.isEmpty {
                messageList(convo)
            } else {
                EmptyStateView(projectName: convo?.projectName)
            }
            if let approval = engine.pendingApproval, approval.conversationID == conversationID {
                ApprovalCard(approval: approval)
                    .padding(.horizontal, 24).padding(.bottom, 8)
                    .frame(maxWidth: 820)
            }
            ComposerView(conversationID: conversationID, draft: $draft, attachments: $attachments)
                .frame(maxWidth: 820)
                .padding(.horizontal, 24)
                .padding(.bottom, 16)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(nsColor: .textBackgroundColor))
        .overlay {
            if dropTargeted {
                RoundedRectangle(cornerRadius: 14)
                    .strokeBorder(Color.accentColor, style: StrokeStyle(lineWidth: 2, dash: [8]))
                    .background(Color.accentColor.opacity(0.06))
                    .overlay(Label("Drop files to attach, or a folder to connect it", systemImage: "paperclip").font(.title3))
                    .padding(12)
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $dropTargeted) { providers in
            for p in providers {
                _ = p.loadObject(ofClass: URL.self) { url, _ in
                    guard let url else { return }
                    DispatchQueue.main.async { handleDrop(url) }
                }
            }
            return true
        }
        .navigationTitle(convo?.messages.isEmpty == false ? (convo?.title ?? "") : "")
        .toolbar {
            ToolbarItem(placement: .automatic) {
                if let name = convo?.projectName {
                    Menu {
                        Button("Show in Finder") {
                            if let p = convo?.projectPath { NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: p) }
                        }
                        Button("Disconnect folder") { store.mutate(conversationID) { $0.projectPath = nil } }
                    } label: {
                        Label(name, systemImage: "folder")
                    }
                    .help("Connected project folder")
                }
            }
        }
    }

    private func handleDrop(_ url: URL) {
        var isDir: ObjCBool = false
        FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir)
        if isDir.boolValue {
            store.mutate(conversationID) { $0.projectPath = url.path }
        } else if let a = AttachmentLoader.load(url) {
            attachments.append(a)
        }
    }

    private func messageList(_ convo: Conversation) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 18) {
                    ForEach(convo.messages) { msg in
                        MessageRow(message: msg, conversation: convo,
                                   isStreaming: engine.generatingID == conversationID && msg.id == convo.messages.last?.id)
                            .id(msg.id)
                    }
                    if engine.generatingID == conversationID {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text(engine.phase).font(.callout).foregroundStyle(.secondary)
                        }
                        .padding(.leading, 2)
                    } else if let last = convo.messages.last, last.role == .assistant {
                        HStack(spacing: 14) {
                            if let stats = last.stats { Text(stats).font(.caption).foregroundStyle(.tertiary) }
                            Button { engine.regenerate(conversationID) } label: {
                                Label("Regenerate", systemImage: "arrow.clockwise").font(.caption)
                            }
                            .buttonStyle(.plain).foregroundStyle(.secondary)
                            Button {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(last.content, forType: .string)
                            } label: { Label("Copy", systemImage: "doc.on.doc").font(.caption) }
                            .buttonStyle(.plain).foregroundStyle(.secondary)
                        }
                        .padding(.top, -8)
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .frame(maxWidth: 780)
                .padding(.horizontal, 28)
                .padding(.vertical, 24)
                .frame(maxWidth: .infinity)
            }
            .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
            .onChange(of: convo.messages.last) { _, _ in
                withAnimation(.linear(duration: 0.08)) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
            .onChange(of: convo.messages.count) { _, _ in proxy.scrollTo("bottom", anchor: .bottom) }
        }
    }
}

// MARK: - Empty state

struct EmptyStateView: View {
    let projectName: String?
    @EnvironmentObject var server: ServerManager

    var body: some View {
        VStack(spacing: 14) {
            Spacer()
            Image(systemName: "sparkle")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.secondary)
            Text(projectName.map { "Working in \($0)" } ?? "What can I help with?")
                .font(.system(size: 26, weight: .semibold))
            switch server.state {
            case .starting(let s):
                HStack(spacing: 8) { ProgressView().controlSize(.small); Text(s) }
                    .foregroundStyle(.secondary)
                Text("The first load reads ~13 GB from disk and can take a minute.")
                    .font(.caption).foregroundStyle(.tertiary)
            case .failed(let msg):
                Text(msg).font(.callout).foregroundStyle(.red).multilineTextAlignment(.center).frame(maxWidth: 520)
                Button("Try again") { server.restart() }
            default:
                Text("Private and offline. Qwen4 35B runs entirely on this Mac.")
                    .foregroundStyle(.secondary)
            }
            Spacer()
        }
        .frame(maxWidth: .infinity)
        .padding()
    }
}

// MARK: - Messages

struct MessageRow: View {
    let message: ChatMessage
    let conversation: Conversation
    let isStreaming: Bool

    var body: some View {
        switch message.role {
        case .user: UserBubble(message: message)
        case .assistant: AssistantMessage(message: message, conversation: conversation, isStreaming: isStreaming)
        case .tool: ToolResultRow(message: message, call: matchingCall)
        }
    }

    private var matchingCall: ToolCall? {
        for m in conversation.messages.reversed() where m.role == .assistant {
            if let c = m.toolCalls.first(where: { $0.id == message.toolCallId }) { return c }
        }
        return nil
    }
}

struct UserBubble: View {
    let message: ChatMessage

    var body: some View {
        VStack(alignment: .trailing, spacing: 6) {
            if !message.attachments.isEmpty {
                FlowChips(attachments: message.attachments)
            }
            if !message.content.isEmpty {
                Text(message.content)
                    .textSelection(.enabled)
                    .lineSpacing(3)
                    .padding(.horizontal, 14).padding(.vertical, 10)
                    .background(RoundedRectangle(cornerRadius: 18).fill(Color.primary.opacity(0.07)))
                    .frame(maxWidth: 560, alignment: .trailing)
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
    }
}

struct FlowChips: View {
    let attachments: [Attachment]
    var body: some View {
        HStack(spacing: 6) {
            ForEach(attachments) { a in
                Label(a.name, systemImage: "doc.text")
                    .font(.caption).lineLimit(1)
                    .padding(.horizontal, 9).padding(.vertical, 5)
                    .background(Capsule().fill(Color.primary.opacity(0.06)))
                    .help(a.path)
            }
        }
    }
}

struct AssistantMessage: View {
    let message: ChatMessage
    let conversation: Conversation
    let isStreaming: Bool
    @State private var showThinking = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !message.reasoning.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Button { withAnimation(.easeOut(duration: 0.15)) { showThinking.toggle() } } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "chevron.right")
                                .font(.caption2.weight(.semibold))
                                .rotationEffect(.degrees(showThinking ? 90 : 0))
                            Text(thinkingLabel)
                        }
                        .font(.callout).foregroundStyle(.secondary)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    if showThinking || (isStreaming && message.content.isEmpty && message.toolCalls.isEmpty) {
                        Text(message.reasoning)
                            .font(.callout).foregroundStyle(.secondary)
                            .lineSpacing(2)
                            .textSelection(.enabled)
                            .padding(.leading, 12)
                            .overlay(alignment: .leading) {
                                Rectangle().fill(Color.secondary.opacity(0.25)).frame(width: 2)
                            }
                    }
                }
            }
            if message.isError {
                Label(message.content, systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.red).textSelection(.enabled)
            } else if !message.content.isEmpty {
                MarkdownView(text: message.content).textSelection(.enabled)
            }
            ForEach(pendingCalls) { call in
                ToolCallLabel(call: call, running: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var thinkingLabel: String {
        if let s = message.thinkingSeconds, !(isStreaming && message.content.isEmpty) {
            return s < 1 ? "Thought briefly" : "Thought for \(Int(s.rounded()))s"
        }
        return isStreaming ? "Thinking…" : "Thoughts"
    }

    private var pendingCalls: [ToolCall] {
        let done = Set(conversation.messages.compactMap(\.toolCallId))
        return message.toolCalls.filter { !done.contains($0.id) }
    }
}

struct ToolCallLabel: View {
    let call: ToolCall
    var running = false

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: icon).foregroundStyle(.secondary).frame(width: 16)
            Text(label).font(.callout).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
            if running { ProgressView().controlSize(.mini) }
        }
    }

    private var args: [String: Any] {
        (try? JSONSerialization.jsonObject(with: Data(call.arguments.utf8))) as? [String: Any] ?? [:]
    }

    private var icon: String {
        switch call.name {
        case "list_directory": return "folder"
        case "read_file": return "doc.text"
        case "search_files": return "magnifyingglass"
        case "write_file": return "square.and.pencil"
        case "edit_file": return "pencil"
        default: return "wrench"
        }
    }

    private var label: String {
        let path = args["path"] as? String
        switch call.name {
        case "list_directory": return "Listed \(path ?? ".")"
        case "read_file": return "Read \(path ?? "file")"
        case "search_files": return "Searched for “\(args["query"] as? String ?? "")”"
        case "write_file": return "Wrote \(path ?? "file")"
        case "edit_file": return "Edited \(path ?? "file")"
        default: return call.name
        }
    }
}

struct ToolResultRow: View {
    let message: ChatMessage
    let call: ToolCall?
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button { expanded.toggle() } label: {
                HStack(spacing: 6) {
                    if let call { ToolCallLabel(call: call) } else { Text(message.toolName ?? "Tool result").foregroundStyle(.secondary) }
                    if message.content.hasPrefix("Error") || message.content.hasPrefix("The user declined") {
                        Image(systemName: "xmark.circle").foregroundStyle(.orange).font(.caption)
                    }
                    Image(systemName: "chevron.right").font(.caption2)
                        .rotationEffect(.degrees(expanded ? 90 : 0)).foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if expanded {
                ScrollView {
                    Text(message.content)
                        .font(.system(size: 11.5, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                }
                .frame(maxHeight: 260)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.04)))
            }
        }
        .padding(.vertical, -6)
    }
}

// MARK: - Approval

struct ApprovalCard: View {
    let approval: ChatEngine.Approval
    @EnvironmentObject var engine: ChatEngine

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Image(systemName: "exclamationmark.shield").foregroundStyle(.orange)
                Text(approval.summary).font(.headline)
                Spacer()
            }
            ScrollView {
                Text(approval.preview)
                    .font(.system(size: 11.5, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                    .padding(10)
            }
            .frame(maxHeight: 200)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.04)))
            HStack {
                Button("Deny") { engine.answerApproval(false) }
                Spacer()
                Button("Allow all in this chat") { engine.answerApproval(true, always: true) }
                Button("Allow") { engine.answerApproval(true) }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(14)
        .background(RoundedRectangle(cornerRadius: 14).fill(Color(nsColor: .windowBackgroundColor)))
        .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color.orange.opacity(0.5)))
        .shadow(color: .black.opacity(0.08), radius: 8, y: 2)
    }
}
