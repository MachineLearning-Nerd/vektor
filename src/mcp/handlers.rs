use std::{
    collections::{HashMap, HashSet},
    future::Future,
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};

use rmcp::model::JsonObject;
use serde_json::{Value, json};

use crate::{
    cli::{IndexOptions, IndexStats},
    config::Config,
    context::{
        assembler::{ContextAssembler, RelatedExpansion, allows_context_path, source_window},
        cache::{CacheKey, QueryCache},
        types::{
            AssemblyConfig, BudgetMode, ChunkSource, Confidence, ContextChunk, ContextPackage,
            GapReason, PREVIEW_REASON,
        },
    },
    embedder::{Embedder, build_embedder},
    index_status::{IndexPhase, IndexStatusTracker, has_full_store, phase_from_disk, project_key},
    search::hybrid::{
        HybridResult, HybridSearchConfig, SearchMode, search_hybrid, search_hybrid_by_vector,
        search_keyword_only, search_semantic_only,
    },
    secrets::SecretDetector,
    shallow_indexer::ShallowIndexer,
    state::{FileStatus, HashStore, hash_file},
    text_index::{KeywordHit, TextIndex},
    vector_store::VectorStore,
};

const FILTERED_SEARCH_CANDIDATE_LIMIT: usize = 10_000;
const MIN_FILTERED_SEARCH_CANDIDATES: usize = 1_024;
const INDEX_HEALTH_CACHE_TTL: Duration = Duration::from_secs(30);

#[derive(Clone, Default)]
pub(crate) struct EmbedderCache {
    inner: Arc<tokio::sync::Mutex<HashMap<EmbedderCacheKey, Arc<dyn Embedder>>>>,
}

#[derive(Clone, PartialEq, Eq, Hash)]
struct EmbedderCacheKey {
    backend: String,
    data_dir: String,
    onnx_model: String,
    openai_base_url: String,
    openai_model: String,
    openai_api_key: String,
    fallback_to_onnx: bool,
    max_requests_per_minute: u32,
}

impl EmbedderCacheKey {
    fn from_config(config: &Config) -> Self {
        Self {
            backend: config.embedding.backend.clone(),
            data_dir: config.index.data_dir.clone(),
            onnx_model: config.embedding.onnx_model.clone(),
            openai_base_url: config.embedding.openai_base_url.clone(),
            openai_model: config.embedding.openai_model.clone(),
            openai_api_key: config.embedding.openai_api_key.clone(),
            fallback_to_onnx: config.embedding.fallback_to_onnx,
            max_requests_per_minute: config.embedding.max_requests_per_minute,
        }
    }
}

impl EmbedderCache {
    pub(crate) async fn get(&self, config: &Config) -> Result<Arc<dyn Embedder>, String> {
        let key = EmbedderCacheKey::from_config(config);
        if let Some(embedder) = self.inner.lock().await.get(&key).cloned() {
            return Ok(embedder);
        }

        let embedder: Arc<dyn Embedder> =
            Arc::from(build_embedder(config).map_err(|e| e.to_string())?);
        let mut cache = self.inner.lock().await;
        Ok(cache.entry(key).or_insert_with(|| embedder.clone()).clone())
    }
}

#[derive(Clone, Default)]
pub(crate) struct IndexHealthCache {
    inner: Arc<tokio::sync::Mutex<HashMap<IndexHealthCacheKey, CachedIndexHealth>>>,
}

#[derive(Clone, Default)]
pub(crate) struct ContextQueryCache {
    inner: Arc<tokio::sync::Mutex<QueryCache>>,
}

impl ContextQueryCache {
    async fn clear(&self) {
        self.inner.lock().await.clear();
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
struct IndexHealthCacheKey {
    root: PathBuf,
    data_dir: String,
    max_file_size_kb: u64,
}

impl IndexHealthCacheKey {
    fn from_config(root: &Path, config: &Config) -> Self {
        Self {
            root: root.to_path_buf(),
            data_dir: config.index.data_dir.clone(),
            max_file_size_kb: config.index.max_file_size_kb,
        }
    }
}

#[derive(Debug, Clone)]
struct CachedIndexHealth {
    computed_at: Instant,
    generation: Option<String>,
    health: IndexHealth,
}

impl IndexHealthCache {
    async fn get(&self, root: &Path, config: &Config) -> IndexHealth {
        let key = IndexHealthCacheKey::from_config(root, config);
        let generation = TextIndex::generation(root, config);
        if let Some(cached) = self.inner.lock().await.get(&key).cloned()
            && generation.is_some()
            && cached.generation == generation
            && cached.computed_at.elapsed() < INDEX_HEALTH_CACHE_TTL
        {
            return cached.health;
        }

        let health = index_health(root, config).await;
        self.inner.lock().await.insert(
            key,
            CachedIndexHealth {
                computed_at: Instant::now(),
                generation,
                health: health.clone(),
            },
        );
        health
    }

    pub(crate) async fn clear(&self) {
        self.inner.lock().await.clear();
    }
}

/// Build or refresh the local codebase index.
///
/// Async because it builds the embedder + LanceDB/Tantivy stores and runs the
/// shared index core. Reads the required `path` argument and optional
/// `force_full`, `extensions`, and `embedding_backend` arguments from the MCP
/// tool arguments, uses the served [`Config`], and calls the SAME
/// [`crate::cli::index_path_with_options`] core the `vektor index` CLI uses —
/// there is no duplicated indexing loop.
///
/// On success it returns real stats JSON
/// (`{ status, files, changed, unchanged, failed, chunks, embeddings, reused,
/// skipped_secrets }`). On any error it returns a JSON error object
/// (`{ status: "error", error: "<message>" }`) rather than panicking.
///
/// It NEVER writes to stdout: stdout is the stdio MCP transport channel, so all
/// diagnostics go through `tracing`.
#[allow(dead_code)]
pub async fn handle_index_codebase(args: Option<JsonObject>) -> Value {
    let config = match Config::load(None) {
        Ok(config) => config,
        Err(error) => {
            let message = error.to_string();
            tracing::error!(error = %message, "index_codebase failed");
            return json!({ "status": "error", "error": message });
        }
    };
    handle_index_codebase_with_config(args, config).await
}

pub async fn handle_index_codebase_with_config(args: Option<JsonObject>, config: Config) -> Value {
    handle_index_codebase_with_optional_cache(
        args,
        config,
        None,
        None,
        IndexStatusTracker::default(),
    )
    .await
}

#[allow(dead_code)]
pub(crate) async fn handle_index_codebase_with_caches(
    args: Option<JsonObject>,
    config: Config,
    health_cache: IndexHealthCache,
    context_cache: ContextQueryCache,
) -> Value {
    handle_index_codebase_with_state(
        args,
        config,
        health_cache,
        context_cache,
        IndexStatusTracker::default(),
    )
    .await
}

pub(crate) async fn handle_index_codebase_with_state(
    args: Option<JsonObject>,
    config: Config,
    health_cache: IndexHealthCache,
    context_cache: ContextQueryCache,
    status_tracker: IndexStatusTracker,
) -> Value {
    handle_index_codebase_with_optional_cache(
        args,
        config,
        Some(&health_cache),
        Some(&context_cache),
        status_tracker,
    )
    .await
}

async fn handle_index_codebase_with_optional_cache(
    args: Option<JsonObject>,
    config: Config,
    health_cache: Option<&IndexHealthCache>,
    context_cache: Option<&ContextQueryCache>,
    status_tracker: IndexStatusTracker,
) -> Value {
    // Production indexer: use the served config + run the shared CLI index core.
    let result = run_index_tool_with_cache_invalidation(
        args,
        |request| async move {
            let mut config = config;
            if let Some(backend) = request.embedding_backend {
                select_mcp_backend(&mut config, backend)?;
            }

            let options = IndexOptions {
                force: request.force,
                extensions: request.extensions,
            };
            let index_path = canonical_index_path(&request.path)?;
            let root = canonical_project_root(&request.path)?;
            let key = project_key(&root);
            let lease =
                crate::cli::IndexLease::acquire(&index_path, &config).map_err(|e| e.to_string())?;
            status_tracker.mark_building(&key);

            let result = async {
                let store = lease.open_store(&config).await?;
                if options.extensions.is_none()
                    && !TextIndex::open_readonly(&root, &config).is_ok_and(|index| index.is_ready())
                {
                    ShallowIndexer::build(&index_path, &config)?;
                    status_tracker.mark_partial(&key);
                }
                crate::cli::index_path_with_options(&lease, store, &index_path, &config, options)
                    .await
            }
            .await;
            let stats = match result {
                Ok(stats) => stats,
                Err(error) => {
                    restore_index_status_from_disk(&status_tracker, &root, &config, &key).await;
                    return Err(error.to_string());
                }
            };
            let text_ready = TextIndex::open_readonly(&root, &config)
                .map(|index| index.is_ready())
                .unwrap_or(false);
            if text_ready && stats.failed == 0 {
                status_tracker.mark_full(&key);
            } else {
                status_tracker.mark_partial(&key);
            }
            Ok(stats)
        },
        health_cache,
        context_cache,
    )
    .await;

    match result {
        Ok(value) => value,
        Err(message) => {
            tracing::error!(error = %message, "index_codebase failed");
            json!({ "status": "error", "error": message })
        }
    }
}

async fn restore_index_status_from_disk(
    status_tracker: &IndexStatusTracker,
    root: &Path,
    config: &Config,
    project_key: &str,
) {
    status_tracker.set_phase(project_key, phase_from_disk(root, config).await);
}

fn canonical_index_path(path: &str) -> Result<PathBuf, String> {
    Path::new(path)
        .canonicalize()
        .map_err(|error| format!("invalid path `{path}`: {error}"))
}

/// Generic core of the `index_codebase` tool: parse args, run `indexer`, map the
/// resulting [`IndexStats`] to JSON.
///
/// `indexer` is injected so tests can run the full tool flow (arg parsing →
/// index → stats JSON) with a FAKE embedder instead of the production
/// `index_path_with_options` (which needs a downloaded model). The production
/// handler passes the real shared core.
async fn run_index_tool<F, Fut>(args: Option<JsonObject>, indexer: F) -> Result<Value, String>
where
    F: FnOnce(IndexToolRequest) -> Fut,
    Fut: Future<Output = Result<IndexStats, String>>,
{
    let args = args.ok_or_else(|| "missing arguments: `path` is required".to_string())?;

    let path = parse_path_arg(&args)?;

    // MCP advertises `force_full`; the CLI calls the same flag `force`.
    let force = args
        .get("force_full")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let extensions = parse_extension_array(&args, "extensions")?;
    let embedding_backend = parse_embedding_backend(&args)?;

    tracing::info!(
        path,
        force,
        extensions = ?extensions,
        embedding_backend = ?embedding_backend,
        "index_codebase requested via MCP"
    );

    let stats = indexer(IndexToolRequest {
        path,
        force,
        extensions,
        embedding_backend,
    })
    .await?;
    Ok(stats_to_json(&stats))
}

async fn run_index_tool_with_cache_invalidation<F, Fut>(
    args: Option<JsonObject>,
    indexer: F,
    health_cache: Option<&IndexHealthCache>,
    context_cache: Option<&ContextQueryCache>,
) -> Result<Value, String>
where
    F: FnOnce(IndexToolRequest) -> Fut,
    Fut: Future<Output = Result<IndexStats, String>>,
{
    let result = run_index_tool(args, indexer).await;
    if let Some(cache) = health_cache {
        cache.clear().await;
    }
    if let Some(cache) = context_cache {
        cache.clear().await;
    }
    result
}

#[derive(Debug)]
struct IndexToolRequest {
    path: String,
    force: bool,
    extensions: Option<Vec<String>>,
    embedding_backend: Option<String>,
}

fn parse_extension_array(args: &JsonObject, name: &str) -> Result<Option<Vec<String>>, String> {
    let Some(value) = args.get(name) else {
        return Ok(None);
    };
    let Value::Array(values) = value else {
        return Err(format!("`{name}` must be an array of strings"));
    };

    let mut extensions = Vec::with_capacity(values.len());
    for value in values {
        let Value::String(raw) = value else {
            return Err(format!("`{name}` entries must be strings"));
        };
        let normalized = raw.trim().trim_start_matches('.').to_ascii_lowercase();
        if normalized.is_empty() {
            return Err(format!("`{name}` entries must not be empty"));
        }
        extensions.push(normalized);
    }

    Ok(Some(extensions))
}

// Only the server configuration can opt in to a remote provider. Neither a
// tool argument nor an index created by another process grants permission.
fn select_mcp_backend(config: &mut Config, backend: String) -> Result<(), String> {
    if backend == "openai" && config.embedding.backend != "openai" {
        return Err(
            "OpenAI-compatible embeddings are disabled by the server's embedding.backend setting."
                .into(),
        );
    }
    config.embedding.backend = backend;
    Ok(())
}

fn parse_embedding_backend(args: &JsonObject) -> Result<Option<String>, String> {
    let Some(value) = args.get("embedding_backend") else {
        return Ok(None);
    };
    let Value::String(raw) = value else {
        return Err("`embedding_backend` must be a string".to_string());
    };
    let backend = raw.trim().to_ascii_lowercase();
    if backend.is_empty() {
        return Err("`embedding_backend` must not be empty".to_string());
    }
    if !matches!(backend.as_str(), "onnx" | "openai") {
        return Err(format!(
            "unsupported `embedding_backend`: \"{raw}\"; supported values are \"onnx\" and \"openai\""
        ));
    }

    Ok(Some(backend))
}

/// Report per-file failures without discarding the run's counters.
fn stats_to_json(stats: &IndexStats) -> Value {
    json!({
        "status": if stats.failed == 0 { "indexed" } else { "partial" },
        "files": stats.files,
        "changed": stats.changed,
        "unchanged": stats.unchanged,
        "failed": stats.failed,
        "chunks": stats.chunks,
        "embeddings": stats.embeddings,
        "reused": stats.reused,
        "skipped_secrets": stats.skipped_secrets,
    })
}

#[allow(dead_code)]
pub async fn handle_search_code(args: Option<JsonObject>) -> Value {
    let config = match Config::load(None) {
        Ok(config) => config,
        Err(error) => {
            let message = error.to_string();
            tracing::error!(error = %message, "search_code failed");
            return json!({ "status": "error", "error": message });
        }
    };
    handle_search_code_with_config(args, config).await
}

pub async fn handle_search_code_with_config(args: Option<JsonObject>, config: Config) -> Value {
    handle_search_code_with_caches(
        args,
        config,
        EmbedderCache::default(),
        IndexHealthCache::default(),
    )
    .await
}

pub(crate) async fn handle_search_code_with_caches(
    args: Option<JsonObject>,
    config: Config,
    embedder_cache: EmbedderCache,
    health_cache: IndexHealthCache,
) -> Value {
    handle_search_code_with_state(
        args,
        config,
        embedder_cache,
        health_cache,
        IndexStatusTracker::default(),
    )
    .await
}

pub(crate) async fn handle_search_code_with_state(
    args: Option<JsonObject>,
    config: Config,
    embedder_cache: EmbedderCache,
    health_cache: IndexHealthCache,
    status_tracker: IndexStatusTracker,
) -> Value {
    let result = run_search_tool_with_status(
        args,
        config,
        &embedder_cache,
        &health_cache,
        Some(&status_tracker),
    )
    .await;

    match result {
        Ok(value) => value,
        Err(message) => {
            tracing::error!("search_code failed");
            json!({ "status": "error", "error": message })
        }
    }
}

pub(crate) async fn handle_resolve_python_symbol(
    args: Option<JsonObject>,
    config: Config,
) -> Value {
    let result = tokio::task::spawn_blocking(move || {
        let args = args.ok_or("missing arguments")?;
        if args.values().any(Value::is_null) {
            return Err("null arguments are not supported");
        }
        let request =
            serde_json::from_value::<crate::context::symbol::Request>(Value::Object(args))
                .map_err(|_| "expected path, file, symbol and valid options")?;
        request.resolve(&config)
    })
    .await
    .unwrap_or(Err("symbol lookup unavailable"));
    result.unwrap_or_else(|error| json!({"status": "error", "error": error}))
}

pub(crate) async fn handle_get_context_for_error(
    args: Option<JsonObject>,
    config: Config,
) -> Value {
    let result = tokio::task::spawn_blocking(move || {
        let args = args.ok_or("missing arguments")?;
        if args.values().any(Value::is_null) {
            return Err("null arguments are not supported");
        }
        let request =
            serde_json::from_value::<crate::context::failure::Request>(Value::Object(args))
                .map_err(|_| "expected path, error_text and valid options")?;
        request.assemble(&config)
    })
    .await
    .unwrap_or(Err("failure context unavailable"));
    result.unwrap_or_else(|error| json!({"status": "error", "error": error}))
}

#[allow(dead_code)]
pub async fn handle_get_context_for_prompt(args: Option<JsonObject>) -> Value {
    let config = match Config::load(None) {
        Ok(config) => config,
        Err(error) => {
            let message = error.to_string();
            tracing::error!(error = %message, "get_context_for_prompt failed");
            return json!({ "status": "error", "error": message });
        }
    };
    handle_get_context_for_prompt_with_config(args, config).await
}

pub async fn handle_get_context_for_prompt_with_config(
    args: Option<JsonObject>,
    config: Config,
) -> Value {
    handle_get_context_for_prompt_with_caches(
        args,
        config,
        EmbedderCache::default(),
        IndexHealthCache::default(),
        ContextQueryCache::default(),
    )
    .await
}

pub(crate) async fn handle_get_context_for_prompt_with_caches(
    args: Option<JsonObject>,
    config: Config,
    embedder_cache: EmbedderCache,
    health_cache: IndexHealthCache,
    context_cache: ContextQueryCache,
) -> Value {
    handle_get_context_for_prompt_with_state(
        args,
        config,
        embedder_cache,
        health_cache,
        context_cache,
        IndexStatusTracker::default(),
    )
    .await
}

pub(crate) async fn handle_get_context_for_prompt_with_state(
    args: Option<JsonObject>,
    config: Config,
    embedder_cache: EmbedderCache,
    health_cache: IndexHealthCache,
    context_cache: ContextQueryCache,
    status_tracker: IndexStatusTracker,
) -> Value {
    let result = run_context_tool_with_status(
        args,
        config,
        &embedder_cache,
        &health_cache,
        &context_cache,
        Some(&status_tracker),
    )
    .await;

    match result {
        Ok(value) => value,
        Err(message) => {
            tracing::error!("get_context_for_prompt failed");
            json!({ "status": "error", "error": message })
        }
    }
}

#[allow(dead_code)]
async fn run_search_tool(args: Option<JsonObject>) -> Result<Value, String> {
    let config = Config::load(None).map_err(|e| e.to_string())?;
    run_search_tool_with_config(
        args,
        config,
        &EmbedderCache::default(),
        &IndexHealthCache::default(),
    )
    .await
}

async fn run_search_tool_with_config(
    args: Option<JsonObject>,
    config: Config,
    embedder_cache: &EmbedderCache,
    health_cache: &IndexHealthCache,
) -> Result<Value, String> {
    run_search_tool_with_status(args, config, embedder_cache, health_cache, None).await
}

async fn run_search_tool_with_status(
    args: Option<JsonObject>,
    mut config: Config,
    embedder_cache: &EmbedderCache,
    health_cache: &IndexHealthCache,
    status_tracker: Option<&IndexStatusTracker>,
) -> Result<Value, String> {
    let request = parse_search_tool_request(args)?;
    let root = canonical_project_root(&request.path)?;

    run_search_request_with_status(
        &request,
        &root,
        &mut config,
        embedder_cache,
        health_cache,
        status_tracker,
    )
    .await
}

#[allow(dead_code)]
async fn run_search_request(
    request: &SearchToolRequest,
    root: &Path,
    config: &mut Config,
    embedder_cache: &EmbedderCache,
    health_cache: &IndexHealthCache,
) -> Result<Value, String> {
    run_search_request_with_status(request, root, config, embedder_cache, health_cache, None).await
}

async fn run_search_request_with_status(
    request: &SearchToolRequest,
    root: &Path,
    config: &mut Config,
    embedder_cache: &EmbedderCache,
    health_cache: &IndexHealthCache,
    status_tracker: Option<&IndexStatusTracker>,
) -> Result<Value, String> {
    if let Some(tracker) = status_tracker {
        match tracker.status_for_root(root, config).await {
            IndexPhase::Building => {
                return Ok(search_results_to_json(
                    &[],
                    request.mode,
                    0,
                    IndexPhase::Building.as_str(),
                    0.0,
                    vec!["index is building; results are unavailable until shallow indexing completes".to_string()],
                ));
            }
            IndexPhase::Partial => {
                return run_search_text_index_only_cached(
                    request,
                    root,
                    config,
                    Some(health_cache),
                    IndexPhase::Partial,
                )
                .await;
            }
            IndexPhase::Full => {}
        }
    }

    if request.mode == SearchMode::Keyword {
        return run_search_keyword_only_cached(request, root, config, Some(health_cache)).await;
    }

    apply_indexed_backend(root, config)?;
    ensure_vector_index_exists(root, config)?;
    let embedder = embedder_cache.get(config).await?;

    run_search_with_embedder_cached(request, root, config, embedder.as_ref(), Some(health_cache))
        .await
}

#[allow(dead_code)]
async fn run_search_keyword_only(
    request: &SearchToolRequest,
    root: &Path,
    config: &Config,
) -> Result<Value, String> {
    run_search_keyword_only_cached(request, root, config, None).await
}

async fn run_search_keyword_only_cached(
    request: &SearchToolRequest,
    root: &Path,
    config: &Config,
    health_cache: Option<&IndexHealthCache>,
) -> Result<Value, String> {
    tracing::info!(
        path = %root.display(),
        query_bytes = request.query.len(),
        top_k = request.top_k,
        mode = ?request.mode,
        "search_code requested via MCP"
    );

    let filter = extension_filter_predicate(request.filter_ext.as_deref());
    let search_limit = expanded_search_limit(request.top_k, request.filter_ext.is_some());
    let (results, search_time_ms) =
        search_project_keyword_only(&request.query, search_limit, filter, root, config)
            .await
            .map_err(|e| e.to_string())?;
    let results = filter_results(
        results,
        &ResultFilters {
            filter_ext: request.filter_ext.as_deref(),
            min_relevance: None,
            include_docs: true,
            scope: None,
            max_files: None,
            limit: Some(request.top_k),
        },
    );
    let IndexHealth {
        mut status,
        coverage_pct,
        mut warnings,
    } = index_health_for(root, config, health_cache).await;
    if let Some(meta) = VectorStore::load_meta(root, config).map_err(|e| e.to_string())?
        && let Some(warning) = meta
            .legacy_pooling_warning(root, config)
            .map_err(|e| e.to_string())?
    {
        status = "partial".to_owned();
        warnings.push(warning);
    }
    if request.bypass_cache {
        warnings.push(
            "`bypass_cache` was accepted, but Phase 4 does not implement query caching".to_string(),
        );
    }

    Ok(search_results_to_json(
        &results,
        request.mode,
        search_time_ms,
        &status,
        coverage_pct,
        warnings,
    ))
}

async fn run_search_text_index_only_cached(
    request: &SearchToolRequest,
    root: &Path,
    config: &Config,
    health_cache: Option<&IndexHealthCache>,
    phase: IndexPhase,
) -> Result<Value, String> {
    tracing::info!(
        path = %root.display(),
        query_bytes = request.query.len(),
        top_k = request.top_k,
        mode = ?request.mode,
        index_status = phase.as_str(),
        "search_code requested via MCP using shallow keyword tier"
    );

    let search_limit = expanded_search_limit(request.top_k, request.filter_ext.is_some());
    let (results, search_time_ms) =
        search_project_text_index_only(&request.query, search_limit, root, config)
            .map_err(|e| e.to_string())?;
    let results = filter_results(
        results,
        &ResultFilters {
            filter_ext: request.filter_ext.as_deref(),
            min_relevance: None,
            include_docs: true,
            scope: None,
            max_files: None,
            limit: Some(request.top_k),
        },
    );
    let health = index_health_for_phase(root, config, health_cache, phase).await;
    Ok(search_results_to_json(
        &results,
        SearchMode::Keyword,
        search_time_ms,
        &health.status,
        health.coverage_pct,
        health.warnings,
    ))
}

#[allow(dead_code)]
async fn run_search_with_embedder(
    request: &SearchToolRequest,
    root: &Path,
    config: &Config,
    embedder: &dyn Embedder,
) -> Result<Value, String> {
    run_search_with_embedder_cached(request, root, config, embedder, None).await
}

async fn run_search_with_embedder_cached(
    request: &SearchToolRequest,
    root: &Path,
    config: &Config,
    embedder: &dyn Embedder,
    health_cache: Option<&IndexHealthCache>,
) -> Result<Value, String> {
    tracing::info!(
        path = %root.display(),
        query_bytes = request.query.len(),
        top_k = request.top_k,
        mode = ?request.mode,
        "search_code requested via MCP"
    );

    let filter = extension_filter_predicate(request.filter_ext.as_deref());
    let search_limit = expanded_search_limit(request.top_k, request.filter_ext.is_some());
    let (results, search_time_ms) = search_project(
        &request.query,
        request.mode,
        search_limit,
        filter,
        root,
        config,
        embedder,
    )
    .await
    .map_err(|e| e.to_string())?;
    let results = filter_results(
        results,
        &ResultFilters {
            filter_ext: request.filter_ext.as_deref(),
            min_relevance: None,
            include_docs: true,
            scope: None,
            max_files: None,
            limit: Some(request.top_k),
        },
    );
    let IndexHealth {
        status,
        coverage_pct,
        mut warnings,
    } = index_health_for(root, config, health_cache).await;
    if request.bypass_cache {
        warnings.push(
            "`bypass_cache` was accepted, but Phase 4 does not implement query caching".to_string(),
        );
    }

    Ok(search_results_to_json(
        &results,
        request.mode,
        search_time_ms,
        &status,
        coverage_pct,
        warnings,
    ))
}

#[allow(dead_code)]
async fn run_context_tool(args: Option<JsonObject>) -> Result<Value, String> {
    let config = Config::load(None).map_err(|e| e.to_string())?;
    run_context_tool_with_config(
        args,
        config,
        &EmbedderCache::default(),
        &IndexHealthCache::default(),
        &ContextQueryCache::default(),
    )
    .await
}

async fn run_context_tool_with_config(
    args: Option<JsonObject>,
    config: Config,
    embedder_cache: &EmbedderCache,
    health_cache: &IndexHealthCache,
    context_cache: &ContextQueryCache,
) -> Result<Value, String> {
    run_context_tool_with_status(
        args,
        config,
        embedder_cache,
        health_cache,
        context_cache,
        None,
    )
    .await
}

async fn run_context_tool_with_status(
    args: Option<JsonObject>,
    mut config: Config,
    embedder_cache: &EmbedderCache,
    health_cache: &IndexHealthCache,
    context_cache: &ContextQueryCache,
    status_tracker: Option<&IndexStatusTracker>,
) -> Result<Value, String> {
    let request = parse_context_tool_request(args)?;
    let root = canonical_project_root(&request.path)?;

    if let Some(tracker) = status_tracker {
        match tracker.status_for_root(&root, &config).await {
            IndexPhase::Building => {
                return assemble_context_from_results(
                    &request,
                    &root,
                    &config,
                    ContextAssemblyRun {
                        results: Vec::new(),
                        search_time_ms: 0,
                        cache_hit: false,
                        phase: IndexPhase::Building,
                    },
                    Some(health_cache),
                )
                .await;
            }
            IndexPhase::Partial => {
                let run = if request.budget_mode == BudgetMode::Rendered {
                    ContextAssemblyRun {
                        results: Vec::new(),
                        search_time_ms: 0,
                        cache_hit: false,
                        phase: IndexPhase::Partial,
                    }
                } else {
                    context_candidates(&request, &root, &config, Some(context_cache), None).await?
                };
                return assemble_context_from_results(
                    &request,
                    &root,
                    &config,
                    run,
                    Some(health_cache),
                )
                .await;
            }
            IndexPhase::Full => {}
        }
    }

    apply_indexed_backend(&root, &mut config)?;
    let embedder = embedder_cache.get(&config).await?;

    run_context_with_embedder_cached(
        &request,
        &root,
        &config,
        embedder.as_ref(),
        Some(health_cache),
        Some(context_cache),
    )
    .await
}

struct ContextAssemblyRun {
    results: Vec<HybridResult>,
    search_time_ms: u128,
    cache_hit: bool,
    phase: IndexPhase,
}

async fn assemble_context_from_results(
    request: &ContextToolRequest,
    root: &Path,
    config: &Config,
    run: ContextAssemblyRun,
    health_cache: Option<&IndexHealthCache>,
) -> Result<Value, String> {
    let health = index_health_for_phase(root, config, health_cache, run.phase).await;
    let assembly_config = AssemblyConfig {
        token_budget: request.token_budget,
        budget_mode: request.budget_mode,
        max_files: request.max_files,
        include_related: request.include_related,
        min_relevance: request.min_relevance,
        deduplicate: true,
        include_docs: request.include_docs,
        scope: request.scope.clone(),
    };
    let assembler = ContextAssembler::with_status(&health.status).with_metadata(
        run.search_time_ms,
        health.coverage_pct,
        run.cache_hit,
    );
    let package = assembler
        .assemble::<VectorStore>(run.results, &assembly_config, None)
        .await
        .map_err(|e| e.to_string())?;

    Ok(context_package_to_json(&package, health.warnings))
}

#[allow(dead_code)]
async fn run_context_with_embedder(
    request: &ContextToolRequest,
    root: &Path,
    config: &Config,
    embedder: &dyn Embedder,
) -> Result<Value, String> {
    run_context_with_embedder_cached(request, root, config, embedder, None, None).await
}

async fn run_context_with_embedder_cached(
    request: &ContextToolRequest,
    root: &Path,
    config: &Config,
    embedder: &dyn Embedder,
    health_cache: Option<&IndexHealthCache>,
    context_cache: Option<&ContextQueryCache>,
) -> Result<Value, String> {
    tracing::info!(
        path = %root.display(),
        query_bytes = request.query.len(),
        max_files = request.max_files,
        min_relevance = request.min_relevance,
        include_docs = request.include_docs,
        scope = ?request.scope,
        "get_context_for_prompt requested via MCP"
    );

    let hybrid = ContextHybrid::new(embedder);
    // Status tracking can be Full while health reports a degraded index.
    // Strict mode abstains before candidate retrieval in that case.
    let assembly_config = AssemblyConfig {
        token_budget: request.token_budget,
        budget_mode: request.budget_mode,
        max_files: request.max_files,
        include_related: request.include_related,
        min_relevance: request.min_relevance,
        deduplicate: true,
        include_docs: request.include_docs,
        scope: request.scope.clone(),
    };
    let strict_health = if request.budget_mode == BudgetMode::Rendered {
        let health = index_health_for(root, config, health_cache).await;
        if health.status != "full" {
            let empty = ContextAssembler::with_status(&health.status)
                .with_metadata(0, health.coverage_pct, false)
                .assemble::<VectorStore>(Vec::new(), &assembly_config, None)
                .await
                .map_err(|e| e.to_string())?;
            return Ok(context_package_to_json(&empty, health.warnings));
        }
        Some(health)
    } else {
        None
    };
    let run = context_candidates(request, root, config, context_cache, Some(&hybrid)).await?;
    let health = match strict_health {
        Some(health) => health,
        None => index_health_for(root, config, health_cache).await,
    };
    let related = if request.include_related {
        let (store, query_vec) = hybrid.prepare(root, config, &request.query).await?;
        Some(RelatedExpansion { query_vec, store })
    } else {
        None
    };
    let assembler = ContextAssembler::with_status(&health.status).with_metadata(
        run.search_time_ms,
        health.coverage_pct,
        run.cache_hit,
    );
    #[cfg(feature = "ranking-trace")]
    let trace = request.trace_candidates.then(|| {
        run.results
            .iter()
            .filter(|hit| !hit.is_preview)
            .filter(|hit| {
                allows_context_path(
                    &hit.rel_path,
                    request.include_docs,
                    request.scope.as_deref(),
                )
            })
            .map(|hit| json!([hit.rel_path, hit.start_line, hit.end_line]))
            .collect::<Vec<_>>()
    });
    let package = assembler
        .assemble(run.results, &assembly_config, related)
        .await
        .map_err(|e| e.to_string())?;

    let response = context_package_to_json(&package, health.warnings);
    #[cfg(feature = "ranking-trace")]
    if let Some(candidates) = trace {
        let mut response = response;
        response["metadata"]["ranked_spans"] = Value::Array(candidates);
        return Ok(response);
    }
    Ok(response)
}

// Share one query embedding across backfill and related expansion, without
// opening the vector store for a cache hit that needs neither.
struct ContextHybrid<'a> {
    embedder: &'a dyn Embedder,
    prepared: tokio::sync::OnceCell<(VectorStore, Vec<f32>)>,
}

impl<'a> ContextHybrid<'a> {
    fn new(embedder: &'a dyn Embedder) -> Self {
        Self {
            embedder,
            prepared: tokio::sync::OnceCell::new(),
        }
    }

    async fn prepare(
        &self,
        root: &Path,
        config: &Config,
        query: &str,
    ) -> Result<&(VectorStore, Vec<f32>), String> {
        self.prepared
            .get_or_try_init(|| async {
                let store = VectorStore::open_existing_for_model(
                    root,
                    config,
                    self.embedder.dim(),
                    self.embedder.index_identity(),
                )
                .await
                .map_err(|e| e.to_string())?;
                let vector = self
                    .embedder
                    .embed_query(query)
                    .await
                    .map_err(|e| e.to_string())?;
                Ok((store, vector))
            })
            .await
    }
}

async fn context_candidates(
    request: &ContextToolRequest,
    root: &Path,
    config: &Config,
    cache: Option<&ContextQueryCache>,
    hybrid: Option<&ContextHybrid<'_>>,
) -> Result<ContextAssemblyRun, String> {
    let (mode, phase) = if hybrid.is_some() {
        (SearchMode::Hybrid, IndexPhase::Full)
    } else {
        (SearchMode::Keyword, IndexPhase::Partial)
    };
    let generation = TextIndex::generation(root, config);
    let cache = cache.filter(|_| generation.is_some());
    let identity = hybrid.map_or("", |h| h.embedder.index_identity());
    let project = format!(
        "{}:{}:{identity}",
        project_key(root),
        generation.unwrap_or_default()
    );
    let mut depth = expanded_search_limit(request.max_files.saturating_mul(4).max(8), true);
    let mut cache_hit = true;
    let mut search_time_ms = 0;
    loop {
        let key = CacheKey::new(&request.query, mode, &project, depth);
        let cached = match cache {
            Some(cache) if !request.bypass_cache => cache.inner.lock().await.get(&key),
            _ => None,
        };
        let results = if let Some(cached) = cached {
            cached
        } else {
            cache_hit = false;
            let start = Instant::now();
            let results = if let Some(hybrid) = hybrid {
                let (store, vector) = hybrid.prepare(root, config, &request.query).await?;
                let index = TextIndex::open_readonly(root, config).map_err(|e| e.to_string())?;
                search_hybrid_by_vector(&request.query, vector, depth, store, &index)
                    .await
                    .map_err(|e| e.to_string())?
            } else {
                search_project_text_index_only(&request.query, depth, root, config)
                    .map_err(|e| e.to_string())?
                    .0
            };
            search_time_ms += start.elapsed().as_millis();
            let results = Arc::new(results);
            if let Some(cache) = cache {
                cache.inner.lock().await.put(key, Arc::clone(&results));
            }
            results
        };

        // A full global pool can hide every allowed path. Don't widen for a
        // token or relevance cutoff, or beyond the existing retrieval cap.
        if depth < FILTERED_SEARCH_CANDIDATE_LIMIT
            && results.len() == depth
            && !results.iter().any(|hit| {
                allows_context_path(
                    &hit.rel_path,
                    request.include_docs,
                    request.scope.as_deref(),
                )
            })
        {
            depth = (depth * 2).min(FILTERED_SEARCH_CANDIDATE_LIMIT);
            continue;
        }
        return Ok(ContextAssemblyRun {
            results: Arc::unwrap_or_clone(results),
            search_time_ms,
            cache_hit,
            phase,
        });
    }
}

fn search_project_text_index_only(
    query: &str,
    top_k: usize,
    root: &Path,
    config: &Config,
) -> crate::error::Result<(Vec<HybridResult>, u128)> {
    let started_at = Instant::now();
    let text_index = TextIndex::open_readonly(root, config)?;
    let results = text_index
        .search(query, top_k)?
        .into_iter()
        .map(keyword_hit_to_result)
        .collect();

    Ok((results, started_at.elapsed().as_millis()))
}

fn keyword_hit_to_result(hit: KeywordHit) -> HybridResult {
    HybridResult {
        is_preview: hit.is_preview,
        chunk_id: hit.chunk_id,
        rel_path: hit.rel_path,
        start_line: hit.start_line,
        end_line: hit.end_line,
        symbol_name: hit.symbol_name,
        symbol_type: None,
        language: hit.language,
        content: hit.content,
        relevance_score: hit.score,
        semantic_score: None,
        keyword_score: Some(hit.score),
        last_modified: 0,
    }
}

async fn search_project(
    query: &str,
    mode: SearchMode,
    top_k: usize,
    filter: Option<String>,
    root: &Path,
    config: &Config,
    embedder: &dyn Embedder,
) -> crate::error::Result<(Vec<HybridResult>, u128)> {
    let started_at = Instant::now();
    let store = VectorStore::open_existing_for_model(
        root,
        config,
        embedder.dim(),
        embedder.index_identity(),
    )
    .await?;
    let mut search_config = HybridSearchConfig::new(mode, top_k);
    search_config.filter = filter;
    let results = if mode == SearchMode::Semantic {
        search_semantic_only(query, &search_config, &store, embedder).await?
    } else {
        let text_index = TextIndex::open_readonly(root, config)?;
        search_hybrid(query, &search_config, &store, &text_index, embedder).await?
    };

    Ok((results, started_at.elapsed().as_millis()))
}

async fn search_project_keyword_only(
    query: &str,
    top_k: usize,
    filter: Option<String>,
    root: &Path,
    config: &Config,
) -> crate::error::Result<(Vec<HybridResult>, u128)> {
    let started_at = Instant::now();
    let store = VectorStore::open_existing(root, config).await?;
    let text_index = TextIndex::open_readonly(root, config)?;
    let mut search_config = HybridSearchConfig::new(SearchMode::Keyword, top_k);
    search_config.filter = filter;
    let results = search_keyword_only(query, &search_config, &store, &text_index).await?;

    Ok((results, started_at.elapsed().as_millis()))
}

fn apply_indexed_backend(root: &Path, config: &mut Config) -> Result<(), String> {
    let Some(meta) = VectorStore::load_meta(root, config).map_err(|e| e.to_string())? else {
        return Ok(());
    };

    if let Some(warning) = meta
        .legacy_pooling_warning(root, config)
        .map_err(|e| e.to_string())?
    {
        return Err(warning);
    }
    let local =
        meta.model_name == crate::embedder::OnnxEmbedder::index_model(&config.embedding.onnx_model);
    let remote = meta.model_name == config.embedding.openai_model;
    match (local, remote) {
        (true, false) => select_mcp_backend(config, "onnx".into()),
        (false, true) => select_mcp_backend(config, "openai".into()),
        // A model name shared by both providers cannot disambiguate them.
        _ => Ok(()),
    }
}

fn ensure_vector_index_exists(root: &Path, config: &Config) -> Result<(), String> {
    if VectorStore::load_meta(root, config)
        .map_err(|e| e.to_string())?
        .is_some()
    {
        return Ok(());
    }

    Err(format!(
        "vector index not found for {}; run `vektor index` first",
        root.display()
    ))
}

#[derive(Debug)]
struct SearchToolRequest {
    path: String,
    query: String,
    top_k: usize,
    mode: SearchMode,
    filter_ext: Option<Vec<String>>,
    bypass_cache: bool,
}

fn parse_search_tool_request(args: Option<JsonObject>) -> Result<SearchToolRequest, String> {
    let args =
        args.ok_or_else(|| "missing arguments: `query` and `path` are required".to_string())?;

    let query = args
        .get("query")
        .and_then(Value::as_str)
        .ok_or_else(|| "missing or non-string `query` argument".to_string())?
        .trim()
        .to_string();
    if query.is_empty() {
        return Err("`query` must not be empty".to_string());
    }

    let path = parse_path_arg(&args)?;

    let top_k = match args.get("top_k") {
        Some(value) => {
            let raw = value
                .as_u64()
                .ok_or_else(|| "`top_k` must be a positive integer".to_string())?;
            if raw == 0 {
                return Err("`top_k` must be at least 1".to_string());
            }
            usize::try_from(raw).map_err(|_| "`top_k` is too large".to_string())?
        }
        None => 8,
    };

    let mode = match args.get("mode") {
        Some(value) => {
            let raw = value
                .as_str()
                .ok_or_else(|| "`mode` must be a string".to_string())?;
            SearchMode::parse(raw).map_err(|e| e.to_string())?
        }
        None => SearchMode::Hybrid,
    };

    let bypass_cache = parse_bool_arg(&args, "bypass_cache", false)?;
    let filter_ext = parse_extension_array(&args, "filter_ext")?;

    Ok(SearchToolRequest {
        path,
        query,
        top_k,
        mode,
        filter_ext,
        bypass_cache,
    })
}

#[derive(Debug)]
struct ContextToolRequest {
    path: String,
    query: String,
    token_budget: usize,
    budget_mode: BudgetMode,
    max_files: usize,
    include_related: bool,
    min_relevance: f32,
    include_docs: bool,
    bypass_cache: bool,
    #[cfg(feature = "ranking-trace")]
    trace_candidates: bool,
    scope: Option<String>,
}

fn parse_context_tool_request(args: Option<JsonObject>) -> Result<ContextToolRequest, String> {
    let args =
        args.ok_or_else(|| "missing arguments: `query` and `path` are required".to_string())?;

    let query = args
        .get("query")
        .and_then(Value::as_str)
        .ok_or_else(|| "missing or non-string `query` argument".to_string())?
        .trim()
        .to_string();
    if query.is_empty() {
        return Err("`query` must not be empty".to_string());
    }

    let path = parse_path_arg(&args)?;

    let token_budget = parse_positive_usize_arg(&args, "token_budget", 8_000)?;
    let budget_mode = match args.get("budget_mode") {
        None => BudgetMode::Source,
        Some(value) => match value.as_str() {
            Some("source") => BudgetMode::Source,
            Some("rendered") => BudgetMode::Rendered,
            _ => return Err("`budget_mode` must be 'source' or 'rendered'".to_string()),
        },
    };
    let max_files = parse_positive_usize_arg(&args, "max_files", 10)?;
    let include_related = parse_bool_arg(&args, "include_related", true)?;
    let min_relevance = parse_min_relevance(&args)?;
    let include_docs = parse_bool_arg(&args, "include_docs", true)?;
    let bypass_cache = parse_bool_arg(&args, "bypass_cache", false)?;
    let scope = parse_scope(&args)?;

    Ok(ContextToolRequest {
        path,
        query,
        token_budget,
        budget_mode,
        max_files,
        include_related,
        min_relevance,
        include_docs,
        bypass_cache,
        #[cfg(feature = "ranking-trace")]
        trace_candidates: parse_bool_arg(&args, "trace_candidates", false)?,
        scope,
    })
}

fn parse_positive_usize_arg(
    args: &JsonObject,
    name: &str,
    default: usize,
) -> Result<usize, String> {
    let Some(value) = args.get(name) else {
        return Ok(default);
    };
    let raw = value
        .as_u64()
        .ok_or_else(|| format!("`{name}` must be a positive integer"))?;
    if raw == 0 {
        return Err(format!("`{name}` must be at least 1"));
    }
    usize::try_from(raw).map_err(|_| format!("`{name}` is too large"))
}

fn parse_path_arg(args: &JsonObject) -> Result<String, String> {
    let raw = args
        .get("path")
        .and_then(Value::as_str)
        .ok_or_else(|| "missing or non-string `path` argument".to_string())?;
    let path = raw.trim();
    if path.is_empty() {
        return Err("`path` must not be empty".to_string());
    }
    Ok(path.to_string())
}

fn parse_bool_arg(args: &JsonObject, name: &str, default: bool) -> Result<bool, String> {
    match args.get(name) {
        Some(value) => value
            .as_bool()
            .ok_or_else(|| format!("`{name}` must be a boolean")),
        None => Ok(default),
    }
}

fn parse_min_relevance(args: &JsonObject) -> Result<f32, String> {
    let Some(value) = args.get("min_relevance") else {
        return Ok(0.5);
    };
    let raw = value
        .as_f64()
        .ok_or_else(|| "`min_relevance` must be a number".to_string())?;
    if !(0.0..=1.0).contains(&raw) {
        return Err("`min_relevance` must be between 0.0 and 1.0".to_string());
    }
    Ok(raw as f32)
}

fn parse_scope(args: &JsonObject) -> Result<Option<String>, String> {
    let Some(value) = args.get("scope") else {
        return Ok(None);
    };
    let raw = value
        .as_str()
        .ok_or_else(|| "`scope` must be a string".to_string())?;
    let scope = normalize_scope(raw);
    if scope.is_empty() {
        return Err("`scope` must not be empty".to_string());
    }
    if scope.split('/').any(|part| part == "..") {
        return Err("`scope` must not contain parent directory components".to_string());
    }
    Ok(Some(scope))
}

fn normalize_scope(scope: &str) -> String {
    scope
        .trim()
        .replace('\\', "/")
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect::<Vec<_>>()
        .join("/")
}

fn canonical_project_root(path: &str) -> Result<PathBuf, String> {
    let canonical = Path::new(path)
        .canonicalize()
        .map_err(|e| format!("invalid `path` argument `{path}`: {e}"))?;
    if canonical.is_file() {
        return canonical
            .parent()
            .map(Path::to_path_buf)
            .ok_or_else(|| format!("invalid `path` argument `{path}`: file has no parent"));
    }
    Ok(canonical)
}

fn search_results_to_json(
    results: &[HybridResult],
    mode: SearchMode,
    search_time_ms: u128,
    index_status: &str,
    index_coverage_pct: f64,
    missing_context_warnings: Vec<String>,
) -> Value {
    let max_score = max_relevance_score(results);
    json!({
        "results": results
            .iter()
            .map(|result| search_result_to_json(result, max_score))
            .collect::<Vec<_>>(),
        "metadata": {
            "search_time_ms": search_time_ms,
            "mode": search_mode_name(mode),
            "cache_hit": false,
            "index_status": index_status,
            "index_coverage_pct": index_coverage_pct,
            "result_confidence": result_confidence(results, 0.0),
            "missing_context_warnings": missing_context_warnings,
        }
    })
}

fn search_result_to_json(result: &HybridResult, max_score: f32) -> Value {
    let (lines, snippet, reason) = if result.is_preview {
        (None, result.content.as_str(), PREVIEW_REASON.to_string())
    } else if result.content.is_empty() {
        (
            None,
            "",
            "Matched index entry has no source text".to_string(),
        )
    } else {
        (
            Some(format!("{}-{}", result.start_line, result.end_line)),
            source_window(&result.content, (result.start_line, result.end_line)),
            format!(
                "Top {} match for query",
                search_mode_name_for_scores(result)
            ),
        )
    };
    json!({
        "chunk_id": result.chunk_id.as_str(),
        "file": result.rel_path.as_str(),
        "lines": lines,
        "symbol": result.symbol_name.as_deref(),
        "type": result.symbol_type.as_deref(),
        "language": result.language.as_str(),
        "score": normalized_relevance(result, max_score),
        "reason": reason,
        "snippet": snippet,
    })
}

fn context_package_to_json(package: &ContextPackage, health_warnings: Vec<String>) -> Value {
    let warnings = merged_warnings(health_warnings, package.missing_context_warnings.clone());
    let mut response = json!({
        "context": package
            .chunks
            .iter()
            .map(context_chunk_to_json)
            .collect::<Vec<_>>(),
        "metadata": {
            "files_included": package.files_included.len(),
            "total_tokens": package.total_tokens,
            "budget_used_pct": package.budget_used_pct,
            "chunks_returned": package.chunks.len(),
            "chunks_deduplicated": package.chunks_deduplicated,
            "search_time_ms": package.search_metadata.search_time_ms,
            "cache_hit": package.cache_hit,
            "index_status": package.index_status,
            "index_coverage_pct": package.index_coverage_pct,
            "result_confidence": confidence_name(package.result_confidence),
            "budget_gap_reason": gap_reason_value(package.budget_gap_reason),
            "missing_context_warnings": warnings,
            "suggested_action": package.suggested_action,
            "clusters": package.clusters.iter().map(cluster_to_json).collect::<Vec<_>>(),
        }
    });
    if let Some(budget) = &package.rendered_budget {
        response["metadata"]["rendered_budget"] = json!({
            "format": budget.format,
            "tokenizer": budget.tokenizer,
            "limit": budget.limit,
            "total_tokens": budget.total_tokens,
        });
    }
    response
}

fn context_chunk_to_json(chunk: &ContextChunk) -> Value {
    json!({
        "file": chunk.rel_path.as_str(),
        "lines": (chunk.source != ChunkSource::Preview).then(|| format!("{}-{}", chunk.lines.0, chunk.lines.1)),
        "symbol": chunk.symbol.as_deref(),
        "type": chunk.symbol_type.as_deref(),
        "language": chunk.language.as_str(),
        "relevance": chunk.relevance_score.clamp(0.0, 1.0),
        "source": chunk_source_name(chunk.source),
        "reason": chunk.reason.as_str(),
        "content": chunk.content.as_str(),
    })
}

fn merged_warnings(first: Vec<String>, second: Vec<String>) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut warnings = Vec::new();
    for warning in first.into_iter().chain(second) {
        if seen.insert(warning.clone()) {
            warnings.push(warning);
        }
    }
    warnings
}

fn chunk_source_name(source: ChunkSource) -> &'static str {
    match source {
        ChunkSource::Search => "search",
        ChunkSource::Preview => "preview",
        ChunkSource::Related => "related",
        ChunkSource::Dependency => "dependency",
    }
}

fn confidence_name(confidence: Confidence) -> &'static str {
    match confidence {
        Confidence::High => "high",
        Confidence::Medium => "medium",
        Confidence::Low => "low",
    }
}

fn gap_reason_value(reason: Option<GapReason>) -> Value {
    match reason {
        Some(GapReason::NoMoreRelevant) => json!("no_more_relevant"),
        Some(GapReason::MaxFilesReached) => json!("max_files_reached"),
        Some(GapReason::RefillTargetReached) => json!("refill_target_reached"),
        Some(GapReason::IndexIncomplete) => json!("index_incomplete"),
        Some(GapReason::BudgetTooSmall) => json!("budget_too_small"),
        Some(GapReason::ThresholdFiltered) => json!("threshold_filtered"),
        None => Value::Null,
    }
}

fn cluster_to_json(cluster: &crate::context::types::ResultCluster) -> Value {
    json!({
        "path": cluster.path_prefix.as_str(),
        "chunk_count": cluster.chunk_count,
        "avg_relevance": cluster.avg_relevance,
    })
}

fn search_mode_name(mode: SearchMode) -> &'static str {
    match mode {
        SearchMode::Hybrid => "hybrid",
        SearchMode::Semantic => "semantic",
        SearchMode::Keyword => "keyword",
    }
}

fn search_mode_name_for_scores(result: &HybridResult) -> &'static str {
    match (result.semantic_score, result.keyword_score) {
        (Some(_), Some(_)) => "hybrid",
        (Some(_), None) => "semantic",
        (None, Some(_)) => "keyword",
        (None, None) => "hybrid",
    }
}

fn expanded_search_limit(limit: usize, has_post_filters: bool) -> usize {
    if has_post_filters {
        limit.saturating_mul(64).max(limit).clamp(
            MIN_FILTERED_SEARCH_CANDIDATES,
            FILTERED_SEARCH_CANDIDATE_LIMIT,
        )
    } else {
        limit
    }
}

#[derive(Debug)]
struct ResultFilters<'a> {
    filter_ext: Option<&'a [String]>,
    min_relevance: Option<f32>,
    include_docs: bool,
    scope: Option<&'a str>,
    max_files: Option<usize>,
    limit: Option<usize>,
}

fn filter_results(results: Vec<HybridResult>, filters: &ResultFilters<'_>) -> Vec<HybridResult> {
    let hard_filtered = results
        .into_iter()
        .filter(|result| match filters.filter_ext {
            Some(extensions) => path_matches_extensions(&result.rel_path, extensions),
            None => true,
        })
        .filter(|result| filters.include_docs || !is_obvious_doc_path(&result.rel_path))
        .filter(|result| match filters.scope {
            Some(scope) => path_in_scope(&result.rel_path, scope),
            None => true,
        })
        .collect::<Vec<_>>();
    let max_score = max_relevance_score(&hard_filtered);
    let mut filtered = Vec::new();
    let mut files = HashSet::new();

    for result in hard_filtered {
        if filters
            .min_relevance
            .is_some_and(|min_relevance| normalized_relevance(&result, max_score) < min_relevance)
        {
            continue;
        }
        if let Some(max_files) = filters.max_files
            && !files.contains(&result.rel_path)
            && files.len() >= max_files
        {
            continue;
        }

        files.insert(result.rel_path.clone());
        filtered.push(result);

        if filters.limit.is_some_and(|limit| filtered.len() >= limit) {
            break;
        }
    }

    filtered
}

fn path_matches_extensions(rel_path: &str, extensions: &[String]) -> bool {
    let Some(extension) = Path::new(rel_path).extension().and_then(|ext| ext.to_str()) else {
        return false;
    };
    let extension = extension.to_ascii_lowercase();
    extensions.iter().any(|allowed| allowed == &extension)
}

fn is_obvious_doc_path(rel_path: &str) -> bool {
    let lower = rel_path.to_ascii_lowercase();
    if lower.starts_with("docs/") || lower.contains("/docs/") {
        return true;
    }

    let Some(extension) = Path::new(&lower).extension().and_then(|ext| ext.to_str()) else {
        return lower == "readme" || lower.ends_with("/readme");
    };

    matches!(
        extension,
        "adoc" | "asciidoc" | "md" | "markdown" | "rst" | "txt"
    )
}

fn path_in_scope(rel_path: &str, scope: &str) -> bool {
    rel_path == scope
        || rel_path
            .strip_prefix(scope)
            .is_some_and(|rest| rest.starts_with('/'))
}

fn extension_filter_predicate(extensions: Option<&[String]>) -> Option<String> {
    let extensions = extensions?;
    let predicates = extensions
        .iter()
        .filter(|extension| extension.chars().all(|ch| ch.is_ascii_alphanumeric()))
        .map(|extension| format!("lower(rel_path) LIKE '%.{}'", sql_string_literal(extension)))
        .collect::<Vec<_>>();
    or_predicates(predicates)
}

#[allow(dead_code)]
fn scope_filter_predicate(scope: Option<&str>) -> Option<String> {
    let scope = scope?;
    or_predicates(vec![
        format!("rel_path = '{}'", sql_string_literal(scope)),
        format!("rel_path LIKE '{}/%' ESCAPE '\\'", sql_like_literal(scope)),
    ])
}

fn or_predicates(predicates: Vec<String>) -> Option<String> {
    if predicates.is_empty() {
        return None;
    }
    Some(format!("({})", predicates.join(" OR ")))
}

fn sql_string_literal(value: &str) -> String {
    value.replace('\'', "''")
}

#[allow(dead_code)]
fn sql_like_literal(value: &str) -> String {
    let mut escaped = String::with_capacity(value.len());
    for ch in value.chars() {
        match ch {
            '\'' => escaped.push_str("''"),
            '%' | '_' | '\\' => {
                escaped.push('\\');
                escaped.push(ch);
            }
            _ => escaped.push(ch),
        }
    }
    escaped
}

#[derive(Debug, Clone)]
struct IndexHealth {
    status: String,
    coverage_pct: f64,
    warnings: Vec<String>,
}

async fn index_health_for(
    root: &Path,
    config: &Config,
    cache: Option<&IndexHealthCache>,
) -> IndexHealth {
    match cache {
        Some(cache) => cache.get(root, config).await,
        None => index_health(root, config).await,
    }
}

async fn index_health_for_phase(
    root: &Path,
    config: &Config,
    cache: Option<&IndexHealthCache>,
    phase: IndexPhase,
) -> IndexHealth {
    let mut health = if phase == IndexPhase::Building {
        IndexHealth {
            status: phase.as_str().to_string(),
            coverage_pct: 0.0,
            warnings: Vec::new(),
        }
    } else {
        index_health_for(root, config, cache).await
    };
    apply_index_phase(&mut health, phase);
    health
}

fn apply_index_phase(health: &mut IndexHealth, phase: IndexPhase) {
    health.status = phase.as_str().to_string();
    if phase == IndexPhase::Building {
        health.coverage_pct = 0.0;
    }
    health
        .warnings
        .retain(|warning| !warning.starts_with("index_status is `"));
    match phase {
        IndexPhase::Building => {
            health.warnings.push(
                "index is building; results are unavailable until shallow indexing completes"
                    .to_string(),
            );
        }
        IndexPhase::Partial => {
            health.warnings.push(
                "index_status is `partial`; shallow keyword results may be incomplete".to_string(),
            );
        }
        IndexPhase::Full => {}
    }
}

async fn index_health(root: &Path, config: &Config) -> IndexHealth {
    match calculate_index_health(root, config) {
        Ok(health) if health.status == "full" && !has_full_store(root, config).await => {
            IndexHealth {
                status: "partial".into(),
                coverage_pct: 0.0,
                warnings: vec![
                    "No complete vector index is available. Run a full index of the project root."
                        .into(),
                ],
            }
        }
        Ok(health) => health,
        Err(error) => IndexHealth {
            status: "unknown".to_string(),
            coverage_pct: 0.0,
            warnings: vec![format!("could not determine index coverage: {error}")],
        },
    }
}

fn calculate_index_health(root: &Path, config: &Config) -> Result<IndexHealth, String> {
    let (_root, files) =
        crate::cli::collect_index_files(root, config).map_err(|e| e.to_string())?;
    let detector = SecretDetector::new();
    let files = files
        .into_iter()
        .filter(|file| !detector.should_skip_file(&file.rel_path))
        .collect::<Vec<_>>();
    if files.is_empty() {
        return Ok(IndexHealth {
            status: "empty".to_string(),
            coverage_pct: 0.0,
            warnings: vec!["no indexable files were discovered for this path".to_string()],
        });
    }

    let Some(hash_store) = HashStore::open_readonly(root, config).map_err(|e| e.to_string())?
    else {
        return Ok(IndexHealth {
            status: "partial".into(),
            coverage_pct: 0.0,
            warnings: vec!["No indexed file hashes are available.".into()],
        });
    };
    let mut indexed = 0usize;
    let mut known = 0usize;
    for file in &files {
        if let Some(status) = hash_store
            .get_status(&file.rel_path)
            .map_err(|e| e.to_string())?
        {
            known += 1;
            let current_hash = hash_file(&root.join(&file.rel_path)).map_err(|e| e.to_string())?;
            let stored_hash = hash_store
                .get_hash(&file.rel_path)
                .map_err(|e| e.to_string())?;
            if status == FileStatus::Indexed
                && stored_hash.as_deref() == Some(current_hash.as_str())
            {
                indexed += 1;
            }
        }
    }

    let absent = hash_store
        .tracked_count()
        .map_err(|e| e.to_string())?
        .saturating_sub(known);
    let vector_coverage_pct = percentage(indexed, files.len() + absent);
    let text_index_ready = TextIndex::open_readonly(root, config)
        .map(|index| index.is_ready())
        .unwrap_or(false);
    let coverage_pct = if text_index_ready {
        vector_coverage_pct
    } else if vector_coverage_pct >= 100.0 {
        99.9
    } else {
        vector_coverage_pct
    };
    let status = if indexed == files.len() && text_index_ready && absent == 0 {
        "full"
    } else if indexed > 0 || known > 0 {
        "partial"
    } else {
        "empty"
    };
    let mut warnings = Vec::new();
    if status != "full" {
        warnings.push(format!(
            "index_status is `{status}`; results may be incomplete"
        ));
    }
    if absent > 0 {
        warnings.push(format!(
            "Index contains {absent} stale path(s); run a full reindex"
        ));
    }
    if indexed == files.len() && !text_index_ready {
        warnings.push(
            "Tantivy text index is not fully backfilled; keyword and hybrid results may be incomplete"
                .to_string(),
        );
    }

    Ok(IndexHealth {
        status: status.to_string(),
        coverage_pct,
        warnings,
    })
}

fn result_confidence(results: &[HybridResult], min_relevance: f32) -> &'static str {
    let max_score = max_relevance_score(results);
    let Some(top_score) = results
        .first()
        .map(|result| normalized_relevance(result, max_score))
    else {
        return "low";
    };
    let above_threshold = results
        .iter()
        .filter(|result| normalized_relevance(result, max_score) >= min_relevance)
        .count();

    if top_score > 0.8 && above_threshold >= 3 {
        "high"
    } else if top_score >= 0.5 || above_threshold >= 2 {
        "medium"
    } else {
        "low"
    }
}

fn percentage(numerator: usize, denominator: usize) -> f64 {
    if denominator == 0 {
        return 0.0;
    }
    ((numerator as f64 / denominator as f64) * 1000.0).round() / 10.0
}

fn max_relevance_score(results: &[HybridResult]) -> f32 {
    results
        .iter()
        .map(|result| result.relevance_score)
        .fold(0.0_f32, f32::max)
}

fn normalized_relevance(result: &HybridResult, max_score: f32) -> f32 {
    if max_score <= 0.0 {
        return 0.0;
    }
    (result.relevance_score / max_score).clamp(0.0, 1.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    use std::{
        collections::HashSet,
        path::PathBuf,
        sync::atomic::{AtomicUsize, Ordering},
    };

    use crate::chunker::{Chunk, Language};
    use crate::config::Config;
    use crate::embedder::Embedder;
    use crate::error::Result as VektorResult;
    use crate::vector_store::{ChunkRow, VectorStore};
    use serde_json::json;

    #[tokio::test]
    async fn trace_floor_and_clip_controls() {
        crate::context::stage_trace::controls(|package| {
            context_package_to_json(package, Vec::new())
        })
        .await;
    }

    const TEST_DIM: usize = 8;
    const TEST_MODEL: &str = "fake-embedder";

    /// Fake embedder: deterministic vectors, no model download.
    struct FakeEmbedder {
        texts: AtomicUsize,
    }

    impl FakeEmbedder {
        fn new() -> Self {
            Self {
                texts: AtomicUsize::new(0),
            }
        }

        fn texts_embedded(&self) -> usize {
            self.texts.load(Ordering::SeqCst)
        }
    }

    #[async_trait::async_trait]
    impl Embedder for FakeEmbedder {
        async fn embed(&self, texts: &[String]) -> VektorResult<Vec<Vec<f32>>> {
            self.texts.fetch_add(texts.len(), Ordering::SeqCst);
            Ok(texts
                .iter()
                .map(|t| vec![t.len() as f32; TEST_DIM])
                .collect())
        }
        fn dim(&self) -> usize {
            TEST_DIM
        }
        fn name(&self) -> &str {
            TEST_MODEL
        }
        fn prefix_for_document(&self) -> &str {
            ""
        }
        fn prefix_for_query(&self) -> &str {
            ""
        }
    }

    async fn run_request_with_fake_index(
        request: IndexToolRequest,
        mut config: Config,
    ) -> Result<IndexStats, String> {
        let IndexToolRequest {
            path,
            force,
            extensions,
            embedding_backend,
        } = request;
        if let Some(backend) = embedding_backend {
            select_mcp_backend(&mut config, backend)?;
        }

        let options = IndexOptions { force, extensions };
        let (root, files) =
            crate::cli::collect_index_files_with_options(Path::new(&path), &config, &options)
                .map_err(|e| e.to_string())?;
        let embedder = FakeEmbedder::new();
        let store = VectorStore::new(&root, &config, TEST_DIM, TEST_MODEL)
            .await
            .map_err(|e| e.to_string())?;
        let mut text_index =
            crate::text_index::TextIndex::new(&root, &config).map_err(|e| e.to_string())?;
        let was_text_index_ready = text_index.is_ready();
        let is_full_directory_path = Path::new(&path).is_dir() && options.extensions.is_none();
        let run_options = crate::cli::IndexRunOptions::from_index_options(
            &options,
            was_text_index_ready,
            is_full_directory_path,
        );

        crate::cli::index_path_with_embedder(
            &root,
            files,
            &config,
            &embedder,
            store,
            &mut text_index,
            run_options,
        )
        .await
        .map_err(|e| e.to_string())
    }

    struct IndexedFixture {
        _tempdir: tempfile::TempDir,
        repo: PathBuf,
        config: Config,
    }

    async fn indexed_fixture(files: &[(&str, &str)]) -> IndexedFixture {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        for (rel_path, content) in files {
            let path = repo.join(rel_path);
            if let Some(parent) = path.parent() {
                std::fs::create_dir_all(parent).expect("mkdir parent");
            }
            std::fs::write(path, content).expect("write fixture file");
        }

        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut index_args = JsonObject::new();
        index_args.insert(
            "path".into(),
            Value::String(repo.to_string_lossy().into_owned()),
        );
        run_index_tool(Some(index_args), |request| {
            run_request_with_fake_index(request, config.clone())
        })
        .await
        .expect("index should succeed");

        IndexedFixture {
            _tempdir: tempdir,
            repo,
            config,
        }
    }

    fn search_args(repo: &std::path::Path, query: &str) -> JsonObject {
        let mut args = JsonObject::new();
        args.insert("query".into(), Value::String(query.to_string()));
        args.insert(
            "path".into(),
            Value::String(repo.to_string_lossy().into_owned()),
        );
        args
    }

    fn string_values(values: &[&str]) -> Value {
        Value::Array(
            values
                .iter()
                .map(|value| Value::String((*value).to_string()))
                .collect(),
        )
    }

    /// `handle_index_codebase` with no args returns a JSON error object, never panics.
    #[tokio::test]
    async fn index_codebase_missing_args_returns_json_error() {
        let response = handle_index_codebase(None).await;
        assert_eq!(response["status"], "error");
        assert!(
            response["error"]
                .as_str()
                .expect("error string")
                .contains("path"),
            "error must mention the required path argument: {response}"
        );
    }

    #[tokio::test]
    async fn index_codebase_honors_extensions_filter() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        std::fs::write(repo.join("lib.rs"), "pub fn hello() -> u32 { 1 }\n").expect("write rs");
        std::fs::write(repo.join("notes.txt"), "plain notes\n").expect("write txt");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut args = JsonObject::new();
        args.insert(
            "path".into(),
            Value::String(repo.to_string_lossy().into_owned()),
        );
        args.insert(
            "extensions".into(),
            Value::Array(vec![Value::String("rs".into())]),
        );

        let response = run_index_tool(Some(args), |request| {
            run_request_with_fake_index(request, config.clone())
        })
        .await
        .expect("tool should succeed");

        assert_eq!(response["status"], "indexed");
        assert_eq!(response["files"], 1);
        assert_eq!(response["changed"], 1);
    }

    #[tokio::test]
    async fn index_codebase_normalizes_extension_filters() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        std::fs::write(repo.join("lib.rs"), "pub fn hello() -> u32 { 1 }\n").expect("write rs");
        std::fs::write(repo.join("notes.txt"), "plain notes\n").expect("write txt");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut args = JsonObject::new();
        args.insert(
            "path".into(),
            Value::String(repo.to_string_lossy().into_owned()),
        );
        args.insert(
            "extensions".into(),
            Value::Array(vec![Value::String(".RS".into())]),
        );

        let response = run_index_tool(Some(args), |request| {
            run_request_with_fake_index(request, config.clone())
        })
        .await
        .expect("tool should succeed");

        assert_eq!(response["status"], "indexed");
        assert_eq!(response["files"], 1);
        assert_eq!(response["changed"], 1);
    }

    #[tokio::test]
    async fn legacy_declarations_reindex_once_and_filtered_scans_leave_other_files_stale() {
        let fixture = indexed_fixture(&[
            ("a.rs", "\nfn keep() {}\n"),
            ("b.py", "\ndef keep(): pass\n"),
            ("notes.md", "unchanged docs"),
        ])
        .await;
        let (repo, config) = (&fixture.repo, &fixture.config);

        // Simulate v1: both stores contain only the functions, while SQLite
        // records the actual (unchanged) file bytes without a recipe prefix.
        let hashes = HashStore::open(repo, config).unwrap();
        let db = rusqlite::Connection::open(hashes.db_path()).unwrap();
        for (path, content) in [
            ("a.rs", "enum GapReason { Missing }\nfn keep() {}\n"),
            ("b.py", "ITEM_LIMIT = 3\ndef keep(): pass\n"),
        ] {
            let file = repo.join(path);
            std::fs::write(&file, content).unwrap();
            assert_eq!(
                db.execute(
                    "UPDATE file_hashes SET hash = ?1 WHERE rel_path = ?2",
                    rusqlite::params![hash_file(&file).unwrap(), path]
                )
                .unwrap(),
                1
            );
        }
        let run = |extensions| {
            run_request_with_fake_index(
                IndexToolRequest {
                    path: repo.to_string_lossy().into_owned(),
                    force: false,
                    extensions,
                    embedding_backend: None,
                },
                config.clone(),
            )
        };
        let filtered = run(Some(vec!["rs".to_owned()])).await.unwrap();
        assert_eq!(
            (filtered.changed, filtered.reused, filtered.embeddings),
            (1, 1, 1)
        );
        let mut args = search_args(repo, "GapReason");
        args.insert("mode".into(), json!("keyword"));
        let mut request = parse_search_tool_request(Some(args)).unwrap();
        let partial = run_search_keyword_only(&request, repo, config)
            .await
            .unwrap();
        assert_eq!(partial["metadata"]["index_status"], "partial");
        assert_eq!(partial["results"][0]["symbol"], "GapReason");
        let full = run(None).await.unwrap();
        assert_eq!(
            (full.changed, full.unchanged, full.reused, full.embeddings),
            (1, 2, 1, 1)
        );
        request.query = "ITEM_LIMIT".to_owned();
        let complete = run_search_keyword_only(&request, repo, config)
            .await
            .unwrap();
        assert_eq!(complete["metadata"]["index_status"], "full");
        assert_eq!(complete["results"][0]["symbol"], "ITEM_LIMIT");
        let warm = run(None).await.unwrap();
        assert_eq!((warm.unchanged, warm.embeddings, warm.failed), (3, 0, 0));
    }

    #[tokio::test]
    async fn keyword_search_works_after_filtered_index() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        std::fs::write(
            repo.join("lib.rs"),
            "pub fn filtered_search_needle() -> bool {\n    true\n}\n",
        )
        .expect("write rs");
        std::fs::write(
            repo.join("helper.py"),
            "def unindexed_python():\n    return True\n",
        )
        .expect("write py");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut index_args = JsonObject::new();
        index_args.insert(
            "path".into(),
            Value::String(repo.to_string_lossy().into_owned()),
        );
        index_args.insert("extensions".into(), string_values(&["rs"]));
        run_index_tool(Some(index_args), |request| {
            run_request_with_fake_index(request, config.clone())
        })
        .await
        .expect("filtered index should succeed");

        let mut args = search_args(&repo, "filtered_search_needle");
        args.insert("mode".into(), Value::String("keyword".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let response = run_search_keyword_only(&request, &root, &config)
            .await
            .expect("filtered text index should be searchable");

        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "lib.rs");
        assert_eq!(response["metadata"]["index_status"], "partial");
    }

    #[tokio::test]
    async fn index_codebase_parses_embedding_backend_override() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let mut args = JsonObject::new();
        args.insert(
            "path".into(),
            Value::String(tempdir.path().to_string_lossy().into_owned()),
        );
        args.insert("embedding_backend".into(), Value::String("OpenAI".into()));

        let response = run_index_tool(Some(args), |request| async move {
            assert_eq!(request.embedding_backend.as_deref(), Some("openai"));
            Ok(IndexStats {
                files: 1,
                ..IndexStats::default()
            })
        })
        .await
        .expect("tool should succeed");

        assert_eq!(response["status"], "indexed");
        assert_eq!(response["files"], 1);
    }

    #[tokio::test]
    async fn index_codebase_rejects_invalid_optional_args() {
        let tempdir = tempfile::tempdir().expect("tempdir");

        let mut bad_extension = JsonObject::new();
        bad_extension.insert(
            "path".into(),
            Value::String(tempdir.path().to_string_lossy().into_owned()),
        );
        bad_extension.insert(
            "extensions".into(),
            Value::Array(vec![Value::String(".".into())]),
        );
        let error = run_index_tool(Some(bad_extension), |_request| async {
            Ok(IndexStats::default())
        })
        .await
        .expect_err("empty extension must fail");
        assert!(error.contains("extensions"), "{error}");

        let mut bad_backend = JsonObject::new();
        bad_backend.insert(
            "path".into(),
            Value::String(tempdir.path().to_string_lossy().into_owned()),
        );
        bad_backend.insert("embedding_backend".into(), Value::String("bogus".into()));
        let error = run_index_tool(Some(bad_backend), |_request| async {
            Ok(IndexStats::default())
        })
        .await
        .expect_err("unknown backend must fail");
        assert!(error.contains("embedding_backend"), "{error}");
    }

    #[tokio::test]
    async fn tool_requests_trim_and_reject_paths() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let expected_path = tempdir.path().to_string_lossy().into_owned();
        let raw_path = format!(" {expected_path}\n");

        let mut index_args = JsonObject::new();
        index_args.insert("path".into(), Value::String(raw_path.clone()));
        let expected_index_path = expected_path.clone();
        let response = run_index_tool(Some(index_args), |request| async move {
            assert_eq!(request.path, expected_index_path);
            Ok(IndexStats::default())
        })
        .await
        .expect("trimmed index path should parse");
        assert_eq!(response["status"], "indexed");

        let mut search_args = JsonObject::new();
        search_args.insert("query".into(), Value::String("needle".into()));
        search_args.insert("path".into(), Value::String(raw_path.clone()));
        let request = parse_search_tool_request(Some(search_args)).expect("trimmed search path");
        assert_eq!(request.path, expected_path);

        let mut context_args = JsonObject::new();
        context_args.insert("query".into(), Value::String("needle".into()));
        context_args.insert("path".into(), Value::String(raw_path));
        let request = parse_context_tool_request(Some(context_args)).expect("trimmed context path");
        assert_eq!(request.path, expected_path);

        let mut blank_index = JsonObject::new();
        blank_index.insert("path".into(), Value::String(" \n\t".into()));
        let error = run_index_tool(Some(blank_index), |_request| async {
            Ok(IndexStats::default())
        })
        .await
        .expect_err("blank index path must fail");
        assert!(error.contains("path"), "{error}");

        let mut blank_search = JsonObject::new();
        blank_search.insert("query".into(), Value::String("needle".into()));
        blank_search.insert("path".into(), Value::String(" \n\t".into()));
        let response = handle_search_code(Some(blank_search)).await;
        assert_eq!(response["status"], "error");
        assert!(
            response["error"]
                .as_str()
                .expect("error string")
                .contains("path"),
            "blank search path should be a path validation error: {response}"
        );

        let mut blank_context = JsonObject::new();
        blank_context.insert("query".into(), Value::String("needle".into()));
        blank_context.insert("path".into(), Value::String(" \n\t".into()));
        let response = handle_get_context_for_prompt(Some(blank_context)).await;
        assert_eq!(response["status"], "error");
        assert!(
            response["error"]
                .as_str()
                .expect("error string")
                .contains("path"),
            "blank context path should be a path validation error: {response}"
        );
    }

    /// End-to-end through the tool flow with a FAKE embedder seam: indexes a real
    /// tempdir, returns real stats JSON, and (by construction) writes nothing to
    /// stdout — the handler never calls `println!`/`print!`, only returns JSON and
    /// logs via tracing.
    #[tokio::test]
    async fn index_codebase_with_fake_embedder_returns_real_stats_json() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        std::fs::write(repo.join("lib.rs"), "pub fn hello() -> u32 { 1 }\n").expect("write");
        // A secret-bearing chunk to exercise skipped_secrets in the response.
        std::fs::write(
            repo.join("notes.txt"),
            "notes\nAWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n",
        )
        .expect("write notes");

        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut args = JsonObject::new();
        args.insert(
            "path".into(),
            Value::String(repo.to_string_lossy().into_owned()),
        );

        // Inject the fake embedder by running the shared `index_path_with_embedder`
        // seam instead of the production `index_path_with_options` (which needs a model).
        let config_for_closure = config.clone();
        let response = run_index_tool(Some(args), |request| {
            run_request_with_fake_index(request, config_for_closure.clone())
        })
        .await
        .expect("tool should succeed");

        assert_eq!(response["status"], "indexed");
        assert!(
            response["files"].as_u64().expect("files") >= 2,
            "both files counted: {response}"
        );
        assert!(
            response["chunks"].as_u64().expect("chunks") >= 1,
            "lib.rs produced chunks: {response}"
        );
        assert!(
            response["embeddings"].as_u64().expect("embeddings") >= 1,
            "fresh chunks embedded: {response}"
        );
        assert!(
            response["skipped_secrets"]
                .as_u64()
                .expect("skipped_secrets")
                >= 1,
            "the AWS secret chunk is skipped + counted: {response}"
        );
    }

    /// Bad path returns a JSON error object (no panic). Errors at path validation
    /// before building the embedder, so no model is needed.
    #[tokio::test]
    async fn index_codebase_bad_path_returns_json_error() {
        let mut args = JsonObject::new();
        args.insert(
            "path".into(),
            Value::String("/nonexistent/path/for/vektor/test".into()),
        );

        let response = handle_index_codebase(Some(args)).await;
        assert_eq!(response["status"], "error");
        assert!(response["error"].is_string());
    }

    #[tokio::test]
    async fn search_cites_only_the_indexed_window_in_every_mode() {
        let mut lines = vec!["fn citationneedle() {".to_string()];
        for n in 2..360 {
            lines.push(if n == 350 {
                String::new()
            } else {
                format!("    // δ\u{2028}line {n}")
            });
        }
        lines.push("}".into());
        let fixture = indexed_fixture(&[("window.rs", &lines.join("\r\n"))]).await;
        let embedder = FakeEmbedder::new();
        for mode in ["keyword", "semantic", "hybrid"] {
            let mut args = search_args(&fixture.repo, "citationneedle");
            args.insert("mode".into(), json!(mode));
            let req = parse_search_tool_request(Some(args)).unwrap();
            let response = if mode == "keyword" {
                run_search_keyword_only(&req, &fixture.repo, &fixture.config).await
            } else {
                run_search_with_embedder(&req, &fixture.repo, &fixture.config, &embedder).await
            }
            .unwrap();
            let hits = response["results"].as_array().unwrap();
            for (start, end) in [(1, 200), (151, 350), (301, 360)] {
                let hit = hits
                    .iter()
                    .find(|row| row["lines"] == format!("{start}-{end}"))
                    .expect("missing indexed window");
                let snippet = hit["snippet"].as_str().unwrap();
                assert_eq!(
                    snippet.split('\n').count(),
                    end - start + 1,
                    "{mode}: {start}-{end}"
                );
                assert_eq!(snippet, lines[start - 1..end].join("\n"));
            }
        }
    }

    #[tokio::test]
    async fn mixed_partial_index_only_cites_deep_hits_even_when_preview_is_trimmed() {
        let fixture = indexed_fixture(&[("real.md", "path: real.md\nmixedneedle")]).await;
        let preview = format!("path: brief.rs\nmixedneedle\n{}", "tail ".repeat(60));
        let mut projection = Chunk::new(preview, "brief.rs".into(), 1, 3, None, None, None);
        projection.id = "preview-id".into();
        let mut text = TextIndex::new(&fixture.repo, &fixture.config).unwrap();
        text.add_shallow_chunks(&[projection]).unwrap();
        text.commit().unwrap();
        drop(text);

        let tracker = IndexStatusTracker::default();
        tracker.mark_partial(&project_key(&fixture.repo.canonicalize().unwrap()));
        let args = search_args(&fixture.repo, "mixedneedle");
        let embeddings = EmbedderCache::default();
        let health = IndexHealthCache::default();
        let search = run_search_tool_with_status(
            Some(args.clone()),
            fixture.config.clone(),
            &embeddings,
            &health,
            Some(&tracker),
        )
        .await
        .unwrap();
        for row in search["results"].as_array().unwrap() {
            if row["file"] == "brief.rs" {
                assert_eq!(row.get("lines"), Some(&Value::Null));
                assert!(row["reason"].as_str().unwrap().contains("preview"));
            } else {
                assert_eq!(row["lines"], "1-2");
                assert_eq!(row["snippet"], "path: real.md\nmixedneedle");
            }
        }
        assert_eq!(search["results"].as_array().unwrap().len(), 2);
        let mut args = args;
        args.insert("scope".into(), json!("brief.rs"));
        args.insert("token_budget".into(), json!(12));
        let context = run_context_tool_with_status(
            Some(args),
            fixture.config.clone(),
            &embeddings,
            &health,
            &ContextQueryCache::default(),
            Some(&tracker),
        )
        .await
        .unwrap();
        let row = &context["context"][0];
        assert_eq!(row.get("lines"), Some(&Value::Null));
        assert_eq!(row["source"], "preview");
        assert!(row["reason"].as_str().unwrap().contains("trimmed"));
    }

    #[tokio::test]
    async fn search_code_returns_ranked_results() {
        let fixture = indexed_fixture(&[
            (
                "src/auth.rs",
                "pub fn validate_token(token: &str) -> bool {\n    token.contains(\"jwt\")\n}\n",
            ),
            (
                "src/db.rs",
                "pub fn connect_database() -> bool {\n    true\n}\n",
            ),
        ])
        .await;
        let mut args = search_args(&fixture.repo, "validate_token jwt");
        args.insert("top_k".into(), Value::Number(3.into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        assert!(
            response.get("status").is_none(),
            "success uses PRD envelope"
        );
        let results = response["results"].as_array().expect("results array");
        assert!(!results.is_empty(), "search returned no hits: {response}");
        assert_eq!(results[0]["file"], "src/auth.rs");
        assert_eq!(results[0]["language"], "rust");
        assert!(results[0]["lines"].as_str().expect("lines").contains('-'));
        assert!(results[0]["score"].is_number());
        let score = results[0]["score"].as_f64().expect("score");
        assert!(
            (0.0..=1.0).contains(&score),
            "wire scores must be normalized for PRD metadata: {response}"
        );
        assert!(
            results[0]["snippet"]
                .as_str()
                .expect("snippet")
                .contains("validate_token"),
            "result snippet must come from the real hybrid search path: {response}"
        );
        assert_eq!(response["metadata"]["mode"], "hybrid");
        assert_eq!(response["metadata"]["cache_hit"], false);
        assert_eq!(response["metadata"]["index_status"], "full");
        assert_eq!(response["metadata"]["index_coverage_pct"], 100.0);
        assert_eq!(
            embedder.texts_embedded(),
            1,
            "hybrid mode must embed the query through search_hybrid"
        );
    }

    #[tokio::test]
    async fn search_metadata_excludes_file_level_secret_skips_from_coverage() {
        let fixture = indexed_fixture(&[
            (
                "src/lib.rs",
                "pub fn healthneedle() -> bool {\n    true\n}\n",
            ),
            (".env", "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n"),
        ])
        .await;
        let args = search_args(&fixture.repo, "healthneedle");
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        assert_eq!(response["metadata"]["index_status"], "full");
        assert_eq!(response["metadata"]["index_coverage_pct"], 100.0);
        let warnings = response["metadata"]["missing_context_warnings"]
            .as_array()
            .expect("warnings");
        assert!(
            warnings.is_empty(),
            "file-level secret skips should not create permanent incomplete-index warnings: {response}"
        );
    }

    #[tokio::test]
    async fn search_health_reports_stale_paths_before_a_full_rescan() {
        let fixture = indexed_fixture(&[
            ("keep.rs", "pub fn keep() {}\n"),
            ("old.rs", "pub fn removed() {}\n"),
        ])
        .await;
        std::fs::remove_file(fixture.repo.join("old.rs")).unwrap();
        let health = calculate_index_health(&fixture.repo, &fixture.config).unwrap();
        assert_eq!(health.status, "partial");
        assert!(health.coverage_pct < 100.0);
        assert!(!health.warnings.is_empty());
    }

    #[tokio::test]
    async fn search_metadata_marks_changed_files_stale() {
        let fixture = indexed_fixture(&[(
            "src/lib.rs",
            "pub fn staleneedle() -> bool {\n    true\n}\n",
        )])
        .await;
        std::fs::write(
            fixture.repo.join("src/lib.rs"),
            "pub fn staleneedle() -> bool {\n    false\n}\n",
        )
        .expect("modify indexed file");
        let args = search_args(&fixture.repo, "staleneedle");
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        assert_eq!(response["metadata"]["index_status"], "partial");
        assert_eq!(response["metadata"]["index_coverage_pct"], 0.0);
        let warnings = response["metadata"]["missing_context_warnings"]
            .as_array()
            .expect("warnings");
        assert!(
            !warnings.is_empty(),
            "stale indexed files should report incomplete coverage: {response}"
        );
    }

    #[tokio::test]
    async fn search_metadata_marks_unready_text_index_partial_even_with_current_hashes() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(repo.join("src")).expect("mkdir src");
        std::fs::write(
            repo.join("src/lib.rs"),
            "pub fn partialtextneedle() -> bool {\n    true\n}\n",
        )
        .expect("write rs");
        std::fs::write(
            repo.join("src/helper.py"),
            "def partialtextneedle_py():\n    return True\n",
        )
        .expect("write py");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let hash_store = HashStore::open(&repo, &config).expect("open hash store");
        for rel_path in ["src/lib.rs", "src/helper.py"] {
            let current_hash = hash_file(&repo.join(rel_path)).expect("hash file");
            hash_store
                .set_hash(rel_path, &current_hash, FileStatus::Indexed)
                .expect("set indexed hash");
        }

        let mut text_index = TextIndex::new(&repo, &config).expect("create text index");
        let chunks = vec![Chunk::new(
            "pub fn partialtextneedle() -> bool {\n    true\n}\n".to_string(),
            "src/lib.rs".to_string(),
            1,
            3,
            Some("partialtextneedle".to_string()),
            Some("function".to_string()),
            Some(Language::Rust),
        )];
        text_index.add_chunks(&chunks).expect("add partial chunks");
        text_index
            .commit_with_ready_marker(false)
            .expect("commit searchable but not globally ready");

        let health = calculate_index_health(&repo, &config).expect("calculate health");

        assert_eq!(health.status, "partial");
        assert!(
            health.coverage_pct < 100.0,
            "unready text index must not report full coverage"
        );
        assert!(
            health
                .warnings
                .iter()
                .any(|warning| warning.contains("not fully backfilled")),
            "partial text backfill should surface an explicit warning: {health:?}"
        );
    }

    #[tokio::test]
    async fn index_tool_success_invalidates_cached_index_health() {
        let fixture = indexed_fixture(&[(
            "src/lib.rs",
            "pub fn cachehealthneedle() -> bool {\n    true\n}\n",
        )])
        .await;
        let cache = IndexHealthCache::default();

        let cached = cache.get(&fixture.repo, &fixture.config).await;
        assert_eq!(cached.status, "full");

        std::fs::write(
            fixture.repo.join("src/new_file.rs"),
            "pub fn new_cachehealthneedle() -> bool {\n    true\n}\n",
        )
        .expect("write new unindexed file");
        let still_cached = cache.get(&fixture.repo, &fixture.config).await;
        assert_eq!(
            still_cached.status, "full",
            "precondition: health cache should hide the new file until invalidated"
        );

        let mut args = JsonObject::new();
        args.insert(
            "path".into(),
            Value::String(fixture.repo.to_string_lossy().into_owned()),
        );
        let query_cache = ContextQueryCache::default();
        let response = run_index_tool_with_cache_invalidation(
            Some(args),
            |_request| async {
                Ok(IndexStats {
                    files: 1,
                    ..IndexStats::default()
                })
            },
            Some(&cache),
            Some(&query_cache),
        )
        .await
        .expect("successful index tool should invalidate health cache");

        assert_eq!(response["status"], "indexed");
        let refreshed = cache.get(&fixture.repo, &fixture.config).await;
        assert_eq!(refreshed.status, "partial");
        assert!(
            refreshed.coverage_pct < 100.0,
            "cleared cache must recompute coverage against current files"
        );
    }

    #[tokio::test]
    async fn index_tool_success_invalidates_cached_context_queries() {
        let fixture = indexed_fixture(&[(
            "src/auth.rs",
            "pub fn cachequeryneedle() -> bool {\n    true\n}\n",
        )])
        .await;
        let args = search_args(&fixture.repo, "cachequeryneedle");
        let request = parse_context_tool_request(Some(args.clone())).expect("valid context args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();
        let health_cache = IndexHealthCache::default();
        let query_cache = ContextQueryCache::default();

        let first = run_context_with_embedder_cached(
            &request,
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("first context");
        let second = run_context_with_embedder_cached(
            &request,
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("second context");

        assert_eq!(first["metadata"]["cache_hit"], false);
        assert_eq!(second["metadata"]["cache_hit"], true);

        let mut index_args = JsonObject::new();
        index_args.insert(
            "path".into(),
            Value::String(fixture.repo.to_string_lossy().into_owned()),
        );
        let _ = run_index_tool_with_cache_invalidation(
            Some(index_args),
            |_request| async {
                Ok(IndexStats {
                    files: 1,
                    ..IndexStats::default()
                })
            },
            None,
            Some(&query_cache),
        )
        .await
        .expect("index tool should succeed");

        let after_invalidation = run_context_with_embedder_cached(
            &request,
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("context after index");

        assert_eq!(after_invalidation["metadata"]["cache_hit"], false);
    }

    #[tokio::test]
    async fn missing_vectors_do_not_turn_an_unchanged_scan_into_a_full_empty_store() {
        let fixture = indexed_fixture(&[("keep.rs", "pub fn keepneedle() {}\n")]).await;
        let root = &fixture.repo;
        let config = &fixture.config;
        let dir = crate::state::project_data_dir(root, config).unwrap();
        let meta = std::fs::read(dir.join("vector_meta.json")).unwrap();
        std::fs::rename(dir.join("lance"), dir.join("saved")).unwrap();

        let result = run_request_with_fake_index(
            IndexToolRequest {
                path: root.to_string_lossy().into_owned(),
                force: false,
                extensions: None,
                embedding_backend: None,
            },
            config.clone(),
        )
        .await;
        assert!(
            result.is_err(),
            "must not rebuild just the vector table: {result:?}"
        );
        assert!(!dir.join("lance").exists());
        assert_eq!(std::fs::read(dir.join("vector_meta.json")).unwrap(), meta);
        assert_eq!(phase_from_disk(root, config).await, IndexPhase::Partial);

        std::fs::rename(dir.join("saved"), dir.join("lance")).unwrap();
        let stats = crate::cli::index_path(root, config, false).await.unwrap();
        assert_eq!((stats.unchanged, stats.embeddings), (1, 0));
        assert_eq!(phase_from_disk(root, config).await, IndexPhase::Full);
    }

    #[tokio::test]
    async fn missing_vectors_fail_before_model_load_and_downgrade_a_warm_server() {
        let fixture = indexed_fixture(&[("keep.rs", "pub fn keepneedle() {}\n")]).await;
        let canonical = fixture.repo.canonicalize().unwrap();
        let root = &canonical;
        let mut config = fixture.config;
        config.embedding.backend = "cannot-build".into();
        let dir = crate::state::project_data_dir(root, &config).unwrap();
        let tracker = IndexStatusTracker::default();
        let health = IndexHealthCache::default();
        assert_eq!(
            tracker.status_for_root(root, &config).await,
            IndexPhase::Full
        );
        assert_eq!(health.get(root, &config).await.status, "full");
        std::fs::rename(dir.join("lance/chunks.lance"), dir.join("saved")).unwrap();

        let cache = ContextQueryCache::default();
        let mut args = JsonObject::new();
        args.insert("path".into(), json!(root));
        let response = handle_index_codebase_with_state(
            Some(args),
            config.clone(),
            health.clone(),
            cache.clone(),
            tracker.clone(),
        )
        .await;
        assert_eq!(response["status"], "error");
        let error = response["error"].as_str().unwrap();
        assert!(
            error.contains("chunks") && error.contains("backup"),
            "{error}"
        );
        assert!(!dir.join("lance/chunks.lance").exists());
        assert_eq!(
            tracker.status_for_root(root, &config).await,
            IndexPhase::Partial
        );
        let status = health.get(root, &config).await;
        assert_eq!(status.status, "partial");
        assert!(status.coverage_pct < 100.0);

        let mut prompt = search_args(root, "keepneedle");
        prompt.insert("budget_mode".into(), json!("rendered"));
        let context = handle_get_context_for_prompt_with_state(
            Some(prompt),
            config.clone(),
            EmbedderCache::default(),
            health,
            cache,
            tracker,
        )
        .await;
        assert_eq!(context["metadata"]["index_status"], "partial");
        assert_eq!(context["context"], json!([]));
        let error = crate::cli::index_path(root, &config, true)
            .await
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("chunks") && error.contains("backup"),
            "{error}"
        );
    }

    #[tokio::test]
    async fn missing_metadata_and_lance_cannot_reuse_retained_hashes() {
        let fixture = indexed_fixture(&[("keep.rs", "pub fn keepneedle() {}\n")]).await;
        let root = &fixture.repo;
        let config = &fixture.config;
        let dir = crate::state::project_data_dir(root, config).unwrap();
        for item in ["lance", "vector_meta.json", "tantivy"] {
            std::fs::rename(dir.join(item), dir.join(format!("saved-{item}"))).unwrap();
        }
        let error = crate::cli::index_path(root, config, false)
            .await
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("metadata") && error.contains("backup"),
            "{error}"
        );
        assert!(!dir.join("lance").exists());
        assert!(!dir.join("vector_meta.json").exists());
        assert_eq!(
            HashStore::open_readonly(root, config)
                .unwrap()
                .unwrap()
                .tracked_count()
                .unwrap(),
            1
        );
    }

    #[tokio::test]
    async fn empty_previews_do_not_block_initialization_or_an_empty_warm_scan() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("repo");
        std::fs::create_dir(&root).unwrap();
        let mut config = Config::default();
        config.index.data_dir = temp.path().join("data").to_string_lossy().into_owned();
        ShallowIndexer::build(&root, &config).unwrap();
        HashStore::open(&root, &config).unwrap();
        assert_eq!(phase_from_disk(&root, &config).await, IndexPhase::Partial);
        let stats = run_request_with_fake_index(
            IndexToolRequest {
                path: root.to_string_lossy().into_owned(),
                force: false,
                extensions: None,
                embedding_backend: None,
            },
            config.clone(),
        )
        .await
        .unwrap();
        assert_eq!((stats.files, stats.embeddings), (0, 0));
        assert_eq!(phase_from_disk(&root, &config).await, IndexPhase::Full);
        let warm = crate::cli::index_path(&root, &config, false).await.unwrap();
        assert_eq!((warm.failed, warm.embeddings), (0, 0));
    }

    #[tokio::test]
    async fn missing_state_is_not_recreated_by_a_health_check_or_retry() {
        let fixture = indexed_fixture(&[("keep.rs", "pub fn keepneedle() {}\n")]).await;
        let root = &fixture.repo;
        let config = &fixture.config;
        let dir = crate::state::project_data_dir(root, config).unwrap();
        let state = dir.join("state.db");
        std::fs::rename(&state, dir.join("saved.db")).unwrap();
        assert_eq!(phase_from_disk(root, config).await, IndexPhase::Partial);
        assert_eq!(index_health(root, config).await.status, "partial");
        let error = crate::cli::index_path(root, config, false)
            .await
            .unwrap_err()
            .to_string();
        assert!(
            error.contains("state.db") && error.contains("backup"),
            "{error}"
        );
        assert!(!state.exists());
    }

    #[tokio::test]
    async fn restore_index_status_from_disk_keeps_previous_phase_on_error_path() {
        let fixture = indexed_fixture(&[(
            "src/auth.rs",
            "pub fn statusrecovery() -> bool {\n    true\n}\n",
        )])
        .await;
        let tracker = IndexStatusTracker::default();
        let key = project_key(&fixture.repo);
        tracker.mark_building(&key);

        restore_index_status_from_disk(&tracker, &fixture.repo, &fixture.config, &key).await;

        assert_eq!(tracker.status(&key), IndexPhase::Full);
    }

    #[tokio::test]
    async fn search_code_honors_filter_ext_and_bypass_cache() {
        let fixture = indexed_fixture(&[
            (
                "src/lib.rs",
                "pub fn sharedneedle_rust() -> bool {\n    true\n}\n",
            ),
            (
                "tools/helper.py",
                "def sharedneedle_python():\n    return True\n",
            ),
        ])
        .await;
        let mut args = search_args(&fixture.repo, "sharedneedle");
        args.insert("filter_ext".into(), string_values(&[".py"]));
        args.insert("bypass_cache".into(), Value::Bool(true));
        args.insert("top_k".into(), Value::Number(5.into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        let results = response["results"].as_array().expect("results array");
        assert!(
            !results.is_empty(),
            "filtered search returned no hits: {response}"
        );
        assert!(
            results
                .iter()
                .all(|result| result["file"].as_str().expect("file").ends_with(".py")),
            "filter_ext must be enforced after merge too: {response}"
        );
        assert_eq!(response["metadata"]["cache_hit"], false);
        let warnings = response["metadata"]["missing_context_warnings"]
            .as_array()
            .expect("warnings");
        assert!(
            warnings
                .iter()
                .any(|warning| warning.as_str().expect("warning").contains("query caching")),
            "bypass_cache should be accepted but honestly reported: {response}"
        );
    }

    #[tokio::test]
    async fn semantic_search_filter_ext_matches_uppercase_file_extension() {
        let fixture = indexed_fixture(&[(
            "src/Foo.RS",
            "pub fn upperextneedle() -> bool {\n    true\n}\n",
        )])
        .await;
        let mut args = search_args(&fixture.repo, "upperextneedle");
        args.insert("mode".into(), Value::String("semantic".into()));
        args.insert("filter_ext".into(), string_values(&["rs"]));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "src/Foo.RS");
    }

    #[tokio::test]
    async fn search_code_filter_ext_recovers_beyond_initial_keyword_window() {
        let mut paths = Vec::new();
        let mut contents = Vec::new();
        for idx in 0..24 {
            paths.push(format!("src/high_{idx}.rs"));
            contents.push(
                "pub fn rarefilterneedle_rust() -> bool {\n    rarefilterneedle && rarefilterneedle\n}\n"
                    .to_string(),
            );
        }
        paths.push("tools/low.py".to_string());
        contents.push("def rarefilterneedle_python():\n    return True\n".to_string());
        let files = paths
            .iter()
            .zip(contents.iter())
            .map(|(path, content)| (path.as_str(), content.as_str()))
            .collect::<Vec<_>>();
        let fixture = indexed_fixture(&files).await;

        let mut args = search_args(&fixture.repo, "rarefilterneedle");
        args.insert("mode".into(), Value::String("keyword".into()));
        args.insert("filter_ext".into(), string_values(&["py"]));
        args.insert("top_k".into(), Value::Number(1.into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        let results = response["results"].as_array().expect("results array");
        assert_eq!(
            results.len(),
            1,
            "top_k should cap filtered hits: {response}"
        );
        assert_eq!(results[0]["file"], "tools/low.py");
    }

    #[tokio::test]
    async fn keyword_search_does_not_build_embedder() {
        let fixture = indexed_fixture(&[(
            "src/auth.rs",
            "pub fn keywordonlyneedle_auth() -> bool {\n    true\n}\n",
        )])
        .await;
        let mut args = search_args(&fixture.repo, "keywordonlyneedle");
        args.insert("mode".into(), Value::String("keyword".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let mut config = fixture.config.clone();
        config.embedding.backend = "openai".to_string();
        config.embedding.openai_api_key.clear();
        config.embedding.fallback_to_onnx = false;

        let response = run_search_request(
            &request,
            &root,
            &mut config,
            &EmbedderCache::default(),
            &IndexHealthCache::default(),
        )
        .await
        .expect("keyword search should not require embedder construction");

        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "src/auth.rs");
        assert_eq!(response["metadata"]["mode"], "keyword");
    }

    #[tokio::test]
    async fn building_search_returns_empty_without_building_embedder() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        std::fs::write(
            repo.join("lib.rs"),
            "pub fn buildingneedle() -> bool {\n    true\n}\n",
        )
        .expect("write");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();
        config.embedding.backend = "openai".to_string();
        config.embedding.openai_api_key.clear();
        config.embedding.fallback_to_onnx = false;

        let args = search_args(&repo, "buildingneedle");
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let tracker = IndexStatusTracker::default();

        let response = run_search_request_with_status(
            &request,
            &root,
            &mut config,
            &EmbedderCache::default(),
            &IndexHealthCache::default(),
            Some(&tracker),
        )
        .await
        .expect("building search should not require embedder construction");

        assert!(
            response["results"].as_array().expect("results").is_empty(),
            "building phase must return no results: {response}"
        );
        assert_eq!(response["metadata"]["index_status"], "building");
        assert!(
            response["metadata"]["missing_context_warnings"]
                .as_array()
                .expect("warnings")
                .iter()
                .any(|warning| warning.as_str().expect("warning").contains("building")),
            "building status must be explicit: {response}"
        );
    }

    #[tokio::test]
    async fn partial_search_uses_shallow_keyword_tier_without_embedder() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(repo.join("src")).expect("mkdir src");
        std::fs::write(
            repo.join("src/lib.rs"),
            "pub fn partialshallowneedle() -> bool {\n    true\n}\n",
        )
        .expect("write");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();
        config.embedding.backend = "openai".to_string();
        config.embedding.openai_api_key.clear();
        config.embedding.fallback_to_onnx = false;
        ShallowIndexer::build(&repo, &config).expect("build shallow");

        let args = search_args(&repo, "partialshallowneedle");
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let tracker = IndexStatusTracker::default();

        let response = run_search_request_with_status(
            &request,
            &root,
            &mut config,
            &EmbedderCache::default(),
            &IndexHealthCache::default(),
            Some(&tracker),
        )
        .await
        .expect("partial search should not require embedder construction");

        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "src/lib.rs");
        assert!(
            results[0]["snippet"]
                .as_str()
                .expect("snippet")
                .contains("partialshallowneedle"),
            "partial results must use stored shallow content: {response}"
        );
        assert_eq!(results[0].get("lines"), Some(&Value::Null));
        assert_eq!(response["metadata"]["mode"], "keyword");
        assert_eq!(response["metadata"]["index_status"], "partial");
    }

    #[tokio::test]
    async fn search_code_with_config_uses_served_index_data_dir() {
        let fixture = indexed_fixture(&[(
            "src/configured.rs",
            "pub fn configuredneedle() -> bool {\n    true\n}\n",
        )])
        .await;
        let mut args = search_args(&fixture.repo, "configuredneedle");
        args.insert("mode".into(), Value::String("keyword".into()));

        let response = handle_search_code_with_config(Some(args), fixture.config.clone()).await;

        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "src/configured.rs");
        assert_eq!(response["metadata"]["mode"], "keyword");
    }

    #[tokio::test]
    async fn keyword_search_vector_only_index_requires_tantivy_backfill() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();
        VectorStore::new(&repo, &config, TEST_DIM, TEST_MODEL)
            .await
            .expect("seed vector-only metadata");

        let mut args = search_args(&repo, "needle");
        args.insert("mode".into(), Value::String("keyword".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");

        let error = run_search_keyword_only(&request, &root, &config)
            .await
            .expect_err("keyword search should require a committed Tantivy index");

        assert!(error.to_string().contains("vektor index"), "{error}");
        assert!(
            !TextIndex::exists(&root, &config).expect("check Tantivy existence"),
            "keyword search must not create an empty Tantivy index"
        );
    }

    #[tokio::test]
    async fn search_file_path_uses_same_root_as_index_file_path() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        let src = repo.join("src");
        std::fs::create_dir_all(&src).expect("mkdir src");
        let file = src.join("lib.rs");
        std::fs::write(&file, "pub fn fileonlyneedle() -> bool {\n    true\n}\n")
            .expect("write file");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut index_args = JsonObject::new();
        index_args.insert(
            "path".into(),
            Value::String(file.to_string_lossy().into_owned()),
        );
        run_index_tool(Some(index_args), |request| {
            run_request_with_fake_index(request, config.clone())
        })
        .await
        .expect("file index should succeed");

        let mut args = search_args(&file, "fileonlyneedle");
        args.insert("mode".into(), Value::String("keyword".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        assert_eq!(root, src.canonicalize().expect("canonical src"));

        let response = run_search_keyword_only(&request, &root, &config)
            .await
            .expect("searching the same file path should find its parent-scoped index");
        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "lib.rs");
    }

    #[tokio::test]
    async fn legacy_bge_rejects_writes_and_vector_reads_but_preserves_keyword_search() {
        let fixture = indexed_fixture(&[("billing.py", "def billingneedle(): return 1\n")]).await;
        let root = &fixture.repo;
        let mut config = fixture.config;
        let bge = &crate::models::BGE_SMALL_EN_V1_5;
        config.embedding.onnx_model = bge.model_name.into();
        let path = crate::state::project_data_dir(root, &config)
            .unwrap()
            .join("vector_meta.json");
        let mut meta = VectorStore::load_meta(root, &config).unwrap().unwrap();
        meta.model_name = bge.model_name.into();
        meta.embedding_dim = bge.dim;
        let legacy = serde_json::to_vec(&meta).unwrap();
        std::fs::write(&path, &legacy).unwrap();
        for force in [false, true] {
            let err = crate::cli::index_path(root, &config, force)
                .await
                .unwrap_err();
            assert!(err.to_string().contains("BGE pooling changed"), "{err}");
        }
        let mut args = search_args(root, "billingneedle");
        for mode in ["semantic", "hybrid"] {
            args.insert("mode".into(), json!(mode));
            let request = parse_search_tool_request(Some(args.clone())).unwrap();
            let error = run_search_request(
                &request,
                root,
                &mut config,
                &EmbedderCache::default(),
                &IndexHealthCache::default(),
            )
            .await
            .unwrap_err();
            assert!(error.contains("BGE pooling changed"), "{error}");
        }
        args.insert("mode".into(), json!("keyword"));
        let request = parse_search_tool_request(Some(args)).unwrap();
        let result = run_search_keyword_only(&request, root, &config)
            .await
            .unwrap();
        assert_eq!(result["metadata"]["index_status"], "partial");
        assert_eq!(result["results"][0]["file"], "billing.py");
        assert!(
            result["metadata"]["missing_context_warnings"]
                .to_string()
                .contains("BGE pooling changed")
        );
        assert_eq!(std::fs::read(&path).unwrap(), legacy);

        meta.model_name = crate::embedder::OnnxEmbedder::index_model(bge.model_name).into();
        std::fs::write(&path, serde_json::to_vec(&meta).unwrap()).unwrap();
        config.embedding.backend = "openai".into();
        apply_indexed_backend(root, &mut config).unwrap();
        assert_eq!(config.embedding.backend, "onnx");
    }

    #[tokio::test]
    async fn server_backend_gates_remote_indexing_and_search() {
        use wiremock::{Mock, MockServer, ResponseTemplate, matchers::path};

        let server = MockServer::start().await;
        Mock::given(path("/embeddings"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "data": [{"index": 0, "embedding": vec![0.1; 1536]}]
            })))
            .mount(&server)
            .await;

        let tempdir = tempfile::tempdir().unwrap();
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).unwrap();
        std::fs::write(repo.join("lib.rs"), "fn localkeywordneedle() {}\n").unwrap();
        let mut config = Config::default();
        let data = tempdir.path().join("data");
        config.index.data_dir = data.to_string_lossy().into_owned();
        config.embedding.openai_base_url = server.uri();
        config.embedding.openai_api_key = "synthetic".into();
        config.embedding.fallback_to_onnx = false;
        let mut args = JsonObject::new();
        args.insert("path".into(), json!(repo));
        args.insert("embedding_backend".into(), json!(" OpenAI "));

        let denied = handle_index_codebase_with_config(Some(args.clone()), config.clone()).await;
        assert_eq!(denied["status"], "error");
        assert!(denied["error"].as_str().unwrap().contains("disabled"));
        assert!(!data.exists());
        assert!(server.received_requests().await.unwrap().is_empty());

        let mut enabled = config.clone();
        enabled.embedding.backend = "openai".into();
        let indexed = handle_index_codebase_with_config(Some(args), enabled.clone()).await;
        assert_eq!(indexed["status"], "indexed", "{indexed}");
        assert_eq!(server.received_requests().await.unwrap().len(), 1);

        let query = search_args(&repo, "localkeywordneedle");
        for mode in ["semantic", "hybrid"] {
            let mut args = query.clone();
            args.insert("mode".into(), json!(mode));
            let denied = handle_search_code_with_config(Some(args), config.clone()).await;
            assert_eq!(denied["status"], "error");
            assert!(denied["error"].as_str().unwrap().contains("disabled"));
        }
        let denied =
            handle_get_context_for_prompt_with_config(Some(query.clone()), config.clone()).await;
        assert_eq!(denied["status"], "error");
        assert!(denied["error"].as_str().unwrap().contains("disabled"));

        let mut keyword = query.clone();
        keyword.insert("mode".into(), json!("keyword"));
        let response = handle_search_code_with_config(Some(keyword), config.clone()).await;
        assert_eq!(response["results"][0]["file"], "lib.rs");
        assert_eq!(server.received_requests().await.unwrap().len(), 1);

        let response = handle_search_code_with_config(Some(query), enabled).await;
        assert_eq!(response["results"][0]["file"], "lib.rs");
        assert_eq!(server.received_requests().await.unwrap().len(), 2);

        config.embedding.onnx_model = config.embedding.openai_model.clone();
        apply_indexed_backend(&repo, &mut config).unwrap();
        assert_eq!(config.embedding.backend, "onnx");
    }

    #[tokio::test]
    async fn semantic_search_unindexed_path_does_not_create_vector_store() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();

        let mut args = search_args(&repo, "needle");
        args.insert("mode".into(), Value::String("semantic".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let error = run_search_with_embedder(&request, &root, &config, &embedder)
            .await
            .expect_err("unindexed semantic search should fail read-only");

        assert!(error.contains("run `vektor index` first"), "{error}");
        assert!(
            VectorStore::load_meta(&root, &config)
                .expect("load meta")
                .is_none(),
            "read-only search must not create vector-store metadata"
        );
    }

    #[tokio::test]
    async fn semantic_search_unindexed_path_does_not_build_embedder() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();
        config.embedding.backend = "openai".to_string();
        config.embedding.openai_api_key.clear();
        config.embedding.fallback_to_onnx = false;

        let mut args = search_args(&repo, "needle");
        args.insert("mode".into(), Value::String("semantic".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");

        let error = run_search_request(
            &request,
            &root,
            &mut config,
            &EmbedderCache::default(),
            &IndexHealthCache::default(),
        )
        .await
        .expect_err("unindexed semantic search should fail before embedder construction");

        assert!(error.contains("vektor index"), "{error}");
        assert!(!error.contains("api key"), "{error}");
        assert!(
            VectorStore::load_meta(&root, &config)
                .expect("load meta")
                .is_none(),
            "read-only search must not create vector-store metadata"
        );
    }

    #[tokio::test]
    async fn semantic_search_vector_only_index_does_not_require_tantivy() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();
        let mut store = VectorStore::new(&repo, &config, TEST_DIM, TEST_MODEL)
            .await
            .expect("create vector store");
        store
            .insert_chunks(&[ChunkRow {
                id: "semantic-vector-only".to_string(),
                content_hash: "semantic-hash".to_string(),
                vector: vec![1.0; TEST_DIM],
                rel_path: "src/lib.rs".to_string(),
                start_line: 1,
                end_line: 3,
                symbol_name: Some("semanticneedle".to_string()),
                symbol_type: Some("function".to_string()),
                language: "rust".to_string(),
                content: "pub fn semanticneedle() -> bool { true }".to_string(),
                last_modified: 1_700_000_000,
            }])
            .await
            .expect("seed vector row");
        assert!(!TextIndex::exists(&repo, &config).expect("check Tantivy existence"));

        let mut args = search_args(&repo, "semanticneedle");
        args.insert("mode".into(), Value::String("semantic".into()));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &config, &embedder)
            .await
            .expect("semantic search should not require Tantivy");

        let results = response["results"].as_array().expect("results array");
        assert_eq!(results[0]["file"], "src/lib.rs");
        assert_eq!(response["metadata"]["mode"], "semantic");
        assert!(!TextIndex::exists(&repo, &config).expect("check Tantivy existence"));
    }

    #[tokio::test]
    async fn search_code_normalizes_filter_ext() {
        let fixture = indexed_fixture(&[
            (
                "src/lib.rs",
                "pub fn normalizeneedle_rust() -> bool {\n    true\n}\n",
            ),
            (
                "tools/helper.py",
                "def normalizeneedle_python():\n    return True\n",
            ),
        ])
        .await;
        let mut args = search_args(&fixture.repo, "normalizeneedle");
        args.insert("filter_ext".into(), string_values(&[".RS"]));
        let request = parse_search_tool_request(Some(args)).expect("valid search args");
        assert_eq!(request.filter_ext.as_deref().expect("filter ext"), ["rs"]);
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_search_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("search should succeed");

        let results = response["results"].as_array().expect("results array");
        assert!(
            !results.is_empty(),
            "filtered search returned no hits: {response}"
        );
        assert!(
            results
                .iter()
                .all(|result| result["file"].as_str().expect("file").ends_with(".rs")),
            "dotted/uppercase filter_ext should normalize to bare lowercase: {response}"
        );
    }

    #[tokio::test]
    async fn rendered_context_requires_deep_sources_in_mixed_and_degraded_indexes() {
        let fixture =
            indexed_fixture(&[("src/billing.py", "def stablematch():\n    return 3\n")]).await;
        let mut text = TextIndex::new(&fixture.repo, &fixture.config).unwrap();
        let mut projection = crate::chunker::Chunk::new(
            "path: src/billing.py\nshallowfakecoordinate\n".into(),
            "src/billing.py".into(),
            1,
            2,
            None,
            None,
            Some(crate::chunker::Language::Python),
        );
        projection.id = "unhydrated-shallow-marker".into();
        text.add_shallow_chunks(&[projection]).unwrap();
        text.commit().unwrap();
        drop(text);
        let read = TextIndex::open_readonly(&fixture.repo, &fixture.config).unwrap();
        let shallow_hits = read.search("shallowfakecoordinate", 10).unwrap();
        assert!(
            shallow_hits
                .iter()
                .any(|hit| hit.chunk_id == "unhydrated-shallow-marker")
        );

        let mut args = search_args(&fixture.repo, "shallowfakecoordinate stablematch");
        args.insert("budget_mode".into(), json!("rendered"));
        args.insert("min_relevance".into(), json!(0));
        let req = parse_context_tool_request(Some(args)).unwrap();
        let embedder = FakeEmbedder::new();
        let good = run_context_with_embedder(&req, &fixture.repo, &fixture.config, &embedder)
            .await
            .unwrap();
        assert_eq!(good["metadata"]["index_status"], "full");
        let chunks = good["context"].as_array().unwrap();
        assert!(!chunks.is_empty());
        assert!(chunks.iter().all(|chunk| chunk["lines"] == "1-2"
            && chunk["content"] == "def stablematch():\n    return 3"));

        // The full-vector marker remains, but current-file hash health is
        // degraded. Strict rendering must not claim the stale view is full.
        std::fs::write(fixture.repo.join("src/billing.py"), "def edited(): pass\n").unwrap();
        assert_eq!(
            phase_from_disk(&fixture.repo, &fixture.config).await,
            IndexPhase::Full
        );
        let degraded = run_context_with_embedder(&req, &fixture.repo, &fixture.config, &embedder)
            .await
            .unwrap();
        assert_eq!(degraded["metadata"]["index_status"], "partial");
        assert_eq!(
            degraded["metadata"]["budget_gap_reason"],
            "index_incomplete"
        );
        assert_eq!(degraded["metadata"]["rendered_budget"]["total_tokens"], 0);
        assert_eq!(degraded["context"], json!([]));
    }

    #[tokio::test]
    async fn context_unhydrated_keyword_hit_cannot_mask_source() {
        const BODY: &str = "def stable_definition():\n    return 42";
        const QUERY: &str = "orphan_lookup";
        let fixture = indexed_fixture(&[("src/current.py", BODY)]).await;
        let embedder = FakeEmbedder::new();

        let get_context = async |limit| {
            let mut args = search_args(&fixture.repo, QUERY);
            args.extend(
                json!({
                    "scope": "src",
                    "include_related": false,
                    "budget_mode": "rendered",
                    "token_budget": limit,
                    "min_relevance": 0.8,
                    "bypass_cache": true,
                })
                .as_object()
                .unwrap()
                .clone(),
            );
            let request = parse_context_tool_request(Some(args)).unwrap();
            run_context_with_embedder(&request, &fixture.repo, &fixture.config, &embedder)
                .await
                .unwrap()
        };
        let clean = [get_context(2_000).await, get_context(8_000).await];

        {
            let mut text = TextIndex::new(&fixture.repo, &fixture.config).unwrap();
            text.add_chunks(&[Chunk {
                id: "text-only-test-row".to_owned(),
                content: QUERY.to_owned(),
                content_hash: crate::state::hash_content(QUERY),
                rel_path: "src/no_vector.py".to_owned(),
                start_line: 1,
                end_line: 1,
                symbol_name: Some(QUERY.to_owned()),
                symbol_type: Some("function".to_owned()),
                language: Some(Language::Python),
            }])
            .unwrap();
            text.commit().unwrap();
        }

        // search_code deliberately retains this metadata-only row, first for
        // this identifier-heavy query. It must not set the context relevance scale.
        let (search, _) = search_project(
            QUERY,
            SearchMode::Hybrid,
            1,
            None,
            &fixture.repo,
            &fixture.config,
            &embedder,
        )
        .await
        .unwrap();
        assert_eq!(search.len(), 1);
        assert_eq!(search[0].chunk_id, "text-only-test-row");
        assert!(search[0].content.is_empty());
        let retained = [get_context(2_000).await, get_context(8_000).await];
        assert_eq!(
            retained
                .each_ref()
                .map(|r| r["context"].as_array().unwrap().len()),
            [1, 1],
            "expected one source hit at both rendered budgets",
        );
        let tokens = tiktoken_rs::cl100k_base()
            .unwrap()
            .encode_ordinary(&format!("src/current.py:1-2\n{BODY}"))
            .len();
        for ((limit, before), after) in [2_000, 8_000].into_iter().zip(clean).zip(retained) {
            assert_eq!(before["metadata"]["index_status"], "full");
            assert_eq!(after["metadata"]["index_status"], "full");
            assert_eq!(before["context"].as_array().unwrap().len(), 1);
            assert_eq!(before["context"], after["context"], "cap {limit}");
            let hit = &after["context"][0];
            assert_eq!(hit["file"], "src/current.py");
            assert_eq!(hit["lines"], "1-2");
            assert_eq!(hit["content"], BODY);
            assert_eq!(after["metadata"]["rendered_budget"]["total_tokens"], tokens);
            assert!(tokens <= limit);
        }
    }

    #[tokio::test]
    async fn get_context_returns_context_package() {
        let fixture = indexed_fixture(&[(
            "src/auth.rs",
            "pub fn validate_token(token: &str) -> bool {\n    token.contains(\"jwt\")\n}\n",
        )])
        .await;
        let mut args = search_args(&fixture.repo, "validate_token jwt");
        args.insert("token_budget".into(), Value::Number(1_000.into()));
        args.insert("include_related".into(), Value::Bool(false));
        let request = parse_context_tool_request(Some(args)).expect("valid context args");
        assert_eq!(request.min_relevance, 0.5);
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_context_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("context should succeed");

        let context = response["context"].as_array().expect("context array");
        assert!(!context.is_empty(), "context returned no hits: {response}");
        assert_eq!(context[0]["file"], "src/auth.rs");
        assert_eq!(context[0]["source"], "search");
        assert!(context[0]["relevance"].is_number());
        let relevance = context[0]["relevance"].as_f64().expect("relevance");
        assert!(
            (0.5..=1.0).contains(&relevance),
            "min_relevance must compare normalized PRD relevance: {response}"
        );
        assert!(
            context[0]["content"]
                .as_str()
                .expect("content")
                .contains("validate_token")
        );
        assert_eq!(response["metadata"]["files_included"], 1);
        assert_eq!(response["metadata"]["chunks_returned"], context.len());
        assert_eq!(response["metadata"]["chunks_deduplicated"], 0);
        assert_eq!(response["metadata"]["cache_hit"], false);
        assert_eq!(response["metadata"]["index_status"], "full");
        assert!(response["metadata"]["total_tokens"].is_number());
        assert!(response["metadata"]["budget_gap_reason"].is_string());
        assert!(response["metadata"]["clusters"].is_array());
        let warnings = response["metadata"]["missing_context_warnings"]
            .as_array()
            .expect("warnings");
        assert!(
            warnings
                .iter()
                .all(|warning| !warning.as_str().expect("warning").contains("Phase 4")),
            "real assembler should not emit Phase 4 deferral warnings: {response}"
        );
    }

    #[tokio::test]
    async fn building_context_returns_empty_package_without_building_embedder() {
        let tempdir = tempfile::tempdir().expect("tempdir");
        let repo = tempdir.path().join("repo");
        std::fs::create_dir_all(&repo).expect("mkdir repo");
        std::fs::write(
            repo.join("lib.rs"),
            "pub fn contextbuildingneedle() -> bool {\n    true\n}\n",
        )
        .expect("write");
        let mut config = Config::default();
        config.index.data_dir = tempdir.path().join("data").to_string_lossy().into_owned();
        config.embedding.backend = "openai".to_string();
        config.embedding.openai_api_key.clear();
        config.embedding.fallback_to_onnx = false;

        let mut args = search_args(&repo, "contextbuildingneedle");
        args.insert("include_related".into(), Value::Bool(false));
        let tracker = IndexStatusTracker::default();
        let response = run_context_tool_with_status(
            Some(args),
            config,
            &EmbedderCache::default(),
            &IndexHealthCache::default(),
            &ContextQueryCache::default(),
            Some(&tracker),
        )
        .await
        .expect("building context should not require embedder construction");

        assert!(
            response["context"].as_array().expect("context").is_empty(),
            "building phase must return an empty context package: {response}"
        );
        assert_eq!(response["metadata"]["index_status"], "building");
        assert_eq!(
            response["metadata"]["budget_gap_reason"],
            "index_incomplete"
        );
    }

    #[tokio::test]
    async fn context_reports_a_file_cap_only_when_another_file_was_skipped() {
        let fixture = indexed_fixture(&[
            ("src/a.py", "def firstneedle():\n    return 'packneedle'\n"),
            ("src/b.py", "def secondneedle():\n    return 'packneedle'\n"),
        ])
        .await;
        let embedder = FakeEmbedder::new();
        for mode in ["source", "rendered"] {
            for (max_files, reason) in [(1, "max_files_reached"), (2, "no_more_relevant")] {
                let mut args = search_args(&fixture.repo, "packneedle");
                args.insert("max_files".into(), json!(max_files));
                args.insert("budget_mode".into(), json!(mode));
                args.insert("min_relevance".into(), json!(0.0));
                args.insert("include_related".into(), json!(false));
                let req = parse_context_tool_request(Some(args)).unwrap();
                let value =
                    run_context_with_embedder(&req, &fixture.repo, &fixture.config, &embedder)
                        .await
                        .unwrap();
                assert_eq!(value["metadata"]["budget_gap_reason"], reason);
                assert_eq!(value["metadata"]["files_included"], max_files);
            }
        }
    }

    #[tokio::test]
    async fn get_context_honors_wire_controls_with_real_assembler() {
        let fixture = indexed_fixture(&[
            (
                "src/auth.rs",
                "pub fn controlneedle_auth() -> bool {\n    true\n}\n",
            ),
            (
                "src/payments.rs",
                "pub fn controlneedle_payments() -> bool {\n    true\n}\n",
            ),
            (
                "README.md",
                "# controlneedle docs\n\nThis document should be filtered.\n",
            ),
        ])
        .await;
        let mut args = search_args(&fixture.repo, "controlneedle");
        args.insert("max_files".into(), Value::Number(1.into()));
        args.insert("min_relevance".into(), json!(0.5));
        args.insert("include_docs".into(), Value::Bool(false));
        args.insert("scope".into(), Value::String("src".to_string()));
        args.insert("token_budget".into(), Value::Number(1.into()));
        args.insert("include_related".into(), Value::Bool(true));
        args.insert("bypass_cache".into(), Value::Bool(true));
        let request = parse_context_tool_request(Some(args)).expect("valid context args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();

        let response = run_context_with_embedder(&request, &root, &fixture.config, &embedder)
            .await
            .expect("context should succeed");

        let context = response["context"].as_array().expect("context array");
        assert!(!context.is_empty(), "context returned no hits: {response}");
        let files = context
            .iter()
            .map(|item| item["file"].as_str().expect("file"))
            .collect::<HashSet<_>>();
        assert!(
            files.len() <= 1,
            "max_files must cap distinct files: {response}"
        );
        assert!(
            files
                .iter()
                .all(|file| file.starts_with("src/") && !file.ends_with(".md")),
            "scope and include_docs=false must shape returned context: {response}"
        );
        assert_eq!(response["metadata"]["files_included"], files.len());
        assert!(
            response["metadata"]["total_tokens"]
                .as_u64()
                .expect("total tokens")
                <= 1,
            "real assembler must enforce token_budget: {response}"
        );
        let warnings = response["metadata"]["missing_context_warnings"]
            .as_array()
            .expect("warnings");
        assert!(
            warnings
                .iter()
                .all(|warning| !warning.as_str().expect("warning").contains("deferred")),
            "Phase 4 deferral warnings should be gone: {response}"
        );
    }

    #[tokio::test]
    async fn partial_context_backfills_displaced_paths_and_caches_by_depth() {
        let docs = (0..=MIN_FILTERED_SEARCH_CANDIDATES)
            .map(|i| {
                format!(
                    "def navmatch{i}():\n    return 'fixtureterm fixtureterm fixtureterm {i}'\n\n"
                )
            })
            .collect::<String>();
        let fixture = indexed_fixture(&[
            ("docs/bulk.py", &docs),
            ("src/target.py", "def targetvariant():\n    return 'fixtureterm added to each return entry on this alternate path'\n"),
        ]).await;
        let tracker = IndexStatusTracker::default();
        tracker.mark_partial(&project_key(&fixture.repo.canonicalize().unwrap()));
        let cache = ContextQueryCache::default();
        let query = async |max_files: usize, options: Value| {
            let mut args = search_args(&fixture.repo, "fixtureterm");
            args.insert("max_files".into(), json!(max_files));
            args.insert("min_relevance".into(), json!(0.0));
            args.insert("token_budget".into(), json!(64));
            args.extend(options.as_object().unwrap().clone());
            let response = run_context_tool_with_status(
                Some(args),
                fixture.config.clone(),
                &EmbedderCache::default(),
                &IndexHealthCache::default(),
                &cache,
                Some(&tracker),
            )
            .await
            .expect("partial context");
            assert_eq!(response["metadata"]["index_status"], "partial");
            response
        };

        let broad = query(1, json!({})).await;
        assert_eq!(broad["context"][0]["file"], "docs/bulk.py");
        let deeper = query(10, json!({"scope": "src"})).await;
        assert_eq!(deeper["metadata"]["cache_hit"], false);
        assert_eq!(deeper["context"][0]["file"], "src/target.py");
        let narrow = query(1, json!({"include_docs": false})).await;
        assert_eq!(narrow["context"][0]["file"], "src/target.py");
        let warm = query(2, json!({"scope": "./src/target.py"})).await;
        assert_eq!(warm["metadata"]["cache_hit"], true);
        assert_eq!(warm["context"], narrow["context"]);
        let fresh = query(1, json!({"scope": "src", "bypass_cache": true})).await;
        assert_eq!(fresh["metadata"]["cache_hit"], false);
        assert_eq!(fresh["context"], narrow["context"]);
    }

    #[tokio::test]
    async fn get_context_cache_hit_and_bypass() {
        let fixture = indexed_fixture(&[(
            "src/auth.rs",
            "pub fn cachenoodle_auth() -> bool {\n    true\n}\n",
        )])
        .await;
        let args = search_args(&fixture.repo, "cachenoodle");
        let request = parse_context_tool_request(Some(args.clone())).expect("valid context args");
        let root = canonical_project_root(&request.path).expect("canonical root");
        let embedder = FakeEmbedder::new();
        let health_cache = IndexHealthCache::default();
        let query_cache = ContextQueryCache::default();

        let first = run_context_with_embedder_cached(
            &request,
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("first context");
        let second = run_context_with_embedder_cached(
            &request,
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("second context");

        let mut shallow_args = args.clone();
        shallow_args.insert("max_files".into(), json!(1));
        let shallow = run_context_with_embedder_cached(
            &parse_context_tool_request(Some(shallow_args)).unwrap(),
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("different retrieval depth");
        assert_eq!(shallow["metadata"]["cache_hit"], false);

        let mut bypass_args = args;
        bypass_args.insert("bypass_cache".into(), Value::Bool(true));
        let bypass_request =
            parse_context_tool_request(Some(bypass_args)).expect("valid bypass args");
        let bypass = run_context_with_embedder_cached(
            &bypass_request,
            &root,
            &fixture.config,
            &embedder,
            Some(&health_cache),
            Some(&query_cache),
        )
        .await
        .expect("bypass context");

        assert_eq!(first["metadata"]["cache_hit"], false);
        assert_eq!(second["metadata"]["cache_hit"], true);
        assert_eq!(bypass["metadata"]["cache_hit"], false);
    }

    #[test]
    fn scope_preserves_literal_components_and_rejects_traversal() {
        let scope = |value: &str| {
            let mut args = JsonObject::new();
            args.insert("scope".into(), json!(value));
            parse_scope(&args)
        };
        assert_eq!(
            scope("./.github//./path%_/").unwrap().as_deref(),
            Some(".github/path%_")
        );
        assert!(scope("./").is_err());
        assert!(scope(r"src\..\other").is_err());
    }

    #[test]
    fn scope_filter_predicate_escapes_like_wildcards() {
        let predicate = scope_filter_predicate(Some("src/my_mod%")).expect("scope predicate");

        assert!(
            predicate.contains("rel_path = 'src/my_mod%'"),
            "exact predicate should remain SQL literal escaped: {predicate}"
        );
        assert!(
            predicate.contains("rel_path LIKE 'src/my\\_mod\\%/%' ESCAPE '\\'"),
            "LIKE predicate must treat `_` and `%` as literal path characters: {predicate}"
        );
    }

    #[tokio::test]
    async fn handlers_reject_bad_args_as_json_error() {
        let response = handle_search_code(None).await;
        assert_eq!(response["status"], "error");
        assert!(
            response["error"]
                .as_str()
                .expect("error string")
                .contains("query"),
            "error must mention required search arguments: {response}"
        );

        let mut bad_search = JsonObject::new();
        bad_search.insert("query".into(), Value::String("hello".into()));
        bad_search.insert("path".into(), Value::String(".".into()));
        bad_search.insert("filter_ext".into(), string_values(&[""]));
        let response = handle_search_code(Some(bad_search)).await;
        assert_eq!(response["status"], "error");
        assert!(
            response["error"]
                .as_str()
                .expect("error string")
                .contains("filter_ext"),
            "bad filter_ext should be a JSON error: {response}"
        );

        let mut bad_context = JsonObject::new();
        bad_context.insert("query".into(), Value::String("hello".into()));
        bad_context.insert("path".into(), Value::String(".".into()));
        bad_context.insert("min_relevance".into(), json!(2.0));
        let response = handle_get_context_for_prompt(Some(bad_context)).await;
        assert_eq!(response["status"], "error");
        assert!(
            response["error"]
                .as_str()
                .expect("error string")
                .contains("min_relevance"),
            "bad context args should be a JSON error: {response}"
        );
    }
}
