# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- Loopback contract probe for the GigaChat function and token contract. It uses a synthetic fixture, keeps cloud mode off in the sample config, and does not call the provider.
- Public open-core release.
- Local command renders a Markdown document passport from operator-reviewed findings, without MCP, network, or a live infobase. `--output` refuses the input path and any existing file.
- A second local command imports `get_object_profile` and `grep_code` JSON into an unconfirmed findings draft. It never sets operator confirmation.
- The importer accepts the tool JSON a user can save from MCP stdio (`content[0].text`, or `structuredContent` for `get_object_profile`). A synthetic stdio capture checks line coordinates, does not mix base with extension, and leaves the confirmed section empty.
- Builds and releases `bsl-indexer.exe` as the primary public asset.
- MCP server surface: code-index, skills-bridge, prompt-gallery, help-index, ibcmd-bridge.
- Healthcheck and E2E smoke pipeline.
