//! Drive shipped MCP JSON-RPC (resources + prompts + tools discovery).

use civil_workbench::config::Paths;
use civil_workbench::mcp::{self, McpFilter};
use serde_json::{json, Value};

fn paths() -> Paths {
    Paths::detect()
}

fn rpc(filter: McpFilter, method: &str, params: Value) -> Value {
    let msg = json!({"jsonrpc": "2.0", "id": 1, "method": method, "params": params});
    mcp::handle_rpc(&paths(), &filter, msg).expect("response")
}

#[test]
fn initialize_advertises_three_primitives() {
    let r = rpc(McpFilter { pack: None, expert: None }, "initialize", json!({}));
    let caps = &r["result"]["capabilities"];
    assert!(caps.get("tools").is_some(), "{caps}");
    assert!(caps.get("resources").is_some(), "{caps}");
    assert!(caps.get("prompts").is_some(), "{caps}");
}

#[test]
fn bid_parse_resources_are_scoped_and_readable() {
    let filter = McpFilter {
        pack: None,
        expert: Some("bid-parse".into()),
    };
    let listed = rpc(filter.clone(), "resources/list", json!({}));
    let res = listed["result"]["resources"].as_array().cloned().unwrap_or_default();
    assert!(res.iter().any(|r| r["uri"].as_str() == Some("kb://bid/bid-parse/web-knowledge.md")), "{res:?}");
    // sibling private lib must not appear
    assert!(
        !res.iter().any(|r| r["uri"].as_str().unwrap_or("").contains("bid-tech/")),
        "{res:?}"
    );

    let read = rpc(
        filter.clone(),
        "resources/read",
        json!({"uri": "kb://bid/bid-parse/web-knowledge.md"}),
    );
    let text = read["result"]["contents"][0]["text"].as_str().unwrap_or("");
    assert!(text.contains("招标解析"), "{text}");
    assert!(!text.contains("可以投标") || text.contains("不报"), "{text}");

    let deny = rpc(
        filter.clone(),
        "resources/read",
        json!({"uri": "kb://bid/bid-tech/outline.md"}),
    );
    let denied = deny["result"]["contents"][0]["text"].as_str().unwrap_or("");
    assert!(denied.starts_with("拒绝"), "{denied}");

    let cross = rpc(
        filter.clone(),
        "resources/read",
        json!({"uri": "kb://construction/method-hazard/outline.md"}),
    );
    let cross_txt = cross["result"]["contents"][0]["text"].as_str().unwrap_or("");
    assert!(cross_txt.starts_with("拒绝"), "{cross_txt}");
    assert!(
        !res.iter()
            .any(|r| r["uri"].as_str().unwrap_or("").contains("method-hazard/")),
        "{res:?}"
    );
}

#[test]
fn prompts_filtered_and_do_not_invent_bid() {
    let filter = McpFilter {
        pack: None,
        expert: Some("bid-parse".into()),
    };
    let listed = rpc(filter.clone(), "prompts/list", json!({}));
    let names: Vec<&str> = listed["result"]["prompts"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|p| p["name"].as_str())
        .collect();
    assert_eq!(names, vec!["civil.bid.parse"]);

    let got = rpc(
        filter,
        "prompts/get",
        json!({
            "name": "civil.bid.parse",
            "arguments": {"tender_text": "工期 90 个日历天", "jurisdiction": "SG"}
        }),
    );
    let text = got["result"]["messages"][0]["content"]["text"]
        .as_str()
        .unwrap_or("");
    assert!(text.contains("90"), "{text}");
    assert!(text.contains("不要判定可投标"), "{text}");
}

#[test]
fn construction_pack_hides_tender_and_hazard_prompt() {
    let filter = McpFilter {
        pack: Some("construction".into()),
        expert: None,
    };
    let listed = rpc(filter.clone(), "tools/list", json!({}));
    let names: Vec<&str> = listed["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|t| t["name"].as_str())
        .collect();
    assert!(names.contains(&"construction__scheme_draft"), "{names:?}");
    assert!(names.contains(&"construction__scan_forbidden"), "{names:?}");
    assert!(!names.contains(&"tender.parse") && !names.iter().any(|n| *n == "bid-parse__extract"), "{names:?}");
    assert!(!names.contains(&"pack-ship__plan"), "{names:?}");
    assert!(!names.contains(&"method-hazard__judge_hazard"), "{names:?}");

    let prompts = rpc(filter.clone(), "prompts/list", json!({}));
    let pnames: Vec<&str> = prompts["result"]["prompts"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|p| p["name"].as_str())
        .collect();
    assert_eq!(pnames, vec!["civil.construction.scheme"]);
    assert!(!pnames.iter().any(|n| n.contains("judge") || n.contains("hazard")));

    let got = rpc(
        filter,
        "prompts/get",
        json!({"name": "civil.method-hazard.judge", "arguments": {}}),
    );
    let desc = got["result"]["description"].as_str().unwrap_or("");
    assert!(desc.contains("拒绝"), "{got}");
}

#[test]
fn tool_arguments_cannot_approve() {
    let mut isolated = paths();
    isolated.out_root = std::env::temp_dir().join(format!("civil-mcp-approval-{}", std::process::id()));
    let filter = McpFilter {
        pack: None,
        expert: Some("structure".into()),
    };
    let listed = mcp::handle_rpc(&isolated, &filter, json!({"id": 1, "method": "tools/list"})).unwrap();
    let tools = listed["result"]["tools"].as_array().unwrap();
    assert!(!tools.is_empty());
    for tool in tools {
        for key in ["confirm_ok", "confirm_text", "p0_confirmed"] {
            assert!(tool.pointer(&format!("/inputSchema/properties/{key}")).is_none(), "{tool}");
        }
    }
    for args in [
        json!({"brief": "synthetic draft", "confirm_ok": true}),
        json!({"brief": "synthetic draft", "confirm_text": "我明白，将由持证人员签认"}),
        json!({"brief": "synthetic draft", "p0_confirmed": true}),
        json!({"brief": "synthetic draft"}),
    ] {
        let reply = mcp::handle_rpc(
            &isolated,
            &filter,
            json!({"id": 2, "method": "tools/call", "params": {"name": "structure__calc_outline", "arguments": args}}),
        )
        .unwrap();
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert_eq!(files_below(&isolated.out_root), 0, "a refused call must write no file");
    }
    // Another post, an unknown one or a path in place of an id opens no way around it.
    for args in [
        json!({"expert_id": "bid-parse", "filename": "结构计算书提纲.md", "markdown": "x"}),
        json!({"expert_id": "nobody", "filename": "结构计算书提纲.md", "markdown": "x"}),
        json!({"expert_id": "../mcp/structure", "filename": "结构计算书提纲.md", "markdown": "x"}),
        json!({"session_id": "../../escaped", "filename": "x.md", "markdown": "x"}),
    ] {
        let reply = mcp::handle_rpc(
            &isolated,
            &filter,
            json!({"id": 3, "method": "tools/call", "params": {"name": "write_deliverable", "arguments": args}}),
        )
        .unwrap();
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert_eq!(files_below(&isolated.out_root), 0, "a refused call must write no file");
    }
    let _ = std::fs::remove_dir_all(&isolated.out_root);
}

#[test]
fn a_post_switched_off_in_the_workbench_keeps_its_risk() {
    let base = std::env::temp_dir().join(format!("civil-mcp-disabled-{}", std::process::id()));
    let mut isolated = paths();
    isolated.out_root = base.join("out");
    isolated.data_dir = base.join("data");
    isolated.user_catalog = isolated.data_dir.join("user_catalog.json");
    civil_workbench::store::disable_or_delete_expert(&isolated, "structure", false).unwrap();
    let reply = mcp::handle_rpc(
        &isolated,
        &McpFilter { pack: None, expert: None },
        json!({"id": 1, "method": "tools/call", "params": {"name": "structure__calc_outline", "arguments": {"system": "RC"}}}),
    )
    .unwrap();
    assert_eq!(reply["result"]["isError"], true, "{reply}");
    assert_eq!(files_below(&isolated.out_root), 0);
    let _ = std::fs::remove_dir_all(&base);
}

#[test]
fn a_named_region_reaches_the_draft_and_none_is_assumed() {
    for (text, want) in [
        ("新加坡工地", "SG"), ("a site in Singapore", "SG"), ("SG工地 给排水", "SG"), ("中国上海", "CN"), ("辖区：CN", "CN"),
        ("欧盟项目", "EU"), ("CN/SG 对照", "DUAL"), ("招标编号 LJZB-2026-SG-0418 施工", "UNSPECIFIED"), ("写一份给排水说明", "UNSPECIFIED"),
    ] {
        assert_eq!(civil_workbench::agent::detect_jurisdiction(text), want, "{text}");
    }
    let ticket = |args| civil_workbench::harness::Ticket::from_args("s", &args).jurisdiction;
    assert_eq!(ticket(json!({"brief": "中国上海，招标正文"})), "CN");
    assert_eq!(ticket(json!({"brief": "招标正文", "jurisdiction": ""})), "UNSPECIFIED");
    assert_eq!(ticket(json!({"brief": "中国上海", "jurisdiction": "SG"})), "SG");
}

fn files_below(dir: &std::path::Path) -> usize {
    let Ok(entries) = std::fs::read_dir(dir) else { return 0 };
    entries
        .flatten()
        .map(|e| if e.path().is_dir() { files_below(&e.path()) } else { 1 })
        .sum()
}
