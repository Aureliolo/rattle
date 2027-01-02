// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0
//
// ui.js on a page that is no browser's, where a form answers with its field of a name before its own
// member, as a browser's does: `form.parentNode` is then a field, and a walk up by it never ends.
// Each case runs in a process of its own with a time limit.
//
// Run: node stack/ui-web/test_dom.mjs
import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {copyFileSync, mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";

// Stands for `Node` and `Element`: what is here is what the browser itself answers.
class Page {
    static ELEMENT_NODE = 1;
    static TEXT_NODE = 3;
    #tag;
    #parent = null;
    #children = [];
    #attributes = new Map();
    constructor(tag) {
        this.#tag = tag;
        this.heard = new Map();
    }
    get nodeType() { return this.#tag === "#text" ? 3 : 1; }
    get localName() { return this.#tag; }
    get namespaceURI() { return null; }
    get parentNode() { return this.#parent; }
    get parentElement() { return this.#parent; }
    get childNodes() { return this.#children; }
    get firstChild() { return this.#children[0] ?? null; }
    get firstElementChild() { return this.#children[0] ?? null; }
    hasAttribute(name) { return this.#attributes.has(name); }
    getAttribute(name) { return this.#attributes.get(name) ?? null; }
    getAttributeNames() { return [...this.#attributes.keys()]; }
    setAttribute(name, value) { this.#attributes.set(name, String(value)); }
    removeAttribute(name) { this.#attributes.delete(name); }
    insertBefore(child, before) {
        if (child.#parent) child.#parent.#children.splice(child.#parent.#children.indexOf(child), 1);
        child.#parent = this;
        this.#children.splice(before ? this.#children.indexOf(before) : this.#children.length, 0, child);
        const name = child.#attributes.get("name");
        // A form's named property hides the member of the same name.
        if (this.#tag === "form" && name) Object.defineProperty(this, name, {value: child, configurable: true});
        return child;
    }
    appendChild(child) { return Page.prototype.insertBefore.call(this, child, null); }
    removeChild(child) {
        this.#children.splice(this.#children.indexOf(child), 1);
        child.#parent = null;
        return child;
    }
    replaceChild(child, old) {
        Page.prototype.insertBefore.call(this, child, old);
        return Page.prototype.removeChild.call(this, old);
    }
    replaceChildren(...children) {
        for (const child of [...this.#children]) Page.prototype.removeChild.call(this, child);
        for (const child of children) Page.prototype.appendChild.call(this, child);
    }
    contains(other) {
        for (let node = other; node; node = node.#parent) if (node === this) return true;
        return false;
    }
    getRootNode() { return {activeElement: null}; }
    querySelectorAll() { return this.#children.flatMap((child) => [child, ...Page.prototype.querySelectorAll.call(child)]); }
    addEventListener(type, listener) { this.heard.set(type, listener); }
    removeEventListener(type) { this.heard.delete(type); }
    dispatchEvent() {}
}
globalThis.Node = globalThis.Element = Page;

const NAMES = ["parentNode", "parentElement", "childNodes", "firstChild", "nodeType", "localName", "namespaceURI",
    "hasAttribute", "getAttribute", "getAttributeNames", "setAttribute", "removeAttribute", "appendChild",
    "insertBefore", "removeChild", "replaceChild", "contains", "getRootNode", "moveBefore"];
const fields = NAMES.map((name) => ["input", {name}, []]);
const form = (attributes) => ["form", {"data-on-click": "go", ...attributes}, [...fields, ["button", {}, []]]];

const document = {
    createElement: (tag) => new Page(tag),
    createTextNode: () => new Page("#text"),
    createDocumentFragment: () => new Page("#fragment"),
    addEventListener() {},
    removeEventListener() {},
};

// Mounts an app whose view is a `div` with `view` in it. `answers` are the patches of the clicks in turn.
async function mounted(view, answers = [], around = null) {
    const folder = mkdtempSync(join(tmpdir(), "ui-web-page-"));
    const module = join(folder, "ui.mjs");
    copyFileSync(fileURLToPath(new URL("src/ui.js", import.meta.url)), module);
    const {mount} = await import(pathToFileURL(module).href);
    rmSync(folder, {recursive: true, force: true});
    const memory = {buffer: new ArrayBuffer(1 << 16)};
    const write = (value) => {
        const bytes = new TextEncoder().encode(JSON.stringify(value));
        new Uint8Array(memory.buffer).set(bytes);
        return bytes.length;
    };
    // The child indices of each event that reached the app.
    const sent = [];
    const app = {
        memory,
        ui_bytes: () => 0,
        ui_start: () => write(["div", {}, [view]]),
        ui_event: () => {
            const words = new DataView(memory.buffer);
            sent.push(Array.from({length: words.getUint32(4, true)}, (_, i) => words.getUint32(8 + 4 * i, true)));
            return write([false, false, answers.shift() ?? []]);
        },
        ui_stop() {},
    };
    const host = new Page("main");
    host.ownerDocument = document;
    if (around) Page.prototype.appendChild.call(around, host);
    const stop = mount(host, app);
    const root = host.childNodes[0], shown = root.childNodes[0];
    return {host, sent, stop, shown, last: Page.prototype.querySelectorAll.call(shown).at(-1)};
}

const click = (host, target) =>
    host.heard.get("click")({type: "click", target, eventPhase: 3, bubbles: true, clientX: 1, clientY: 2});

const cases = {
    // Every patch, then a second click, and the unmount that walks the whole page.
    async events() {
        const patches = [["attrs", [0], {"data-on-click": "go", class: "on"}], ["insert", [0], 0, ["p", {}, ["x"]]],
            ["text", [0, 0, 0], "y"], ["move", [0], 0, 1], ["remove", [0], 1], ["replace", [0, 0], ["i", {}, []]]];
        const {host, sent, stop, shown, last} = await mounted(form({}), [patches]);
        click(host, last);
        click(host, last);
        assert.deepEqual(sent, [[0, NAMES.length], [0, NAMES.length]]);
        assert.equal(Page.prototype.getAttribute.call(shown, "class"), "on");
        stop();
    },
    // The mouse goes down in the form: with no part that keeps the focus, and with the form as one.
    async press() {
        for (const [attributes, kept] of [[{}, 0], [{"data-ui-keep-focus": ""}, 1]]) {
            const {host, stop, last} = await mounted(form(attributes));
            let prevented = 0;
            host.heard.get("mousedown")({type: "mousedown", target: last, preventDefault: () => prevented++});
            assert.equal(prevented, kept);
            stop();
        }
    },
    // The app is mounted inside a page's own form.
    async inside() {
        const around = new Page("form");
        const field = new Page("input");
        field.setAttribute("name", "parentNode");
        around.appendChild(field);
        const {host, sent, stop, last} = await mounted(form({}), [], around);
        click(host, last);
        assert.equal(sent.length, 1);
        stop();
    },
};

if (process.argv[2]) {
    await cases[process.argv[2]]();
} else {
    for (const name of Object.keys(cases)) {
        const ran = spawnSync(process.execPath, [fileURLToPath(import.meta.url), name], {encoding: "utf8", timeout: 20000});
        assert.equal(ran.signal, null, `${name}: still running after 20 s, a walk that never ends`);
        assert.equal(ran.status, 0, `${name}: ${ran.stderr}`);
        console.log("ok", name);
    }
}
