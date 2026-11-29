// Source SVG deliberately uses only filled rect, polygonal path, and circle.
// Render deterministically using macOS frameworks; no third-party graphics tools.
import AppKit
import Foundation

final class Renderer: NSObject, XMLParserDelegate {
    let context: CGContext
    init(_ context: CGContext) { self.context = context }
    func parser(_ parser: XMLParser, didStartElement element: String,
                namespaceURI: String?, qualifiedName: String?, attributes a: [String: String]) {
        guard let fill = a["fill"], let rgb = UInt32(fill.dropFirst(), radix: 16) else { return }
        context.setFillColor(CGColor(red: CGFloat((rgb >> 16) & 255) / 255,
                                    green: CGFloat((rgb >> 8) & 255) / 255,
                                    blue: CGFloat(rgb & 255) / 255, alpha: 1))
        func n(_ key: String) -> CGFloat { CGFloat(Double(a[key] ?? "0") ?? 0) }
        switch element {
        case "rect":
            let rect = CGRect(x: n("x"), y: n("y"), width: n("width"), height: n("height"))
            context.addPath(CGPath(roundedRect: rect, cornerWidth: n("rx"), cornerHeight: n("rx"), transform: nil))
        case "circle":
            context.addEllipse(in: CGRect(x: n("cx") - n("r"), y: n("cy") - n("r"), width: n("r") * 2, height: n("r") * 2))
        case "path":
            let parts = (a["d"] ?? "").split(separator: " ").map(String.init)
            let path = CGMutablePath()
            var i = 0
            while i < parts.count {
                let command = parts[i]; i += 1
                if command == "Z" { path.closeSubpath(); continue }
                guard i + 1 < parts.count, let x = Double(parts[i]), let y = Double(parts[i + 1]) else { fatalError("Invalid SVG path") }
                let point = CGPoint(x: x, y: y)
                if command == "M" { path.move(to: point) }
                else if command == "L" { path.addLine(to: point) }
                else { fatalError("Unsupported SVG command") }
                i += 2
            }
            context.addPath(path)
        default: return
        }
        context.fillPath()
    }
}
let arguments = CommandLine.arguments
precondition(arguments.count == 4, "render.swift SOURCE.svg OUTPUT.png SIZE")
let size = Int(arguments[3])!
let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
    colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
let graphics = NSGraphicsContext(bitmapImageRep: bitmap)!
let context = graphics.cgContext
context.translateBy(x: 0, y: CGFloat(size))
context.scaleBy(x: CGFloat(size) / 1024, y: -CGFloat(size) / 1024)
let renderer = Renderer(context)
let parser = XMLParser(contentsOf: URL(fileURLWithPath: arguments[1]))!
parser.delegate = renderer
precondition(parser.parse(), "SVG parse failed")
try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: arguments[2]))
