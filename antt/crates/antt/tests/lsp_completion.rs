// Copyright 2027 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Completion through the server, including unsaved text and qualified names.
mod common;

use serde_json::{Value, json};

#[test]
fn completion_uses_the_scope_of_the_current_clause() {
    antt_terms::with_large_stack(|stack| {
        let dir = std::env::temp_dir().join(format!("antt-completion-{}", common::unique()));
        std::fs::create_dir_all(&dir).unwrap();
        common::scratch_project(&dir);
        let file = dir.join("Lib.antt");
        std::fs::write(&file, "").unwrap();
        std::fs::create_dir(dir.join("A")).unwrap();
        std::fs::write(dir.join("A.antt"), "pub mod Kid\n").unwrap();
        std::fs::write(
            dir.join("A/Kid.antt"),
            "pub data Nat : Type 0 where\n  z : Nat\n",
        )
        .unwrap();
        let uri = common::file_uri(&file);
        let surface = antt_elab::ide::Surface::on_stack(stack);
        let fronts: [&dyn antt_ide::FrontEnd; 1] = [&surface];
        let mut server = antt_lsp::Server::new(&fronts);
        let init = server.handle(json!({"method":"initialize", "id":1}));
        assert_eq!(
            init[0]["result"]["capabilities"]["completionProvider"]["triggerCharacters"],
            json!(["."])
        );
        server.handle(json!({"method":"textDocument/didOpen", "params":{
            "textDocument":{"uri":uri,"languageId":"antt","version":1,"text":""}}}));
        let mut version = 1;
        let mut complete = |source: &str| {
            version += 1;
            let (before, after) = source.split_once('‸').unwrap();
            let line = before.matches('\n').count();
            let column = before.rsplit('\n').next().unwrap().encode_utf16().count();
            server.handle(json!({"method":"textDocument/didChange", "params":{
                "textDocument":{"uri":uri,"version":version}, "contentChanges":[{"text":format!("{before}{after}")}]}}));
            let replies = server.handle(
                json!({"method":"textDocument/completion", "id":version,"params":{
                "textDocument":{"uri":uri},"position":{"line":line,"character":column}}}),
            );
            assert_eq!(replies.len(), 1, "no diagnostics from a temporary hole");
            assert!(replies[0].get("error").is_none(), "{replies:?}");
            replies[0]["result"].clone()
        };
        let head = "data N : Type 0 where\n  zero : N\n\nkeep : N → N\nkeep x = x\n\n";
        let ask = |body: &str| format!("{head}f : N → N\nf 𝑥ray = {body}\n");
        let local = complete(&ask("𝑥r‸ay\nbroken : ("));
        assert_eq!(local[0]["label"], "𝑥ray", "{local}");
        assert_eq!(local[0]["detail"], "N");
        assert_eq!(
            local[0]["textEdit"],
            json!({"range":{
            "start":{"line":7,"character":10},"end":{"line":7,"character":15}},"newText":"𝑥ray"})
        );
        let global = complete(&ask("ke‸\nbroken : ("));
        assert_eq!(global[0]["label"], "keep", "{global}");
        assert!(
            global[0]["detail"].as_str().unwrap().contains("N → N"),
            "{global}"
        );
        let module = complete("use Prim.Axiom\nf : Type 0\nf = Axiom.le‸\n");
        assert_eq!(module[0]["label"], "lem", "{module}");
        assert!(module[0]["detail"].is_string());
        assert_eq!(module[0]["textEdit"]["range"]["start"]["character"], 10);
        let all = complete("use Prim.Axiom\nf : Type 0\nf = Axiom.‸\n");
        assert!(all.as_array().unwrap().iter().any(|x| x["label"] == "lem"));
        let nested = complete("mod A\nuse scratch.A as Q\nf : Type 0\nf = Q.Kid.‸\n");
        assert!(
            nested
                .as_array()
                .is_some_and(|items| items.iter().any(|x| x["label"] == "Nat")),
            "{nested}"
        );
        let dashes = complete(&ask("ke‸--"));
        assert_eq!(dashes[0]["label"], "keep", "{dashes}");
        assert_eq!(dashes[0]["textEdit"]["range"]["end"]["character"], 14);
        for source in [
            ask("‸-- zero"),
            ask("-‸- zero"),
            ask("--‸ zero"),
            ask("zero -- ke‸"),
            ask("Unknown.‸"),
            ask("ke‸").replace("keep", "gone"),
        ] {
            let items = complete(&source);
            assert!(items == Value::Null || items == json!([]), "{items}");
        }
        std::fs::remove_dir_all(dir).unwrap();
    });
}
