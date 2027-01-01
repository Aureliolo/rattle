# ui-primitives

<!-- Parts of this file: Copyright 2026 Open Rattle contributors, Apache-2.0. -->

Accessible primitive components for the Rattle UI library, tracked in [#35](https://github.com/rattle-foundation/rattle/issues/35). It builds on [`ui`](../ui/README.md).

Each component is a plain state value with a `key` method for the keyboard and a view that builds an element tree with the roles, states and relations a screen reader needs. There is no styling: every part carries `data-part` (what it is), and some also carry `data-state` (`open`, `closed`, `on`, `off`, `active` ...), for any stylesheet to hook. The views are element trees, so every renderer shows them.

Moving focus belongs to the renderer. What a `key` method returns depends on the component:

- Menu, tabs, accordion, popover, select, combobox and tooltip return a `Reply`. It says where focus goes (`Target::Trigger` or `Target::Item(n)`), if anywhere, and what was chosen, if anything.
- The dialog returns where focus goes as a path in the element tree (`ui::diff::Path`), if anywhere.
- The switch and the slider return a `bool`: whether the value changed.
- Toasts return the id of the toast that the key closed, if any.

| File | Owns |
|---|---|
| [`src/dialog.rs`](src/dialog.rs) | A modal dialog: Tab and Shift+Tab stay inside, Escape closes, focus goes back to the opener |
| [`src/popover.rs`](src/popover.rs) | A button and a panel; Escape or a click outside closes it |
| [`src/menu.rs`](src/menu.rs) | A menu button: arrows go round the items, Home/End, typeahead, Enter chooses, Escape and Tab close, even with every item disabled |
| [`src/tabs.rs`](src/tabs.rs) | Tabs: Left/Right select and go round, only the selected tab takes Tab, other panels hidden |
| [`src/accordion.rs`](src/accordion.rs) | Headings with buttons that show or hide named regions, one or several open |
| [`src/slider.rs`](src/slider.rs) | A whole-number slider: arrows, Page Up/Down, Home/End, clamped and snapped to steps |
| [`src/switch.rs`](src/switch.rs) | An on/off switch: Space or Enter flips it |
| [`src/tooltip.rs`](src/tooltip.rs) | A tip shown on focus or hover that describes its trigger; Escape hides it |
| [`src/select.rs`](src/select.rs) | A combobox over a listbox: opens on the choice, Up/Down, typeahead, Enter chooses, Escape cancels |
| [`src/combobox.rs`](src/combobox.rs) | A text box that filters a list: matches any part of a label, arrows go round the matches, Enter chooses, Escape or leaving puts the choice back |
| [`src/command_palette.rs`](src/command_palette.rs) | A modal search for commands: named groups, a live match count, arrows move and Enter runs, Escape returns focus |
| [`src/toast.rs`](src/toast.rs) | Toasts in a polite region, errors in an assertive one, closing on time, by button or by Escape |
| [`src/roving.rs`](src/roving.rs) | The shared arrow, Home/End and typeahead model, skipping disabled items |
| [`src/key.rs`](src/key.rs) | `Key`, read from the platform's key names |
| `src/tests.rs` and [`src/tests/`](src/tests/) | Keyboard and accessibility-tree tests, one file per component |

Pass a combobox the text of its box after each edit (`type_text`), and call `leave` when focus goes out. A key it does not take is the text box's own: leave its default alone.

## Example

```rust
use ui_primitives::{switch::Switch, Key};

let mut wifi = Switch::new(false);
wifi.key(Key::Space);               // on
let view = wifi.view("Wi-Fi")?;     // <button role="switch" aria-checked="true" data-state="on">Wi-Fi</button>
```

## Command palette

Pass the groups to `CommandPalette::new` in display order. Each is a
`Group::new` of a name and a list of (command label, disabled) pairs, and
`Words::new` takes the words that `view` shows. The
returned command number is its zero-based index across all the groups,
before filtering, so keep the caller's actions in the same order.

Open it from a button or the app's chosen shortcut with `open`, render,
then move focus to the returned search field path. The app supplies
translated labels and a match-count formatter. While the palette is
open, make the rest of the app inert, pass the whole input value after
each edit to `type_text`, and pass unmodified keys (and Shift+Tab) to
`key`. Leave composition keys to the input method and pass modified
text editing keys to the renderer. Prevent the native action when
`Reply::handled` is true. Put DOM focus where `Reply::focus` says after
rendering and keep the active option in view; the input uses
`aria-activedescendant` for that option. If a click on a non-focusable
part leaves focus on the dialog, Up and Down return it to the input and
move the active option; Enter only returns focus. The count is in a
polite live region; a screen reader may not announce the initial count
when the dialog first appears.

Pass clicks on options to `click` with the original command index from
`data-command`; tie the close button's activation to `close`. Render
the closed state before restoring focus and running the returned
command, if any. If it opens another view or removes the opener, focus
may go to a suitable element there instead.

The [rendering example](examples/command_palette.rs) shows the whole
list with no argument, the filtered list with an argument such as
`open`, and the empty state with a query matching nothing.

## Tests

`stack/test.sh ui-primitives` runs them. Each component's tests read its view through `ui::a11y::tree`, the tree a screen reader gets. The tests of the dialog, select, slider and tabs also check `ui::a11y::focus_order`, the Tab order the keyboard gets. The dialog test checks that Tab and Shift+Tab go round inside it, that focus outside is pulled in, and that Escape returns focus to the opener and takes the dialog out of the tree. `stack/controls.py ui-primitives` breaks each behaviour on purpose and checks that exactly its test fails.
