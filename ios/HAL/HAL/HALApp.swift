// HALApp.swift — app entry + main screen: canvas, latency meter, talk toggle,
// persona picker, typed input, transcript.

import SwiftUI
import AVFoundation

@main
struct HALApp: App {
    var body: some Scene {
        WindowGroup { HALScreen() }
    }
}

struct HALScreen: View {
    @StateObject private var hal = HALSession()
    @State private var ttsEnergy: Float = 0
    @State private var text = ""
    @State private var timer: Timer?

    var body: some View {
        VStack(spacing: 14) {
            header
            ThemeView(state: hal.state, micLevel: micLevelProxy, ttsEnergy: ttsEnergy, persona: hal.persona)
                .frame(height: 300)
            latencyBar
            personaPicker
            transcriptView
            inputBar
            talkButton
        }
        .padding()
        .background(Color.black.ignoresSafeArea())
        .preferredColorScheme(.dark)
        .onAppear { hal.connect(); pollEnergy() }
    }

    // playback energy: rough proxy = playback queue activity; refine with an
    // AVAudioEngine tap on the player later (web client uses a real analyser)
    private var micLevelProxy: Float { hal.state == "listening" ? (hal.onMicLevelDummy ?? 0) : 0 }

    private var header: some View {
        HStack {
            Text("H · A · L").font(.system(size: 22, weight: .semibold, design: .rounded)).kerning(6)
            Spacer()
            Circle().fill(hal.connected ? Color.green : Color.red).frame(width: 9, height: 9)
            Button("⟳ New") { hal.newConversation() }
                .font(.footnote).foregroundColor(.secondary)
        }
    }

    private var latencyBar: some View {
        HStack(spacing: 14) {
            Label("\(hal.latency.stt ?? 0) ms", systemImage: "waveform").foregroundColor(.secondary)
            Label("\(hal.latency.think ?? 0) ms", systemImage: "brain").foregroundColor(.secondary)
            Label("\(hal.latency.firstAudio ?? 0) ms", systemImage: "speaker.wave.2").foregroundColor(.secondary)
            Spacer()
        }.font(.caption2)
    }

    private var personaPicker: some View {
        HStack {
            ForEach(HALPersona.allCases) { p in
                Button { hal.setPersona(p) } label: {
                    Text(p.label)
                        .padding(.vertical, 6).padding(.horizontal, 10)
                        .background(hal.persona == p ? Color.accentColor.opacity(0.25) : Color.clear)
                        .cornerRadius(9)
                }.buttonStyle(.plain)
            }
            Spacer()
        }
    }

    private var transcriptView: some View {
        ScrollViewReader { proxy in
            ScrollView {
                ForEach(hal.transcript) { line in
                    HStack {
                        if line.who == "hal" { Spacer() }
                        Text(line.text)
                            .padding(8)
                            .background(line.who == "you" ? Color.blue.opacity(0.18) : Color.white.opacity(0.07))
                            .cornerRadius(10)
                        if line.who != "hal" { Spacer() }
                    }
                    .id(line.id)
                }
            }
            .onChange(of: hal.transcript.count) { _ in
                if let last = hal.transcript.last { proxy.scrollTo(last.id, anchor: .bottom) }
            }
        }
        .frame(maxHeight: 220)
    }

    private var inputBar: some View {
        HStack {
            TextField("…or type to HAL", text: $text)
                .textFieldStyle(.roundedBorder)
            Button("Send") {
                let t = text.trimmingCharacters(in: .whitespaces)
                guard !t.isEmpty else { return }
                hal.sendText(t); text = ""
            }
        }
    }

    private var talkButton: some View {
        Button { hal.toggleTalk() } label: {
            Text(hal.state == "listening" ? "⏹ Stop" : "🎙 Talk")
                .font(.headline).frame(maxWidth: .infinity)
                .padding(.vertical, 12)
                .background(hal.state == "listening" ? Color.red.opacity(0.7) : Color.blue.opacity(0.7))
                .foregroundColor(.white).cornerRadius(14)
        }
    }

    private func pollEnergy() {
        timer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in
            // drive visuals from session activity (mic during listening)
            ttsEnergy = hal.state == "speaking" ? min(1, ttsEnergy + 0.05) : max(0, ttsEnergy - 0.08)
        }
    }
}

extension HALSession {
    // placeholder hook until the mic RMS bridge is wired to SwiftUI directly
    var onMicLevelDummy: Float? { nil }
}
