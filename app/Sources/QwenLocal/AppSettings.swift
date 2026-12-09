import Foundation
import SwiftUI

enum FocusMode: String, CaseIterable, Identifiable {
    case off, whileGenerating, whileOpen
    var id: String { rawValue }
    var label: String {
        switch self {
        case .off: return "Off"
        case .whileGenerating: return "Only while the model is answering"
        case .whileOpen: return "The whole time Qwen Local is open"
        }
    }
}

/// Paths shared between the app and its crash watchdog.
enum AppPaths {
    static let support: URL = {
        let url = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("QwenLocal", isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }()
    static var conversations: URL {
        let url = support.appendingPathComponent("conversations", isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }
    static var pausedPids: URL { support.appendingPathComponent("paused.pids") }
    static var serverPid: URL { support.appendingPathComponent("server.pid") }
    static var serverLog: URL { support.appendingPathComponent("server.log") }
}

final class AppSettings: ObservableObject {
    static let defaultModelPath = NSHomeDirectory()
        + "/qwenlocal/models/UD-IQ2_XS/Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00001-of-00002.gguf"

    static let defaultExcluded = [
        "com.apple.finder", "com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty",
        "dev.warp.Warp-Stable", "com.apple.ActivityMonitor", "com.apple.systempreferences",
        "com.apple.dt.Xcode",
    ].joined(separator: "\n")

    static let defaultSystemPrompt = """
    You are a helpful, direct assistant running locally on the user's Mac. Answer the question that was asked, \
    completely and honestly. Use Markdown for formatting and fenced code blocks for code.
    """

    @AppStorage("modelPath") var modelPath: String = AppSettings.defaultModelPath
    @AppStorage("llamaServerPath") var llamaServerPath: String = "/opt/homebrew/bin/llama-server"
    @AppStorage("port") var port: Int = 8737
    @AppStorage("contextSize") var contextSize: Int = 16384
    @AppStorage("threads") var threads: Int = 4
    @AppStorage("useMTP") var useMTP: Bool = false  // measured 2x slower on a 16 GB M2
    @AppStorage("extraArgs") var extraArgs: String = ""

    @AppStorage("systemPrompt") var systemPrompt: String = AppSettings.defaultSystemPrompt
    @AppStorage("defaultEffort") var defaultEffortRaw: String = ReasoningEffort.low.rawValue

    @AppStorage("focusMode") var focusModeRaw: String = FocusMode.whileOpen.rawValue
    @AppStorage("focusExcluded") var focusExcluded: String = AppSettings.defaultExcluded
    @AppStorage("autoApproveWrites") var autoApproveWrites: Bool = false

    var focusMode: FocusMode {
        get { FocusMode(rawValue: focusModeRaw) ?? .whileOpen }
        set { focusModeRaw = newValue.rawValue }
    }
    var defaultEffort: ReasoningEffort {
        get { ReasoningEffort(rawValue: defaultEffortRaw) ?? .low }
        set { defaultEffortRaw = newValue.rawValue }
    }
    var excludedBundleIDs: Set<String> {
        Set(focusExcluded.split(whereSeparator: { $0 == "\n" || $0 == "," })
            .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty })
    }
}
