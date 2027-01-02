// Copyright 2026 Open Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! `ui_pwa [--scheme web+NAME]... DIR NAME SHELL FILE...`: writes `manifest.webmanifest` and
//! `sw.js` into DIR for an app named NAME that keeps FILE... (paths under
//! DIR) offline, with SHELL, one of them, the page shown when a navigation
//! finds no network. Links of each `--scheme` open the app.

use std::path::Path;

use ui_pwa::{write_with_links, Links, LinksError, Manifest};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut rest = args.as_slice();
    let mut schemes = Vec::new();
    while let [option, scheme, after @ ..] = rest {
        if option != "--scheme" {
            break;
        }
        schemes.push(scheme.clone());
        rest = after;
    }
    let [dir, name, shell, files @ ..] = rest else {
        eprintln!("usage: ui_pwa [--scheme web+NAME]... DIR NAME SHELL FILE...");
        std::process::exit(2);
    };
    let files: Vec<&str> = files.iter().map(String::as_str).collect();
    let mut links = Links::default();
    links.schemes = schemes;
    match write_with_links(Path::new(dir), &Manifest::new(name), &links, shell, &files) {
        Ok(written) => {
            for path in written {
                println!("{}", path.display());
            }
        }
        Err(e) => {
            // What `write` refuses too is said as before.
            match e {
                LinksError::Pwa(e) => eprintln!("ui_pwa: {e:?}"),
                e => eprintln!("ui_pwa: {e:?}"),
            }
            std::process::exit(1);
        }
    }
}
