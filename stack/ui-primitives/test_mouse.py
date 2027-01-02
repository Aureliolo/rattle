# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Run the combobox and select examples in headless Chrome and use them with the mouse: an app that
closes the list when the box loses the focus still gets the click on an option."""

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
    const {instance} = await WebAssembly.instantiateStreaming(fetch("./NAME.wasm"));
    mount(document.querySelector("main"), instance.exports);
    window.ready = true;
</script>
"""

def state(box, shown):
    """The chosen option, whether the list is shown, what `shown` reads of the box and what has the focus."""
    return f"""[chosen.textContent, document.getElementById("{box}-list").hidden ? "closed" : "open",
        {shown}, document.activeElement.id || document.activeElement.dataset.part
        || document.activeElement.localName].join(" ")"""


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".wasm": "application/wasm", ".js": "text/javascript"}

    def log_message(self, *args):
        pass


def combobox(chrome, click, wait):
    click("[data-part=button]", "none open  city", "the button first: the box takes the focus")
    click("#outside", "none closed  outside", "and a click elsewhere leaves it")
    click("#city", "none closed  city", "the box takes the focus")
    chrome.page("Input.insertText", {"text": "li"})
    wait("none open li city", "typing opens the list")
    click("#city-option-2", "2 closed Lisbon city", "a click on an option chooses it")
    click("[data-part=button]", "2 open Lisbon city", "the button opens the list")
    click("#city-option-1", "2 open Lisbon city", "a click on a disabled option leaves all as it is")
    click("[data-part=button]", "2 closed Lisbon city", "the button closes the list again")
    click("[data-part=button]", "2 open Lisbon city", "and opens it")
    click("#outside", "2 closed Lisbon outside", "a click elsewhere leaves the box")


def select(chrome, click, wait):
    click("[data-part=trigger]", "none open Any size trigger", "a click opens the list")
    click("#size-option-2", "2 closed Large trigger", "a click on an option chooses it")
    click("[data-part=trigger]", "2 open Large trigger", "the box opens the list again")
    click("#size-option-1", "2 open Large trigger", "a click on a disabled option leaves all as it is")
    click("#outside", "2 closed Large outside", "a click elsewhere leaves the box")


# Each example: its page's steps, and what of the box the state shows.
EXAMPLES = {
    "combobox": (combobox, "city", 'document.getElementById("city").value'),
    "select": (select, "size", 'document.querySelector("[data-part=trigger]").textContent'),
}


def run(site, name):
    steps, box, shown = EXAMPLES[name]
    site.mkdir()
    build(HERE / f"examples/{name}.rs", site / f"{name}.wasm", extra=("ui-primitives",))
    shutil.copyfile(HERE.parent / "ui-web/src/ui.js", site / "ui.js")
    (site / "index.html").write_text(PAGE.replace("NAME", name), encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chrome = Chrome(site / "profile")

    def wait(want, what):
        chrome.wait(state(box, shown), want, f"{name}: {what}")

    def click(selector, want, what):
        x, y = chrome.evaluate(f"""(box => [box.x + box.width / 2, box.y + box.height / 2])(
            document.querySelector({selector!r}).getBoundingClientRect())""")
        for kind in ("mousePressed", "mouseReleased"):
            chrome.page("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
        wait(want, what)

    try:
        chrome.page("Page.navigate", {"url": f"http://127.0.0.1:{server.server_address[1]}/index.html"})
        chrome.wait("window.ready === true", True, "the app starts")
        steps(chrome, click, wait)
        print(f"ok {name}: used with the mouse, and leaving still closes the list")
    finally:
        chrome.close()
        server.shutdown()


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        for name in sys.argv[1:] or EXAMPLES:
            run(Path(work) / name, name)


if __name__ == "__main__":
    main()
