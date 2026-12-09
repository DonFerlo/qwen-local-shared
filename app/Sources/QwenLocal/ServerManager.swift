import Foundation

/// Owns the llama-server child process that actually runs the model.
@MainActor
final class ServerManager: ObservableObject {
    enum State: Equatable {
        case stopped
        case starting(String)
        case ready
        case failed(String)
    }

    @Published private(set) var state: State = .stopped
    @Published private(set) var logTail: [String] = []
    @Published var lastSpeed: Double? = nil

    private var process: Process?
    private var healthTask: Task<Void, Never>?
    private let settings: AppSettings
    private var logHandle: FileHandle?

    private var pressureSource: DispatchSourceMemoryPressure?

    init(settings: AppSettings) {
        self.settings = settings
        // Safety net: if macOS runs critically low on memory, stop the engine before the system stalls.
        let src = DispatchSource.makeMemoryPressureSource(eventMask: [.critical], queue: .main)
        src.setEventHandler { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.process != nil else { return }
                self.stop()
                self.state = .failed("Stopped the model because the Mac ran critically low on memory. "
                    + "Try a smaller context length in Settings → Model, or close memory-heavy apps.")
            }
        }
        src.resume()
        pressureSource = src
    }

    var baseURL: URL { URL(string: "http://127.0.0.1:\(settings.port)")! }

    var isReady: Bool { state == .ready }

    func arguments() -> [String] {
        var args = [
            "-m", settings.modelPath,
            "--host", "127.0.0.1",
            "--port", String(settings.port),
            "-c", String(settings.contextSize),
            "-t", String(settings.threads),
            "--parallel", "1",
            "-fa", "on",
            "-ctk", "q8_0", "-ctv", "q8_0",
            "--jinja",
            // Let llama.cpp split the model between GPU and CPU, but keep 5 GB of GPU-visible memory free.
            // GPU memory can't be reclaimed by macOS; a smaller GPU share was measured to cost only ~10% speed
            // while keeping the Mac responsive (min 25% memory available vs 11% with the default margin).
            "--fit", "on",
            "--fit-target", "5120",
            // The ~11 GB n-gram table is read from SSD on demand instead of living in RAM.
            // (Don't add -ot overrides: they make --fit give up and put everything on the GPU.)
            "--lazy-mode", "on",
            "--no-ui",
        ]
        if settings.useMTP {
            args += ["--spec-type", "draft-mtp"]
        }
        let extra = settings.extraArgs.split(separator: " ").map(String.init).filter { !$0.isEmpty }
        args += extra
        return args
    }

    private var preparing = false

    /// - Parameter squeezeFirst: push frozen apps' memory out of RAM before loading (see MemorySqueeze).
    func start(squeezeFirst: Bool = false) {
        guard process == nil, !preparing else { return }
        killStaleServer()

        guard FileManager.default.isExecutableFile(atPath: settings.llamaServerPath) else {
            state = .failed("llama-server not found at \(settings.llamaServerPath). Install it with: brew install llama.cpp")
            return
        }
        guard FileManager.default.fileExists(atPath: settings.modelPath) else {
            state = .failed("Model file not found:\n\(settings.modelPath)")
            return
        }

        if let problem = ModelCheck.problem(settings.modelPath) {
            state = .failed(problem)
            return
        }
        guard Bundle.main.bundleIdentifier != nil else {
            state = .failed("Not started: run Qwen Local from its .app bundle.")
            return
        }

        if squeezeFirst {
            preparing = true
            state = .starting("Making room in memory…")
            Task.detached(priority: .userInitiated) {
                MemorySqueeze.run(floor: 14, maxBytes: 12 << 30)
                await MainActor.run {
                    self.preparing = false
                    if case .starting = self.state { self.launch() }
                }
            }
            return
        }
        launch()
    }

    private func launch() {
        guard process == nil else { return }
        state = .starting("Starting engine…")
        logTail = []

        let p = Process()
        p.executableURL = URL(fileURLWithPath: settings.llamaServerPath)
        p.arguments = arguments()
        var env = ProcessInfo.processInfo.environment
        env["LLAMA_LOG_COLORS"] = "off"
        p.environment = env

        FileManager.default.createFile(atPath: AppPaths.serverLog.path, contents: nil)
        logHandle = try? FileHandle(forWritingTo: AppPaths.serverLog)

        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            guard !data.isEmpty else { return }
            Task { @MainActor in self?.ingest(data) }
        }
        p.terminationHandler = { [weak self] proc in
            Task { @MainActor in
                guard let self else { return }
                self.process = nil
                self.healthTask?.cancel()
                try? FileManager.default.removeItem(at: AppPaths.serverPid)
                if case .stopped = self.state { return }
                let tail = self.logTail.suffix(6).joined(separator: "\n")
                self.state = .failed("The model engine exited (code \(proc.terminationStatus)).\n\(tail)")
            }
        }

        do {
            try p.run()
        } catch {
            state = .failed("Could not launch llama-server: \(error.localizedDescription)")
            return
        }
        process = p
        try? String(p.processIdentifier).write(to: AppPaths.serverPid, atomically: true, encoding: .utf8)
        pollHealth()
    }

    func stop() {
        healthTask?.cancel()
        state = .stopped
        if let p = process, p.isRunning {
            p.terminate()
        }
        process = nil
        try? FileManager.default.removeItem(at: AppPaths.serverPid)
    }

    func restart(squeezeFirst: Bool = false) {
        stop()
        Task {
            try? await Task.sleep(nanoseconds: 800_000_000)
            start(squeezeFirst: squeezeFirst)
        }
    }

    /// Synchronous teardown for app termination.
    func stopBlocking() {
        guard let p = process, p.isRunning else { return }
        state = .stopped
        p.terminate()
        let deadline = Date().addingTimeInterval(3)
        while p.isRunning && Date() < deadline { usleep(50_000) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        try? FileManager.default.removeItem(at: AppPaths.serverPid)
    }

    private func killStaleServer() {
        guard let s = try? String(contentsOf: AppPaths.serverPid, encoding: .utf8),
              let pid = Int32(s.trimmingCharacters(in: .whitespacesAndNewlines)) else { return }
        if ProcessUtil.executablePath(pid)?.hasSuffix("llama-server") == true {
            kill(pid, SIGTERM)
            usleep(500_000)
        }
        try? FileManager.default.removeItem(at: AppPaths.serverPid)
    }

    private func ingest(_ data: Data) {
        logHandle?.write(data)
        guard let text = String(data: data, encoding: .utf8) else { return }
        for line in text.split(separator: "\n") where !line.isEmpty {
            logTail.append(String(line))
            if case .starting = state {
                let l = line.lowercased()
                if l.contains("loading model") { state = .starting("Loading model into memory…") }
                else if l.contains("fit") && l.contains("ctx") { state = .starting("Fitting model to memory…") }
                else if l.contains("warming up") { state = .starting("Warming up…") }
            }
        }
        if logTail.count > 400 { logTail.removeFirst(logTail.count - 400) }
    }

    private func pollHealth() {
        healthTask?.cancel()
        healthTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 700_000_000)
                guard let self else { return }
                var req = URLRequest(url: self.baseURL.appendingPathComponent("health"))
                req.timeoutInterval = 2
                if let (_, resp) = try? await URLSession.shared.data(for: req),
                   (resp as? HTTPURLResponse)?.statusCode == 200 {
                    self.state = .ready
                    return
                }
            }
        }
    }
}

enum ProcessUtil {
    static func executablePath(_ pid: pid_t) -> String? {
        var buf = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
        let n = proc_pidpath(pid, &buf, UInt32(buf.count))
        guard n > 0 else { return nil }
        return String(cString: buf)
    }

    static func allPids() -> [pid_t] {
        let count = proc_listallpids(nil, 0)
        guard count > 0 else { return [] }
        var pids = [pid_t](repeating: 0, count: Int(count) + 64)
        let n = proc_listallpids(&pids, Int32(pids.count * MemoryLayout<pid_t>.size))
        guard n > 0 else { return [] }
        return Array(pids.prefix(Int(n))).filter { $0 > 0 }
    }

    static func uid(_ pid: pid_t) -> uid_t? {
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size else { return nil }
        return info.pbi_uid
    }
}

/// Refuses to load a model that is still downloading or missing a shard. Loading a partial 13 GB file can
/// stall the whole machine, so this check runs before every start.
enum ModelCheck {
    static func problem(_ path: String) -> String? {
        let fm = FileManager.default
        let url = URL(fileURLWithPath: path)
        let name = url.lastPathComponent
        var shards = [url]
        // Split models: "...-00001-of-00002.gguf"
        if let r = name.range(of: #"-(\d{5})-of-(\d{5})\.gguf$"#, options: .regularExpression) {
            let suffix = String(name[r])
            let total = Int(suffix.dropFirst(10).prefix(5)) ?? 1
            let stem = String(name[..<r.lowerBound])
            shards = (1...max(total, 1)).map {
                url.deletingLastPathComponent().appendingPathComponent(String(format: "%@-%05d-of-%05d.gguf", stem, $0, total))
            }
        }
        for shard in shards {
            guard fm.fileExists(atPath: shard.path) else { return "Model file missing: \(shard.lastPathComponent)" }
            for marker in [".aria2", ".incomplete", ".part", ".download"] where fm.fileExists(atPath: shard.path + marker) {
                return "The model is still downloading (\(shard.lastPathComponent)). It will start once the download finishes."
            }
            guard let h = FileHandle(forReadingAtPath: shard.path) else { return "Cannot read \(shard.lastPathComponent)" }
            let magic = h.readData(ofLength: 4)
            try? h.close()
            if magic != Data("GGUF".utf8) { return "\(shard.lastPathComponent) is not a valid GGUF model file." }
        }
        return nil
    }
}
