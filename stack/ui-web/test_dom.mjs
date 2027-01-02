// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0
//
// ui.js and hydrate.js on a page that is no browser's, where a form answers with its field of a name before its own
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
    #text = "";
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
    get ownerDocument() { return document; }
    get scrollTop() { return 12; }
    get scrollLeft() { return 3; }
    get nextSibling() { return this.#parent?.#children[this.#parent.#children.indexOf(this) + 1] ?? null; }
    get data() { return this.#text; }
    set data(text) { this.#text = String(text); }
    get firstChild() { return this.#children[0] ?? null; }
    get firstElementChild() { return this.#children[0] ?? null; }
    // What `hydrate.js` asks of a select and of a radio button. `data-edited` is the visitor's choice.
    get type() { return this.#attributes.get("type"); }
    get name() { return this.#attributes.get("name") ?? ""; }
    get value() { return this.#attributes.get("value") ?? ""; }
    get checked() { return this.#attributes.has("data-edited"); }
    set checked(on) { assert.equal(on, this.checked); }
    get defaultChecked() { return false; }
    get options() { return this.#attributes.has("data-edited") ? [{value: "", defaultSelected: false}] : []; }
    get selectedOptions() { return this.options; }
    get selectedIndex() { return this.options.length - 1; }
    hasAttribute(name) { return this.#attributes.has(name); }
    getAttribute(name) { return this.#attributes.get(name) ?? null; }
    getAttributeNames() { return [...this.#attributes.keys()]; }
    setAttribute(name, value) { this.#attributes.set(name, String(value)); }
    removeAttribute(name) { this.#attributes.delete(name); }
    insertBefore(child, before) {
        if (child.#tag === "#fragment") {
            for (const each of [...child.#children]) Page.prototype.insertBefore.call(this, each, before);
            return child;
        }
        if (child.#parent) child.#parent.#children.splice(child.#parent.#children.indexOf(child), 1);
        child.#parent = this;
        this.#children.splice(before ? this.#children.indexOf(before) : this.#children.length, 0, child);
        // A form's named property hides the member of the same name, for a field at any depth.
        for (const field of [child, ...Page.prototype.querySelectorAll.call(child)]) {
            const name = field.#attributes.get("name");
            for (let node = this; name && node; node = node.#parent) {
                if (node.#tag === "form") Object.defineProperty(node, name, {value: field, configurable: true});
            }
        }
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
    remove() { if (this.#parent) Page.prototype.removeChild.call(this.#parent, this); }
    replaceWith(other) { Page.prototype.replaceChild.call(this.#parent, other, this); }
    splitText(at) {
        const rest = document.createTextNode(this.#text.slice(at));
        this.#text = this.#text.slice(0, at);
        Page.prototype.insertBefore.call(this.#parent, rest, this.nextSibling);
        return rest;
    }
    // The tags of a selector, or every element.
    querySelectorAll(selector) {
        const tags = selector?.split(",").map((part) => part.trim().split("[")[0]);
        return this.#children.filter((child) => child.#tag !== "#text").flatMap((child) => [
            ...!tags || tags.includes(child.#tag) ? [child] : [],
            ...Page.prototype.querySelectorAll.call(child, selector)]);
    }
    addEventListener(type, listener) { this.heard.set(type, listener); }
    removeEventListener(type) { this.heard.delete(type); }
    dispatchEvent() {}
}
globalThis.Node = globalThis.Element = Page;

const NAMES = ["parentNode", "parentElement", "childNodes", "firstChild", "nodeType", "localName", "namespaceURI",
    "hasAttribute", "getAttribute", "getAttributeNames", "setAttribute", "removeAttribute", "appendChild",
    "insertBefore", "removeChild", "replaceChild", "contains", "getRootNode", "moveBefore", "ownerDocument",
    "nextSibling", "querySelectorAll", "remove", "replaceWith",
    "addEventListener", "removeEventListener", "replaceChildren", "firstElementChild",
    "scrollTop", "scrollLeft", "selectionStart", "selectionEnd", "value"];
const fields = NAMES.map((name) => ["input", {name}, []]);
const form = (attributes) => ["form", {"data-on-click": "go", ...attributes}, [...fields, ["button", {}, []]]];

const document = {
    createElement: (tag) => new Page(tag),
    createTextNode: (text = "") => Object.assign(new Page("#text"), {data: text}),
    createDocumentFragment: () => new Page("#fragment"),
    getSelection: () => "picked",
    addEventListener() {},
    removeEventListener() {},
};

// A copy of a module of src/ui.js or beside it, as a module of Node's.
async function loaded(file) {
    const folder = mkdtempSync(join(tmpdir(), "ui-web-page-"));
    const module = join(folder, "page.mjs");
    copyFileSync(fileURLToPath(new URL(file, import.meta.url)), module);
    const exports = await import(pathToFileURL(module).href);
    rmSync(folder, {recursive: true, force: true});
    return exports;
}

// Mounts an app whose view is a `div` with `view` in it. `answers` are the patches of the clicks in turn.
async function mounted(view, answers = [], around = null, tag = "main") {
    const {mount} = await loaded("src/ui.js");
    const memory = {buffer: new ArrayBuffer(1 << 16)};
    const write = (value) => {
        const bytes = new TextEncoder().encode(JSON.stringify(value));
        new Uint8Array(memory.buffer).set(bytes);
        return bytes.length;
    };
    // The child indices of each event that reached the app.
    const sent = [];
    // What `ui.js` packed for the last event after the kind and the path.
    const packed = {};
    const app = {
        memory,
        ui_bytes: () => 0,
        ui_start: () => write(["div", {}, [view]]),
        ui_event: () => {
            const words = new DataView(memory.buffer);
            sent.push(Array.from({length: words.getUint32(4, true)}, (_, i) => words.getUint32(8 + 4 * i, true)));
            packed.at = 8 + 4 * words.getUint32(4, true);
            packed.bytes = memory.buffer.slice(packed.at);
            return write([false, false, answers.shift() ?? []]);
        },
        ui_stop() {},
    };
    const host = new Page(tag);
    if (around) Page.prototype.appendChild.call(around, host);
    const stop = mount(host, app);
    const root = Reflect.get(Page.prototype, "childNodes", host)[0], shown = root.childNodes[0];
    return {host, sent, stop, shown, packed, last: Page.prototype.querySelectorAll.call(shown).at(-1)};
}

// Hydrates what a server sent, `sent`, into the view `tree` on a host of the tag `tag`.
async function hydrated(tag, sent, tree) {
    const {mount} = await loaded("src/ui.js");
    const {hydrate} = await loaded("hydrate.js");
    const page = (sent) => {
        if (typeof sent === "string") return document.createTextNode(sent);
        const node = new Page(sent[0]);
        for (const [name, value] of Object.entries(sent[1])) Page.prototype.setAttribute.call(node, name, value);
        for (const child of sent[2]) Page.prototype.appendChild.call(node, page(child));
        return node;
    };
    const host = new Page(tag);
    host.setAttribute("data-ui-state", "seed");
    for (const node of sent) Page.prototype.appendChild.call(host, page(node));
    const memory = {buffer: new ArrayBuffer(1 << 16)};
    const app = {
        memory,
        ui_bytes: () => 0,
        ui_seed: () => 1 << 12,
        ui_hydrate: () => {
            const bytes = new TextEncoder().encode(JSON.stringify(tree));
            new Uint8Array(memory.buffer).set(bytes);
            return bytes.length;
        },
        ui_stop() {},
    };
    const reports = [];
    const stop = mount(host, app, {hydrate, report: (path, why) => reports.push(why)});
    return {host, reports, stop};
}

// A page's tree in the form of a view's, to compare the two.
const own = (node, name) => Reflect.get(Page.prototype, name, node);
const shape = (node) => own(node, "nodeType") === 3 ? node.data : [own(node, "localName"),
    Object.fromEntries(own(node, "getAttributeNames").call(node).map((name) =>
        [name, own(node, "getAttribute").call(node, name)])),
    own(node, "childNodes").map(shape)];

const click = (host, target) =>
    host.heard.get("click")({type: "click", target, eventPhase: 3, bubbles: true, clientX: 1, clientY: 2});

const cases = {
    // Every patch, then a second click, and the unmount that walks the whole page.
    async events() {
        const patches = [["attrs", [0], {"data-on-click": "go", id: "gone"}], ["attrs", [0], {"data-on-click": "go", class: "on"}], ["insert", [0], 0, ["p", {}, ["x"]]],
            ["text", [0, 0, 0], "y"], ["move", [0], 0, 1], ["remove", [0], 1], ["replace", [0, 0], ["i", {}, []]]];
        const {host, sent, stop, shown, last} = await mounted(form({}), [patches]);
        click(host, last);
        click(host, last);
        assert.deepEqual(sent, [[0, NAMES.length], [0, NAMES.length]]);
        assert.equal(Page.prototype.getAttribute.call(shown, "class"), "on");
        stop();
        assert.equal(host.heard.size, 0, "a page without the app hears nothing");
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
    // The app is mounted onto a page's own form, which then answers with the app's fields.
    async onto() {
        const {host, sent, stop, last} = await mounted(form({"data-on-input": "go", "data-on-tap": "go"}), [], null, "form");
        click(host, last);
        // An edit: `ui.js` asks the host whether the field is still in it.
        host.heard.get("input")({type: "input", target: last, eventPhase: 3, bubbles: true});
        assert.equal(sent.length, 2);
        stop();
        assert.equal(host.heard.size, 0, "a form without the app hears nothing");
    },
    // A form's own selected text and scroll position, in a form whose fields are named like them.
    async reads() {
        const {host, stop, shown, packed} = await mounted(form({"data-on-scroll": "go", "data-on-select": "go", "data-on-reset": "go"}));
        const read = (type) => {
            host.heard.get(type)({type, target: shown, eventPhase: 1, bubbles: false});
            const view = new DataView(packed.bytes);
            const numbers = Array.from({length: view.getUint32(0, true)}, (_, i) => view.getFloat64(8 + 8 * i, true));
            let at = 8 + 8 * numbers.length;
            const texts = Array.from({length: view.getUint32(4, true)}, () => {
                const length = view.getUint32(at, true);
                at += 4 + length;
                return new TextDecoder().decode(new Uint8Array(packed.bytes, at - length, length));
            });
            return [numbers, texts];
        };
        assert.deepEqual(read("scroll"), [[12, 3], []]);
        assert.deepEqual(read("select"), [[0, 6], ["picked"]]);
        // A browser answers `form.files` with a list, if two fields have that name.
        Object.defineProperty(shown, "files", {value: [{size: 20, name: "files", type: "checkbox"}]});
        assert.deepEqual(read("reset"), [[], [""]]);
        stop();
    },
    // A server's page with such a form hydrates: one that is what the view says, and one where
    // each repair is made in or beside the form.
    async server() {
        const button = ["button", {}, ["", "go"]];
        const chosen = {"data-ui-field": "", "data-edited": ""};
        const picks = [["select", chosen, []], ["input", {type: "radio", ...chosen}, []]];
        const controls = [...fields, ...picks];
        const view = (inside) => ["div", {}, [["form", {id: "f"}, [...controls, ...inside]]]];
        const text = ["", "a", "b"], joined = "ab";
        const p = ["p", {}, ["a", "b"]];
        const tree = view([...text, p, button]);
        const repairs = [
            [view([joined, ["p", {}, ["ab"]], ["button", {}, ["go"]]]), []],
            [view([joined, ["hr", {}, []], ["p", {class: "x"}, ["ab"]], button]), ["extra child", "different attributes"]],
            [view([joined, button]), ["missing child"]],
            [view([joined, ["i", {}, []], ["s", {}, []]]), ["different node", "different node"]],
            [view([joined, ["p", {}, ["cd"]], button, ["hr", {}, []]]), ["different text", "missing child", "extra child"]],
            [["div", {}, [["form", {id: "g"}, controls], tree[2][0]]], ["extra child"]],
            [["div", {}, [["form", {id: "g"}, controls]]], ["different node"]],
            [["div", {}, [tree[2][0], ["form", {id: "g"}, controls]]], ["extra child"]],
        ];
        for (const tag of ["main", "form"]) {
            for (const [sent, why] of repairs) {
                const {host, reports, stop} = await hydrated(tag, [sent], tree);
                assert.deepEqual(shape(host)[2], [tree]);
                assert.deepEqual(reports, why);
                stop();
            }
        }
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
