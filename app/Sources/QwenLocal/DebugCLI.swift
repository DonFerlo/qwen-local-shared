import AppKit
import SwiftUI
import Foundation

/// Hidden diagnostics: `QwenLocal --focus-plan` and `QwenLocal --focus-test <bundle-id>`.
@MainActor
enum DebugCLI {
    static func runIfRequested() {
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--squeeze") {
            let floor = i + 1 < args.count ? Int(args[i + 1]) ?? 14 : 14
            let (before, after, bytes) = MemorySqueeze.run(floor: floor)
            print("squeeze: available \(before)% -> \(after)%, pushed out \(bytes >> 20) MB")
            exit(0)
        }
        if args.contains("--focus-pids") {
            let excluded = AppSettings().excludedBundleIDs
            print(FocusManager.plan(excluding: excluded).flatMap { $0.1 }.map(String.init).joined(separator: " "))
            exit(0)
        }
        if args.contains("--focus-plan") {
            let excluded = AppSettings().excludedBundleIDs
            for (app, pids) in FocusManager.plan(excluding: excluded) {
                print("\(app.localizedName ?? "?") [\(app.bundleIdentifier ?? "?")]: \(pids.count) processes")
            }
            print("excluded: \(excluded.sorted().joined(separator: ", "))")
            exit(0)
        }
        if let i = args.firstIndex(of: "--snapshot"), i + 1 < args.count {
            snapshot(to: args[i + 1], dark: args.contains("--dark"))
            exit(0)
        }
        if let i = args.firstIndex(of: "--focus-test"), i + 1 < args.count {
            let id = args[i + 1]
            guard let (app, pids) = FocusManager.plan(excluding: [], only: id).first else {
                print("not running: \(id)"); exit(1)
            }
            print("\(app.localizedName ?? id): pausing \(pids.count) processes")
            pids.forEach { kill($0, SIGSTOP) }
            usleep(400_000)
            print("states while paused: \(states(pids))")
            pids.forEach { kill($0, SIGCONT) }
            usleep(400_000)
            print("states after resume: \(states(pids))")
            exit(0)
        }
    }

    /// Renders the main window with sample content to a PNG, for checking the design without a display grab.
    private static func snapshot(to path: String, dark: Bool) {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        app.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        let settings = AppSettings()
        let server = ServerManager(settings: settings)
        let focus = FocusManager(settings: settings)
        let store = ConversationStore(inMemory: true)
        let engine = ChatEngine(store: store, server: server, focus: focus, settings: settings)
        let c = store.newConversation(effort: .high, projectPath: NSHomeDirectory() + "/qwenlocal/app")
        store.mutate(c.id, save: false) { c in
            c.title = "Explain the focus manager"
            c.messages = [
                ChatMessage(role: .user, content: "How does the app pause other apps? Keep it short.",
                            attachments: [Attachment(name: "FocusManager.swift", path: "/tmp/x", content: "")]),
                ChatMessage(role: .assistant, content: "", reasoning: "The user wants a short explanation.",
                            toolCalls: [ToolCall(id: "1", name: "read_file", arguments: "{\"path\":\"Sources/FocusManager.swift\"}")],
                            thinkingSeconds: 3),
                ChatMessage(role: .tool, content: "...", toolCallId: "1", toolName: "read_file"),
                ChatMessage(role: .assistant, content: """
                It **freezes** them instead of quitting them:

                1. Finds every regular app and all its *helper* processes
                2. Sends `SIGSTOP` to each one
                3. Sends `SIGCONT` when you quit

                ```swift
                pids.forEach { kill($0, SIGSTOP) }
                ```

                | Mode | When |
                |---|---|
                | Off | never |
                | While open | always |
                """, stats: "14.2 tok/s · 212 tokens · 9s"),
            ]
        }
        let root = ContentView()
            .environmentObject(settings).environmentObject(server).environmentObject(focus)
            .environmentObject(store).environmentObject(engine)
            .frame(width: 1100, height: 760)
        let host = NSHostingView(rootView: root)
        host.frame = NSRect(x: 0, y: 0, width: 1100, height: 760)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled, .fullSizeContentView], backing: .buffered, defer: false)
        window.contentView = host
        window.appearance = app.appearance
        for _ in 0..<20 { RunLoop.main.run(until: Date().addingTimeInterval(0.05)); host.layoutSubtreeIfNeeded() }
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
        host.cacheDisplay(in: host.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
        print("wrote \(path)")
    }

    private static func states(_ pids: [pid_t]) -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/ps")
        p.arguments = ["-o", "stat=", "-p", pids.map(String.init).joined(separator: ",")]
        let pipe = Pipe()
        p.standardOutput = pipe
        try? p.run()
        p.waitUntilExit()
        let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        return out.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.joined(separator: " ")
    }
}
