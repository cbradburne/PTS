// Run a script in WebKit, Safari's engine, off screen, in a page that opens another.
//
//   swift tools/wkpages.swift URL SCRIPT.js [PICTURES]
//
// Loads URL (a server on this computer: modules do not load from a file), gives each
// window the page opens a WKWebView of its own, and runs SCRIPT.js in the page as the
// body of an async function: `await` works, and what it returns is printed as JSON.
// With a folder for PICTURES, `await shot('name')` writes one of each window there:
// name-0.png the page, name-1.png the first window it opened.
//
// Nothing is put on screen.  requestAnimationFrame would never fire then, so here it
// calls back at once; and WebKit slows such a page's timers to one a second, so each
// window's __timers lists what it gave setInterval, [function, ms], for the script to
// call itself.  Uncaught errors are collected in each window's __errors.
//
// Used by tools/test_multicam_windows.py.  tools/wkshot.swift is the simpler one, for a
// single page from a file.
//
// A script that sets window.__at as it goes is told where it was, should it time out.
//
// Exit status: 0 done, 1 bad arguments, 2 timed out, 3 the script threw.

import Cocoa
import WebKit

func fail(_ code: Int32, _ what: String) -> Never {
    FileHandle.standardError.write((what + "\n").data(using: .utf8)!)
    exit(code)
}
let args = CommandLine.arguments
guard args.count >= 3, let start = URL(string: args[1]) else { fail(1, "usage: wkpages URL SCRIPT.js [PICTURES]") }
let script = (try? String(contentsOfFile: args[2], encoding: .utf8)) ?? "throw new Error('no script')"
let pictures = args.count > 3 ? args[3] : ""

final class Pages: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandlerWithReply {
    var views: [WKWebView] = [], windows: [NSWindow] = [], started = false

    func add(_ cfg: WKWebViewConfiguration, _ w: CGFloat, _ h: CGFloat) -> WKWebView {
        let v = WKWebView(frame: NSRect(x: 0, y: 0, width: w, height: h), configuration: cfg)
        v.navigationDelegate = self
        v.uiDelegate = self
        let win = NSWindow(contentRect: v.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        win.contentView = v
        views.append(v)
        windows.append(win)
        return v
    }

    func webView(_ v: WKWebView, createWebViewWith cfg: WKWebViewConfiguration,
                 for _: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        add(cfg, CGFloat(truncating: windowFeatures.width ?? 1440), CGFloat(truncating: windowFeatures.height ?? 900))
    }

    func webView(_ v: WKWebView, didFinish _: WKNavigation!) {
        if started || v !== views[0] { return }
        started = true
        v.callAsyncJavaScript("const out = await (async () => {" + script + "\n})(); return JSON.stringify(out);",
                              arguments: [:], in: nil, in: .page) { r in
            switch r {
            case .success(let s): print(s as? String ?? "null"); exit(0)
            case .failure(let e): fail(3, "the script threw: \(e)")
            }
        }
    }

    func userContentController(_: WKUserContentController, didReceive m: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard !pictures.isEmpty, let name = m.body as? String else { replyHandler(false, nil); return }
        var left = views.count
        for (i, v) in views.enumerated() {
            v.takeSnapshot(with: WKSnapshotConfiguration()) { img, _ in
                if let tiff = img?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
                   let png = rep.representation(using: .png, properties: [:]) {
                    try? png.write(to: URL(fileURLWithPath: "\(pictures)/\(name)-\(i).png"))
                }
                left -= 1
                if left == 0 { replyHandler(true, nil) }
            }
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)            // no Dock icon, nothing on screen
let pages = Pages()
let cfg = WKWebViewConfiguration()
cfg.websiteDataStore = .nonPersistent()          // the pages' localStorage dies with them
cfg.preferences.javaScriptCanOpenWindowsAutomatically = true
cfg.userContentController.addScriptMessageHandler(pages, contentWorld: .page, name: "shot")
cfg.userContentController.addUserScript(WKUserScript(source: """
    { const c = new MessageChannel(), due = [], every = window.setInterval;
      c.port1.onmessage = () => due.splice(0).forEach(f => f(performance.now()));
      window.requestAnimationFrame = f => { due.push(f); c.port2.postMessage(0); return 0; };
      window.__timers = [];
      window.setInterval = (f, ms) => { window.__timers.push([f, ms]); return every(f, ms); }; }
    window.shot = name => window.webkit.messageHandlers.shot.postMessage(name);
    window.__errors = [];
    window.addEventListener('error', e => window.__errors.push(String(e.message) + ' @' + e.lineno));
    window.addEventListener('unhandledrejection', e => window.__errors.push('rejected: ' + e.reason));
    """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
pages.add(cfg, 900, 900).load(URLRequest(url: start))
DispatchQueue.main.asyncAfter(deadline: .now() + 50) {
    pages.views[0].evaluateJavaScript("String(window.__at)") { r, _ in fail(2, "timed out, at: \(r as? String ?? "?")") }
}
app.run()
