import AppKit
import SwiftUI

struct SettingsView: View {
    var body: some View {
        TabView {
            GeneralSettings().tabItem { Label("General", systemImage: "gearshape") }
            FocusSettings().tabItem { Label("Focus", systemImage: "pause.circle") }
            ModelSettings().tabItem { Label("Model", systemImage: "cpu") }
        }
        .frame(width: 560, height: 460)
    }
}

struct GeneralSettings: View {
    @EnvironmentObject var settings: AppSettings

    var body: some View {
        Form {
            Picker("Default thinking", selection: Binding(get: { settings.defaultEffort }, set: { settings.defaultEffort = $0 })) {
                ForEach(ReasoningEffort.allCases) { Text($0.label).tag($0) }
            }
            Toggle("Let the model change project files without asking", isOn: $settings.autoApproveWrites)
            Section("System prompt") {
                TextEditor(text: $settings.systemPrompt)
                    .font(.system(size: 12))
                    .frame(height: 150)
                Button("Reset to default") { settings.systemPrompt = AppSettings.defaultSystemPrompt }
            }
        }
        .formStyle(.grouped)
    }
}

struct FocusSettings: View {
    @EnvironmentObject var server: ServerManager
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var focus: FocusManager

    var body: some View {
        Form {
            Picker("Pause other apps", selection: Binding(get: { settings.focusMode }, set: { mode in
                settings.focusMode = mode
                if mode == .whileOpen { focus.pauseOthers(); server.restart(squeezeFirst: focus.isActive) } else { focus.resumeAll() }
            })) {
                ForEach(FocusMode.allCases) { Text($0.label).tag($0) }
            }
            Text("Paused apps are frozen in place, not quit: a video stops where it is and continues when they resume. Apps resume automatically when you quit Qwen Local, even if it crashes.")
                .font(.caption).foregroundStyle(.secondary)
            Section("Never pause (bundle IDs, one per line)") {
                TextEditor(text: $settings.focusExcluded)
                    .font(.system(size: 12, design: .monospaced))
                    .frame(height: 140)
                Menu("Add a running app") {
                    ForEach(runningApps, id: \.self) { id in
                        Button(id) { settings.focusExcluded += (settings.focusExcluded.hasSuffix("\n") ? "" : "\n") + id }
                    }
                }
            }
        }
        .formStyle(.grouped)
    }

    private var runningApps: [String] {
        NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular }
            .compactMap(\.bundleIdentifier)
            .filter { !settings.excludedBundleIDs.contains($0) && $0 != Bundle.main.bundleIdentifier }
            .sorted()
    }
}

struct ModelSettings: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var server: ServerManager
    @State private var showLog = false

    var body: some View {
        Form {
            LabeledContent("Model file") {
                HStack {
                    Text(URL(fileURLWithPath: settings.modelPath).lastPathComponent)
                        .lineLimit(1).truncationMode(.middle).foregroundStyle(.secondary)
                    Button("Choose…") {
                        let p = NSOpenPanel()
                        p.allowedContentTypes = [.init(filenameExtension: "gguf")!]
                        if p.runModal() == .OK, let u = p.url { settings.modelPath = u.path }
                    }
                }
            }
            Picker("Context length", selection: $settings.contextSize) {
                Text("8K tokens").tag(8192)
                Text("16K tokens").tag(16384)
                Text("32K tokens").tag(32768)
                Text("64K tokens").tag(65536)
            }
            Stepper("CPU threads: \(settings.threads)", value: $settings.threads, in: 1...8)
            Toggle("Speculative decoding (MTP)", isOn: $settings.useMTP)
            TextField("Extra llama-server arguments", text: $settings.extraArgs)
                .font(.system(size: 12, design: .monospaced))
            HStack {
                Button("Restart model to apply") { server.restart() }
                Spacer()
                Button("Show engine log") { showLog = true }
                Button("Open log file") { NSWorkspace.shared.open(AppPaths.serverLog) }
            }
        }
        .formStyle(.grouped)
        .sheet(isPresented: $showLog) {
            VStack(alignment: .leading) {
                ScrollView {
                    Text(server.logTail.joined(separator: "\n"))
                        .font(.system(size: 11, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                HStack { Spacer(); Button("Close") { showLog = false }.keyboardShortcut(.defaultAction) }
            }
            .padding()
            .frame(width: 720, height: 460)
        }
    }
}
