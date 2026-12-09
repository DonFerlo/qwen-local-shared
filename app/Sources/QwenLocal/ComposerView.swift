import AppKit
import SwiftUI

struct ComposerView: View {
    let conversationID: UUID
    @Binding var draft: String
    @Binding var attachments: [Attachment]

    @EnvironmentObject var store: ConversationStore
    @EnvironmentObject var engine: ChatEngine
    @FocusState private var focused: Bool

    private var convo: Conversation? { store.conversation(conversationID) }
    private var generatingHere: Bool { engine.generatingID == conversationID }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !attachments.isEmpty || convo?.projectPath != nil {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        if let name = convo?.projectName {
                            chip(name, icon: "folder.fill", tint: .accentColor) {
                                store.mutate(conversationID) { $0.projectPath = nil }
                            }
                            .help(convo?.projectPath ?? "")
                        }
                        ForEach(attachments) { a in
                            chip(a.name, icon: "doc.text", tint: .secondary) {
                                attachments.removeAll { $0.id == a.id }
                            }
                            .help(a.truncated ? "\(a.path)\n(very long; only the beginning is included)" : a.path)
                        }
                    }
                }
            }

            TextField(placeholder, text: $draft, axis: .vertical)
                .textFieldStyle(.plain)
                .font(.system(size: 14))
                .lineLimit(1...12)
                .focused($focused)
                .onSubmit(send)
                .padding(.top, 2)

            HStack(spacing: 10) {
                Menu {
                    Button { pickFiles() } label: { Label("Attach files…", systemImage: "paperclip") }
                    Button { pickFolder() } label: { Label("Connect a folder…", systemImage: "folder.badge.plus") }
                    if convo?.projectPath != nil {
                        Divider()
                        Button { store.mutate(conversationID) { $0.projectPath = nil } } label: {
                            Label("Disconnect \(convo?.projectName ?? "folder")", systemImage: "folder.badge.minus")
                        }
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 14, weight: .medium))
                        .frame(width: 28, height: 28)
                        .background(Circle().stroke(Color.primary.opacity(0.15)))
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .help("Attach files or connect a folder")

                Menu {
                    ForEach(ReasoningEffort.allCases) { e in
                        Button {
                            store.mutate(conversationID) { $0.effort = e }
                        } label: {
                            if convo?.effort == e { Label(e.label, systemImage: "checkmark") } else { Text(e.label) }
                        }
                    }
                } label: {
                    Label(convo?.effort.label ?? "", systemImage: convo?.effort.symbol ?? "brain")
                        .font(.callout)
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
                .foregroundStyle(.secondary)
                .help("How much the model thinks before answering. Instant is fastest.")

                Spacer()

                if generatingHere {
                    Button { engine.stop() } label: {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 11))
                            .frame(width: 30, height: 30)
                            .background(Circle().fill(Color.primary))
                            .foregroundStyle(Color(nsColor: .textBackgroundColor))
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut(".", modifiers: .command)
                    .help("Stop (⌘.)")
                } else {
                    Button(action: send) {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 14, weight: .semibold))
                            .frame(width: 30, height: 30)
                            .background(Circle().fill(canSend ? Color.primary : Color.primary.opacity(0.15)))
                            .foregroundStyle(Color(nsColor: .textBackgroundColor))
                    }
                    .buttonStyle(.plain)
                    .disabled(!canSend)
                    .help("Send (Return). New line: Option-Return")
                }
            }
        }
        .padding(.horizontal, 14).padding(.top, 12).padding(.bottom, 10)
        .background(
            RoundedRectangle(cornerRadius: 20)
                .fill(Color(nsColor: .controlBackgroundColor))
                .shadow(color: .black.opacity(0.06), radius: 10, y: 2)
        )
        .overlay(RoundedRectangle(cornerRadius: 20).stroke(Color.primary.opacity(focused ? 0.18 : 0.1)))
        .onAppear { focused = true }
    }

    private var placeholder: String {
        convo?.projectPath != nil ? "Ask about \(convo?.projectName ?? "the project"), or ask for changes…" : "Message Qwen"
    }

    private var canSend: Bool {
        !engine.isGenerating && (!draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !attachments.isEmpty)
    }

    private func send() {
        guard canSend else { return }
        engine.send(text: draft, attachments: attachments, in: conversationID)
        draft = ""
        attachments = []
    }

    private func chip(_ text: String, icon: String, tint: Color, remove: @escaping () -> Void) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon).foregroundStyle(tint)
            Text(text).lineLimit(1)
            Button(action: remove) { Image(systemName: "xmark").font(.system(size: 9, weight: .bold)) }
                .buttonStyle(.plain).foregroundStyle(.secondary)
        }
        .font(.caption)
        .padding(.horizontal, 9).padding(.vertical, 5)
        .background(Capsule().fill(Color.primary.opacity(0.06)))
    }

    private func pickFiles() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.message = "Choose files to include in your message"
        guard panel.runModal() == .OK else { return }
        attachments += panel.urls.compactMap(AttachmentLoader.load)
    }

    private func pickFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.prompt = "Connect"
        panel.message = "Choose a project folder. The model can read it, and edit it with your approval."
        guard panel.runModal() == .OK, let url = panel.url else { return }
        store.mutate(conversationID) { $0.projectPath = url.path }
    }
}
