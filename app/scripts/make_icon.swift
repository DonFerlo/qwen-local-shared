import AppKit
let size: CGFloat = 1024
let img = NSImage(size: NSSize(width: size, height: size))
img.lockFocus()
let rect = NSRect(x: 100, y: 100, width: 824, height: 824)
let path = NSBezierPath(roundedRect: rect, xRadius: 185, yRadius: 185)
NSGradient(colors: [NSColor(calibratedRed: 0.11, green: 0.11, blue: 0.14, alpha: 1),
                    NSColor(calibratedRed: 0.20, green: 0.17, blue: 0.30, alpha: 1)])!.draw(in: path, angle: -90)
// Soft glow
let glow = NSBezierPath(ovalIn: NSRect(x: 262, y: 262, width: 500, height: 500))
NSGradient(colors: [NSColor(calibratedRed: 0.55, green: 0.45, blue: 1.0, alpha: 0.55), .clear])!
    .draw(in: glow, relativeCenterPosition: .zero)
// Four-point sparkle
let c = NSPoint(x: 512, y: 512)
let s = NSBezierPath()
let r: CGFloat = 250, w: CGFloat = 62
s.move(to: NSPoint(x: c.x, y: c.y + r))
s.curve(to: NSPoint(x: c.x + r, y: c.y), controlPoint1: NSPoint(x: c.x + w, y: c.y + w), controlPoint2: NSPoint(x: c.x + w, y: c.y + w))
s.curve(to: NSPoint(x: c.x, y: c.y - r), controlPoint1: NSPoint(x: c.x + w, y: c.y - w), controlPoint2: NSPoint(x: c.x + w, y: c.y - w))
s.curve(to: NSPoint(x: c.x - r, y: c.y), controlPoint1: NSPoint(x: c.x - w, y: c.y - w), controlPoint2: NSPoint(x: c.x - w, y: c.y - w))
s.curve(to: NSPoint(x: c.x, y: c.y + r), controlPoint1: NSPoint(x: c.x - w, y: c.y + w), controlPoint2: NSPoint(x: c.x - w, y: c.y + w))
NSColor(calibratedWhite: 0.97, alpha: 1).setFill()
s.fill()
img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
