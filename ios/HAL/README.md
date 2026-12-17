# H.A.L. iOS — build & run

Native SwiftUI client for the H.A.L. voice server (v0.3.1 protocol). Xcode 27+,
iOS 17+ deployment target, no third-party dependencies.

## Open & run
1. Copy the `HAL/` folder to your Mac (it lives at `/opt/hal/ios/HAL/` on the server).
2. In Xcode: **File → New → Project → iOS App**, name `HAL`, interface **SwiftUI**, language **Swift**.
3. Delete the generated `ContentView.swift` and the generated `HALApp.swift`, then add all files from `HAL/HAL/` (keep `EntryPoint.swift` as the `@main` — delete the template app entry if Xcode generated one).
4. Signing: your Apple ID, any team. Bundle id `ie.dodson.hal`.
5. Run on **your physical iPhone** (same tailnet). The **simulator's mic is not representative** of the real voice loop — use device for all audio testing.

## Files
| File | Role |
|---|---|
| `HALProtocol.swift` | Wire contract: client commands (`start/stop/text/persona`), server events (`state/partial/transcript/reply/latency/clear/error`) |
| `AudioEngine.swift` | AVAudioEngine capture → 16 kHz mono PCM16 in 64 ms blocks; sequenced playback; barge-in flush |
| `HALSession.swift` | URLSessionWebSocketTask client, transcript state, persona, `/reset` |
| `Themes.swift` | The three visualisers (HAL eye / Jarvis net / KITT scanner) as SwiftUI Canvas |
| `HALApp.swift` | Main screen UI |
| `EntryPoint.swift` | `@main` |
| `Info.plist` | Mic permission, ATS exception for the self-hosted HTTPS endpoint, background audio |

## Protocol notes (must match server v0.3.1)
- Binary WS frames: PCM16 mono 16 kHz. Send mic audio in ≥1024-sample blocks (64 ms) — smaller frames drop under load.
- One shared conversation lives server-side; `transcript` events echo typed input, so **never log typed text locally** (duplicate-message rule).
- Replies can re-send an index after retries — de-dup on `(index, text)`.
- `clear` = barge-in: flush all scheduled playback immediately.
- Persona is declared on connect (`{"type":"persona","persona":"hal|jarvis|kitt"}`) and on theme switch; server changes both the voice and the reply style.

## Known simplifications (v1 TODOs)
- `ttsEnergy` for visuals is currently a decay proxy — replace with an AVAudioEngine tap on the player node (installTap on engine mainMixerNode) for true voice-synced visuals.
- `onMicLevelDummy` placeholder — wire `AudioEngine.micLevel` directly into the ThemeView.
- Escalation ("One moment." ack) arrives as normal `reply` text — fine, but could be styled distinctly.
- Wake-word: not in this build; the protocol supports it later via a server-side VAD trigger event.
