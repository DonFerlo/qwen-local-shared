import Foundation
import SwiftUI

/// Drives a conversation: builds the prompt, streams the answer, and runs the file-tool loop for projects.
@MainActor
final class ChatEngine: ObservableObject {
    struct Approval: Identifiable {
        let id = UUID()
        let conversationID: UUID
        let call: ToolCall
        let summary: String
        let preview: String
        let continuation: CheckedContinuation<Bool, Never>
    }

    @Published private(set) var generatingID: UUID?
    @Published var pendingApproval: Approval?
    @Published private(set) var phase: String = ""

    private var task: Task<Void, Never>?
    private var approveAllFor: Set<UUID> = []

    let store: ConversationStore
    let server: ServerManager
    let focus: FocusManager
    let settings: AppSettings

    init(store: ConversationStore, server: ServerManager, focus: FocusManager, settings: AppSettings) {
        self.store = store
        self.server = server
        self.focus = focus
        self.settings = settings
    }

    var isGenerating: Bool { generatingID != nil }

    func send(text: String, attachments: [Attachment], in conversationID: UUID) {
        guard !isGenerating else { return }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || !attachments.isEmpty else { return }

        store.mutate(conversationID) { c in
            if c.messages.isEmpty {
                let base = trimmed.isEmpty ? (attachments.first?.name ?? "Files") : trimmed
                let firstLine = base.components(separatedBy: .newlines).first ?? base
                c.title = firstLine.count > 48 ? String(firstLine.prefix(48)) + "…" : firstLine
            }
            c.messages.append(ChatMessage(role: .user, content: trimmed, attachments: attachments))
        }
        store.touch(conversationID)
        run(conversationID)
    }

    /// Re-run the last answer.
    func regenerate(_ conversationID: UUID) {
        guard !isGenerating else { return }
        store.mutate(conversationID) { c in
            while let last = c.messages.last, last.role != .user { c.messages.removeLast() }
        }
        run(conversationID)
    }

    func stop() {
        task?.cancel()
        if let a = pendingApproval {
            pendingApproval = nil
            a.continuation.resume(returning: false)
        }
    }

    func answerApproval(_ allow: Bool, always: Bool = false) {
        guard let a = pendingApproval else { return }
        if always { approveAllFor.insert(a.conversationID) }
        pendingApproval = nil
        a.continuation.resume(returning: allow)
    }

    // MARK: - Generation loop

    private func run(_ id: UUID) {
        generatingID = id
        if settings.focusMode == .whileGenerating { focus.pauseOthers() }
        task = Task { [weak self] in
            guard let self else { return }
            await self.loop(id)
            self.generatingID = nil
            self.phase = ""
            if self.settings.focusMode == .whileGenerating { self.focus.resumeAll() }
            self.store.saveNow(id)
        }
    }

    private func loop(_ id: UUID) async {
        if !server.isReady {
            phase = "Waiting for the model to load…"
            while !server.isReady && !Task.isCancelled {
                if case .failed = server.state { break }
                try? await Task.sleep(nanoseconds: 300_000_000)
            }
            guard server.isReady else {
                appendError(id, "The model isn't running. Check Settings → Model.")
                return
            }
        }

        for _ in 0..<30 {
            guard !Task.isCancelled, let convo = store.conversation(id) else { return }
            let tools = convo.projectPath.map(ProjectTools.init(path:))
            let calls = await streamOneTurn(convo, tools: tools)
            guard let calls, !calls.isEmpty, let tools, !Task.isCancelled else { return }

            for call in calls {
                if Task.isCancelled { return }
                var output: String
                if ProjectTools.needsApproval(call.name) && !settings.autoApproveWrites && !approveAllFor.contains(id) {
                    let (summary, preview) = describe(call)
                    phase = "Waiting for your approval…"
                    let allowed = await withCheckedContinuation { cont in
                        pendingApproval = Approval(conversationID: id, call: call, summary: summary,
                                                   preview: preview, continuation: cont)
                    }
                    output = allowed ? tools.run(name: call.name, arguments: call.arguments)
                                     : "The user declined this change. Do not retry it unless they ask."
                } else {
                    phase = "Running \(call.name.replacingOccurrences(of: "_", with: " "))…"
                    let name = call.name, args = call.arguments
                    output = await Task.detached { tools.run(name: name, arguments: args) }.value
                }
                if output.count > 40_000 { output = String(output.prefix(40_000)) + "\n… (output truncated)" }
                store.mutate(id) { c in
                    c.messages.append(ChatMessage(role: .tool, content: output, toolCallId: call.id, toolName: call.name))
                }
            }
        }
    }

    /// Streams one assistant message. Returns tool calls the model asked for, if any.
    private func streamOneTurn(_ convo: Conversation, tools: ProjectTools?) async -> [ToolCall]? {
        let id = convo.id
        var assistant = ChatMessage(role: .assistant, content: "")
        let msgID = assistant.id
        store.mutate(id, save: false) { $0.messages.append(assistant) }

        var body: [String: Any] = [
            "model": "local",
            "messages": apiMessages(convo, tools: tools),
            "stream": true,
            "stream_options": ["include_usage": true],
            "return_progress": true,
            "chat_template_kwargs": ["enable_thinking": convo.effort != .off,
                                     "reasoning_effort": convo.effort.rawValue, "preserve_thinking": false],
            "top_k": 20,
            "min_p": 0.0,
            "repeat_penalty": 1.0,
        ]
        if convo.effort == .off {
            body["temperature"] = 0.7; body["top_p"] = 0.8; body["presence_penalty"] = 1.5
        } else {
            body["temperature"] = 1.0; body["top_p"] = 0.95; body["presence_penalty"] = 0.0
        }
        if tools != nil { body["tools"] = ProjectTools.schema }

        let client = ChatClient(baseURL: server.baseURL)
        var partialCalls: [Int: ToolCall] = [:]
        let start = Date()
        var thinkingStart: Date?
        var contentStarted = false
        var lastFlush = Date.distantPast
        phase = "Reading…"

        func flush(force: Bool = false) {
            guard force || Date().timeIntervalSince(lastFlush) > 0.05 else { return }
            lastFlush = Date()
            let snapshot = assistant
            store.mutate(id, save: false) { c in
                if let i = c.messages.lastIndex(where: { $0.id == msgID }) { c.messages[i] = snapshot }
            }
        }

        do {
            for try await event in client.stream(body: body) {
                switch event {
                case .reasoning(let r):
                    if thinkingStart == nil { thinkingStart = Date(); phase = "Thinking…" }
                    assistant.reasoning += r
                case .content(let c):
                    if !contentStarted {
                        contentStarted = true
                        phase = "Writing…"
                        if let t = thinkingStart { assistant.thinkingSeconds = Date().timeIntervalSince(t) }
                    }
                    assistant.content += c
                case .promptProgress(let done, let total):
                    if total > 64 && !contentStarted && thinkingStart == nil {
                        phase = "Reading \(total) tokens… \(min(99, done * 100 / total))%"
                    }
                case .toolCallDelta(let index, let callID, let name, let args):
                    var call = partialCalls[index] ?? ToolCall(id: "", name: "", arguments: "")
                    if let callID, !callID.isEmpty { call.id = callID }
                    if let name, !name.isEmpty { call.name += name }
                    if let args { call.arguments += args }
                    partialCalls[index] = call
                    phase = "Using tools…"
                case .finished(_, let speed, let promptN, let completionN):
                    if let speed {
                        server.lastSpeed = speed
                        var parts = [String(format: "%.1f tok/s", speed)]
                        if let completionN { parts.append("\(completionN) tokens") }
                        if let promptN { parts.append("\(promptN) context") }
                        parts.append(String(format: "%.0fs", Date().timeIntervalSince(start)))
                        assistant.stats = parts.joined(separator: " · ")
                    }
                }
                flush()
            }
        } catch is CancellationError {
            assistant.stats = (assistant.stats.map { $0 + " · " } ?? "") + "stopped"
        } catch let e as URLError where e.code == .cancelled {
            assistant.stats = "stopped"
        } catch {
            if Task.isCancelled {
                assistant.stats = "stopped"
            } else {
                flush(force: true)
                appendError(id, error.localizedDescription)
                return nil
            }
        }
        if thinkingStart != nil && assistant.thinkingSeconds == nil, let t = thinkingStart {
            assistant.thinkingSeconds = Date().timeIntervalSince(t)
        }

        var calls = partialCalls.keys.sorted().compactMap { partialCalls[$0] }.filter { !$0.name.isEmpty }
        // Fallback: the server left the model's raw <tool_call> markup in the text.
        if calls.isEmpty, tools != nil, assistant.content.contains("<tool_call>") {
            let (clean, parsed) = Self.parseXMLToolCalls(assistant.content)
            assistant.content = clean
            calls = parsed
        }
        for i in calls.indices where calls[i].id.isEmpty { calls[i].id = "call_\(UUID().uuidString.prefix(8))" }
        assistant.toolCalls = calls
        flush(force: true)
        store.mutate(id) { _ in }

        // Drop a fully empty assistant message (e.g. stopped before any output).
        if assistant.content.isEmpty && assistant.reasoning.isEmpty && calls.isEmpty {
            store.mutate(id) { c in c.messages.removeAll { $0.id == msgID } }
        }
        return Task.isCancelled ? nil : calls
    }

    private func appendError(_ id: UUID, _ text: String) {
        store.mutate(id) { c in
            var m = ChatMessage(role: .assistant, content: text)
            m.isError = true
            c.messages.append(m)
        }
    }

    // MARK: - Prompt building

    private func apiMessages(_ convo: Conversation, tools: ProjectTools?) -> [[String: Any]] {
        var system = settings.systemPrompt
        if let tools {
            system += """


            The user has connected the project folder "\(tools.root.lastPathComponent)" (\(tools.root.path)). \
            You can explore it with list_directory, read_file and search_files, and change it with write_file \
            and edit_file (the user approves each change). Paths are relative to the project root. Look at the \
            relevant files before answering questions about the project. Make focused edits; prefer edit_file \
            for small changes to existing files.
            """
        }
        var out: [[String: Any]] = []
        for m in convo.messages where !m.isError {
            switch m.role {
            case .user:
                var text = ""
                for a in m.attachments {
                    text += "<file name=\"\(a.name)\">\n\(a.content)\n</file>\n\n"
                }
                text += m.content
                out.append(["role": "user", "content": text])
            case .assistant:
                if m.content.isEmpty && m.toolCalls.isEmpty { continue }
                var msg: [String: Any] = ["role": "assistant", "content": m.content]
                if !m.reasoning.isEmpty { msg["reasoning_content"] = m.reasoning }
                if !m.toolCalls.isEmpty {
                    msg["tool_calls"] = m.toolCalls.map { call -> [String: Any] in
                        let args = (try? JSONSerialization.jsonObject(with: Data(call.arguments.utf8))) as? [String: Any] ?? [:]
                        return ["id": call.id, "type": "function", "function": ["name": call.name, "arguments": args]]
                    }
                }
                out.append(msg)
            case .tool:
                out.append(["role": "tool", "tool_call_id": m.toolCallId ?? "", "content": m.content])
            }
        }
        out = trimToContext(out, systemChars: system.count + (tools == nil ? 0 : 3000))
        return [["role": "system", "content": system]] + out
    }

    /// Drop the oldest turns so the prompt leaves room for the answer (rough 3.2 chars/token estimate).
    private func trimToContext(_ msgs: [[String: Any]], systemChars: Int) -> [[String: Any]] {
        let budgetChars = Int(Double(max(4096, settings.contextSize - 6144)) * 3.2) - systemChars
        func size(_ m: [String: Any]) -> Int {
            ((m["content"] as? String)?.count ?? 0) + ((m["reasoning_content"] as? String)?.count ?? 0) / 4 + 200
        }
        var msgs = msgs
        var total = msgs.reduce(0) { $0 + size($1) }
        while total > budgetChars && msgs.count > 1 {
            total -= size(msgs.removeFirst())
            // Never start on an orphaned tool result or assistant message.
            while let first = msgs.first, first["role"] as? String != "user", msgs.count > 1 {
                total -= size(msgs.removeFirst())
            }
        }
        return msgs
    }

    private func describe(_ call: ToolCall) -> (String, String) {
        let args = (try? JSONSerialization.jsonObject(with: Data(call.arguments.utf8))) as? [String: Any] ?? [:]
        let path = args["path"] as? String ?? "?"
        switch call.name {
        case "write_file":
            let content = args["content"] as? String ?? ""
            return ("Write \(path) (\(content.components(separatedBy: "\n").count) lines)", String(content.prefix(6000)))
        case "edit_file":
            let old = args["old_text"] as? String ?? "", new = args["new_text"] as? String ?? ""
            let preview = old.components(separatedBy: "\n").map { "- " + $0 }.joined(separator: "\n") + "\n"
                + new.components(separatedBy: "\n").map { "+ " + $0 }.joined(separator: "\n")
            return ("Edit \(path)", String(preview.prefix(6000)))
        default:
            return (call.name, call.arguments)
        }
    }

    /// Parses Qwen's XML tool-call format: <tool_call><function=name><parameter=key>value</parameter></function></tool_call>
    static func parseXMLToolCalls(_ text: String) -> (String, [ToolCall]) {
        var calls: [ToolCall] = []
        var clean = text
        let blockRe = try! NSRegularExpression(pattern: "<tool_call>([\\s\\S]*?)(</tool_call>|$)")
        let fnRe = try! NSRegularExpression(pattern: "<function=([^>\\n]+)>")
        let paramRe = try! NSRegularExpression(pattern: "<parameter=([^>\\n]+)>\\n?([\\s\\S]*?)\\n?</parameter>")
        let ns = text as NSString
        for m in blockRe.matches(in: text, range: NSRange(location: 0, length: ns.length)) {
            let inner = ns.substring(with: m.range(at: 1))
            let ins = inner as NSString
            guard let f = fnRe.firstMatch(in: inner, range: NSRange(location: 0, length: ins.length)) else { continue }
            let name = ins.substring(with: f.range(at: 1)).trimmingCharacters(in: .whitespaces)
            var args: [String: Any] = [:]
            for p in paramRe.matches(in: inner, range: NSRange(location: 0, length: ins.length)) {
                let key = ins.substring(with: p.range(at: 1)).trimmingCharacters(in: .whitespaces)
                let raw = ins.substring(with: p.range(at: 2))
                if let n = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)) { args[key] = n } else { args[key] = raw }
            }
            let json = (try? JSONSerialization.data(withJSONObject: args)).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
            calls.append(ToolCall(id: "", name: name, arguments: json))
        }
        if !calls.isEmpty, let first = text.range(of: "<tool_call>") {
            clean = String(text[..<first.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return (clean, calls)
    }
}
