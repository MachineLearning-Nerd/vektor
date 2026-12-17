//! Model artifact downloader — task 3.11 (`vektor models download`).
//!
//! Downloads the required ONNX model artifacts (tokenizer + ONNX graph) from
//! HuggingFace into the local model cache directory used by
//! [`crate::embedder::OnnxEmbedder`]. The download path scheme matches
//! task 3.2 exactly: `<data_dir>/models/<safe-model-name>/`, where `safe-model-name`
//! replaces `/` with `--`.
//!
//! Built-in downloads are pinned to immutable provider revisions. Check
//! both cached and downloaded bytes before reporting a verified cache. An
//! interrupted download can resume from its temporary file.

use std::{
    borrow::Cow,
    fmt::Write as _,
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
};

use indicatif::{ProgressBar, ProgressStyle};
use reqwest::{Client, StatusCode, header};
use sha2::{Digest, Sha256};

use crate::{
    config::Config,
    error::{Result, VektorError},
    state::expand_data_dir,
};

// ---------------------------------------------------------------------------
// Static model table
// ---------------------------------------------------------------------------

/// One asset relative to both the pinned provider revision and the model cache.
pub struct Artifact {
    pub path: &'static str,
    pub bytes: u64,
    pub sha256: Cow<'static, str>,
}

/// Static descriptor for a downloadable ONNX model.
pub struct ModelSpec {
    /// HuggingFace repo id (e.g. `jinaai/jina-embeddings-v2-base-code`).
    pub model_name: &'static str,
    /// Embedding dimensionality — informational, used in progress messages.
    pub dim: usize,
    /// HuggingFace repo slug (e.g. `jinaai/jina-embeddings-v2-base-code`).
    pub hf_repo: &'static str,
    pub hf_revision: &'static str,
    pub artifacts: [Artifact; 2],
}

/// Default model: Jina v2 Base Code, 768-dimensional.
pub static JINA_V2_BASE_CODE: ModelSpec = ModelSpec {
    model_name: "jinaai/jina-embeddings-v2-base-code",
    dim: 768,
    hf_repo: "jinaai/jina-embeddings-v2-base-code",
    hf_revision: "9d61b434b354511c603038133a8c1ce2190e4d98",
    artifacts: [
        Artifact {
            path: "tokenizer.json",
            bytes: 2_561_316,
            sha256: Cow::Borrowed(
                "b01c78a902aa4facb2f47f95449f48e2f7bbfea5d2472ee2f6ce92323c6f86e5",
            ),
        },
        Artifact {
            path: "onnx/model.onnx",
            bytes: 641_517_466,
            sha256: Cow::Borrowed(
                "63363fc178428b74620c6f3780cbc7191883fa5c7f84c0945c45eb5c4256733b",
            ),
        },
    ],
};

/// Lite model: BAAI BGE-Small-EN-v1.5, 384-dimensional.
pub static BGE_SMALL_EN_V1_5: ModelSpec = ModelSpec {
    model_name: "BAAI/bge-small-en-v1.5",
    dim: 384,
    hf_repo: "BAAI/bge-small-en-v1.5",
    hf_revision: "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    artifacts: [
        Artifact {
            path: "tokenizer.json",
            bytes: 711_396,
            sha256: Cow::Borrowed(
                "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
            ),
        },
        Artifact {
            path: "onnx/model.onnx",
            bytes: 133_093_490,
            sha256: Cow::Borrowed(
                "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
            ),
        },
    ],
};

pub(crate) fn downloadable_model(model_name: &str) -> Option<&'static ModelSpec> {
    [&JINA_V2_BASE_CODE, &BGE_SMALL_EN_V1_5]
        .into_iter()
        .find(|spec| spec.model_name == model_name)
}

// ---------------------------------------------------------------------------
// Public entry point
// ---------------------------------------------------------------------------

/// Download all artifacts for the given model spec into the local model cache.
///
/// Uses `base_url` as the HuggingFace base (default: `https://huggingface.co`).
/// Tests pass a local `wiremock` URL here so no real network traffic occurs.
///
/// Prints progress to **stderr** via `indicatif`.
pub async fn download_model(spec: &ModelSpec, config: &Config, base_url: &str) -> Result<()> {
    let model_dir = resolve_model_dir(spec.model_name, config)?;
    fs::create_dir_all(&model_dir)?;
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(model_dir.join("download.lock"))?;
    lock.try_lock().map_err(|error| {
        VektorError::Download(format!(
            "cannot lock model cache {}: {error}",
            model_dir.display()
        ))
    })?;

    eprintln!(
        "Checking pinned assets for model '{}' ({}d, revision {}) in {}",
        spec.model_name,
        spec.dim,
        spec.hf_revision,
        model_dir.display()
    );

    let mut missing = Vec::new();
    for asset in &spec.artifacts {
        let local_path = model_dir.join(asset.path);
        if file_len(&local_path)? > 0 {
            if !verify_asset(&local_path, asset)? {
                return Err(VektorError::Download(format!(
                    "{} does not match the pinned SHA256 for '{}'; left it unchanged. \
                     If you supplied this file manually, you can use it without running the downloader. \
                     To install the pinned artifacts, back up this file outside the cache or use a fresh index.data_dir.",
                    local_path.display(),
                    spec.model_name,
                )));
            }
            eprintln!("  [verified] {}", asset.path);
        } else {
            missing.push((asset, local_path));
        }
    }
    let client = Client::new();
    for (asset, local_path) in &missing {
        if let Some(parent) = local_path.parent() {
            fs::create_dir_all(parent)?;
        }
        let url = format!(
            "{}/resolve/{}/{}",
            hf_repo_base(base_url, spec.hf_repo),
            spec.hf_revision,
            asset.path,
        );
        download_artifact(&client, &url, &part_file_path(local_path), asset).await?;
    }
    for (_, local_path) in missing {
        fs::rename(part_file_path(&local_path), local_path)?;
    }
    eprintln!(
        "Model '{}' cache files matched the pinned SHA256 checksums. \
         The model was not loaded; select this local ONNX model for indexing or serving.",
        spec.model_name,
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// Internal helpers
// ---------------------------------------------------------------------------

/// Build the `<base_url>/<hf_repo>` prefix for resolve URLs.
fn hf_repo_base(base_url: &str, hf_repo: &str) -> String {
    format!("{}/{}", base_url.trim_end_matches('/'), hf_repo)
}

fn file_len(path: &Path) -> Result<u64> {
    match fs::metadata(path) {
        Ok(meta) => Ok(meta.len()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(0),
        Err(error) => Err(error.into()),
    }
}

fn digest_hex(digest: &[u8]) -> String {
    let mut hex = String::with_capacity(digest.len() * 2);
    for byte in digest {
        write!(&mut hex, "{byte:02x}").expect("format into String");
    }
    hex
}

fn verify_asset(path: &Path, asset: &Artifact) -> Result<bool> {
    let mut file = File::open(path)?;
    if file.metadata()?.len() != asset.bytes {
        return Ok(false);
    }
    let mut hash = Sha256::new();
    let mut buffer = [0; 64 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            return Ok(digest_hex(&hash.finalize()) == asset.sha256);
        }
        hash.update(&buffer[..read]);
    }
}

async fn download_artifact(
    client: &Client,
    url: &str,
    part_path: &Path,
    asset: &Artifact,
) -> Result<()> {
    let mut part_len = file_len(part_path)?;
    if part_len >= asset.bytes {
        if verify_asset(part_path, asset)? {
            return Ok(());
        }
        fs::remove_file(part_path)?;
        part_len = 0;
    }

    let mut request = client.get(url);
    if part_len > 0 {
        request = request.header(header::RANGE, format!("bytes={part_len}-"));
    }
    let mut response = request.send().await.map_err(VektorError::Network)?;
    let status = response.status();
    if status != StatusCode::OK && status != StatusCode::PARTIAL_CONTENT {
        return Err(VektorError::Download(format!(
            "download failed for '{}': HTTP {status} (url={url})",
            asset.path
        )));
    }

    let append = part_len > 0 && status == StatusCode::PARTIAL_CONTENT;
    let mut bytes_written = if append { part_len } else { 0 };
    let pb = build_progress_bar(asset.bytes, asset.path);
    pb.set_position(bytes_written);
    {
        let mut file = if append {
            OpenOptions::new().append(true).open(part_path)?
        } else {
            File::create(part_path)?
        };
        while let Some(chunk) = response.chunk().await.map_err(VektorError::Network)? {
            bytes_written = bytes_written.saturating_add(chunk.len() as u64);
            if bytes_written > asset.bytes {
                return Err(VektorError::Download(format!(
                    "download exceeded the pinned size for '{}'; no file installed",
                    asset.path,
                )));
            }
            file.write_all(&chunk)?;
            pb.set_position(bytes_written);
        }
        file.flush()?;
    }
    pb.finish_and_clear();
    if bytes_written != asset.bytes {
        return Err(VektorError::Download(format!(
            "incomplete download for '{}': {bytes_written}/{} bytes; retry to resume",
            asset.path, asset.bytes,
        )));
    }
    if !verify_asset(part_path, asset)? {
        fs::remove_file(part_path)?;
        return Err(VektorError::Download(format!(
            "SHA256 mismatch for '{}'; no file installed. Retry for a fresh copy.",
            asset.path,
        )));
    }
    Ok(())
}

/// Path of the temporary in-progress file for `dest`.
fn part_file_path(dest: &Path) -> PathBuf {
    let mut name = dest
        .file_name()
        .expect("artifact path has a file name")
        .to_os_string();
    name.push(".part");
    dest.with_file_name(name)
}

/// Resolve `<data_dir>/models/<safe-model-name>/` using the same expansion
/// rules as the ONNX embedder (task 3.2) so paths match exactly.
fn resolve_model_dir(model_name: &str, config: &Config) -> Result<PathBuf> {
    let base = expand_data_dir(&config.index.data_dir)?;
    let safe = model_name.replace('/', "--");
    Ok(base.join("models").join(safe))
}

/// Construct an `indicatif` progress bar attached to **stderr**.
///
/// If `total == 0` the bar spins (unknown size); otherwise it shows bytes
/// transferred / total in human-readable form.
fn build_progress_bar(total: u64, display_name: &str) -> ProgressBar {
    let pb = if total > 0 {
        ProgressBar::new(total)
    } else {
        ProgressBar::new_spinner()
    };

    // indicatif writes to stderr by default when constructed via ProgressBar::new.
    // We force stderr explicitly to be safe.
    pb.set_draw_target(indicatif::ProgressDrawTarget::stderr());

    let style = ProgressStyle::with_template(
        "{msg} [{elapsed_precise}] [{wide_bar:.cyan/blue}] {bytes}/{total_bytes} ({eta})",
    )
    .unwrap_or_else(|_| ProgressStyle::default_bar())
    .progress_chars("=>-");

    pb.set_style(style);
    pb.set_message(format!("  {display_name}"));
    pb
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::{EmbeddingConfig, IndexConfig};
    use wiremock::matchers::{method, path};
    use wiremock::{Mock, MockServer, ResponseTemplate};

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    fn config_for(data_dir: &Path) -> Config {
        Config {
            index: IndexConfig {
                data_dir: data_dir.to_string_lossy().into_owned(),
                ..Default::default()
            },
            ..Default::default()
        }
    }

    fn config_for_lite(data_dir: &Path) -> Config {
        Config {
            embedding: EmbeddingConfig {
                onnx_model: "BAAI/bge-small-en-v1.5".into(),
                ..Default::default()
            },
            index: IndexConfig {
                data_dir: data_dir.to_string_lossy().into_owned(),
                ..Default::default()
            },
            ..Default::default()
        }
    }

    // -----------------------------------------------------------------------
    // Unit tests — path helpers (no network)
    // -----------------------------------------------------------------------

    #[test]
    fn models_download_resolve_model_dir_jina_default() {
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        let dir =
            resolve_model_dir("jinaai/jina-embeddings-v2-base-code", &config).expect("resolve dir");

        assert_eq!(
            dir,
            tmpdir
                .path()
                .join("models")
                .join("jinaai--jina-embeddings-v2-base-code")
        );
    }

    #[test]
    fn models_download_resolve_model_dir_lite() {
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for_lite(tmpdir.path());

        let dir = resolve_model_dir("BAAI/bge-small-en-v1.5", &config).expect("resolve dir");

        assert_eq!(
            dir,
            tmpdir.path().join("models").join("BAAI--bge-small-en-v1.5")
        );
    }

    #[test]
    fn models_download_part_file_path_appends_part_suffix() {
        let dest = PathBuf::from("/tmp/models/jinaai--jina/tokenizer.json");
        let part = part_file_path(&dest);
        assert_eq!(
            part,
            PathBuf::from("/tmp/models/jinaai--jina/tokenizer.json.part")
        );
    }

    #[test]
    fn models_download_hf_repo_base_builds_correct_url() {
        let base = hf_repo_base(
            "https://huggingface.co",
            "jinaai/jina-embeddings-v2-base-code",
        );
        assert_eq!(
            base,
            "https://huggingface.co/jinaai/jina-embeddings-v2-base-code"
        );
    }

    #[test]
    fn models_download_hf_repo_base_strips_trailing_slash() {
        let base = hf_repo_base("https://huggingface.co/", "BAAI/bge-small-en-v1.5");
        assert_eq!(base, "https://huggingface.co/BAAI/bge-small-en-v1.5");
    }

    #[test]
    fn models_download_static_table_jina_has_two_artifacts() {
        assert_eq!(JINA_V2_BASE_CODE.artifacts.len(), 2);
        assert_eq!(JINA_V2_BASE_CODE.dim, 768);
        assert!(
            JINA_V2_BASE_CODE
                .artifacts
                .iter()
                .any(|a| a.path == "tokenizer.json")
        );
        assert!(
            JINA_V2_BASE_CODE
                .artifacts
                .iter()
                .any(|a| a.path == "onnx/model.onnx")
        );
    }

    #[test]
    fn models_download_static_table_bge_has_two_artifacts() {
        assert_eq!(BGE_SMALL_EN_V1_5.artifacts.len(), 2);
        assert_eq!(BGE_SMALL_EN_V1_5.dim, 384);
        assert!(
            BGE_SMALL_EN_V1_5
                .artifacts
                .iter()
                .any(|a| a.path == "tokenizer.json")
        );
        assert!(
            BGE_SMALL_EN_V1_5
                .artifacts
                .iter()
                .any(|a| a.path == "onnx/model.onnx")
        );
    }

    // -----------------------------------------------------------------------
    // Integration tests — wiremock (local fixture server, no HuggingFace)
    // -----------------------------------------------------------------------

    /// Mount a wiremock route that serves `body` for `GET /<path>`.
    async fn mount_200(server: &MockServer, route_path: &str, body: Vec<u8>) {
        Mock::given(method("GET"))
            .and(path(route_path))
            .respond_with(
                ResponseTemplate::new(200)
                    .set_body_bytes(body)
                    .insert_header("content-type", "application/octet-stream"),
            )
            .mount(server)
            .await;
    }

    fn fixture_spec(model: &'static ModelSpec, bytes: [&[u8]; 2]) -> ModelSpec {
        ModelSpec {
            artifacts: std::array::from_fn(|i| Artifact {
                path: model.artifacts[i].path,
                bytes: bytes[i].len() as u64,
                sha256: Cow::Owned(digest_hex(&Sha256::digest(bytes[i]))),
            }),
            ..*model
        }
    }

    /// Fresh download installs both artifacts in the correct directories.
    #[tokio::test]
    async fn models_download_fresh_download_installs_both_artifacts() {
        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        // Serve tokenizer.json and onnx/model.onnx for the default (Jina) model.
        mount_200(
            &server,
            "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json",
            b"fake-tokenizer-content".to_vec(),
        )
        .await;
        mount_200(
            &server,
            "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/onnx/model.onnx",
            b"fake-onnx-content".to_vec(),
        )
        .await;

        let spec = fixture_spec(
            &JINA_V2_BASE_CODE,
            [b"fake-tokenizer-content", b"fake-onnx-content"],
        );
        download_model(&spec, &config, &server.uri())
            .await
            .expect("download should succeed");

        let model_dir = tmpdir
            .path()
            .join("models")
            .join("jinaai--jina-embeddings-v2-base-code");

        assert!(
            model_dir.join("tokenizer.json").exists(),
            "tokenizer.json must be installed"
        );
        assert!(
            model_dir.join("onnx").join("model.onnx").exists(),
            "onnx/model.onnx must be installed"
        );

        // Verify content (not truncated or corrupted).
        let tok = fs::read(model_dir.join("tokenizer.json")).expect("read tokenizer");
        assert_eq!(tok, b"fake-tokenizer-content");
        let onnx = fs::read(model_dir.join("onnx").join("model.onnx")).expect("read onnx");
        assert_eq!(onnx, b"fake-onnx-content");
    }

    /// Lite download uses the BGE model dir.
    #[tokio::test]
    async fn models_download_lite_installs_under_bge_dir() {
        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for_lite(tmpdir.path());

        mount_200(
            &server,
            "/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/tokenizer.json",
            b"bge-tokenizer".to_vec(),
        )
        .await;
        mount_200(
            &server,
            "/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/onnx/model.onnx",
            b"bge-onnx".to_vec(),
        )
        .await;

        let spec = fixture_spec(&BGE_SMALL_EN_V1_5, [b"bge-tokenizer", b"bge-onnx"]);
        download_model(&spec, &config, &server.uri())
            .await
            .expect("lite download should succeed");

        let model_dir = tmpdir.path().join("models").join("BAAI--bge-small-en-v1.5");

        assert!(model_dir.join("tokenizer.json").exists());
        assert!(model_dir.join("onnx").join("model.onnx").exists());
    }

    /// Idempotent: a second call with verified cache files must
    /// NOT issue a new GET (the file is unchanged and no second request is made).
    #[tokio::test]
    async fn models_download_idempotent_skips_existing_files() {
        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        // Pre-populate both artifact files so the downloader should skip.
        let model_dir = tmpdir
            .path()
            .join("models")
            .join("jinaai--jina-embeddings-v2-base-code");
        fs::create_dir_all(model_dir.join("onnx")).expect("mkdir");
        fs::write(model_dir.join("tokenizer.json"), b"existing-tok").expect("write tok");
        fs::write(model_dir.join("onnx").join("model.onnx"), b"existing-onnx").expect("write onnx");

        // No mock routes registered — any GET would fail the test (404 wiremock error).
        // The downloader must return Ok without issuing any request.
        let spec = fixture_spec(&JINA_V2_BASE_CODE, [b"existing-tok", b"existing-onnx"]);
        download_model(&spec, &config, &server.uri())
            .await
            .expect("idempotent call must succeed");

        // Files must remain unchanged.
        let tok = fs::read(model_dir.join("tokenizer.json")).expect("read");
        assert_eq!(tok, b"existing-tok");
    }

    /// Partial `.part` file + server returns HTTP 206 → append and succeed.
    #[tokio::test]
    async fn models_download_resume_206_appends_and_renames() {
        use wiremock::matchers::header_exists;

        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        let model_dir = tmpdir
            .path()
            .join("models")
            .join("jinaai--jina-embeddings-v2-base-code");
        fs::create_dir_all(&model_dir).expect("mkdir");

        // Pre-create a .part file with the first half of the content.
        let first_half = b"AAAA";
        let second_half = b"BBBB";
        let part_path = model_dir.join("tokenizer.json.part");
        fs::write(&part_path, first_half).expect("write part");

        // Mount a 206 response for the Range request for tokenizer.json.
        Mock::given(method("GET"))
            .and(path(
                "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json",
            ))
            .and(header_exists("range"))
            .respond_with(
                ResponseTemplate::new(206)
                    .set_body_bytes(second_half.to_vec())
                    .insert_header("content-type", "application/octet-stream"),
            )
            .mount(&server)
            .await;

        // onnx/model.onnx also needs a fresh (no range) download.
        mount_200(
            &server,
            "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/onnx/model.onnx",
            b"fake-onnx".to_vec(),
        )
        .await;

        let spec = fixture_spec(&JINA_V2_BASE_CODE, [b"AAAABBBB", b"fake-onnx"]);
        download_model(&spec, &config, &server.uri())
            .await
            .expect("resumed download should succeed");

        // tokenizer.json must be the concatenation of first_half + second_half.
        let tok = fs::read(model_dir.join("tokenizer.json")).expect("read");
        let mut expected = Vec::new();
        expected.extend_from_slice(first_half);
        expected.extend_from_slice(second_half);
        assert_eq!(
            tok, expected,
            "resumed content must be first_half + second_half"
        );

        // No .part file should remain.
        assert!(
            !part_path.exists(),
            "part file must be cleaned up after successful rename"
        );
    }

    /// If the server returns 200 in response to a range request (no range
    /// support), the partial is discarded and the full download proceeds cleanly.
    #[tokio::test]
    async fn models_download_server_ignores_range_restarts_cleanly() {
        use wiremock::matchers::header_exists;

        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        let model_dir = tmpdir
            .path()
            .join("models")
            .join("jinaai--jina-embeddings-v2-base-code");
        fs::create_dir_all(&model_dir).expect("mkdir");

        // Pre-create a stale .part file.
        let part_path = model_dir.join("tokenizer.json.part");
        fs::write(&part_path, b"stale-partial").expect("write stale part");

        let full_body = b"FULL-TOKENIZER-CONTENT";

        // Server returns 200 (not 206) even when a Range header is sent.
        Mock::given(method("GET"))
            .and(path(
                "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json",
            ))
            .and(header_exists("range"))
            .respond_with(
                ResponseTemplate::new(200)
                    .set_body_bytes(full_body.to_vec())
                    .insert_header("content-type", "application/octet-stream"),
            )
            .mount(&server)
            .await;

        mount_200(
            &server,
            "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/onnx/model.onnx",
            b"onnx-content".to_vec(),
        )
        .await;

        let spec = fixture_spec(&JINA_V2_BASE_CODE, [full_body, b"onnx-content"]);
        download_model(&spec, &config, &server.uri())
            .await
            .expect("restart download should succeed");

        let tok = fs::read(model_dir.join("tokenizer.json")).expect("read");
        assert_eq!(tok, full_body, "full body must be written after restart");

        // .part must be gone.
        assert!(
            !part_path.exists(),
            "stale part file must be removed after successful download"
        );
    }

    /// HTTP 404 from the server produces a clear error that names the artifact path.
    #[tokio::test]
    async fn models_download_http_404_yields_clear_error() {
        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        // tokenizer.json returns 404.
        Mock::given(method("GET"))
            .and(path(
                "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json",
            ))
            .respond_with(ResponseTemplate::new(404))
            .mount(&server)
            .await;

        let err = download_model(&JINA_V2_BASE_CODE, &config, &server.uri())
            .await
            .expect_err("404 must produce an error");

        let msg = err.to_string();
        assert!(
            msg.contains("tokenizer.json"),
            "error must name the artifact: {msg}"
        );
        assert!(
            msg.contains("404"),
            "error must include the HTTP status code: {msg}"
        );
        // Must NOT contain any secret or credential.
        assert!(!msg.contains("sk-"), "no API key in error: {msg}");
    }

    /// HTTP 500 from the server also produces a clear, non-panicking error.
    #[tokio::test]
    async fn models_download_http_500_yields_clear_error() {
        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        Mock::given(method("GET"))
            .and(path(
                "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json",
            ))
            .respond_with(ResponseTemplate::new(500))
            .mount(&server)
            .await;

        let err = download_model(&JINA_V2_BASE_CODE, &config, &server.uri())
            .await
            .expect_err("500 must produce an error");

        let msg = err.to_string();
        assert!(
            msg.contains("500") || msg.contains("tokenizer.json"),
            "error: {msg}"
        );
    }

    /// Zero-byte final file is treated as incomplete and re-downloaded.
    #[tokio::test]
    async fn models_download_zero_byte_final_file_is_redownloaded() {
        let server = MockServer::start().await;
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        let model_dir = tmpdir
            .path()
            .join("models")
            .join("jinaai--jina-embeddings-v2-base-code");
        fs::create_dir_all(model_dir.join("onnx")).expect("mkdir");

        // Write zero-byte tokenizer.json (truncation artifact).
        fs::write(model_dir.join("tokenizer.json"), b"").expect("write empty tok");
        fs::write(model_dir.join("onnx").join("model.onnx"), b"existing-onnx").expect("write onnx");

        mount_200(
            &server,
            "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json",
            b"fresh-tokenizer-content".to_vec(),
        )
        .await;

        // onnx/model.onnx is non-zero, so it must NOT issue a request.
        // (No mock route for it → any GET would produce a 404 and fail the test.)

        let spec = fixture_spec(
            &JINA_V2_BASE_CODE,
            [b"fresh-tokenizer-content", b"existing-onnx"],
        );
        download_model(&spec, &config, &server.uri())
            .await
            .expect("re-download of zero-byte file should succeed");

        let tok = fs::read(model_dir.join("tokenizer.json")).expect("read");
        assert_eq!(tok, b"fresh-tokenizer-content");
        // onnx must remain unchanged.
        let onnx = fs::read(model_dir.join("onnx").join("model.onnx")).expect("read onnx");
        assert_eq!(onnx, b"existing-onnx");
    }

    #[tokio::test]
    async fn models_download_rejects_wrong_bytes_with_correct_length() {
        let server = MockServer::start().await;
        let temp = tempfile::tempdir().unwrap();
        let config = config_for(temp.path());
        let spec = fixture_spec(&JINA_V2_BASE_CODE, [b"right", b"model"]);
        let dir = resolve_model_dir(spec.model_name, &config).unwrap();
        let dest = dir.join("tokenizer.json");
        fs::create_dir_all(&dir).unwrap();
        fs::write(&dest, b"wrong").unwrap();
        let error = download_model(&spec, &config, &server.uri())
            .await
            .unwrap_err();
        assert!(error.to_string().contains("left it unchanged"));
        assert_eq!(fs::read(&dest).unwrap(), b"wrong");
        assert!(server.received_requests().await.unwrap().is_empty());
    }

    #[tokio::test]
    async fn models_download_never_installs_corrupt_resumed_bytes_and_can_retry() {
        use wiremock::matchers::header;

        let server = MockServer::start().await;
        let temp = tempfile::tempdir().unwrap();
        let config = config_for(temp.path());
        let spec = fixture_spec(&JINA_V2_BASE_CODE, [b"abcdef", b"model"]);
        let dir = resolve_model_dir(spec.model_name, &config).unwrap();
        let dest = dir.join("tokenizer.json");
        fs::create_dir_all(&dir).unwrap();
        let part = part_file_path(&dest);
        fs::write(&part, b"BAD").unwrap();
        let route = "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/tokenizer.json";
        Mock::given(method("GET"))
            .and(path(route))
            .and(header("range", "bytes=3-"))
            .respond_with(ResponseTemplate::new(206).set_body_bytes(b"def"))
            .expect(1)
            .mount(&server)
            .await;
        let error = download_model(&spec, &config, &server.uri())
            .await
            .unwrap_err();
        assert!(error.to_string().contains("SHA256 mismatch"));
        assert!(!dest.exists());
        assert!(!part.exists());

        mount_200(&server, route, b"abcdef".to_vec()).await;
        mount_200(&server, "/jinaai/jina-embeddings-v2-base-code/resolve/9d61b434b354511c603038133a8c1ce2190e4d98/onnx/model.onnx", b"model".to_vec()).await;
        download_model(&spec, &config, &server.uri()).await.unwrap();
        assert_eq!(fs::read(dest).unwrap(), b"abcdef");
    }

    #[tokio::test]
    async fn models_download_does_not_publish_the_first_asset_if_the_second_fails() {
        let server = MockServer::start().await;
        let temp = tempfile::tempdir().unwrap();
        let config = config_for(temp.path());
        let spec = fixture_spec(&JINA_V2_BASE_CODE, [b"tokenizer", b"model"]);
        let dir = resolve_model_dir(spec.model_name, &config).unwrap();
        let url_prefix = format!("/{}/resolve/{}/", spec.hf_repo, spec.hf_revision);
        mount_200(
            &server,
            &format!("{url_prefix}tokenizer.json"),
            b"tokenizer".to_vec(),
        )
        .await;
        mount_200(
            &server,
            &format!("{url_prefix}onnx/model.onnx"),
            b"WRONG".to_vec(),
        )
        .await;
        let error = download_model(&spec, &config, &server.uri())
            .await
            .unwrap_err();
        assert!(error.to_string().contains("SHA256 mismatch"));
        assert!(!dir.join("tokenizer.json").exists());
        assert!(!dir.join("onnx/model.onnx").exists());
        assert_eq!(
            fs::read(dir.join("tokenizer.json.part")).unwrap(),
            b"tokenizer"
        );
    }

    // -----------------------------------------------------------------------
    #[tokio::test]
    async fn models_download_respects_an_existing_cache_lock() {
        let server = MockServer::start().await;
        let temp = tempfile::tempdir().unwrap();
        let config = config_for(temp.path());
        let dir = resolve_model_dir(JINA_V2_BASE_CODE.model_name, &config).unwrap();
        fs::create_dir_all(&dir).unwrap();
        let lock = File::create(dir.join("download.lock")).unwrap();
        lock.try_lock().unwrap();
        let error = download_model(&JINA_V2_BASE_CODE, &config, &server.uri())
            .await
            .unwrap_err();
        assert!(error.to_string().contains("cannot lock model cache"));
        assert!(server.received_requests().await.unwrap().is_empty());
        assert!(!dir.join("tokenizer.json.part").exists());
    }

    // -----------------------------------------------------------------------
    // Ignored smoke tests — require real HuggingFace network access
    // -----------------------------------------------------------------------

    /// Smoke test: downloads real artifacts from HuggingFace into a temp dir and
    /// verifies both files are present and non-empty.
    ///
    /// NOTE: artifact paths (`tokenizer.json`, `onnx/model.onnx`) must exist on
    /// the `jinaai/jina-embeddings-v2-base-code` HF repo. Verify manually if
    /// HuggingFace reorganizes the repo.
    ///
    /// Run: `cargo test models_download -- --ignored --nocapture`
    #[tokio::test]
    #[ignore = "requires HuggingFace network access; run manually to verify real artifact paths"]
    async fn models_download_smoke_real_hf_jina_default() {
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for(tmpdir.path());

        download_model(&JINA_V2_BASE_CODE, &config, "https://huggingface.co")
            .await
            .expect("real HuggingFace download should succeed");

        let model_dir = tmpdir
            .path()
            .join("models")
            .join("jinaai--jina-embeddings-v2-base-code");
        assert!(model_dir.join("tokenizer.json").exists());
        assert!(model_dir.join("onnx").join("model.onnx").exists());
        assert!(
            model_dir.join("tokenizer.json").metadata().unwrap().len() > 0,
            "tokenizer.json must not be empty"
        );
        assert!(
            model_dir
                .join("onnx")
                .join("model.onnx")
                .metadata()
                .unwrap()
                .len()
                > 0,
            "onnx/model.onnx must not be empty"
        );
    }

    /// Smoke test: downloads real BGE-small artifacts from HuggingFace.
    ///
    /// Run: `cargo test models_download -- --ignored --nocapture`
    #[tokio::test]
    #[ignore = "requires HuggingFace network access; run manually to verify real artifact paths"]
    async fn models_download_smoke_real_hf_bge_lite() {
        let tmpdir = tempfile::tempdir().expect("tempdir");
        let config = config_for_lite(tmpdir.path());

        download_model(&BGE_SMALL_EN_V1_5, &config, "https://huggingface.co")
            .await
            .expect("real HuggingFace lite download should succeed");

        let model_dir = tmpdir.path().join("models").join("BAAI--bge-small-en-v1.5");
        assert!(model_dir.join("tokenizer.json").exists());
        assert!(model_dir.join("onnx").join("model.onnx").exists());
    }
}
