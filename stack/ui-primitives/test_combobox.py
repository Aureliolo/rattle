# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Run the combobox example in headless Chrome and use it with the mouse: an app that leaves the
component when the box loses the focus still gets the click on an option."""

import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import sys
import tempfile
import threading

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "ui-web"), str(HERE.parent)]
from build import build  # noqa: E402
from chrome import Chrome  # noqa: E402

PAGE = """<!doctype html>
<meta charset="utf-8">
<link rel="icon" href="data:,">
<main></main>
<script type="module">
    import {mount} from "./ui.js";
    const {instance} = await WebAssembly.instantiateStreaming(fetch("./combobox.wasm"));
    mount(document.querySelector("main"), instance.exports);
    window.ready = true;
</script>
"""

# The chosen option, whether the list is shown, the box's text and what has the focus.
STATE = """[chosen.textContent, document.getElementById("city-list").hidden ? "closed" : "open",
    document.getElementById("city").value, document.activeElement.id || document.activeElement.dataset.part
    || document.activeElement.localName].join(" ")"""


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".wasm": "application/wasm", ".js": "text/javascript"}

    def log_message(self, *args):
        pass


def run(site):
    build(HERE / "examples/combobox.rs", site / "combobox.wasm", extra=("ui-primitives",))
    shutil.copyfile(HERE.parent / "ui-web/src/ui.js", site / "ui.js")
    (site / "index.html").write_text(PAGE, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chrome = Chrome(site / "profile")

    def click(selector, want, what):
        x, y = chrome.evaluate(f"""(box => [box.x + box.width / 2, box.y + box.height / 2])(
            document.querySelector({selector!r}).getBoundingClientRect())""")
        for kind in ("mousePressed", "mouseReleased"):
            chrome.page("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
        chrome.wait(STATE, want, what)

    try:
        chrome.page("Page.navigate", {"url": f"http://127.0.0.1:{server.server_address[1]}/index.html"})
        chrome.wait("window.ready === true", True, "the app starts")
        click("#city", "none closed  city", "the box takes the focus")
        chrome.page("Input.insertText", {"text": "li"})
        chrome.wait(STATE, "none open li city", "typing opens the list")
        click("#city-option-2", "2 closed Lisbon city", "a click on an option chooses it")
        click("[data-part=button]", "2 open Lisbon city", "the button opens the list")
        click("#city-option-1", "2 open Lisbon city", "a click on a disabled option leaves all as it is")
        click("[data-part=button]", "2 closed Lisbon city", "the button closes the list again")
        click("[data-part=button]", "2 open Lisbon city", "and opens it")
        click("#outside", "2 closed Lisbon outside", "a click elsewhere leaves the box")
        print("ok options and the button are used with the mouse, and leaving still closes the list")
    finally:
        chrome.close()
        server.shutdown()


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        run(Path(work))


if __name__ == "__main__":
    main()
