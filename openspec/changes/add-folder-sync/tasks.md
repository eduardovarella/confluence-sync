# Implementation Plan

Draft. Approve the solution and plan before starting implementation. After each numbered chunk, explain what changed and why and wait for approval. Commit and push an approved chunk to the current branch if the project is in Git, then propose the next chunk.

## 1. Read-only discovery

- [x] 1.1 Add the PowerShell launcher and Python CLI. Validate configuration, load API tokens from the local .env file, and provide a placeholder .env.example with Git ignore rules for the real file.
- [x] 1.2 Inventory both folder trees with pagination and report content types and access failures.

## 2. Dry-run planning

- [x] 2.1 Read existing mappings and show the direction of planned creates and updates and list skipped items without writing.
- [x] 2.2 Report ambiguous matches, unsupported items, missing mapped items, and unexpected edits on both sides.

## 3. Apply folder and page changes

- [x] 3.1 Apply folder and page operations in hierarchy order and verify updates in both directions and skip pages with unexpected edits on both sides.
- [x] 3.2 Persist mappings and progress, verify recovery after interrupted writes, and record successful sync times.

## 4. Attachments and links

- [x] 4.1 Copy attachments and verify reruns skip unchanged files and flag unexpected edits on both sides.
- [ ] 4.2 Verify embedded images and implement the agreed link handling with representative content from both test tenants.
