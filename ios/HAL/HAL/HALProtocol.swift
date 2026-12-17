// HALProtocol.swift — the wire contract with the H.A.L. server (v0.3.1).
//
// Server: wss://openclaw-kal.tail0defa1.ts.net:8310/ws
// One shared conversation lives server-side; voice and typed input are the
// same thread. Binary frames are PCM16 mono 16 kHz; control is JSON text.

import Foundation

enum ServerEvent {
    case state(String)                    // idle | listening | thinking | speaking
    case partial(String)                  // live STT partial
    case transcript(String)               // final user text (also echoes typed input)
    case reply(index: Int, text: String)  // one sentence of the answer
    case latency(sttMs: Int?, thinkMs: Int?, firstAudioMs: Int?)
    case clear                            // flush playback queue (barge-in)
    case error(String)
}

enum ClientCommand {
    case start                            // begin listening
    case stop                             // end-of-speech
    case text(String)                     // typed input (same conversation)
    case persona(String)                  // "hal" | "jarvis" | "kitt"
}

enum HALPersona: String, CaseIterable, Identifiable {
    case hal, jarvis, kitt
    var id: String { rawValue }
    var label: String {
        switch self {
        case .hal: return "🔴 HAL 9000"
        case .jarvis: return "🕸 JARVIS"
        case .kitt: return "📻 KITT"
        }
    }
}

/// JSON codec for the control channel.
struct HALWire {
    static func encode(_ cmd: ClientCommand) -> Data {
        let obj: [String: Any]
        switch cmd {
        case .start: obj = ["type": "start"]
        case .stop: obj = ["type": "stop"]
        case .text(let t): obj = ["type": "text", "text": t]
        case .persona(let p): obj = ["type": "persona", "persona": p]
        }
        return try! JSONSerialization.data(withJSONObject: obj)
    }

    static func decode(_ data: Data) -> ServerEvent? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = obj["type"] as? String else { return nil }
        switch type {
        case "state":      return .state(obj["state"] as? String ?? "")
        case "partial":    return .partial(obj["text"] as? String ?? "")
        case "transcript": return .transcript(obj["text"] as? String ?? "")
        case "reply":      return .reply(index: obj["index"] as? Int ?? 0,
                                         text: obj["text"] as? String ?? "")
        case "latency":    return .latency(sttMs: obj["stt_ms"] as? Int,
                                           thinkMs: obj["think_ms"] as? Int,
                                           firstAudioMs: obj["first_audio_ms"] as? Int)
        case "clear":      return .clear
        case "error":      return .error(obj["message"] as? String ?? "unknown")
        default:           return nil
        }
    }
}
