import Foundation

enum Role: String, Codable {
    case user, assistant, tool
}

enum ReasoningEffort: String, Codable, CaseIterable, Identifiable {
    case off, low, high, xhigh
    var id: String { rawValue }
    var label: String {
        switch self {
        case .off: return "Instant"
        case .low: return "Think a little"
        case .high: return "Think"
        case .xhigh: return "Think hard"
        }
    }
    var symbol: String {
        switch self {
        case .off: return "bolt"
        case .low: return "brain"
        case .high: return "brain.head.profile"
        case .xhigh: return "sparkles"
        }
    }
}

struct Attachment: Codable, Identifiable, Hashable {
    var id = UUID()
    var name: String
    var path: String
    var content: String
    var truncated: Bool = false
}

struct ToolCall: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var arguments: String
}

struct ChatMessage: Codable, Identifiable, Equatable {
    var id = UUID()
    var role: Role
    var content: String
    var reasoning: String = ""
    var attachments: [Attachment] = []
    var toolCalls: [ToolCall] = []
    var toolCallId: String? = nil
    var toolName: String? = nil
    var createdAt = Date()
    var thinkingSeconds: Double? = nil
    var stats: String? = nil
    var isError: Bool = false

    static func == (a: ChatMessage, b: ChatMessage) -> Bool {
        a.id == b.id && a.content == b.content && a.reasoning == b.reasoning
            && a.toolCalls == b.toolCalls && a.stats == b.stats && a.thinkingSeconds == b.thinkingSeconds
    }
}

struct Conversation: Codable, Identifiable, Equatable {
    var id = UUID()
    var title: String = "New chat"
    var messages: [ChatMessage] = []
    var projectPath: String? = nil
    var effort: ReasoningEffort = .high
    var createdAt = Date()
    var updatedAt = Date()

    var projectName: String? {
        projectPath.map { URL(fileURLWithPath: $0).lastPathComponent }
    }
}
