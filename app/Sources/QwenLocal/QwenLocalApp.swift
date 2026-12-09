import AppKit
import PDFKit
import SwiftUI

@main
struct QwenLocalApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate

    init() {
        // Diagnostics flags exit here, before the engine or focus mode can start.
        DebugCLI.runIfRequested()
    }

    var body: some Scene {
        WindowGroup("Qwen Local", id: "main") {
            ContentView()
                .environmentObject(delegate.env.settings)
                .environmentObject(delegate.env.server)
                .environmentObject(delegate.env.focus)
                .environmentObject(delegate.env.store)
                .environmentObject(delegate.env.engine)
                .frame(minWidth: 760, minHeight: 520)
        }
        .windowStyle(.hiddenTitleBar)
        .windowToolbarStyle(.unified(showsTitle: false))
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Chat") { delegate.env.newChat() }.keyboardShortcut("n")
            }
            CommandMenu("Model") {
                Button("Restart Model") { delegate.env.server.restart(squeezeFirst: delegate.env.focus.isActive) }
                Button("Resume Paused Apps") { delegate.env.focus.resumeAll() }
                Button("Pause Other Apps") { delegate.env.focus.pauseOthers() }
            }
        }

        Settings {
            SettingsView()
                .environmentObject(delegate.env.settings)
                .environmentObject(delegate.env.server)
                .environmentObject(delegate.env.focus)
        }
    }
}

@MainActor
final class AppEnvironment {
    let settings = AppSettings()
    lazy var server = ServerManager(settings: settings)
    lazy var focus = FocusManager(settings: settings)
    let store = ConversationStore()
    lazy var engine = ChatEngine(store: store, server: server, focus: focus, settings: settings)

    func newChat() {
        store.newConversation(effort: settings.defaultEffort)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor lazy var env = AppEnvironment()

    func applicationDidFinishLaunching(_ notification: Notification) {
        MainActor.assumeIsolated {
            Watchdog.launch()
            // Focus mode: freeze other apps first, then push their memory out before the model loads.
            if env.settings.focusMode == .whileOpen { env.focus.pauseOthers() }
            env.server.start(squeezeFirst: env.focus.isActive)
            env.newChat()
        }
        signal(SIGTERM) { _ in
            // Last resort if we're killed politely: thaw everything we froze.
            if let s = try? String(contentsOf: AppPaths.pausedPids, encoding: .utf8) {
                s.split(separator: "\n").compactMap { pid_t($0) }.forEach { kill($0, SIGCONT) }
            }
            exit(0)
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) {
        MainActor.assumeIsolated {
            env.engine.stop()
            env.focus.resumeAll()
            env.store.saveAll()
            env.server.stopBlocking()
        }
    }
}

enum AttachmentLoader {
    static let maxChars = 120_000

    static func load(_ url: URL) -> Attachment? {
        let name = url.lastPathComponent
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), !isDir.boolValue else { return nil }

        var text: String?
        if url.pathExtension.lowercased() == "pdf", let doc = PDFDocument(url: url) {
            text = doc.string
        } else if ["docx", "rtf", "rtfd", "doc", "odt", "html", "htm"].contains(url.pathExtension.lowercased()),
                  let attr = try? NSAttributedString(url: url, options: [:], documentAttributes: nil) {
            text = attr.string
        } else {
            text = try? ProjectTools.readText(url)
        }
        guard var content = text else {
            return Attachment(name: name, path: url.path, content: "[Could not read \(name): not a text file]")
        }
        var truncated = false
        if content.count > maxChars {
            content = String(content.prefix(maxChars)) + "\n… [truncated]"
            truncated = true
        }
        return Attachment(name: name, path: url.path, content: content, truncated: truncated)
    }
}
