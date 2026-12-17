// AudioEngine.swift — native mic capture + sequenced playback.
//
// Capture: AVAudioEngine input tap at the hardware rate, converted to 16 kHz
// mono PCM16 with AVAudioConverter (proper anti-aliased resampling — no
// browser-class decimation bugs), batched into 64 ms blocks (~1024 samples).
// Playback: scheduled AVAudioPlayerNodes on a 16 kHz format, sequential —
// each buffer starts when the previous ends (no talking-over-itself).

import AVFoundation

final class AudioEngine {
    // 16 kHz mono s16le framing, matches the server wire format
    static let wireSampleRate: Double = 16000
    static let blockSize: AVAudioFrameCount = 1024  // 64 ms

    private let engine = AVAudioEngine()
    private var converter: AVAudioConverter?
    private var pendingPCM = [Int16]()               // capture accumulator
    var onPCMBlock: ((Data) -> Void)?                // 64 ms blocks of s16le

    // playback graph
    private let playerNode = AVAudioPlayerNode()
    private var playFormat: AVAudioFormat
    private var scheduledEnd: AVAudioTime?

    var micLevel: ((Float) -> Void)?                 // 0..1 RMS for visuals

    init() {
        playFormat = AVAudioFormat(commonFormat: .pcmFormatInt16,
                                   sampleRate: Self.wireSampleRate,
                                   channels: 1, interleaved: true)!
    }

    func startCapture() throws {
        let input = engine.inputNode
        let hwFormat = input.outputFormat(forBus: 0)
        converter = AVAudioConverter(from: hwFormat, to: playFormat)
        input.installTap(onBus: 0, bufferSize: 1024, format: hwFormat) { [weak self] buffer, _ in
            self?.ingest(buffer)
        }
        engine.prepare()
        try engine.start()
    }

    func stopCapture() {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        pendingPCM.removeAll()
    }

    private func ingest(_ buffer: AVAudioPCMBuffer) {
        guard let converter else { return }
        // ratio for 64 ms target sizing
        let ratio = Self.wireSampleRate / converter.inputFormat.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 32
        guard let out = AVAudioPCMBuffer(pcmFormat: playFormat, frameCapacity: capacity) else { return }
        var error: NSError?
        var fed = false
        let status = converter.convert(to: out, error: &error) { _, outStatus in
            if fed { outStatus.pointe = .noDataNow; return nil }
            fed = true
            outStatus.pointee = .haveData
            return buffer
        }
        guard status != .error, error == nil, out.frameLength > 0,
              let ch = out.int16ChannelData else { return }
        let frames = Int(out.frameLength)
        let slice = UnsafeBufferPointer(start: ch[0], count: frames)

        // mic level RMS (before batching, on the 16k data)
        var acc: Float = 0
        for v in slice { let f = Float(v) / 32768; acc += f * f }
        micLevel?(min(1, sqrt(acc / Float(frames)) * 4))

        pendingPCM.append(contentsOf: slice)
        while pendingPCM.count >= Int(Self.blockSize) {
            let block = Array(pendingPCM.prefix(Int(Self.blockSize)))
            pendingPCM.removeFirst(Int(Self.blockSize))
            let data = block.withUnsafeBufferPointer { Data(buffer: $0) }
            onPCMBlock?(data)
        }
    }

    /// Schedule one TTS buffer (s16le 16k mono); plays after everything queued.
    func enqueuePlayback(_ pcm: Data) {
        if !engine.isRunning {
            try? engine.start()
        }
        let frames = pcm.count / 2
        guard frames > 0, let buf = AVAudioPCMBuffer(pcmFormat: playFormat,
                                                     frameCapacity: AVAudioFrameCount(frames)) else { return }
        buf.frameLength = AVAudioFrameCount(frames)
        pcm.withUnsafeBytes { raw in
            let src = raw.bindMemory(to: Int16.self)
            buf.int16ChannelData![0].update(fromContentsOf: src, count: frames)
        }
        playerNode.scheduleBuffer(buf) { [weak self] in
            _ = self // completion: could notify UI of true end-of-speech
        }
        if !playerNode.isPlaying { playerNode.play() }
    }

    /// Barge-in: stop all scheduled audio now.
    func flushPlayback() {
        playerNode.stop()
        scheduledEnd = nil
    }
}
