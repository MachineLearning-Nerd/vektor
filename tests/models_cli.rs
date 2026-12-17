use std::{
    fs,
    path::Path,
    process::{Command, Output},
};

const JINA: &str = "jinaai/jina-embeddings-v2-base-code";
const BGE: &str = "BAAI/bge-small-en-v1.5";

fn command(home: &Path) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_vektor"));
    for (name, _) in std::env::vars_os() {
        let key = name.to_string_lossy().to_ascii_uppercase();
        if key.starts_with("VEKTOR") || key.ends_with("_PROXY") {
            cmd.env_remove(name);
        }
    }
    cmd.env("HOME", home)
        .env("USERPROFILE", home)
        .env("HTTPS_PROXY", "http://127.0.0.1:1")
        .env("VEKTOR__INDEX__DATA_DIR", home.join(".vektor"));
    cmd
}

fn seed_model(home: &Path, model: &str) {
    let target = home.join(".vektor/models").join(model.replace('/', "--"));
    fs::create_dir_all(target.join("onnx")).unwrap();
    fs::write(target.join("tokenizer.json"), b"offline fixture").unwrap();
    fs::write(target.join("onnx/model.onnx"), b"offline fixture").unwrap();
}

fn stderr(output: &Output) -> String {
    String::from_utf8_lossy(&output.stderr).into_owned()
}

fn rejected_for_model(output: Output, model: &str) -> String {
    let message = stderr(&output);
    assert!(!output.status.success(), "{message}");
    assert!(
        message.contains(&format!("Checking pinned assets for model '{model}'")),
        "{message}"
    );
    assert!(
        message.contains("does not match the pinned SHA256"),
        "{message}"
    );
    message
}

#[test]
fn cached_download_rejects_and_preserves_malformed_artifacts() {
    let home = tempfile::tempdir().unwrap();
    seed_model(home.path(), JINA);
    let target = home
        .path()
        .join(".vektor/models")
        .join(JINA.replace('/', "--"));
    let config = home.path().join("defaults.toml");
    let contents = "# all defaults\n";
    fs::write(&config, contents).unwrap();

    let output = command(home.path())
        .arg("--config")
        .arg(&config)
        .args(["models", "download"])
        .output()
        .unwrap();
    let message = stderr(&output);
    assert!(!output.status.success(), "{message}");
    assert!(output.stdout.is_empty());
    assert!(message.contains("left it unchanged"), "{message}");
    for name in ["tokenizer.json", "onnx/model.onnx"] {
        assert_eq!(fs::read(target.join(name)).unwrap(), b"offline fixture");
    }
    assert_eq!(fs::read_to_string(&config).unwrap(), contents);
    assert!(!home.path().join(".vektor/config.toml").exists());
    assert!(!message.contains("is ready"), "{message}");
    rejected_for_model(output, JINA);
}

#[cfg(not(windows))]
#[test]
fn failed_lite_download_does_not_change_default() {
    let home = tempfile::tempdir().unwrap();
    let source = home.path().join("code.py");
    fs::write(&source, "def context_fixture(x):\n    return x + 1\n").unwrap();
    seed_model(home.path(), BGE);
    let message = rejected_for_model(
        command(home.path())
            .args(["models", "download", "--lite"])
            .output()
            .unwrap(),
        BGE,
    );
    assert!(!message.contains("is ready"), "{message}");
    assert!(!home.path().join(".vektor/config.toml").exists());
    let index = command(home.path())
        .arg("index")
        .arg(source)
        .output()
        .unwrap();
    let message = stderr(&index);
    assert!(
        !index.status.success() && message.contains(JINA),
        "{message}"
    );
    assert!(message.contains("not found"), "{message}");
}

#[test]
fn configured_default_and_explicit_lite_select_the_expected_model_without_config_writes() {
    let home = tempfile::tempdir().unwrap();
    for model in [JINA, BGE] {
        seed_model(home.path(), model);
    }

    let defaults = home.path().join("defaults.toml");
    fs::write(&defaults, "# all defaults\n").unwrap();
    rejected_for_model(
        command(home.path())
            .arg("--config")
            .arg(defaults)
            .args(["models", "download"])
            .output()
            .unwrap(),
        JINA,
    );
    let config = home.path().join("existing.toml");
    let input = format!("[embedding]\nbackend = \"openai\"\nonnx_model = \"{BGE}\"\n");
    fs::write(&config, &input).unwrap();
    let output = command(home.path())
        .arg("--config")
        .arg(&config)
        .args(["models", "download"])
        .output()
        .unwrap();
    rejected_for_model(output, BGE);
    let output = command(home.path())
        .arg("--config")
        .arg(&config)
        .env("VEKTOR__EMBEDDING__ONNX_MODEL", JINA)
        .args(["models", "download"])
        .output()
        .unwrap();
    rejected_for_model(output, JINA);
    let output = command(home.path())
        .arg("--config")
        .arg(&config)
        .args(["models", "download", "--lite"])
        .output()
        .unwrap();
    let message = rejected_for_model(output, BGE);
    assert!(!message.contains("is ready"), "{message}");
    assert_eq!(fs::read_to_string(config).unwrap(), input);
    assert!(!home.path().join(".vektor/config.toml").exists());
}

#[test]
fn unsupported_model_id_is_not_used_as_a_remote_path_or_asset_directory() {
    let home = tempfile::tempdir().unwrap();
    let defaults = home.path().join("defaults.toml");
    fs::write(&defaults, "# all defaults\n").unwrap();
    for model in [
        "example/custom-model",
        "baai/bge-small-en-v1.5",
        "../outside",
    ] {
        let output = command(home.path())
            .arg("--config")
            .arg(&defaults)
            .env("VEKTOR__EMBEDDING__ONNX_MODEL", model)
            .args(["models", "download"])
            .output()
            .unwrap();
        let message = stderr(&output);
        assert!(!output.status.success(), "{message}");
        assert!(message.contains("No built-in download"), "{message}");
        assert!(!home.path().join(".vektor").exists());
    }
}
