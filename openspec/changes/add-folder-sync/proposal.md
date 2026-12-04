# Add on-demand Confluence folder sync

Status: Draft for review.

## Why

Content under corresponding folders in two Confluence tenants needs to stay aligned without manual copying or a continuously running service.

## What Changes

- Run a local PowerShell script for a named folder pair, with a read-only preview and an explicit apply command.
- Synchronize nested folders, current pages, and attachments in both directions.
- Record content mappings and the last successful sync locally so repeated runs can detect changes and resume interrupted work.
- Report unsupported content and unexpected edits on both sides for review.

## Capabilities

### New Capabilities

- `folder-sync`: Discover, preview, and apply changes for a configured folder pair.

### Modified Capabilities

None.

## Impact

The script reads and writes to two Confluence Cloud sites using Atlassian API tokens. One person edits content and runs a sync before editing on either site. See [design.md](design.md) for the remaining scope decisions.
