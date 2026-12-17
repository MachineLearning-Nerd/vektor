use std::{
    io::{BufRead, BufReader, Write},
    process::{Child, Command, Stdio},
    sync::mpsc,
    time::{Duration, Instant},
};

use serde_json::{Value, json};

#[test]
fn mcp_stdio_initialize_list_and_call() {
    let fake_home = tempfile::tempdir().expect("create fake home");
    let mut child = Command::new(env!("CARGO_BIN_EXE_vektor"))
        .arg("serve")
        .args(["--transport", "stdio"])
        .env("HOME", fake_home.path())
        .env("USERPROFILE", fake_home.path())
        .env("VEKTOR_LOG", "trace")
        .env("VEKTOR_UNSAFE_SKIP_WARMUP", "1")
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
    let stderr_handle = std::thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            assert!(
                !line.contains("PRIVATE_SENTINEL"),
                "diagnostic leaked to stderr"
            );
        }
    });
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
                "clientInfo": { "name": "vektor-integration-test", "version": "0.1.0" }
            }
        }),
    );
    let init_response = read_response(&line_rx, "initialize");
    assert_eq!(init_response["id"], 1);
    assert!(
        init_response["result"]["capabilities"]["tools"].is_object(),
        "initialize response must advertise tools capability: {init_response:#}"
    );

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
            "method": "tools/list"
        }),
    );
    let list_response = read_response(&line_rx, "tools/list");
    let tools = list_response["result"]["tools"]
        .as_array()
        .expect("tools array");
    let tool_names = tools
        .iter()
        .map(|tool| tool["name"].as_str().expect("tool name"))
        .collect::<Vec<_>>();
    assert_eq!(
        tool_names,
        [
            "index_codebase",
            "search_code",
            "get_context_for_prompt",
            "get_context_for_error",
            "resolve_python_symbol"
        ]
    );
    assert_tool_schema_property(tools, "index_codebase", "force_full");
    assert_tool_schema_property(tools, "search_code", "top_k");
    assert_tool_schema_property(tools, "search_code", "mode");
    assert_tool_schema_property(tools, "get_context_for_prompt", "max_files");

    // `index_codebase` is now a REAL async handler. Pointed at a non-existent
    // path, it fails gracefully (path validation) and returns a structured JSON
    // error object — never a protocol error, never a panic, and (crucially for
    // the stdio transport) nothing leaks onto stdout besides the JSON-RPC frame.
    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "index_codebase",
                "arguments": { "path": "/nonexistent/vektor/serve/test/path" }
            }
        }),
    );
    let call_response = read_response(&line_rx, "index_codebase call");
    assert_eq!(call_response["id"], 3);
    assert_eq!(call_response["result"]["isError"], false);
    assert_eq!(
        call_response["result"]["structuredContent"]["status"], "error",
        "bad path yields a structured error status: {call_response:#}"
    );
    assert!(
        call_response["result"]["structuredContent"]["error"].is_string(),
        "error response carries a message: {call_response:#}"
    );

    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "unknown_tool",
                "arguments": {}
            }
        }),
    );
    let error_response = read_response(&line_rx, "unknown_tool call");
    assert_eq!(error_response["id"], 4);
    assert!(error_response["error"].is_object());
    assert_eq!(error_response["error"]["code"], -32602); // invalid_params

    let project = tempfile::tempdir().unwrap();
    let source = project.path().join("app.py");
    for (id, expected) in [(5, "raise Exception()"), (6, "print(False)")] {
        std::fs::write(
            &source,
            format!("{}{expected}\n", "# padding\n".repeat(120)),
        )
        .unwrap();
        send(
            &mut stdin,
            json!({
                "jsonrpc": "2.0", "id": id, "method": "tools/call",
                "params": {
                    "name": "get_context_for_error",
                    "arguments": {
                        "path": project.path(),
                        "error_text": "app.py:121: AssertionError\nE PRIVATE_SENTINEL",
                        "token_budget": 32
                    }
                }
            }),
        );
        let response = read_response(&line_rx, "failure context");
        assert!(!response.to_string().contains("PRIVATE_SENTINEL"));
        let result = &response["result"]["structuredContent"];
        let evidence = &result["context"][0];
        assert_eq!(evidence["file"], "app.py");
        assert_eq!(evidence["anchor_line"], 121);
        assert!(evidence["content"].as_str().unwrap().contains(expected));
        assert!(result["metadata"]["tokens_used"].as_u64().unwrap() <= 32);
    }
    std::fs::write(&source, "class Order:\n    def save(self): return 1\nclass Invoice:\n    def save(self): return 1\n").unwrap();
    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name":"resolve_python_symbol", "arguments":{
                "path":project.path(), "file":"app.py", "symbol":"Invoice.save"
            }}
        }),
    );
    let response = read_response(&line_rx, "Python definition");
    let result = &response["result"]["structuredContent"];
    assert_eq!(result["status"], "resolved");
    assert_eq!(result["context"][0]["lines"], "4-4");
    assert_eq!(
        result["context"][0]["content"],
        "    def save(self): return 1"
    );
    assert_tool_schema_property(tools, "get_context_for_error", "resolve_calls");
    std::fs::write(&source, "from bill import charge as pay\npay(2)\n").unwrap();
    std::fs::write(
        project.path().join("bill.py"),
        "def charge(n): return n + 1\n",
    )
    .unwrap();
    let trace = "app.py:2\nE PRIVATE_SENTINEL";
    send(
        &mut stdin,
        json!({
            "jsonrpc": "2.0", "id": 8, "method": "tools/call",
            "params": {"name":"get_context_for_error", "arguments":{
                "path":project.path(), "error_text":trace, "resolve_calls":true
            }}
        }),
    );
    let response = read_response(&line_rx, "linked traceback");
    let result = &response["result"]["structuredContent"];
    assert_eq!(result["metadata"]["call_resolution"], "linked");
    assert_eq!(result["metadata"]["call_path"][2]["file"], "bill.py");
    assert!(!response.to_string().contains("PRIVATE_SENTINEL"));

    let mut cli = Command::new(env!("CARGO_BIN_EXE_vektor"))
        .arg("explain")
        .arg(project.path())
        .env("HOME", fake_home.path())
        .env("USERPROFILE", fake_home.path())
        .env("VEKTOR_LOG", "trace")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    cli.stdin
        .take()
        .unwrap()
        .write_all(trace.as_bytes())
        .unwrap();
    let output = cli.wait_with_output().unwrap();
    assert!(output.status.success());
    assert!(!String::from_utf8_lossy(&output.stderr).contains("PRIVATE_SENTINEL"));
    assert_eq!(
        serde_json::from_slice::<Value>(&output.stdout).unwrap(),
        *result
    );
    drop(stdin);
    wait_or_kill(&mut child);
    reader_handle.join().expect("stdout reader join");
    stderr_handle.join().expect("stderr reader join");
}

fn send(stdin: &mut std::process::ChildStdin, request: Value) {
    writeln!(stdin, "{request}").expect("write request");
    stdin.flush().expect("flush request");
}

fn read_response(line_rx: &mpsc::Receiver<String>, label: &str) -> Value {
    let line = line_rx
        .recv_timeout(Duration::from_secs(30))
        .unwrap_or_else(|_| panic!("read JSON-RPC response line for {label}"));

    serde_json::from_str(&line).expect("parse JSON-RPC response")
}

fn assert_tool_schema_property(tools: &[Value], tool_name: &str, property_name: &str) {
    let tool = tools
        .iter()
        .find(|tool| tool["name"] == tool_name)
        .expect("tool exists");
    assert!(
        tool["inputSchema"]["properties"][property_name].is_object(),
        "{tool_name} inputSchema must advertise {property_name}: {tool:#}"
    );
}

fn wait_or_kill(child: &mut Child) {
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        match child.try_wait().expect("poll child") {
            Some(_status) => return,
            None => std::thread::sleep(Duration::from_millis(50)),
        }
    }

    child.kill().expect("kill hung child");
    child.wait().expect("wait child after kill");
    panic!("vektor serve did not shut down after stdin EOF");
}
