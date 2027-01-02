// Copyright 2027 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! Render the command palette with its full list, some matches, or none.

use ui::render::render_to_string;
use ui_primitives::command_palette::{CommandPalette, Group, Words};

/// The example's English result-count announcement.
fn result_count(count: usize) -> String {
    if count == 1 { "1 command".to_string() } else { format!("{count} commands") }
}

fn main() {
    let mut palette = CommandPalette::new("editor-commands", &[
        Group::new("Files", &[("Open file", false), ("Open remote", true), ("Save file", false)]),
        Group::new("View", &[("Open preview", false), ("Zoom in", false)]),
    ]);
    // This example renders only the dialog, at the root of the view.
    palette.open(&vec![], vec![]);
    if let Some(query) = std::env::args().nth(1) {
        palette.type_text(&query);
    }
    let words = Words::new("Command palette", "Find a command", "Type to search", "Close", &result_count);
    let view = palette.view(words).unwrap();
    println!("{}", render_to_string(&view));
}
