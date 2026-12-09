import AppKit
import Foundation

/// Freezes (SIGSTOP) other apps and all their helper processes so the model gets the CPU, GPU and memory
/// bandwidth to itself, then thaws them (SIGCONT) again. Nothing is quit: frozen apps keep their state, and
/// macOS can compress or swap their idle memory to give the model room.
@MainActor
final class FocusManager: ObservableObject {
    struct PausedApp: Identifiable, Hashable {
        var id: String { bundleID }
        let bundleID: String
        let name: String
        let icon: NSImage?
        let pids: [pid_t]
    }

    @Published private(set) var paused: [PausedApp] = []

    private let settings: AppSettings
    private var activationObserver: NSObjectProtocol?

    init(settings: AppSettings) {
        self.settings = settings
        resumeLeftovers()
        // If the user switches to a frozen app (Dock click, Cmd-Tab), thaw it: they clearly want to use it.
        activationObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] note in
            guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
                  let id = app.bundleIdentifier else { return }
            Task { @MainActor in self?.resume(bundleID: id) }
        }
    }

    var isActive: Bool { !paused.isEmpty }

    func pauseOthers() {
        // Safety: a bare binary (tests, debugging) must never freeze the user's apps.
        guard Bundle.main.bundleIdentifier != nil else { return }
        let alreadyPaused = Set(paused.map(\.bundleID))
        var newlyPaused: [PausedApp] = []
        for (app, pids) in Self.plan(excluding: settings.excludedBundleIDs.union(alreadyPaused)) {
            let stopped = pids.filter { kill($0, SIGSTOP) == 0 }
            guard !stopped.isEmpty, let id = app.bundleIdentifier else { continue }
            newlyPaused.append(PausedApp(bundleID: id, name: app.localizedName ?? id, icon: app.icon, pids: stopped))
        }
        paused += newlyPaused
        persist()
    }

    /// Which apps would be frozen, with the main process plus every helper process inside each app bundle
    /// (browser renderers, GPU and audio helpers etc).
    static func plan(excluding excluded: Set<String>, only: String? = nil) -> [(NSRunningApplication, [pid_t])] {
        let me = ProcessInfo.processInfo.processIdentifier
        let myUID = getuid()
        let apps = NSWorkspace.shared.runningApplications.filter { app in
            guard app.activationPolicy == .regular,
                  app.processIdentifier != me,
                  let id = app.bundleIdentifier,
                  !excluded.contains(id),
                  only == nil || only == id,
                  !app.isTerminated else { return false }
            return true
        }
        guard !apps.isEmpty else { return [] }

        // Map every process of this user to its executable path once.
        var pathsByPid: [pid_t: String] = [:]
        for pid in ProcessUtil.allPids() where pid != me {
            guard ProcessUtil.uid(pid) == myUID, let path = ProcessUtil.executablePath(pid) else { continue }
            pathsByPid[pid] = path
        }

        return apps.compactMap { app in
            guard let bundlePath = app.bundleURL?.path else { return nil }
            let prefix = bundlePath.hasSuffix("/") ? bundlePath : bundlePath + "/"
            var pids = Set(pathsByPid.filter { $0.value.hasPrefix(prefix) }.map(\.key))
            pids.insert(app.processIdentifier)
            return (app, pids.sorted())
        }
    }

    func resumeAll() {
        for app in paused { app.pids.forEach { kill($0, SIGCONT) } }
        paused = []
        persist()
    }

    func resume(bundleID: String) {
        guard let idx = paused.firstIndex(where: { $0.bundleID == bundleID }) else { return }
        paused[idx].pids.forEach { kill($0, SIGCONT) }
        paused.remove(at: idx)
        persist()
    }

    /// Record frozen PIDs so the watchdog (or the next launch) can thaw them even if we crash.
    private func persist() {
        let pids = paused.flatMap(\.pids).map(String.init).joined(separator: "\n")
        if pids.isEmpty {
            try? FileManager.default.removeItem(at: AppPaths.pausedPids)
        } else {
            try? (pids + "\n").write(to: AppPaths.pausedPids, atomically: true, encoding: .utf8)
        }
    }

    private func resumeLeftovers() {
        guard let s = try? String(contentsOf: AppPaths.pausedPids, encoding: .utf8) else { return }
        for line in s.split(separator: "\n") {
            if let pid = pid_t(line.trimmingCharacters(in: .whitespaces)) { kill(pid, SIGCONT) }
        }
        try? FileManager.default.removeItem(at: AppPaths.pausedPids)
    }
}

/// A tiny detached shell process that outlives us: when this app exits for any reason (including a crash or
/// force quit), it thaws every frozen app and shuts down the model engine.
enum Watchdog {
    static func launch() {
        let me = ProcessInfo.processInfo.processIdentifier
        let paused = AppPaths.pausedPids.path
        let server = AppPaths.serverPid.path
        let script = """
        while kill -0 \(me) 2>/dev/null; do sleep 1; done
        if [ -f "\(paused)" ]; then while read -r p; do kill -CONT "$p" 2>/dev/null; done < "\(paused)"; rm -f "\(paused)"; fi
        if [ -f "\(server)" ]; then
          p=$(cat "\(server)")
          case "$(ps -p "$p" -o comm= 2>/dev/null)" in *llama-server*) kill "$p" 2>/dev/null ;; esac
          rm -f "\(server)"
        fi
        """
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", script]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try? p.run()
    }
}
