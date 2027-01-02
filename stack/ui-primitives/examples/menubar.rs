// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

// A menu bar in the browser, with the handlers an app gives its parts: each title's keys, clicks
// and leaving, and each item.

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
        "trigger" => &[("click", &click), ("keydown", &keys), ("focusout", "leave")],
        "item" => &[("click", &click)],
        _ => &[],
    };
    for (event, name) in handlers {
        copy = copy.attr(&format!("data-on-{event}"), name).unwrap();
    }
    Element::node(copy.with_children(node.children().iter().map(wired)).unwrap())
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
            ("key", Event::KeyDown { key }, Some(menu), _) => {
                let Some(key) = Key::from_name(key, false) else { return };
                let reply = app.0.key(Focus::Menu(menu), key);
                if reply.handled {
                    control.prevent_default();
                }
                reply
            }
            ("trigger", _, Some(menu), _) => app.0.click_menu(menu),
            ("item", _, Some(menu), Some(item)) => app.0.click_item(menu, item),
            ("leave", ..) => return app.0.leave(),
            _ => return,
        };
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
        Element::node(Node::new("div").unwrap().with_children([bar, chosen, outside]).unwrap())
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
