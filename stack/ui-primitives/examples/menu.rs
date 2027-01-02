// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

// A menu button in the browser, with the handlers an app gives its parts: the keys, clicks and
// leaving of the button and of each item. The app moves the focus where a reply says. A focus outside
// the menu closes it without choosing, as Escape does.

use ui::element::{Element, Node};
use ui_primitives::{menu::Menu, Key, Target};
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
    let item = format!("pick-{}", id.rsplit('-').next().unwrap_or_default());
    let handlers: &[(&str, &str)] = match part {
        "trigger" => &[("click", "button"), ("keydown", "key"), ("focusout", "leave")],
        "item" => &[("click", &item), ("keydown", "key"), ("focusout", "leave")],
        _ => &[],
    };
    // Safari gives a button no focus as the mouse goes down: the open menu would lose it, close, and
    // the click would open it again.
    if part == "trigger" {
        copy = copy.attr("data-ui-keep-focus", "").unwrap();
    }
    for (event, name) in handlers {
        copy = copy.attr(&format!("data-on-{event}"), name).unwrap();
    }
    Element::node(copy.with_children(node.children().iter().map(wired)).unwrap())
}

/// Gives the element `id` the focus, once the view is patched.
fn focus(id: String) {
    let _ = ui_web::script::run("widget-focus", &format!("document.getElementById('{id}').focus();"));
}

/// Asks the page whether the focus is outside the menu, once it has settled: a focus event of
/// `ui-web` does not say where the focus goes. The answer comes back to `data-on-widget-left`.
const LEFT: &str = "await new Promise(done => setTimeout(done));
    return !document.getElementById('file-button').parentElement.contains(document.activeElement);";

/// A button over a menu of actions, and the number of the one last chosen.
struct Actions;

impl App for Actions {
    type State = (Menu, String);
    type Msg = ();

    fn update(_: &mut Self::State, _: (), _: &mut Outbox<()>) {}

    fn on_event(app: &mut Self::State, name: &str, event: Event<'_>, control: &mut Control, _: &mut Outbox<()>) {
        let reply = match (name, event) {
            ("key", Event::KeyDown { key }) => {
                let Some(key) = Key::from_name(key, false) else { return };
                let reply = app.0.key(key);
                if reply.focus.is_some() {
                    control.prevent_default();
                }
                reply
            }
            ("button", _) => app.0.toggle(),
            ("leave", _) => {
                let _ = ui_web::script::run("widget-left", LEFT);
                return;
            }
            // `Escape` would give the focus back to the button, and it is elsewhere by now.
            ("left", Event::Custom { detail, .. }) if detail == r#"{"result":true}"# && app.0.is_open() => {
                app.0.key(Key::Escape);
                return;
            }
            _ => match name.strip_prefix("pick-").map(str::parse) {
                Some(Ok(item)) => app.0.click(item),
                _ => return,
            },
        };
        match reply.focus {
            Some(Target::Trigger) => focus("file-button".to_owned()),
            Some(Target::Item(item)) => focus(format!("file-{item}")),
            None => {}
        }
        if let Some(item) = reply.chose {
            app.1 = item.to_string();
        }
    }

    fn view(app: &Self::State) -> Element {
        let node = |tag: &str, id: &str| Node::new(tag).unwrap().attr("id", id).unwrap();
        let chosen = Element::node(node("output", "chosen").child(Element::text(&app.1)).unwrap());
        let outside = node("button", "outside").attr("type", "button").unwrap();
        let outside = Element::node(outside.child(Element::text("Elsewhere")).unwrap());
        let menu = wired(&app.0.view("File").unwrap());
        let page = Node::new("div").unwrap().attr("data-on-widget-left", "left").unwrap();
        Element::node(page.with_children([menu, chosen, outside]).unwrap())
    }

    fn message(_: &str) -> Option<()> {
        None
    }
}

/// Starts the app in the page.
#[unsafe(no_mangle)]
pub extern "C" fn ui_start() -> usize {
    let items = [("New", false), ("Print", true), ("Quit", false)];
    ui_web::start::<Actions>((Menu::new("file", &items), "none".to_owned()))
}
