import Foundation

/// Streams chat completions from llama-server's OpenAI-compatible endpoint.
struct ChatClient {
    let baseURL: URL

    enum Event {
        case reasoning(String)
        case content(String)
        case toolCallDelta(index: Int, id: String?, name: String?, arguments: String?)
        case promptProgress(processed: Int, total: Int)
        case finished(reason: String?, tokensPerSecond: Double?, promptTokens: Int?, completionTokens: Int?)
    }

    struct ServerError: LocalizedError {
        let message: String
        var errorDescription: String? { message }
    }

    func stream(body: [String: Any]) -> AsyncThrowingStream<Event, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    var req = URLRequest(url: baseURL.appendingPathComponent("v1/chat/completions"))
                    req.httpMethod = "POST"
                    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                    req.timeoutInterval = 3600
                    req.httpBody = try JSONSerialization.data(withJSONObject: body)

                    let (bytes, response) = try await URLSession.shared.bytes(for: req)
                    if let http = response as? HTTPURLResponse, http.statusCode != 200 {
                        var text = ""
                        for try await line in bytes.lines { text += line }
                        throw ServerError(message: Self.errorMessage(text, status: http.statusCode))
                    }

                    var finishReason: String?
                    var speed: Double?
                    var promptN: Int?
                    var predictedN: Int?
                    for try await line in bytes.lines {
                        try Task.checkCancellation()
                        guard line.hasPrefix("data:") else { continue }
                        let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                        if payload == "[DONE]" { break }
                        guard let obj = try? JSONSerialization.jsonObject(with: Data(payload.utf8)) as? [String: Any] else { continue }
                        if let err = obj["error"] as? [String: Any] {
                            throw ServerError(message: err["message"] as? String ?? "Server error")
                        }
                        if let pp = obj["prompt_progress"] as? [String: Any],
                           let total = pp["total"] as? Int, let processed = pp["processed"] as? Int {
                            let cached = pp["cache"] as? Int ?? 0
                            continuation.yield(.promptProgress(processed: max(0, processed - cached),
                                                               total: max(1, total - cached)))
                        }
                        if let choices = obj["choices"] as? [[String: Any]], let choice = choices.first {
                            if let fr = choice["finish_reason"] as? String { finishReason = fr }
                            if let delta = choice["delta"] as? [String: Any] {
                                if let r = delta["reasoning_content"] as? String, !r.isEmpty { continuation.yield(.reasoning(r)) }
                                if let c = delta["content"] as? String, !c.isEmpty { continuation.yield(.content(c)) }
                                if let calls = delta["tool_calls"] as? [[String: Any]] {
                                    for call in calls {
                                        let fn = call["function"] as? [String: Any]
                                        continuation.yield(.toolCallDelta(
                                            index: call["index"] as? Int ?? 0,
                                            id: call["id"] as? String,
                                            name: fn?["name"] as? String,
                                            arguments: fn?["arguments"] as? String))
                                    }
                                }
                            }
                        }
                        if let timings = obj["timings"] as? [String: Any] {
                            speed = timings["predicted_per_second"] as? Double ?? speed
                            promptN = timings["prompt_n"] as? Int ?? promptN
                            predictedN = timings["predicted_n"] as? Int ?? predictedN
                        }
                        if let usage = obj["usage"] as? [String: Any] {
                            promptN = usage["prompt_tokens"] as? Int ?? promptN
                            predictedN = usage["completion_tokens"] as? Int ?? predictedN
                        }
                    }
                    continuation.yield(.finished(reason: finishReason, tokensPerSecond: speed,
                                                 promptTokens: promptN, completionTokens: predictedN))
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private static func errorMessage(_ text: String, status: Int) -> String {
        if let obj = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
           let err = obj["error"] as? [String: Any], let msg = err["message"] as? String {
            return msg
        }
        return "Server returned \(status). \(text.prefix(300))"
    }
}
