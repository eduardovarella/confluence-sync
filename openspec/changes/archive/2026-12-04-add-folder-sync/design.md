# Design

## Context

ConfluenceSync runs on demand on Windows through a PowerShell launcher. Python implements the CLI, API client, sync planner, and local state. Both sites are Confluence Cloud and their root folders already exist. One person edits content and runs sync before editing on either tenant.

## Goals / Non-Goals

- **Goals** — Preview changes, preserve the folder hierarchy, copy current pages and attachments, and make retries safe.
- **Non-goals for the proposed first release** — Background sync, automatic deletion, historical versions, and automatic merging. Discovery will report additional content types so their handling can be agreed.

## Decisions

1. **Configuration and authentication.** Keep tenant URLs, account emails, token environment-variable names, and two folder IDs per named pair in `config.json`. Store token values in a local project-root `.env` file. Load it in Python using its path relative to the project root so the launcher works from other directories. Values already set in the process environment take precedence. Ignore `.env` in Git and provide a tracked `.env.example` with placeholder values. Report missing token names without printing values. Confirm the required permissions and token routing during read-only discovery. [Atlassian Cloud authentication](https://developer.atlassian.com/cloud/confluence/basic-auth-for-rest-apis/)
2. **Discovery and preview.** Walk both trees with pagination. Key objects by tenant and content ID. Use saved mappings for previously synced objects. Present an explicit mapping decision when similar unmapped items already exist on both sides. Preview has no remote writes or sync-state changes.
3. **Apply.** Create parents before descendants. Compare both current versions against their last synced versions. Copy one-sided changes to the other tenant. Recheck both sides at apply time and use versioned page writes. If both sides changed, skip the item and report it for manual reconciliation. If a mapped item disappears, report it and preserve the remaining copy. If a folder operation or ambiguous create cannot be reconciled safely, report it and require review before retrying. [Atlassian folder API](https://developer.atlassian.com/cloud/confluence/rest/v2/api-group-folder/)
4. **State and retries.** Keep a separate `state.json` with per-pair mappings, last synced versions for both tenants, and a last-success timestamp. Allow one local writer at a time and replace state atomically. Record confirmed writes as they occur. Reconcile any uncertain write against the destination before retrying it. Advance the success timestamp only when all planned operations complete.
5. **Attachments and links.** Verify attachment upload, embedded image rendering, and cross-page links on test tenants. Transfer attachments for mapped pages and use their mappings when rewriting supported references. [Atlassian attachment API](https://developer.atlassian.com/cloud/confluence/rest/v1/api-group-content---attachments/)

## Risks / Trade-offs

- The API token sees content according to its account permissions. Discovery describes the visible tree.
- Title collisions and unexpected edits on both sides can block individual operations. Report the affected IDs and keep unrelated destination content intact.
- Some macros and links contain source-specific identifiers. Verify supported formats with representative pages.

## Open Questions

- Which other discovered types, such as comments, whiteboards, databases, and Smart Links, need support?
- Should renames and moves be reflected automatically wherever the Cloud API supports them? Should in-tree links point to the corresponding copy on the other tenant?
