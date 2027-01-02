# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Run the camera example in headless Chrome, with its own test devices: a photo or a recording that the
browser cannot make is answered with NotNow."""

import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import sys
import tempfile
import threading

from build import HERE, build

sys.path.insert(0, str(HERE.parent))
from chrome import Chrome  # noqa: E402

PAGE = """<!doctype html>
<meta charset="utf-8">
<link rel="icon" href="data:,">
<main></main>
<script type="module">
    import {mount} from "./ui.js";
    const {instance} = await WebAssembly.instantiateStreaming(fetch("./camera.wasm"));
    mount(document.querySelector("main"), instance.exports);
    window.ready = true;
</script>
"""


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".wasm": "application/wasm", ".js": "text/javascript"}

    def log_message(self, *args):
        pass


# What the app has heard: how many answers, and the last one.
HEARD = "(log => [log.length, log.at(-1)].join(' '))(document.getElementById('log').textContent.split('|'))"


def run(site):
    build(HERE / "examples/camera.rs", site / "camera.wasm")
    shutil.copyfile(HERE / "src/ui.js", site / "ui.js")
    (site / "index.html").write_text(PAGE, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chrome = Chrome(site / "profile", flags=("--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"))
    answers = 0

    def click(name, answer):
        nonlocal answers
        answers += 1
        chrome.evaluate(f"document.getElementById('{name}').click()")
        chrome.wait(HEARD, f"{answers} {answer}", f"{name} is answered")

    try:
        chrome.page("Page.navigate", {"url": f"http://127.0.0.1:{server.server_address[1]}/index.html"})
        chrome.wait("window.ready === true", True, "the app starts")
        chrome.evaluate("document.getElementById('show').click()")
        click("both", "Open { camera: true, microphone: true }")
        click("photo", "Photo 640 480")
        chrome.evaluate("HTMLCanvasElement.prototype.toDataURL = () => { throw new Error('refused') }")
        click("photo", "NotNow")
        chrome.evaluate("HTMLCanvasElement.prototype.toDataURL = () => 'data:,'")
        click("photo", "NotNow")
        chrome.evaluate("window.MediaRecorder = class { constructor() { throw new Error('refused') } }")
        click("record", "NotNow")
        click("close", "Closed")
        print("ok a photo or a recording that the browser refuses is answered")
    finally:
        chrome.close()
        server.shutdown()


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        run(Path(work))


if __name__ == "__main__":
    main()
