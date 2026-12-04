# ConfluenceSync

Read-only discovery lists the visible content tree under a configured folder on each Confluence Cloud tenant. It reports the type, title, ID, and parent ID of each descendant and totals by type. The inventory covers content-tree items. Page attachments and comments are outside this command's inventory.

## Set up discovery

From the project directory in PowerShell, create a Python environment and install the dependencies.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.json config.json
Copy-Item .env.example .env
```

Set both site URLs, account emails, and folder IDs in `config.json`. Set the corresponding API token variables in `.env`. Existing environment variables take precedence. For a scoped API token, add `"cloudId": "<site Cloud ID>"` to that tenant's configuration. Discovery needs permission to view the folder and its descendants. For scoped tokens, the API lists `read:folder:confluence` and `read:hierarchical-content:confluence` for these operations.

```powershell
.\ConfluenceSync.ps1 discover example
```

Discovery uses only GET requests and makes no sync-state changes. A tenant access error is reported to standard error, and the command returns a nonzero exit code if either inventory fails. The inventory reflects the content visible to the configured accounts.

## Preview a sync

```powershell
.\ConfluenceSync.ps1 plan example
```

The plan lists creates and page updates with their direction, skips, and items that need review. It reads `state.json` beside the configuration file when present. Without saved mappings, it treats the pair as a first sync and flags possible matches for review. The planner checks for title collisions within the visible folder trees. The preview makes no remote or local state changes.

## Apply folder and page changes

Review the preview, then run:

```powershell
.\ConfluenceSync.ps1 apply example
```

Apply builds a fresh plan, stops if any item needs review, and creates folders and pages before their descendants. It copies current page bodies in Confluence storage format and rechecks page versions before updating. It then copies attachments for new and already-mapped pages, preserving filenames so embedded images that refer to local attachments can resolve.

When a page is copied or updated, supported internal links to mapped or planned pages are rewritten for the receiving tenant. This covers native Confluence page references and common page URLs. External URLs are preserved. Unmatched Confluence references are reported in `LINK` notes and retained as written. Previously synced pages get link rewrites when a page change is next transferred. For scoped tokens, reading space keys for link rewriting needs `read:space:confluence`.

For scoped API tokens, folder and page operations need `read:page:confluence`, `write:page:confluence`, and `write:folder:confluence` as applicable. Attachment operations use `read:attachment:confluence`, `write:attachment:confluence`, and `read:content-details:confluence` as applicable. The preview flags same-name unmapped files, missing mapped attachments, renamed files, and edits made on both tenants for review.

Keep the local state file between runs. Confirmed writes are saved as they complete, so a rerun skips them. If a response is lost, the pending operation blocks further apply runs. Check the target folder or page against the pending entry in `state.json` before retrying. Back up the state file before making a manual correction. Clear a pending entry only after verifying that the write did not happen or recording the confirmed mapping and versions.

If a source attachment download fails, apply reports the filename and continues with independent attachment transfers. It leaves the failed attachment's destination copy and saved versions intact, exits with an incomplete status, and keeps the previous successful-sync timestamp.

The preview also flags a zero-byte version that would replace a non-empty copy of a mapped attachment. Apply defers that update, preserves the non-empty copy, and continues independent transfers. The run reports an incomplete status until the flagged attachment is resolved.
