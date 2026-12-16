//! A batch preserves per-selector evidence, including order and unresolved slots.
use serde_json::{Value, json};
use std::io::{BufRead, BufReader, Write};
use std::process::{Command, Stdio};
use std::{env, fs};

#[test]
fn ordered_call_frontiers_match_single_requests() {
    let root = env::temp_dir().join(format!("rqg-frontier-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    fs::write(
        root.join("one.ts"),
        "export function sink(){return 1;}\nexport function start(){return sink();}",
    )
    .unwrap();
    fs::write(root.join("two.ts"), "export function sink(){return 2;}").unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_rqg-graph"))
        .args(["session", "--repo"])
        .arg(&root)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    {
        let mut input = child.stdin.take().unwrap();
        let mut output = BufReader::new(child.stdout.take().unwrap());
        let mut request = |argv: Value| {
            writeln!(input, "{}", json!({"id":1,"argv":argv})).unwrap();
            let mut line = String::new();
            output.read_line(&mut line).unwrap();
            let response: Value = serde_json::from_str(&line).unwrap();
            assert!(response.get("error").is_none(), "{response}");
            response["result"].clone()
        };
        let declarations = request(json!(["declarations"]));
        let mut selectors: Vec<_> = declarations["declarations"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| json!({"target_id":r["declaration_id"],"file":r["source_path"]}))
            .collect();
        assert_eq!(selectors.len(), 3);
        selectors.push(selectors[0].clone());
        for direction in ["incoming", "outgoing"] {
            let empty = request(json!(["calls-batch", direction, "[]"]));
            assert_eq!(empty["items"], json!([]));
            let mut mixed = selectors.clone();
            mixed.insert(1, json!({"target_id":"missing","file":"one.ts"}));
            let batch = request(json!([
                "calls-batch",
                direction,
                serde_json::to_string(&mixed).unwrap()
            ]));
            let items = batch["items"].as_array().unwrap();
            assert_eq!(items.len(), mixed.len());
            let mut edges = 0;
            for (i, (row, target)) in items.iter().zip(&mixed).enumerate() {
                assert_eq!(row["index"], i);
                assert_eq!(row["target_id"], target["target_id"]);
                if i == 1 {
                    assert!(row["error"].is_string());
                    continue;
                }
                let one = request(json!([
                    "calls",
                    "--direction",
                    direction,
                    "--file",
                    target["file"],
                    "--target-id",
                    target["target_id"]
                ]));
                assert_eq!(row["result"], one);
                edges += one["calls"].as_array().unwrap().len();
            }
            assert!(edges > 0);
        }
    }
    assert!(child.wait().unwrap().success());
    fs::remove_dir_all(root).unwrap();
}
