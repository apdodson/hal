// HALSession.swift — WebSocket client + conversation state machine.
// Drives the UI with events; owns capture, playback and the transcript.

import Foundation
import Combine

final class HALSession: ObservableObject {
    @Published var state = "idle"                  // idle|listening|thinking|speaking
    @Published var transcript: [TranscriptLine] = []
    @Published var partial: String?
    @Published var persona: HALPersona = .hal
    @Published var latency = Latency()
    @Published var connected = false

    struct TranscriptLine: Identifiable {
        let id = UUID()
        let who: String      // "you" | "hal" | "sys"
        let text: String
    }
    struct Latency: Identifiable {
        let id = UUID()
        var stt: Int?; var think: Int?; var firstAudio: Int?
    }

    let engine = AudioEngine()
    private var session: URLSessionWebSocketTask?
    private var seenReplies = Set<String>()        // de-dup (index|text)
    private var recording = false

    var onMicLevel: ((Float) -> Void)? {
        didSet { engine.micLevel = onMicLevel }
    }

    func connect() {
        guard session == nil else { return }
        let url = URL(string: "wss://openclaw-kal.tail0defa1.ts.net:8310/ws")!
        let s = URLSession(configuration: .default)
        let task = s.webSocketTask(with: url)
        session = task
        task.resume()
        receive()
        send(.persona(persona.rawValue))           // declare persona on connect
        engine.onPCMBlock = { [weak self] data in
            self?.session?.send(.data(data), completionHandler: { _ in })
        }
    }

    private func receive() {
        session?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let msg):
                switch msg {
                case .data(let d):   self.engine.enqueuePlayback(d)
                case .string(let t): self.handle(t)
                @unknown default:    break
                }
                self.receive()
            case .failure:
                DispatchQueue.main.async { self.connected = false }
            }
        }
        DispatchQueue.main.async { self.connected = true }
    }

    private func handle(_ text: String) {
        guard let ev = HALWire.decode(Data(text.utf8)) else { return }
        DispatchQueue.main.async {
            switch ev {
            case .state(let s):        self.state = s
            case .partial(let t):      self.partial = t
            case .transcript(let t):
                self.partial = nil
                self.transcript.append(.init(who: "you", text: t))
            case .reply(let idx, let t):
                let key = "\(idx)|\(t)"
                guard !self.seenReplies.contains(key) else { return }
                self.seenReplies.insert(key)
                self.transcript.append(.init(who: "hal", text: t))
            case .latency(let stt, let think, let fa):
                self.latency = .init(stt: stt, think: think, firstAudio: fa)
            case .clear:
                self.engine.flushPlayback()
                self.partial = nil
            case .error(let m):
                self.transcript.append(.init(who: "sys", text: "⚠️ \(m)"))
            }
        }
    }

    func send(_ cmd: ClientCommand) {
        session?.send(.string(String(data: HALWire.encode(cmd), encoding: .utf8)!),
                      completionHandler: { _ in })
    }

    // Talk toggle (single tap; no long-press selection fights)
    func toggleTalk() {
        if !recording {
            connect()
            do {
                try AVAudioSession.sharedInstance().setCategory(.playAndRecord, mode: .voiceChat, options: [.defaultToSpeaker, .allowBluetooth])
                try AVAudioSession.sharedInstance().setActive(true)
                try engine.startCapture()
                send(.start)
                recording = true
            } catch {
                transcript.append(.init(who: "sys", text: "⚠️ mic: \(error.localizedDescription)"))
            }
        } else {
            engine.stopCapture()
            send(.stop)
            recording = false
        }
        objectWillChange.send()
    }

    func sendText(_ t: String) {
        connect()
        // no local echo: server transcript event renders it once
        send(.text(t))
    }

    func setPersona(_ p: HALPersona) {
        persona = p
        send(.persona(p.rawValue))
    }

    func newConversation() {
        var req = URLRequest(url: URL(string: "https://openclaw-kal.tail0defa1.ts.net:8310/reset")!)
        req.httpMethod = "POST"
        URLSession.shared.dataTask(with: req).resume()
        transcript.removeAll()
        seenReplies.removeAll()
        transcript.append(.init(who: "sys", text: "🧹 fresh conversation"))
    }
}

import AVFoundation
