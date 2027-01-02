// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

// A drop-down with search in the browser, with the handlers an app gives its parts: the box's
// text, keys and leaving, the button, and each option.

use ui::element::{Element, Node};
use ui_primitives::{combobox::Combobox, Key};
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
    let pick = format!("pick-{}", id.rsplit('-').next().unwrap_or_default());
    let handlers: &[(&str, &str)] = match part {
        "trigger" => &[("input", "typed"), ("keydown", "key"), ("focusout", "leave")],
        "button" => &[("click", "button")],
        "option" => &[("click", &pick)],
        _ => &[],
    };
    for (event, name) in handlers {
        copy = copy.attr(&format!("data-on-{event}"), name).unwrap();
    }
    Element::node(copy.with_children(node.children().iter().map(wired)).unwrap())
}

/// A box for choosing a city.
struct Picker;

impl App for Picker {
    type State = Combobox;
    type Msg = ();

    fn update(_: &mut Combobox, _: (), _: &mut Outbox<()>) {}

    fn on_event(cities: &mut Combobox, name: &str, event: Event<'_>, control: &mut Control, _: &mut Outbox<()>) {
        match (name, event) {
            ("typed", Event::Input { value }) => cities.type_text(value),
            ("key", Event::KeyDown { key }) => {
                let Some(key) = Key::from_name(key, false) else { return };
                if cities.key(key).focus.is_some() {
                    control.prevent_default();
                }
            }
            ("leave", _) => cities.leave(),
            // A click on the button leaves the focus where it was, so the app gives it to the box.
            ("button", _) => {
                if cities.click_button().focus.is_some() {
                    let _ = ui_web::script::run("box", "document.getElementById('city').focus();");
                }
            }
            _ => {
                if let Some(Ok(option)) = name.strip_prefix("pick-").map(str::parse) {
                    cities.click(option);
                }
            }
        }
    }

    fn view(cities: &Combobox) -> Element {
        let node = |tag: &str, id: &str| Node::new(tag).unwrap().attr("id", id).unwrap();
        let chosen = cities.chosen().map_or("none".to_owned(), |at| at.to_string());
        let chosen = Element::node(node("output", "chosen").child(Element::text(&chosen)).unwrap());
        let outside = node("button", "outside").attr("type", "button").unwrap();
        let outside = Element::node(outside.child(Element::text("Elsewhere")).unwrap());
        let picker = wired(&cities.view("City", "Any city", "No city found").unwrap());
        Element::node(Node::new("div").unwrap().with_children([picker, chosen, outside]).unwrap())
    }

    fn message(_: &str) -> Option<()> {
        None
    }
}

/// Starts the app in the page.
#[unsafe(no_mangle)]
pub extern "C" fn ui_start() -> usize {
    let cities = [("Bergen", false), ("Berlin", true), ("Lisbon", false), ("Aberdeen", false)];
    ui_web::start::<Picker>(Combobox::new("city", &cities))
}
