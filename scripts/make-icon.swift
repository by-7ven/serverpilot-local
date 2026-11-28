// Dessine l'icône de ServerPilot (1024 px) : trois serveurs empilés, celui du
// haut en ligne (voyant vert), sur un carré arrondi bleu nuit → sarcelle.
// Usage : swift scripts/make-icon.swift sortie.png
import AppKit

let size: CGFloat = 1024
let output = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "icon.png"
let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size), pixelsHigh: Int(size),
                           bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                           colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
let ctx = NSGraphicsContext.current!.cgContext

func color(_ hex: UInt32, _ alpha: CGFloat = 1) -> NSColor {
    NSColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
}

// Fond : grille macOS (824 px, coins 185 px), ombre douce.
let tile = NSRect(x: 100, y: 100, width: 824, height: 824)
let shape = NSBezierPath(roundedRect: tile, xRadius: 185, yRadius: 185)
ctx.saveGState()
let shadow = NSShadow()
shadow.shadowColor = color(0x000000, 0.4)
shadow.shadowBlurRadius = 28
shadow.shadowOffset = NSSize(width: 0, height: -12)
shadow.set()
color(0x0E2240).setFill()
shape.fill()
ctx.restoreGState()

ctx.saveGState()
shape.addClip()
NSGradient(colors: [color(0x1D3B6E), color(0x0F2142), color(0x0B5A5E)],
           atLocations: [0, 0.5, 1], colorSpace: .sRGB)!
    .draw(in: tile, angle: -55)
NSGradient(colors: [color(0xFFFFFF, 0.10), color(0xFFFFFF, 0)])!
    .draw(in: NSRect(x: 100, y: 560, width: 824, height: 364), angle: -90)
ctx.restoreGState()

// Trois serveurs : barres blanches arrondies, fente à gauche, voyant à droite.
let barWidth: CGFloat = 540, barHeight: CGFloat = 132, gap: CGFloat = 34
let barX = (size - barWidth) / 2
let totalHeight = 3 * barHeight + 2 * gap
let firstY = (size - totalHeight) / 2
for index in 0..<3 {
    let y = firstY + CGFloat(index) * (barHeight + gap)
    let isTop = index == 2
    color(0xFFFFFF, isTop ? 1 : 0.92).setFill()
    NSBezierPath(roundedRect: NSRect(x: barX, y: y, width: barWidth, height: barHeight),
                 xRadius: 40, yRadius: 40).fill()
    // Fentes de ventilation.
    color(0x0F2142, 0.85).setFill()
    for slot in 0..<3 {
        NSBezierPath(roundedRect: NSRect(x: barX + 58 + CGFloat(slot) * 52, y: y + barHeight / 2 - 30,
                                         width: 22, height: 60), xRadius: 11, yRadius: 11).fill()
    }
    // Voyant : vert lumineux en haut (site en ligne), éteint ailleurs.
    let dot = NSRect(x: barX + barWidth - 112, y: y + barHeight / 2 - 26, width: 52, height: 52)
    if isTop {
        ctx.saveGState()
        let glow = NSShadow()
        glow.shadowColor = color(0x35E39A, 0.9)
        glow.shadowBlurRadius = 26
        glow.set()
        color(0x2FD98E).setFill()
        NSBezierPath(ovalIn: dot).fill()
        ctx.restoreGState()
    } else {
        color(0x0F2142, 0.35).setFill()
        NSBezierPath(ovalIn: dot).fill()
    }
}

NSGraphicsContext.restoreGraphicsState()
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: output))
print(output)
