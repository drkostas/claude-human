// sckshot takes one screenshot through ScreenCaptureKit.
//
// Usage: sckshot --out <path> [--window <CGWindowID> [--with <CGWindowID>]...] [--max-width <N>]
//
// --with adds a window drawn by a helper of the same application (a menu or a sheet that another
// process owns) to the picture of --window. The picture is then the display cropped to --window's
// rectangle, through a filter that holds only --window and the --with windows, so no other
// application's window can show in it, whatever lies on top. A --with window that is gone by the
// time of the capture (a menu that closed) is left out.
//
// The output format follows the --out extension (.jpg or .jpeg gives JPEG at quality 0.7, anything
// else gives PNG). --max-width scales the image down to that width, keeping the aspect ratio. Without it,
// or with --max-width 0, the picture has the screen's real pixels (on a Retina screen, more than the
// window's or display's size in points).
// On success it prints "OK <width>x<height>" and exits 0. On failure it prints the reason to stderr
// and exits 1. It gives up after 15 seconds.
//
// ScreenCaptureKit is the capture path on recent macOS that is not throttled (the older
// CGWindowListCreateImage call is rate limited there), and its async completion does not fire
// through PyObjC, which is why this is a small compiled tool. It scales and encodes the image
// itself, because a process started by launchd can have a broken CoreGraphics and ImageIO pipeline
// (blank frames, invalid JPEG files) while a GUI-session app like this one encodes correctly. The
// caller only has to run it and read the file.
import ScreenCaptureKit
import AppKit
import Foundation

func die(_ m: String) -> Never {
    FileHandle.standardError.write((m + "\n").data(using: .utf8)!)
    exit(1)
}

func scaled(_ img: CGImage, toWidth maxW: Int) -> CGImage {
    guard maxW > 0, img.width > maxW else { return img }
    let nw = maxW
    let nh = max(1, Int(Double(img.height) * Double(maxW) / Double(img.width)))
    let cs = CGColorSpaceCreateDeviceRGB()
    guard let ctx = CGContext(data: nil, width: nw, height: nh, bitsPerComponent: 8,
                              bytesPerRow: 0, space: cs,
                              bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue) else { return img }
    ctx.interpolationQuality = .medium
    ctx.draw(img, in: CGRect(x: 0, y: 0, width: nw, height: nh))
    return ctx.makeImage() ?? img
}

@main
struct SckShot {
    static func main() {
        var windowID: CGWindowID? = nil
        var withIDs: [CGWindowID] = []
        var out = "sckshot.png"
        var maxWidth = 0
        var i = 1
        let argv = CommandLine.arguments
        while i < argv.count {
            switch argv[i] {
            case "--window":    i += 1; if i < argv.count { windowID = CGWindowID(UInt32(argv[i]) ?? 0) }
            case "--with":      i += 1; if i < argv.count, let v = UInt32(argv[i]) { withIDs.append(CGWindowID(v)) }
            case "--out":       i += 1; if i < argv.count { out = argv[i] }
            case "--max-width": i += 1; if i < argv.count { maxWidth = Int(argv[i]) ?? 0 }
            case "--help", "-h":
                print("usage: sckshot --out <path> [--window <CGWindowID> [--with <CGWindowID>]...] [--max-width <N>]")
                exit(0)
            default: break
            }
            i += 1
        }
        if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }

        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { die("timeout") }

        Task {
            do {
                let content = try await SCShareableContent.current
                let cfg = SCStreamConfiguration()
                let filter: SCContentFilter
                let size: CGSize  // in points, as window and display sizes are given
                if let wid = windowID {
                    guard let win = content.windows.first(where: { $0.windowID == wid }) else {
                        die("window \(wid) not found")
                    }
                    size = win.frame.size
                    let extra = content.windows.filter { withIDs.contains($0.windowID) && $0.windowID != wid }
                    if !extra.isEmpty {
                        // the display, holding only this window and its helpers' windows, cropped
                        // to this window: SCWindow and SCDisplay frames are both global points with
                        // the origin at the top left, and sourceRect is relative to the display
                        guard let disp = content.displays.first(where: { $0.frame.intersects(win.frame) })
                                ?? content.displays.first else { die("no display") }
                        cfg.sourceRect = CGRect(x: win.frame.minX - disp.frame.minX,
                                                y: win.frame.minY - disp.frame.minY,
                                                width: win.frame.width, height: win.frame.height)
                        cfg.showsCursor = false
                        filter = SCContentFilter(display: disp, including: [win] + extra)
                    } else {
                        // without this the window's shadow is captured too, and window and shadow
                        // are scaled into the window's size: the window filled about 95% of the
                        // picture, with blank margins, so a point read from it was off by that much
                        if #available(macOS 14.0, *) { cfg.ignoreShadowsSingleWindow = true }
                        // desktopIndependentWindow captures only that window, wherever it is
                        filter = SCContentFilter(desktopIndependentWindow: win)
                    }
                } else {
                    guard let disp = content.displays.first else { die("no display") }
                    size = CGSize(width: disp.width, height: disp.height)
                    filter = SCContentFilter(display: disp, excludingWindows: [])
                }
                if maxWidth == 0 {
                    // real pixels: points times the filter's scale (2 on a Retina screen)
                    let scale = Double(filter.pointPixelScale)
                    cfg.width  = max(1, Int((Double(size.width) * scale).rounded()))
                    cfg.height = max(1, Int((Double(size.height) * scale).rounded()))
                    cfg.captureResolution = .best
                } else {
                    cfg.width  = max(1, Int(size.width))
                    cfg.height = max(1, Int(size.height))
                }
                let raw = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
                let image = scaled(raw, toWidth: maxWidth)
                let rep = NSBitmapImageRep(cgImage: image)
                let lower = out.lowercased()
                let isJpeg = lower.hasSuffix(".jpg") || lower.hasSuffix(".jpeg")
                let data = isJpeg
                    ? rep.representation(using: .jpeg, properties: [.compressionFactor: 0.7])
                    : rep.representation(using: .png, properties: [:])
                guard let bytes = data else { die("encode failed") }
                try bytes.write(to: URL(fileURLWithPath: out))
                print("OK \(image.width)x\(image.height)")
                exit(0)
            } catch {
                die("capture: \(error)")
            }
        }
        app.run()
    }
}
