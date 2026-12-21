# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- Public open-core release.
- Direct stdio contract test for the existing indexer: isolated synthetic mirror, first tool list, read-back, owned-daemon stop, and a clear refusal when no daemon is running. It does not verify START_HERE.ps1 or a GUI client. Timing lines are per RPC after the daemon is ready, not cold start.
- Builds and releases `bsl-indexer.exe` as the primary public asset.
- MCP server surface: code-index, skills-bridge, prompt-gallery, help-index, ibcmd-bridge.
- Healthcheck and E2E smoke pipeline.
