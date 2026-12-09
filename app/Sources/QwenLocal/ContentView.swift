import AppKit
import SwiftUI

struct ContentView: View {
    @EnvironmentObject var store: ConversationStore
    @EnvironmentObject var settings: AppSettings

    var body: some View {
        NavigationSplitView {
            SidebarView()
                .navigationSplitViewColumnWidth(min: 210, ideal: 250, max: 340)
        } detail: {
            if let id = store.selectedID, store.conversation(id) != nil {
                ChatView(conversationID: id).id(id)
            } else {
                Color.clear
            }
        }
    }
}

// MARK: - Sidebar

struct SidebarView: View {
    @EnvironmentObject var store: ConversationStore
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var engine: ChatEngine
    @State private var renaming: UUID?
    @State private var renameText = ""

    var body: some View {
        VStack(spacing: 0) {
            Button {
                store.newConversation(effort: settings.defaultEffort)
            } label: {
                HStack {
                    Image(systemName: "square.and.pencil")
                    Text("New chat")
                    Spacer()
                    Text("⌘N").font(.caption).foregroundStyle(.tertiary)
                }
                .padding(.horizontal, 10).padding(.vertical, 8)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.06)))
            .padding(.horizontal, 10).padding(.top, 6).padding(.bottom, 8)

            List(selection: $store.selectedID) {
                ForEach(groupedConversations, id: \.0) { group, items in
                    Section(group) {
                        ForEach(items) { c in
                            row(c).tag(c.id)
                        }
                    }
                }
            }
            .listStyle(.sidebar)

            Divider()
            StatusFooter()
        }
        .sheet(item: Binding(get: { renaming.map { RenameTarget(id: $0) } }, set: { renaming = $0?.id })) { target in
            VStack(alignment: .leading, spacing: 12) {
                Text("Rename chat").font(.headline)
                TextField("Title", text: $renameText).textFieldStyle(.roundedBorder).frame(width: 300)
                    .onSubmit { commitRename(target.id) }
                HStack {
                    Spacer()
                    Button("Cancel") { renaming = nil }.keyboardShortcut(.cancelAction)
                    Button("Rename") { commitRename(target.id) }.keyboardShortcut(.defaultAction)
                }
            }
            .padding(20)
        }
    }

    private func commitRename(_ id: UUID) {
        let t = renameText.trimmingCharacters(in: .whitespaces)
        if !t.isEmpty { store.rename(id, to: t) }
        renaming = nil
    }

    private struct RenameTarget: Identifiable { let id: UUID }

    private func row(_ c: Conversation) -> some View {
        HStack(spacing: 6) {
            if c.projectPath != nil {
                Image(systemName: "folder.fill").font(.caption).foregroundStyle(.secondary)
            }
            Text(c.messages.isEmpty ? "New chat" : c.title).lineLimit(1)
            Spacer(minLength: 0)
            if engine.generatingID == c.id {
                ProgressView().controlSize(.mini)
            }
        }
        .contextMenu {
            Button("Rename…") { renameText = c.title; renaming = c.id }
            if let p = c.projectPath {
                Button("Show Project in Finder") { NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: p) }
            }
            Divider()
            Button("Delete", role: .destructive) { store.delete(c.id) }
        }
    }

    private var groupedConversations: [(String, [Conversation])] {
        let cal = Calendar.current
        var groups: [(String, [Conversation])] = []
        func add(_ name: String, _ c: Conversation) {
            if let i = groups.firstIndex(where: { $0.0 == name }) { groups[i].1.append(c) } else { groups.append((name, [c])) }
        }
        for c in store.conversations {
            if c.messages.isEmpty && c.id != store.selectedID { continue }
            let d = c.updatedAt
            if cal.isDateInToday(d) { add("Today", c) }
            else if cal.isDateInYesterday(d) { add("Yesterday", c) }
            else if d > Date().addingTimeInterval(-7 * 86400) { add("Previous 7 days", c) }
            else { add("Older", c) }
        }
        return groups
    }
}

// MARK: - Status footer (model + focus mode)

struct StatusFooter: View {
    @EnvironmentObject var server: ServerManager
    @EnvironmentObject var focus: FocusManager
    @EnvironmentObject var settings: AppSettings
    @State private var showFocus = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 7) {
                Circle().fill(statusColor).frame(width: 7, height: 7)
                Text(statusText).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                Spacer()
                if case .failed = server.state {
                    Button("Retry") { server.restart() }.font(.caption).buttonStyle(.link)
                }
            }
            .help(statusHelp)

            Button { showFocus.toggle() } label: {
                HStack(spacing: 7) {
                    Image(systemName: focus.isActive ? "pause.circle.fill" : "pause.circle")
                        .foregroundStyle(focus.isActive ? Color.accentColor : .secondary)
                    Text(focusText).font(.caption).foregroundStyle(.secondary)
                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .popover(isPresented: $showFocus, arrowEdge: .trailing) { FocusPopover() }
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
    }

    private var statusColor: Color {
        switch server.state {
        case .ready: return .green
        case .starting: return .orange
        case .failed: return .red
        case .stopped: return .gray
        }
    }

    private var statusText: String {
        switch server.state {
        case .ready:
            if let s = server.lastSpeed { return String(format: "Qwen4 35B · %.1f tok/s", s) }
            return "Qwen4 35B · ready"
        case .starting(let s): return s
        case .failed: return "Model failed to start"
        case .stopped: return "Model stopped"
        }
    }

    private var statusHelp: String {
        if case .failed(let msg) = server.state { return msg }
        return "Qwen4-35B-A3B abliterated · UD-IQ2_XS · running locally"
    }

    private var focusText: String {
        if focus.isActive {
            let n = focus.paused.count
            return "Focus on · \(n) app\(n == 1 ? "" : "s") paused"
        }
        switch settings.focusMode {
        case .off: return "Focus mode off"
        case .whileGenerating: return "Focus: pauses apps while answering"
        case .whileOpen: return "Focus: no other apps paused"
        }
    }
}

struct FocusPopover: View {
    @EnvironmentObject var server: ServerManager
    @EnvironmentObject var focus: FocusManager
    @EnvironmentObject var settings: AppSettings

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Focus mode").font(.headline)
            Text("Other apps are frozen, not quit, so the model gets the Mac's CPU, GPU and memory to itself. Switching to a frozen app wakes it up.")
                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)

            Picker("Pause other apps", selection: Binding(get: { settings.focusMode }, set: { mode in
                settings.focusMode = mode
                if mode == .whileOpen { focus.pauseOthers(); server.restart(squeezeFirst: focus.isActive) } else { focus.resumeAll() }
            })) {
                ForEach(FocusMode.allCases) { Text($0.label).tag($0) }
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()

            if !focus.paused.isEmpty {
                Divider()
                ForEach(focus.paused) { app in
                    HStack {
                        if let icon = app.icon { Image(nsImage: icon).resizable().frame(width: 18, height: 18) }
                        Text(app.name)
                        Spacer()
                        Button("Resume") { focus.resume(bundleID: app.bundleID) }.controlSize(.small)
                    }
                }
            }
            Divider()
            HStack {
                Button("Pause others now") { focus.pauseOthers() }
                Spacer()
                Button("Resume all") { focus.resumeAll() }.disabled(focus.paused.isEmpty)
            }
            .controlSize(.small)
        }
        .padding(16)
        .frame(width: 320)
    }
}
