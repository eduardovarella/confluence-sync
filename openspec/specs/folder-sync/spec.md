# Folder Sync

## Purpose

Synchronize corresponding folder trees in two Confluence Cloud tenants on demand.

## Requirements

### Requirement: Select a configured folder pair
The script SHALL run on demand for a named pair of folders in two tenants.

#### Scenario: Unknown pair
- GIVEN no folder pair with the requested name exists
- WHEN the user invokes the script for that pair
- THEN the script reports the configuration error before making remote changes

### Requirement: Preview synchronization
The script SHALL preview proposed operations without changing either tenant or advancing sync state.

#### Scenario: Mixed content in either folder tree
- GIVEN one folder tree containing a nested page and an unsupported item
- WHEN the user previews the pair
- THEN the script reports the planned page operation and identifies the unsupported item

### Requirement: Preserve hierarchy on apply
The script SHALL copy current pages and nested folders to the corresponding hierarchy on the other tenant.

#### Scenario: Nested page is copied once
- GIVEN an unmapped page in a nested folder on either tenant
- WHEN the user applies the sync twice with no intervening changes
- THEN the other tenant contains one copy under the corresponding nested folder
- AND the second run leaves its version unchanged

### Requirement: Propagate one-sided page edits
The script SHALL update the other copy when exactly one copy of a mapped page changed since the last sync.

#### Scenario: Edit on the second tenant after an earlier copy
- GIVEN a page was copied from the first tenant to the second tenant during an earlier sync
- AND only the copy on the second tenant was edited since that sync
- WHEN the user applies sync
- THEN the first tenant receives the edit

### Requirement: Protect mapped content
The script SHALL skip and report mapped content if both copies changed or one copy disappears.

#### Scenario: Both copies were edited unexpectedly
- GIVEN both copies of a mapped page changed since the last sync
- WHEN the user applies sync
- THEN both edits are preserved and the page is reported for review

#### Scenario: One copy was deleted
- GIVEN one copy of a previously mapped page disappears
- WHEN the user applies sync
- THEN the remaining copy is preserved and the missing copy is reported

### Requirement: Synchronize page attachments
The script SHALL copy new or changed attachments on mapped pages and skip and report unexpected edits to the same attachment on both tenants.

#### Scenario: A page gains an attachment
- GIVEN a mapped page has a new attachment on either tenant
- WHEN the user applies sync
- THEN the corresponding page on the other tenant contains a copy of the attachment
- AND an unchanged rerun creates no additional attachment version

### Requirement: Track successful synchronization
The script SHALL track progress per folder pair and record the time of its most recent successful sync.

#### Scenario: A run is interrupted after a page is created
- GIVEN the receiving tenant accepted a page creation and the run stopped before completing the pair
- WHEN the user reruns the sync
- THEN the script reuses the created page if it can identify it safely or reports the uncertain operation for review
- AND the last successful sync time advances only after the pair completes
