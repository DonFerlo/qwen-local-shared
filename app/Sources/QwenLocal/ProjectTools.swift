import Foundation

/// File tools the model can use inside a connected project folder. Every path is confined to that folder.
struct ProjectTools {
    let root: URL

    init(path: String) {
        root = URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath()
    }

    static let skipDirs: Set<String> = [
        ".git", "node_modules", ".build", "build", "dist", ".next", "DerivedData", "Pods", ".venv", "venv",
        "__pycache__", ".cache", "target", ".idea", ".gradle",
    ]

    static func needsApproval(_ name: String) -> Bool {
        name == "write_file" || name == "edit_file"
    }

    /// OpenAI-style tool schema sent to the model.
    static let schema: [[String: Any]] = [
        tool("list_directory", "List files and folders in the project. Use depth to see nested folders.", [
            "path": ["type": "string", "description": "Folder relative to the project root. Default: \".\""],
            "depth": ["type": "integer", "description": "How many levels deep to list (1-4). Default: 2"],
        ], required: []),
        tool("read_file", "Read a text file from the project, optionally a range of lines.", [
            "path": ["type": "string", "description": "File path relative to the project root"],
            "start_line": ["type": "integer", "description": "First line to read (1-based, optional)"],
            "end_line": ["type": "integer", "description": "Last line to read (inclusive, optional)"],
        ], required: ["path"]),
        tool("search_files", "Search the text of all files in the project (case-insensitive). Returns matching lines with file and line number.", [
            "query": ["type": "string", "description": "Text to search for"],
            "path": ["type": "string", "description": "Folder to limit the search to (optional)"],
        ], required: ["query"]),
        tool("write_file", "Create a new file or completely replace an existing file. The user must approve.", [
            "path": ["type": "string", "description": "File path relative to the project root"],
            "content": ["type": "string", "description": "The full new contents of the file"],
        ], required: ["path", "content"]),
        tool("edit_file", "Replace one exact, unique piece of text in an existing file. The user must approve.", [
            "path": ["type": "string", "description": "File path relative to the project root"],
            "old_text": ["type": "string", "description": "Exact text to replace; must appear exactly once"],
            "new_text": ["type": "string", "description": "Replacement text"],
        ], required: ["path", "old_text", "new_text"]),
    ]

    private static func tool(_ name: String, _ desc: String, _ props: [String: Any], required: [String]) -> [String: Any] {
        ["type": "function",
         "function": ["name": name, "description": desc,
                      "parameters": ["type": "object", "properties": props, "required": required]]]
    }

    enum ToolError: LocalizedError {
        case message(String)
        var errorDescription: String? { if case .message(let m) = self { return m }; return nil }
    }

    // MARK: Path confinement

    func resolve(_ relative: String?, mustExist: Bool = true) throws -> URL {
        var rel = (relative ?? ".").trimmingCharacters(in: .whitespacesAndNewlines)
        if rel.isEmpty { rel = "." }
        // Accept absolute paths only if they point inside the project.
        let candidate: URL = rel.hasPrefix("/") ? URL(fileURLWithPath: rel) : root.appendingPathComponent(rel)
        var resolved = candidate.standardizedFileURL
        if FileManager.default.fileExists(atPath: resolved.path) {
            resolved = resolved.resolvingSymlinksInPath()
        } else if mustExist {
            throw ToolError.message("Not found: \(rel)")
        } else {
            // New file: the parent folder that does exist must be inside the project.
            var parent = resolved.deletingLastPathComponent()
            while !FileManager.default.fileExists(atPath: parent.path) && parent.path != "/" {
                parent = parent.deletingLastPathComponent()
            }
            let realParent = parent.resolvingSymlinksInPath()
            guard inside(realParent) else { throw ToolError.message("Path is outside the project folder: \(rel)") }
        }
        guard inside(resolved) else { throw ToolError.message("Path is outside the project folder: \(rel)") }
        return resolved
    }

    private func inside(_ url: URL) -> Bool {
        url.path == root.path || url.path.hasPrefix(root.path + "/")
    }

    func relative(_ url: URL) -> String {
        let p = url.path
        if p == root.path { return "." }
        return p.hasPrefix(root.path + "/") ? String(p.dropFirst(root.path.count + 1)) : p
    }

    // MARK: Execution

    func run(name: String, arguments: String) -> String {
        let args = (try? JSONSerialization.jsonObject(with: Data(arguments.utf8))) as? [String: Any] ?? [:]
        do {
            switch name {
            case "list_directory":
                return try listDirectory(args["path"] as? String, depth: intArg(args["depth"]) ?? 2)
            case "read_file":
                return try readFile(args["path"] as? String, start: intArg(args["start_line"]), end: intArg(args["end_line"]))
            case "search_files":
                guard let q = args["query"] as? String, !q.isEmpty else { throw ToolError.message("query is required") }
                return try search(q, in: args["path"] as? String)
            case "write_file":
                guard let content = args["content"] as? String else { throw ToolError.message("content is required") }
                return try writeFile(args["path"] as? String, content: content)
            case "edit_file":
                guard let old = args["old_text"] as? String, let new = args["new_text"] as? String else {
                    throw ToolError.message("old_text and new_text are required")
                }
                return try editFile(args["path"] as? String, old: old, new: new)
            default:
                return "Error: unknown tool \(name)"
            }
        } catch {
            return "Error: \(error.localizedDescription)"
        }
    }

    private func intArg(_ v: Any?) -> Int? {
        if let i = v as? Int { return i }
        if let d = v as? Double { return Int(d) }
        if let s = v as? String { return Int(s) }
        return nil
    }

    func listDirectory(_ path: String?, depth: Int) throws -> String {
        let dir = try resolve(path)
        let maxDepth = max(1, min(depth, 4))
        var lines: [String] = []
        func walk(_ url: URL, level: Int) {
            guard lines.count < 600 else { return }
            let items = ((try? FileManager.default.contentsOfDirectory(
                at: url, includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey], options: [.skipsHiddenFiles]
            )) ?? []).sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
            for item in items {
                guard lines.count < 600 else { lines.append("… (truncated)"); return }
                let isDir = (try? item.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
                let indent = String(repeating: "  ", count: level)
                if isDir {
                    let skipped = Self.skipDirs.contains(item.lastPathComponent)
                    lines.append("\(indent)\(item.lastPathComponent)/\(skipped ? " (skipped)" : "")")
                    if level + 1 < maxDepth && !skipped { walk(item, level: level + 1) }
                } else {
                    let size = (try? item.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
                    lines.append("\(indent)\(item.lastPathComponent) (\(Self.formatSize(size)))")
                }
            }
        }
        walk(dir, level: 0)
        return "\(relative(dir))/\n" + (lines.isEmpty ? "(empty)" : lines.joined(separator: "\n"))
    }

    func readFile(_ path: String?, start: Int?, end: Int?) throws -> String {
        let url = try resolve(path)
        let text = try Self.readText(url)
        let all = text.components(separatedBy: "\n")
        let s = max(1, start ?? 1)
        let e = min(all.count, end ?? min(all.count, s + 799))
        guard s <= e else { return "(file has \(all.count) lines)" }
        var out = all[(s - 1)..<e].enumerated().map { "\(s + $0.offset)\t\($0.element)" }.joined(separator: "\n")
        if out.count > 60_000 { out = String(out.prefix(60_000)) + "\n… (truncated)" }
        let note = e < all.count ? "\n[Showing lines \(s)-\(e) of \(all.count). Ask for more with start_line.]" : ""
        return out + note
    }

    func search(_ query: String, in path: String?) throws -> String {
        let base = try resolve(path)
        let needle = query.lowercased()
        var results: [String] = []
        let fm = FileManager.default
        guard let e = fm.enumerator(at: base, includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey],
                                    options: [.skipsHiddenFiles]) else { return "No matches." }
        for case let url as URL in e {
            if results.count >= 120 { break }
            let vals = try? url.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey])
            if vals?.isDirectory == true {
                if Self.skipDirs.contains(url.lastPathComponent) { e.skipDescendants() }
                continue
            }
            guard (vals?.fileSize ?? 0) < 2_000_000, let text = try? Self.readText(url) else { continue }
            for (i, line) in text.components(separatedBy: "\n").enumerated() where line.lowercased().contains(needle) {
                let trimmed = line.trimmingCharacters(in: .whitespaces)
                results.append("\(relative(url)):\(i + 1): \(trimmed.prefix(240))")
                if results.count >= 120 { break }
            }
        }
        return results.isEmpty ? "No matches for \"\(query)\"." : results.joined(separator: "\n")
    }

    func writeFile(_ path: String?, content: String) throws -> String {
        guard let path, !path.isEmpty else { throw ToolError.message("path is required") }
        let url = try resolve(path, mustExist: false)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try content.write(to: url, atomically: true, encoding: .utf8)
        return "Wrote \(relative(url)) (\(content.components(separatedBy: "\n").count) lines)."
    }

    func editFile(_ path: String?, old: String, new: String) throws -> String {
        let url = try resolve(path)
        let text = try Self.readText(url)
        let count = text.components(separatedBy: old).count - 1
        guard count == 1 else {
            throw ToolError.message(count == 0 ? "old_text was not found in \(relative(url))."
                                               : "old_text appears \(count) times in \(relative(url)); include more context.")
        }
        try text.replacingOccurrences(of: old, with: new).write(to: url, atomically: true, encoding: .utf8)
        return "Edited \(relative(url))."
    }

    // MARK: Helpers

    static func readText(_ url: URL) throws -> String {
        let data = try Data(contentsOf: url)
        if data.prefix(8000).contains(0) { throw ToolError.message("\(url.lastPathComponent) looks like a binary file.") }
        if let s = String(data: data, encoding: .utf8) { return s }
        if let s = String(data: data, encoding: .isoLatin1) { return s }
        throw ToolError.message("Could not decode \(url.lastPathComponent) as text.")
    }

    static func formatSize(_ bytes: Int) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
    }
}
