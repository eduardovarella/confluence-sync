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
