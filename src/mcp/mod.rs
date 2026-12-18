mod handlers;
mod schemas;
mod server;

pub async fn start_stdio_server(config: crate::config::Config) -> crate::error::Result<()> {
    server::start_stdio_server(config, server::ToolMode::Full).await
}

pub(crate) async fn start_source_only_stdio_server(
    config: crate::config::Config,
) -> crate::error::Result<()> {
    server::start_stdio_server(config, server::ToolMode::SourceOnly).await
}
