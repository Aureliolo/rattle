# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Run the combobox, select, menu and menu bar examples in headless Chrome and use them with the
mouse: an app that closes the list or menu when the focus leaves it still gets the click on what is
in it. The menu and the menu bar are used with the keyboard too: the focus goes where their replies say."""

import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "ui-web"), str(HERE.parent)]
from build import build  # noqa: E402
from chrome import Chrome  # noqa: E402

PAGE = """<!doctype html>
<meta charset="utf-8">
<link rel="icon" href="data:,">
<style>
    /* A bar is a row, and its menus lie over what follows. */
    [data-part="menubar"] { display: flex; gap: 4em; list-style: none; }
    [data-part="menubar"] [data-part="menu"] { position: absolute; }
</style>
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


def menus():
    """The chosen item, the menus that are shown and what has the focus."""
    return """[chosen.textContent, Array.from(document.querySelectorAll("[role=menu]"), menu => menu.hidden
        ? "" : menu.id).join("") || "closed", document.activeElement.id || document.activeElement.localName].join(" ")"""


class Quiet(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".wasm": "application/wasm", ".js": "text/javascript"}

    def log_message(self, *args):
        pass


def combobox(chrome, click, press, wait, mouse):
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


def select(chrome, click, press, wait, mouse):
    click("[data-part=trigger]", "none open Any size trigger", "a click opens the list")
    click("#size-option-2", "2 closed Large trigger", "a click on an option chooses it")
    click("[data-part=trigger]", "2 open Large trigger", "the box opens the list again")
    click("#size-option-1", "2 open Large trigger", "a click on a disabled option leaves all as it is")
    click("#outside", "2 closed Large outside", "a click elsewhere leaves the box")


def menu(chrome, click, press, wait, mouse):
    click("#file-button", "none file file-0", "a click opens the menu on its first item")
    click("#file-2", "2 closed file-button", "a click on an item chooses it")
    click("#file-button", "2 file file-0", "the button opens the menu again")
    click("#file-1", "2 file file-0", "a click on a disabled item leaves all as it is")
    # The button is marked so: where a button gets no focus as the mouse goes down, as in WebKit, the
    # menu would lose the focus, close, and open again with the click.
    mouse("mousePressed", "#file-button")
    wait("2 file file-0", "the mouse on the button leaves the focus on the item")
    mouse("mouseReleased", "#file-button")
    wait("2 closed file-button", "the button closes the menu")
    click("#file-button", "2 file file-0", "and opens it")
    click("#outside", "2 closed outside", "a click elsewhere leaves the menu")
    chrome.evaluate('document.getElementById("file-button").focus()')
    press("ArrowDown", "2 file file-0", "Down opens the menu on its first item")
    press("ArrowDown", "2 file file-2", "Down passes over the disabled item")
    press("ArrowUp", "2 file file-0", "Up goes back")
    press("Enter", "0 closed file-button", "Enter chooses and goes back to the button")
    press("ArrowUp", "0 file file-2", "Up opens on the last item")
    press("Escape", "0 closed file-button", "Escape closes")
    press("ArrowDown", "0 file file-0", "and Down opens again")
    press("Tab", "0 closed outside", "Tab leaves the menu and closes it")


def menubar(chrome, click, press, wait, mouse):
    file, edit = "edit-menu-0", "edit-menu-1"
    click(f"#{file}-button", f"none {file} {file}-0", "a click on a title opens its menu")
    click(f"#{file}-2", f"0.2 closed {file}-button", "a click on an item chooses it")
    click(f"#{file}-button", f"0.2 {file} {file}-0", "the title opens the menu again")
    click(f"#{file}-1", f"0.2 {file} {file}-0", "a click on a disabled item leaves all as it is")
    click(f"#{edit}-button", f"0.2 {edit} {edit}-0", "a click on the next title moves to its menu")
    click(f"#{edit}-1", f"1.1 closed {edit}-button", "and an item of that menu is chosen")
    click(f"#{edit}-button", f"1.1 {edit} {edit}-0", "the title opens its menu")
    click(f"#{edit}-button", f"1.1 closed {edit}-button", "and closes it")
    click(f"#{edit}-button", f"1.1 {edit} {edit}-0", "and opens it")
    click("#outside", "1.1 closed outside", "a click elsewhere leaves the bar")
    chrome.evaluate(f'document.getElementById("{edit}-button").focus()')
    press("ArrowLeft", f"1.1 closed {file}-button", "Left moves to the title before")
    press("ArrowDown", f"1.1 {file} {file}-0", "Down opens the menu on its first item")
    press("Enter", f"0.0 closed {file}-button", "Enter chooses and goes back to the title")
    press("ArrowDown", f"0.0 {file} {file}-0", "the menu opens again")
    press("ArrowDown", f"0.0 {file} {file}-1", "a disabled item of a bar takes the focus")
    press("ArrowRight", f"0.0 {edit} {edit}-0", "Right opens the next menu")
    press("ArrowDown", f"0.0 {edit} {edit}-1", "Down goes on")
    press("Enter", f"1.1 closed {edit}-button", "Enter chooses")
    press("ArrowDown", f"1.1 {edit} {edit}-0", "the menu opens again")
    press("Escape", f"1.1 closed {edit}-button", "Escape closes")
    press("ArrowDown", f"1.1 {edit} {edit}-0", "and Down opens again")
    press("Tab", "1.1 closed outside", "Tab leaves the bar and closes it")


# Each example: its page's steps, and the state they wait for.
EXAMPLES = {
    "combobox": (combobox, state("city", 'document.getElementById("city").value')),
    "select": (select, state("size", 'document.querySelector("[data-part=trigger]").textContent')),
    "menu": (menu, menus()),
    "menubar": (menubar, menus()),
}


def run(site, name):
    steps, shows = EXAMPLES[name]
    site.mkdir()
    build(HERE / f"examples/{name}.rs", site / f"{name}.wasm", extra=("ui-primitives",))
    shutil.copyfile(HERE.parent / "ui-web/src/ui.js", site / "ui.js")
    (site / "index.html").write_text(PAGE.replace("NAME", name), encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chrome = Chrome(site / "profile")

    def wait(want, what):
        chrome.wait(shows, want, f"{name}: {what}")
        # An app may answer a lost focus a moment later: what was shown has to stay.
        time.sleep(0.1)
        chrome.wait(shows, want, f"{name}: {what}, a moment later")

    def mouse(kind, selector):
        x, y = chrome.evaluate(f"""(box => [box.x + box.width / 2, box.y + box.height / 2])(
            document.querySelector({selector!r}).getBoundingClientRect())""")
        chrome.page("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})

    def click(selector, want, what):
        for kind in ("mousePressed", "mouseReleased"):
            mouse(kind, selector)
        wait(want, what)

    def press(key, want, what):
        code = {"Tab": 9, "Enter": 13, "Escape": 27, "ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40}
        event = {"key": key, "code": key, "windowsVirtualKeyCode": code[key]}
        # With its text, Enter also presses the button that has the focus, unless the app says no.
        text = {"text": "\r"} if key == "Enter" else {}
        chrome.page("Input.dispatchKeyEvent", {"type": "keyDown" if text else "rawKeyDown", **event, **text})
        chrome.page("Input.dispatchKeyEvent", {"type": "keyUp", **event})
        wait(want, what)

    try:
        chrome.page("Page.navigate", {"url": f"http://127.0.0.1:{server.server_address[1]}/index.html"})
        chrome.wait("window.ready === true", True, "the app starts")
        steps(chrome, click, press, wait, mouse)
        print(f"ok {name}: used with the mouse, and leaving still closes it")
    finally:
        chrome.close()
        server.shutdown()


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        for name in sys.argv[1:] or EXAMPLES:
            run(Path(work) / name, name)


if __name__ == "__main__":
    main()
