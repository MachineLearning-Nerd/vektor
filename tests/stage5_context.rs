use std::{
    io::{BufRead, BufReader, Write},
    process::{Child, Command, Stdio},
    sync::mpsc,
    time::Duration,
};

use serde_json::{Value, json};
use wiremock::{
    Mock, MockServer, Request, Respond, ResponseTemplate,
    matchers::{method, path},
};

const EMBEDDING_DIM: usize = 1536;

#[tokio::test]
async fn stage5_context_package_over_mcp_has_full_wire_shape() {
    let mock_server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/embeddings"))
        .respond_with(EmbeddingResponder)
        .mount(&mock_server)
        .await;

    let tempdir = tempfile::tempdir().expect("tempdir");
    let fake_home = tempdir.path().join("home");
    let data_dir = tempdir.path().join("data");
    let repo = tempdir.path().join("repo");
    std::fs::create_dir_all(repo.join("src/auth")).expect("mkdir src");
    std::fs::create_dir_all(repo.join("tests")).expect("mkdir tests");
    std::fs::write(
        repo.join("src/auth/jwt.py"),
        "def validate_stage5_token(token):\n    return 'stage5jwt' in token\n",
    )
    .expect("write jwt");
    std::fs::write(
        repo.join("tests/test_auth.py"),
        "def test_validate_stage5_token():\n    assert validate_stage5_token('stage5jwt')\n",
    )
    .expect("write test");
    let partial_repo = tempdir.path().join("partial");
    std::fs::create_dir_all(&partial_repo).expect("mkdir partial");
    let mut long_source = "# denydeepindex shallowheadneedle\n".to_string();
    for i in 2..=165 {
        if i == 100 {
            long_source.push_str("def middledeclarationneedle():\n");
        } else if i == 101 {
            long_source.push_str("    return 'denydeepindex'\n");
        } else {
            long_source.push_str(&format!("# actual line {i}\n"));
        }
    }
    long_source.push_str("# shallowtailneedle at actual line 166\n");
    std::fs::write(partial_repo.join("long.py"), long_source).expect("write long file");
    std::fs::create_dir_all(&fake_home).expect("mkdir home");

    let command = || {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_vektor"));
        cmd.env("HOME", &fake_home)
            .env("USERPROFILE", &fake_home)
            .env("VEKTOR__EMBEDDING__BACKEND", "openai")
            .env("VEKTOR__EMBEDDING__OPENAI_API_KEY", "sk-test")
            .env("VEKTOR__EMBEDDING__OPENAI_BASE_URL", mock_server.uri())
            .env("VEKTOR__EMBEDDING__FALLBACK_TO_ONNX", "false")
            .env("VEKTOR__EMBEDDING__MAX_REQUESTS_PER_MINUTE", "0")
            .env("VEKTOR__INDEX__DATA_DIR", &data_dir);
        cmd
    };
    let mut child = command()
        .env("VEKTOR_LOG", "vektor=info")
        .args(["serve", "--transport", "stdio"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn vektor serve");

    let stdout = child.stdout.take().expect("child stdout");
    let (line_tx, line_rx) = mpsc::channel::<String>();
    let reader_handle = std::thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines() {
            match line {
                Ok(line) => {
                    if line_tx.send(line).is_err() {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
    });
    let stderr = child.stderr.take().expect("child stderr");
    let stderr_handle = std::thread::spawn(move || std::io::read_to_string(stderr).unwrap());
    let mut stdin = child.stdin.take().expect("child stdin");

    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": { "name": "stage5-context-test", "version": "0.1.0" }
            }
        }),
    );
    assert_eq!(read_response(&line_rx, "initialize")["id"], 1);
    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {}
        }),
    );

    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "index_codebase",
                "arguments": { "path": repo.to_string_lossy() }
            }
        }),
    );
    let index_response = read_response(&line_rx, "index_codebase");
    assert_eq!(
        index_response["result"]["structuredContent"]["status"], "indexed",
        "indexing must succeed before context assembly: {index_response:#}"
    );

    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "get_context_for_prompt",
                "arguments": {
                    "path": repo.to_string_lossy(),
                    "query": "validate stage5jwt token",
                    "token_budget": 8000,
                    "max_files": 10,
                    "include_related": true,
                    "min_relevance": 0.0
                }
            }
        }),
    );
    let context_response = read_response(&line_rx, "get_context_for_prompt");
    let content = &context_response["result"]["structuredContent"];
    let context = content["context"].as_array().expect("context array");
    let metadata = &content["metadata"];

    assert!(
        !context.is_empty(),
        "context must include chunks: {content:#}"
    );
    assert!(
        context
            .iter()
            .any(|chunk| chunk["file"] == "src/auth/jwt.py"),
        "context should include the queried source file: {content:#}"
    );
    assert!(metadata.get("ranked_spans").is_none());
    assert_eq!(metadata["cache_hit"], false);
    assert!(metadata["files_included"].is_number());
    assert!(metadata["total_tokens"].is_number());
    assert!(metadata["budget_used_pct"].is_number());
    assert!(metadata["missing_context_warnings"].is_array());
    assert!(metadata["result_confidence"].is_string());
    assert!(metadata["budget_gap_reason"].is_string() || metadata["budget_gap_reason"].is_null());
    assert!(metadata["clusters"].is_array());
    assert_eq!(metadata["index_status"], "full");
    assert!(
        metadata["total_tokens"].as_u64().expect("total_tokens") <= 8000,
        "two-pass token verification must not exceed the requested budget: {content:#}"
    );

    // Reuse the same query: a cached broad search must still respect the new scope.
    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "get_context_for_prompt",
                "arguments": {
                    "path": repo.to_string_lossy(),
                    "query": "validate stage5jwt token",
                    "scope": "./src/auth",
                    "trace_candidates": true,
                    "include_related": true,
                    "min_relevance": 0.0
                }
            }
        }),
    );
    let response = read_response(&line_rx, "scoped get_context_for_prompt");
    let scoped = &response["result"]["structuredContent"];
    let chunks = scoped["context"].as_array().expect("scoped context array");
    assert!(
        !chunks.is_empty()
            && chunks
                .iter()
                .all(|chunk| chunk["file"] == "src/auth/jwt.py"),
        "scope must include the source without adding tests/test_auth.py: {scoped:#}"
    );
    assert_eq!(scoped["metadata"]["cache_hit"], true);
    assert_eq!(scoped["metadata"]["files_included"], 1);
    #[cfg(feature = "ranking-trace")]
    {
        let spans = scoped["metadata"]["ranked_spans"]
            .as_array()
            .expect("trace");
        assert!(!spans.is_empty());
        for span in spans {
            let fields = span.as_array().expect("path, start, end");
            assert_eq!(fields.len(), 3);
            assert_eq!(fields[0], "src/auth/jwt.py");
            assert!(fields[1].is_u64() && fields[2].is_u64());
        }
    }
    #[cfg(not(feature = "ranking-trace"))]
    assert!(scoped["metadata"].get("ranked_spans").is_none());

    // One warm candidate cache, three independently assembled policies.
    // Caching a source-only assembled packet would leak the looser budget
    // and previous scope into the rendered request.
    let encoder = tiktoken_rs::cl100k_base().expect("encoder");
    for (id, mode, limit) in [
        (10, "rendered", 38),
        (11, "rendered", 1),
        (12, "source", 8000),
    ] {
        send(
            &mut stdin,
            json!({
                "jsonrpc":"2.0",
                "id":id,
                "method":"tools/call",
                "params":{"name":"get_context_for_prompt","arguments":{
                    "path":repo.to_string_lossy(),"query":"validate stage5jwt token",
                    "scope":"src/auth","min_relevance":0.0, "include_related":true,
                    "token_budget":limit,"budget_mode":mode
                }}
            }),
        );
        let r = read_response(&line_rx, "switch budget mode");
        assert_eq!(r["id"], id);
        let packet = &r["result"]["structuredContent"];
        let meta = &packet["metadata"];
        assert_eq!(meta["cache_hit"], true);
        let snippets = packet["context"].as_array().expect("context array");
        assert!(
            snippets
                .iter()
                .all(|chunk| chunk["file"] == "src/auth/jwt.py")
        );
        if mode == "source" {
            assert_eq!(packet["context"], scoped["context"]);
            assert!(meta.get("rendered_budget").is_none());
            continue;
        }
        let text = snippets
            .iter()
            .map(|chunk| {
                format!(
                    "{}:{}\n{}",
                    chunk["file"].as_str().unwrap(),
                    chunk["lines"].as_str().unwrap(),
                    chunk["content"].as_str().unwrap()
                )
            })
            .collect::<Vec<_>>()
            .join("\n\n");
        let tokens = encoder.encode_ordinary(&text).len();
        assert_eq!(meta["rendered_budget"]["format"], "citation-lines-v1");
        assert_eq!(meta["rendered_budget"]["tokenizer"], "cl100k_base");
        assert_eq!(meta["rendered_budget"]["total_tokens"], tokens);
        assert_eq!(meta["rendered_budget"]["limit"], limit);
        assert!(tokens <= limit);
        if limit == 1 {
            assert!(snippets.is_empty());
            assert_eq!(tokens, 0);
            assert_eq!(meta["budget_gap_reason"], "budget_too_small");
            assert!(
                meta["suggested_action"]
                    .as_str()
                    .unwrap()
                    .contains("Increase token_budget")
            );
        } else {
            assert!(!snippets.is_empty());
        }
    }

    send(
        &mut stdin,
        json!({
            "jsonrpc":"2.0","id":20,"method":"tools/call",
            "params":{"name":"index_codebase","arguments":{"path":partial_repo.to_string_lossy()}}
        }),
    );
    let result = read_response(&line_rx, "deliberately failed deep index");
    assert_eq!(result["result"]["structuredContent"]["failed"], 1);
    assert_eq!(result["result"]["structuredContent"]["status"], "partial");

    let failed = command().arg("index").arg(&partial_repo).output().unwrap();
    assert!(!failed.status.success());
    assert!(String::from_utf8_lossy(&failed.stdout).contains("failed: 1"));
    assert!(String::from_utf8_lossy(&failed.stderr).contains("index incomplete"));

    let mut previous = None;
    for (id, strict) in [(21, false), (22, true), (23, false)] {
        let mut arguments = json!({"path":partial_repo.to_string_lossy(),
            "query":"shallowtailneedle","min_relevance":0.0,"token_budget":2000});
        if strict {
            arguments["budget_mode"] = json!("rendered");
        }
        send(
            &mut stdin,
            json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
            "params":{"name":"get_context_for_prompt","arguments":arguments}}),
        );
        let r = read_response(&line_rx, "partial source/rendered/source");
        assert_eq!(r["id"], id);
        let response = &r["result"]["structuredContent"];
        assert_eq!(response["metadata"]["index_status"], "partial");
        assert_eq!(
            response["metadata"]["budget_gap_reason"],
            "index_incomplete"
        );
        let content = response["context"]
            .as_array()
            .expect("partial context array");
        if strict {
            assert!(content.is_empty());
            assert_eq!(response["metadata"]["rendered_budget"]["total_tokens"], 0);
            assert!(
                response["metadata"]["missing_context_warnings"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|w| w
                        .as_str()
                        .unwrap()
                        .contains("Rendered citations require a full index"))
            );
        } else {
            assert!(!content.is_empty());
            assert!(response["metadata"].get("rendered_budget").is_none());
            let text = content[0]["content"].as_str().unwrap();
            assert!(text.contains("middledeclarationneedle"));
            assert!(text.contains("shallowtailneedle at actual line 166"));
            assert_eq!(content[0].get("lines"), Some(&Value::Null));
            assert_eq!(content[0]["source"], "preview");
            if let Some(prior) = &previous {
                assert_eq!(prior, &response["context"]);
                assert_eq!(response["metadata"]["cache_hit"], true);
            }
            previous = Some(response["context"].clone());
        }
    }

    let marker = "vektorprivatetestquery";
    for (id, root, mode) in [
        (30, &repo, "keyword"),
        (31, &repo, "hybrid"),
        (32, &partial_repo, "keyword"),
    ] {
        send(
            &mut stdin,
            json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
            "params":{"name":"search_code","arguments":{
                "path":root.to_string_lossy(),"query":marker,"mode":mode
            }}}),
        );
        let reply = read_response(&line_rx, "private query");
        assert_eq!(reply["id"], id);
        assert!(reply["result"]["structuredContent"]["results"].is_array());
    }

    for (id, mode) in [(24, json!("typo")), (25, json!(5))] {
        send(
            &mut stdin,
            json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
            "params":{"name":"get_context_for_prompt","arguments":{
                "path":repo.to_string_lossy(),"query":"stage5jwt","budget_mode":mode
            }}}),
        );
        let r = read_response(&line_rx, "invalid mode must not become source");
        assert_eq!(r["id"], id);
        assert!(r.to_string().contains("budget_mode"));
        assert_eq!(r["result"]["structuredContent"]["status"], "error");
    }

    std::fs::rename(
        repo.join("src/auth/jwt.py"),
        repo.join("src/auth/session.py"),
    )
    .unwrap();
    std::fs::remove_file(repo.join("tests/test_auth.py")).unwrap();
    let output = command().arg("index").arg(&repo).output().unwrap();
    assert!(output.status.success(), "{output:?}");
    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "get_context_for_prompt",
                "arguments": {
                    "path": repo.to_string_lossy(),
                    "query": "validate stage5jwt token",
                    "max_files": 10,
                    "include_related": true,
                    "min_relevance": 0.0
                }
            }
        }),
    );
    let response = read_response(&line_rx, "context after external CLI refresh");
    let refreshed = &response["result"]["structuredContent"];
    let chunks = refreshed["context"].as_array().expect("refreshed context");
    assert!(
        !chunks.is_empty()
            && chunks
                .iter()
                .all(|chunk| chunk["file"] == "src/auth/session.py"),
        "warm server returned stale context after CLI reindex: {refreshed:#}"
    );

    drop(stdin);
    wait_or_kill(&mut child);
    reader_handle.join().expect("stdout reader join");
    let logs = stderr_handle.join().expect("stderr reader join");
    assert!(
        logs.contains("search_code requested via MCP"),
        "INFO must be enabled"
    );
    assert!(
        !logs.contains(marker),
        "search query appeared in server logs"
    );
}

struct EmbeddingResponder;

impl Respond for EmbeddingResponder {
    fn respond(&self, request: &Request) -> ResponseTemplate {
        let body: Value = serde_json::from_slice(&request.body).expect("embedding request json");
        let inputs = body["input"].as_array().expect("input array");
        if inputs.iter().any(|input| {
            input
                .as_str()
                .is_some_and(|text| text.contains("denydeepindex"))
        }) {
            return ResponseTemplate::new(400).set_body_string("synthetic deep indexing failure");
        }
        let data = inputs
            .iter()
            .enumerate()
            .map(|(index, input)| {
                let text = input.as_str().unwrap_or_default();
                let value = deterministic_value(text);
                json!({
                    "index": index,
                    "embedding": vec![value; EMBEDDING_DIM],
                })
            })
            .collect::<Vec<_>>();

        ResponseTemplate::new(200).set_body_json(json!({ "data": data }))
    }
}

fn deterministic_value(text: &str) -> f32 {
    let sum = text
        .bytes()
        .fold(0u32, |acc, byte| acc.wrapping_add(u32::from(byte)));
    (sum % 97) as f32 / 97.0
}

fn send(stdin: &mut std::process::ChildStdin, request: Value) {
    writeln!(stdin, "{request}").expect("write request");
    stdin.flush().expect("flush request");
}

fn read_response(line_rx: &mpsc::Receiver<String>, label: &str) -> Value {
    let line = line_rx
        .recv_timeout(Duration::from_secs(60))
        .unwrap_or_else(|_| panic!("read JSON-RPC response line for {label}"));

    serde_json::from_str(&line).expect("parse JSON-RPC response")
}

fn wait_or_kill(child: &mut Child) {
    let started = std::time::Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) if started.elapsed() > Duration::from_secs(5) => {
                child.kill().expect("kill child");
                let _ = child.wait();
                return;
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(50)),
            Err(error) => panic!("wait for child: {error}"),
        }
    }
}
