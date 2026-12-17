// Themes.swift — the three visualisers as SwiftUI Canvas, driven by real
// playback energy (same rule as the web client: visuals follow the voice).

import SwiftUI

struct ThemeView: View {
    let state: String           // idle|listening|thinking|speaking
    let micLevel: Float         // 0..1 (live)
    let ttsEnergy: Float        // 0..1 (playback analyser)
    let persona: HALPersona

    var body: some View {
        TimelineView(.animation) { timeline in
            Canvas { ctx, size in
                let t = timeline.date.timeIntervalSinceReferenceDate
                let energy: Float = state == "listening" ? micLevel
                                  : state == "speaking" ? ttsEnergy : 0
                let vs = vizState()
                switch persona {
                case .hal:    drawHAL(ctx, size, t, vs, energy)
                case .jarvis: drawJarvis(ctx, size, t, vs, energy)
                case .kitt:   drawKITT(ctx, size, t, vs, energy)
                }
            }
        }
    }

    // voice-sync rule: scheduled playback keeps "speaking" alive
    @State private var lastAudioPulse = Date.distantPast
    private func vizState() -> String {
        let now = Date()
        let speaking = state == "speaking" || now.timeIntervalSince(lastAudioPulse) < 0.35
        if speaking { lastAudioPulse = ttsEnergy > 0.015 ? now : lastAudioPulse; return "speaking" }
        if state == "speaking" { return "thinking" }
        return state
    }

    // MARK: HAL 9000 — pulsing red eye
    private func drawHAL(_ ctx: GraphicsContext, _ size: CGSize, _ t: TimeInterval, _ vs: String, _ energy: Float) {
        let c = CGPoint(x: size.width/2, y: size.height/2)
        let base: CGFloat = [8, 16, 26, 22][["idle","listening","thinking","speaking"].firstIndex(of: vs) ?? 0]
        let speed: Double = [0.4, 1.2, 3.2, 2.2][["idle","listening","thinking","speaking"].firstIndex(of: vs) ?? 0]
        let phase = sin(t * speed * .pi * 2) * 0.5 + 0.5
        let e = CGFloat(energy)
        let r = base + phase * base * 0.8 + e * 40
        let glow = Gradient(colors: [.init(red: 1, green: 0.24, blue: 0.16, opacity: 0.9),
                                     .init(red: 1, green: 0.12, blue: 0.08, opacity: 0.45 + e*0.4),
                                     .init(red: 0.47, green: 0.04, blue: 0.02, opacity: 0)])
        ctx.fill(Path(ellipseIn: CGRect(x: c.x-r*2.4, y: c.y-r*2.4, width: r*4.8, height: r*4.8)),
                 with: .radialGradient(glow, center: c, startRadius: 2, endRadius: r*2.4))
        ctx.fill(Path(ellipseIn: CGRect(x: c.x-r*1.6, y: c.y-r*1.6, width: r*3.2, height: r*3.2)),
                 with: .color(.init(red: 0.086, green: 0.016, blue: 0.016)))
        ctx.fill(Path(ellipseIn: CGRect(x: c.x-r, y: c.y-r, width: r*2, height: r*2)),
                 with: .color(.init(red: 1, green: 0.27 - e*0.16, blue: 0.2)))
        ctx.fill(Path(ellipseIn: CGRect(x: c.x-r*0.25-r*0.18, y: c.y-r*0.25-r*0.18, width: r*0.36, height: r*0.36)),
                 with: .color(.init(red: 1, green: 0.75, blue: 0.7, opacity: 0.9)))
    }

    // MARK: JARVIS — spatial neural net
    private func drawJarvis(_ ctx: GraphicsContext, _ size: CGSize, _ t: TimeInterval, _ vs: String, _ energy: Float) {
        let c = CGPoint(x: size.width/2, y: size.height/2)
        let e = CGFloat(energy)
        let n = 42
        var pts: [CGPoint] = []
        for i in 0..<n {
            let a = Double(i) * 2.399 // golden angle
            let r = 60 + Double(i % 7) * 26
            let wobble = sin(t * 0.6 + Double(i)) * 12
            let rr = r * (1 + e * 0.25) + wobble
            pts.append(CGPoint(x: c.x + cos(a + t*0.15) * rr, y: c.y + sin(a + t*0.15) * rr))
        }
        let maxD = 130 + e * 90
        for i in 0..<n {
            for j in (i+1)..<n {
                let d = hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y)
                if d < maxD {
                    let alpha = (1 - d/maxD) * (vs == "idle" ? 0.10 : 0.30 + e*0.5)
                    var p = Path(); p.move(to: pts[i]); p.addLine(to: pts[j])
                    ctx.stroke(p, with: .color(.init(red: 0.31, green: 0.78, blue: 1, opacity: alpha)), lineWidth: 1)
                }
            }
        }
        for (i, p) in pts.enumerated() {
            let active = vs != "idle" && i % 3 == Int(t * 3.3) % 3
            ctx.fill(Path(ellipseIn: CGRect(x: p.x-2.6, y: p.y-2.6, width: 5.2, height: 5.2)),
                     with: .color(active ? .init(red: 0.63, green: 0.9, blue: 1) : .init(red: 0.31, green: 0.63, blue: 0.86, opacity: 0.5)))
        }
    }

    // MARK: KITT — twin red scanner rows
    private func drawKITT(_ ctx: GraphicsContext, _ size: CGSize, _ t: TimeInterval, _ vs: String, _ energy: Float) {
        let e = Double(energy)
        let n = 26, segW = 16.0, segH = 22.0, gap = 6.0, vgap = 18.0
        let w = Double(n) * segW + Double(n-1) * gap
        let x0 = (size.width - w) / 2
        let y0 = (size.height - 2*segH - vgap) / 2 + 20
        // ping-pong sweep
        let period = 2.0
        let ph = fmod(t / period, 2.0)
        let sweep = ph < 1 ? ph * Double(n-1) : (2 - ph) * Double(n-1)
        // cabinet
        let cab = CGRect(x: x0-30, y: y0-30, width: w+60, height: 2*segH+vgap+60)
        ctx.fill(Path(roundedRect: cab, cornerRadius: 14), with: .color(.init(red: 0.04, green: 0.04, blue: 0.05)))
        ctx.stroke(Path(roundedRect: cab, cornerRadius: 14), with: .color(.init(red: 0.34, green: 0.075, blue: 0.11)), lineWidth: 4)
        for row in 0..<2 {
            let y = y0 + Double(row) * (segH + vgap)
            for i in 0..<n {
                let x = x0 + Double(i) * (segW + gap)
                let d = abs(Double(i) - sweep)
                let trail = max(0, 1 - d/6)
                let target = min(1, trail * (0.55 + e*0.8) + e*0.35 + (vs == "idle" ? 0.02 : 0))
                let box = CGRect(x: x, y: y, width: segW, height: segH)
                ctx.fill(Path(roundedRect: box, cornerRadius: 3), with: .color(.init(red: 0.47, green: 0.08, blue: 0.09, opacity: 0.18)))
                if target > 0.03 {
                    let rr = min(1, 0.75 + 0.24*target)
                    let gg = min(1, 0.09 + 0.55*max(0, target-0.45))
                    ctx.fill(Path(roundedRect: box, cornerRadius: 3), with: .color(.init(red: rr, green: gg, blue: 0.12, opacity: 0.25 + 0.75*target)))
                }
            }
        }
    }
}
