# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- Public open-core release.
- Local command renders a Markdown document passport from operator-reviewed findings, without MCP, network, or a live infobase. `--output` refuses the input path and any existing file.
- A second local command imports `get_object_profile` and `grep_code` JSON into an unconfirmed findings draft. It never sets operator confirmation.
- `audit_metadata` descriptions no longer claim an unused-object search. The three checks are manual-review leads. Who references an object is `find_references`; an empty result is not proof the object is unused. `get_object_profile.found: false` does not mean the object is absent. `/audit-metadata` is not an available prompt; the live check is the MCP tool.
- Builds and releases `bsl-indexer.exe` as the primary public asset.
- MCP server surface: code-index, skills-bridge, prompt-gallery, help-index, ibcmd-bridge.
- Healthcheck and E2E smoke pipeline.
