// HALSession.swift — WebSocket client + conversation state machine.
// Drives the UI with events; owns capture, playback and the transcript.

import Foundation
import Combine

final class HALSession: NSObject, URLSessionDelegate, ObservableObject {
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
        // delegate: accept the server's self-signed cert (tailnet-only personal
        // build). TODO before any public release: pin the cert's public key.
        let s = URLSession(configuration: .default, delegate: self, delegateQueue: nil)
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
                // de-dup: server streams per-sentence replies; the same sentence
                // may be re-sent after reconnects, and iOS voices each reply
                // buffer once — render strictly once per (index, text).
                let key = "\(idx)|\(t)"
                guard !seenReplies.contains(key) else { return }
                seenReplies.insert(key)
                // if the server sends the full reply as one message with an
                // index we've already seen the tail of, don't append partials
                if let last = transcript.last, last.who == "hal", t.hasPrefix(last.text) {
                    transcript[transcript.count - 1] = .init(who: "hal", text: t)
                } else if let last = transcript.last, last.who == "hal",
                          last.text.hasPrefix(t) {
                    return  // stale shorter duplicate of what we already show
                } else {
                    transcript.append(.init(who: "hal", text: t))
                }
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
                // voiceChat mode enables Apple's echo cancellation — without it
                // the mic re-captures the speaker and the server hears HAL's
                // own reply as a new prompt (the "duplicate" mechanism).
                try AVAudioSession.sharedInstance().setPreferredSampleRate(48000)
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

    // MARK: TLS — trust the self-signed HAL server cert (personal build only)
    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            completionHandler(.performDefaultHandling, nil)
            return
        }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }

    func newConversation() {
        var req = URLRequest(url: URL(string: "https://openclaw-kal.tail0defa1.ts.net:8310/reset")!)
        req.httpMethod = "POST"
        URLSession(configuration: .default, delegate: self, delegateQueue: nil)
            .dataTask(with: req).resume()
        transcript.removeAll()
        seenReplies.removeAll()
        transcript.append(.init(who: "sys", text: "🧹 fresh conversation"))
    }
}

import AVFoundation
