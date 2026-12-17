#![cfg(unix)]

use std::{fs, path::Path, process::Command};

fn init(home: &Path) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_vektor"));
    for (key, _) in std::env::vars_os() {
        if key
            .to_string_lossy()
            .to_ascii_uppercase()
            .starts_with("VEKTOR__")
        {
            cmd.env_remove(key);
        }
    }
    cmd.current_dir(home).env("HOME", home);
    cmd
}

#[test]
fn init_forwards_one_absolute_config_argument_to_each_client() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path().canonicalize().unwrap();
    let name = "custom Ω file.toml";
    let config = home.join(name);
    let contents = "[embedding]\nbackend = \"onnx\"\n";
    fs::write(&config, contents).unwrap();
    let status = init(&home)
        .args(["--config", name, "init"])
        .status()
        .unwrap();
    assert!(status.success());

    let expected = [
        "--config",
        config.to_str().unwrap(),
        "serve",
        "--transport",
        "stdio",
    ];
    for path in [".claude.json", ".cursor/mcp.json"] {
        let text = fs::read_to_string(home.join(path)).unwrap();
        let data: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(
            data["mcpServers"]["vektor"]["args"],
            serde_json::json!(expected)
        );
    }
    let text = fs::read_to_string(home.join(".codex/config.toml")).unwrap();
    let data: toml::Table = toml::from_str(&text).unwrap();
    let actual = data["mcp_servers"]["vektor"]["args"].as_array().unwrap();
    assert!(actual.iter().map(|x| x.as_str().unwrap()).eq(expected));
    assert_eq!(fs::read_to_string(config).unwrap(), contents);
}

#[test]
fn init_rejects_bad_explicit_configs_before_updating_any_client() {
    let dir = tempfile::tempdir().unwrap();
    let home = dir.path();
    fs::write(home.join("broken.toml"), "[embedding\n").unwrap();
    fs::write(home.join(".claude.json"), "{}").unwrap();

    for path in ["missing.toml", "broken.toml"] {
        let output = init(home)
            .args(["init", "--force", "--config", path])
            .output()
            .unwrap();
        assert!(!output.status.success());
        assert!(String::from_utf8_lossy(&output.stderr).contains("config"));
        assert_eq!(fs::read_to_string(home.join(".claude.json")).unwrap(), "{}");
        assert!(!home.join(".cursor").exists() && !home.join(".codex").exists());
    }
}
