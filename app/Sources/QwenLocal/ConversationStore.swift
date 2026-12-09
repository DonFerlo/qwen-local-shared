import Foundation

@MainActor
final class ConversationStore: ObservableObject {
    @Published private(set) var conversations: [Conversation] = []
    @Published var selectedID: Conversation.ID?

    private var saveTasks: [UUID: Task<Void, Never>] = [:]
    private let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.dateEncodingStrategy = .iso8601
        return e
    }()
    private let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .iso8601
        return d
    }()

    private let inMemory: Bool

    init(inMemory: Bool = false) {
        self.inMemory = inMemory
        if !inMemory { load() }
    }

    var selected: Conversation? {
        guard let id = selectedID else { return nil }
        return conversations.first { $0.id == id }
    }

    private func load() {
        let files = (try? FileManager.default.contentsOfDirectory(at: AppPaths.conversations, includingPropertiesForKeys: nil)) ?? []
        conversations = files.filter { $0.pathExtension == "json" }
            .compactMap { try? decoder.decode(Conversation.self, from: Data(contentsOf: $0)) }
            .sorted { $0.updatedAt > $1.updatedAt }
    }

    @discardableResult
    func newConversation(effort: ReasoningEffort, projectPath: String? = nil) -> Conversation {
        // Reuse an existing empty chat instead of piling up blank ones.
        if let empty = conversations.first(where: { $0.messages.isEmpty }) {
            var c = empty
            c.effort = effort
            c.projectPath = projectPath ?? c.projectPath
            update(c, save: false)
            selectedID = c.id
            return c
        }
        let c = Conversation(projectPath: projectPath, effort: effort)
        conversations.insert(c, at: 0)
        selectedID = c.id
        return c
    }

    func conversation(_ id: UUID) -> Conversation? {
        conversations.first { $0.id == id }
    }

    func update(_ c: Conversation, save: Bool = true) {
        guard let idx = conversations.firstIndex(where: { $0.id == c.id }) else { return }
        conversations[idx] = c
        if save { scheduleSave(c.id) }
    }

    func mutate(_ id: UUID, save: Bool = true, _ body: (inout Conversation) -> Void) {
        guard let idx = conversations.firstIndex(where: { $0.id == id }) else { return }
        body(&conversations[idx])
        if save { scheduleSave(id) }
    }

    func touch(_ id: UUID) {
        guard let idx = conversations.firstIndex(where: { $0.id == id }) else { return }
        conversations[idx].updatedAt = Date()
        let c = conversations.remove(at: idx)
        conversations.insert(c, at: 0)
        scheduleSave(id)
    }

    func delete(_ id: UUID) {
        conversations.removeAll { $0.id == id }
        try? FileManager.default.removeItem(at: file(id))
        if selectedID == id { selectedID = conversations.first?.id }
    }

    func rename(_ id: UUID, to title: String) {
        mutate(id) { $0.title = title }
    }

    private func file(_ id: UUID) -> URL {
        AppPaths.conversations.appendingPathComponent("\(id.uuidString).json")
    }

    private func scheduleSave(_ id: UUID) {
        saveTasks[id]?.cancel()
        saveTasks[id] = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 600_000_000)
            guard !Task.isCancelled else { return }
            self?.saveNow(id)
        }
    }

    func saveNow(_ id: UUID) {
        guard !inMemory else { return }
        guard let c = conversation(id), !c.messages.isEmpty else { return }
        if let data = try? encoder.encode(c) { try? data.write(to: file(id), options: .atomic) }
    }

    func saveAll() {
        for c in conversations { saveNow(c.id) }
    }
}
