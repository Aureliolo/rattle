// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

// A menu bar in the browser, with the handlers an app gives its parts: the keys, clicks and leaving
// of each title and item. The app moves the focus where a reply says, and closes the menu when the
// focus is outside the bar.

use ui::element::{Element, Node};
use ui_primitives::{menubar::Focus, menubar::Menubar, Key};
use ui_state::events::{Control, Event};
use ui_state::runtime::{App, Outbox};

/// The view of the component, with a handler on each part that takes input.
fn wired(element: &Element) -> Element {
    let Element::Node(node) = element else { return element.clone() };
    let mut copy = Node::new(node.tag()).unwrap();
    if let Some(key) = node.key_of() {
        copy = copy.key(key);
    }
    let mut part = "";
    let mut id = "";
    for (name, value) in node.attrs() {
        copy = copy.attr(name, value).unwrap();
        match name.as_str() {
            "data-part" => part = value,
            "id" => id = value,
            _ => {}
        }
    }
    // An id is `edit-menu-1-button` for a title and `edit-menu-1-0` for an item.
    let place = id.strip_prefix("edit-menu-").unwrap_or_default().trim_end_matches("-button").replace('-', " ");
    let click = format!("{part} {place}");
    let keys = format!("key {place}");
    let handlers: &[(&str, &str)] = match part {
        "trigger" | "item" => &[("click", &click), ("keydown", &keys), ("focusout", "leave")],
        _ => &[],
    };
    for (event, name) in handlers {
        copy = copy.attr(&format!("data-on-{event}"), name).unwrap();
    }
    Element::node(copy.with_children(node.children().iter().map(wired)).unwrap())
}

/// Gives the element `id` the focus, once the view is patched.
fn focus(id: String) {
    let _ = ui_web::script::run("widget-focus", &format!("document.getElementById('{id}').focus();"));
}

/// Asks the page whether the focus is outside the bar, once it has settled: a focus event of
/// `ui-web` does not say where the focus goes. The answer comes back to `data-on-widget-left`.
const LEFT: &str = "await new Promise(done => setTimeout(done));
    return !document.querySelector('[role=menubar]').contains(document.activeElement);";

/// The id of what a reply gives the focus.
fn id_of(target: Focus) -> String {
    match target {
        Focus::Menu(menu) => format!("edit-menu-{menu}-button"),
        Focus::Item { menu, item } => format!("edit-menu-{menu}-{item}"),
    }
}

/// A row of two menus, and the menu and item last chosen.
struct Commands;

impl App for Commands {
    type State = (Menubar, String);
    type Msg = ();

    fn update(_: &mut Self::State, _: (), _: &mut Outbox<()>) {}

    fn on_event(app: &mut Self::State, name: &str, event: Event<'_>, control: &mut Control, _: &mut Outbox<()>) {
        let mut words = name.split(' ');
        let what = words.next().unwrap_or_default();
        let mut number = || words.next().and_then(|word| word.parse().ok());
        let reply = match (what, event, number(), number()) {
            ("key", Event::KeyDown { key }, Some(menu), item) => {
                let Some(key) = Key::from_name(key, false) else { return };
                let from = item.map_or(Focus::Menu(menu), |item| Focus::Item { menu, item });
                let reply = app.0.key(from, key);
                if reply.handled {
                    control.prevent_default();
                }
                reply
            }
            ("trigger", _, Some(menu), _) => app.0.click_menu(menu),
            ("item", _, Some(menu), Some(item)) => app.0.click_item(menu, item),
            ("leave", ..) => {
                let _ = ui_web::script::run("widget-left", LEFT);
                return;
            }
            ("left", Event::Custom { detail, .. }, ..) if detail == r#"{"result":true}"# => return app.0.leave(),
            _ => return,
        };
        if let Some(target) = reply.focus {
            focus(id_of(target));
        }
        if let Some((menu, item)) = reply.chose {
            app.1 = format!("{menu}.{item}");
        }
    }

    fn view(app: &Self::State) -> Element {
        let node = |tag: &str, id: &str| Node::new(tag).unwrap().attr("id", id).unwrap();
        let chosen = Element::node(node("output", "chosen").child(Element::text(&app.1)).unwrap());
        let outside = node("button", "outside").attr("type", "button").unwrap();
        let outside = Element::node(outside.child(Element::text("Elsewhere")).unwrap());
        let bar = wired(&app.0.view("Editor").unwrap());
        let page = Node::new("div").unwrap().attr("data-on-widget-left", "left").unwrap();
        Element::node(page.with_children([bar, chosen, outside]).unwrap())
    }

    fn message(_: &str) -> Option<()> {
        None
    }
}

/// Starts the app in the page.
#[unsafe(no_mangle)]
pub extern "C" fn ui_start() -> usize {
    let file: &[(&str, bool)] = &[("New", false), ("Print", true), ("Quit", false)];
    let edit: &[(&str, bool)] = &[("Cut", false), ("Copy", false)];
    ui_web::start::<Commands>((Menubar::new("edit", &[("File", file), ("Edit", edit)]), "none".to_owned()))
}
