// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Query a temporary hole, never an edit to the stored document. The compiler
//! already knows which binders a goal can use, and which names a module exports.

use super::{Surface, SurfaceAnalysis, analyze_in, block_at};
use crate::token::is_name_char;
use antt_ide::{Analysis, Completion, Span, TokenKind};

impl Surface {
    pub(super) fn complete_name(
        &self,
        path: &str,
        text: &str,
        at: usize,
    ) -> Option<(Span, Vec<Completion>)> {
        let left = text.get(..at)?;
        let start = left.trim_end_matches(is_name_char).len();
        // Inserting a name directly before `--` would turn the opener into
        // part of the name, even with a zero-width edit. Leave it alone.
        if text[start..].starts_with("--") && crate::token::dashes_begin_a_comment(text, start) {
            return None;
        }
        let end = text.len() - text[at..].trim_start_matches(is_name_char).len();
        let prefix = &text[start..at];
        let before = &text[..start];
        let qualified = before.strip_suffix('.').map(|s| {
            let qualifier = |c| c == '.' || is_name_char(c);
            &s[s.trim_end_matches(qualifier).len()..]
        });
        let hole = qualified.map_or(start, |q| start - q.len() - 1);
        let mut probe = String::with_capacity(text.len() + 1);
        probe.push_str(&text[..hole]);
        probe.push('?');
        probe.push_str(&text[end..]);
        let offset = hole as u32;
        let seen = analyze_in(
            path.as_ref(),
            &probe,
            self.options.clone(),
            (self.resolver.as_deref(), self.held.as_deref()),
            (
                self.enablers.as_ref(),
                true,
                Some((crate::span::Span::at(hole), true)),
            ),
        );
        // In particular a question mark in a comment or a string isn't a goal.
        let (site, goals) = seen.hole_at(offset)?;
        if site.start != offset || goals.is_empty() {
            return None;
        }
        let range = Span::new(start, end);
        if let Some(module) = qualified {
            // A qualified child need not have a row of its own. Keep the root
            // in scope: contents can also look up modules not yet imported.
            let root = module.split('.').next()?;
            if root.is_empty() || !seen.names_at(offset).iter().any(|(name, _)| name == root) {
                return None;
            }
            let members = self.contents((path, &probe), &seen, offset, module).ok()?;
            let items = members
                .into_iter()
                .filter(|m| m.name.starts_with(prefix))
                .map(|m| Completion {
                    name: m.name,
                    kind: m.kind,
                    detail: m.declared.map(|(signature, _)| signature),
                })
                .collect();
            return Some((range, items));
        }
        let items = seen
            .names_at(offset)
            .into_iter()
            .filter(|(name, _)| !name.contains('.') && name.starts_with(prefix))
            .map(|(name, kind)| Completion {
                detail: seen.detail(offset, &name, kind),
                name,
                kind,
            })
            .collect();
        Some((range, items))
    }
}

impl SurfaceAnalysis {
    fn detail(&self, offset: u32, name: &str, kind: TokenKind) -> Option<String> {
        if kind == TokenKind::Variable {
            let (_, goals) = self.hole_at(offset)?;
            let mut entries = goals
                .iter()
                .flat_map(|g| g.context.iter().rev().chain(&g.opened));
            let entry = entries.find(|e| e.in_scope && crate::names::shown(&e.name) == name)?;
            return Some(entry.ty.as_ref()?.glued.clone());
        }
        let around = block_at(&self.blocks, offset).map_or("", |it| &it.1);
        if let Some(bound) = self.bound.iter().rev().find(|b| {
            b.name == name
                && b.kind == kind
                && b.holds.contains(&offset)
                && around.starts_with(&*b.within)
        }) {
            return Some(self.hover(bound.at)?.declared);
        }
        let signatures = self
            .names_shown(offset, name)
            .into_iter()
            .flat_map(|n| n.items)
            .filter_map(|(item, _)| self.declared(item).map(|s| s.0))
            .collect::<Vec<_>>();
        (!signatures.is_empty()).then(|| signatures.join("\n"))
    }
}
