"""Plan and checkpoint attachment transfers for corresponding pages."""

from collections import defaultdict
import sys
from typing import NamedTuple

from sync_apply import ApplyError, WriteRejected, save_state
from sync_plan import Change


class AttachmentDownloadError(ApplyError):
    """A source read failed before any write was attempted for this attachment."""


class DeferredAttachmentReview(NamedTuple):
    """A review item that does not prevent independent writes."""

    action: str
    description: str


def attachment_entry(item):
    return {"id": item["id"], "pageId": item["parentId"],
            "version": item["version"], "title": item["title"]}


def plan_attachments(tenants, inventories, page_mappings, page_actions, mappings, list_files):
    first, second = tenants
    visible_pages = {
        tenant: {item["id"] for item in inventory
                 if item["type"] == "page" and item.get("status", "current") == "current"}
        for tenant, inventory in inventories.items()
    }
    by_page = defaultdict(list)
    for mapping in mappings:
        by_page[mapping[first]["pageId"], mapping[second]["pageId"]].append(mapping)

    actions = []
    for mapping in page_mappings:
        left, right = mapping[first]["id"], mapping[second]["id"]
        if left in visible_pages[first] and right in visible_pages[second]:
            actions.extend(compare_files(
                first, second, list_files(first, left), list_files(second, right),
                by_page.pop((left, right), []), left, right,
            ))
    if by_page:
        actions.append(("REVIEW", "Saved attachments refer to missing or unavailable page pairs."))
    for change in page_actions:
        if change[0] == "CREATE" and change.item["type"] == "page":
            page_id = change.item["id"]
            actions.extend(compare_files(
                change.source, change.target, list_files(change.source, page_id), [], [],
                page_id, None,
            ))
    return actions


def compare_files(first, second, left, right, mappings, left_page, right_page):
    actions = []
    indexed = [{item["id"]: item for item in files} for files in (left, right)]
    matched = [set(), set()]
    for mapping in mappings:
        a, b = mapping[first], mapping[second]
        matched[0].add(a["id"])
        matched[1].add(b["id"])
        current_a, current_b = indexed[0].get(a["id"]), indexed[1].get(b["id"])
        label = f"attachment {a['title']!r} ({first} [{a['id']}] / {second} [{b['id']}])"
        if current_a is None or current_b is None:
            actions.append(("REVIEW", f"{label} is missing from one or both pages"))
        elif current_a["title"] != a["title"] or current_b["title"] != b["title"]:
            actions.append(("REVIEW", f"{label} was renamed"))
        else:
            changed = current_a["version"] != a["version"], current_b["version"] != b["version"]
            if changed == (True, True):
                actions.append(("REVIEW", f"{label} changed on both tenants"))
            elif changed == (True, False):
                actions.append(file_change("UPDATE", first, second, current_a, right_page, current_b))
            elif changed == (False, True):
                actions.append(file_change("UPDATE", second, first, current_b, left_page, current_a))
            else:
                actions.append(("SKIP", f"{label} unchanged"))

    for side, source, target, target_page in ((0, first, second, right_page), (1, second, first, left_page)):
        files = indexed[side].values()
        other_names = {item["title"].casefold() for item in indexed[1 - side].values()}
        for item in files:
            if item["id"] in matched[side]:
                continue
            if item["title"].casefold() in other_names:
                actions.append(("REVIEW", f"{source} attachment {item['title']!r} already has a filename match on {target}"))
            else:
                actions.append(file_change("CREATE", source, target, item, target_page))
    return actions


def file_change(action, source, target, item, target_page, counterpart=None):
    if (action == "UPDATE" and item.get("size") == 0
            and (counterpart.get("size") or 0) > 0):
        return DeferredAttachmentReview(
            "REVIEW",
            f"{source} attachment {item['title']!r} [{item['id']}] is zero bytes; "
            f"preserving the non-empty copy on {target} [{counterpart['id']}]",
        )
    location = f"page [{target_page}]" if target_page else f"planned copy of page [{item['parentId']}]"
    description = f"{source} attachment {item['title']!r} [{item['id']}] -> {target} {location}"
    return Change(action, description, source, target, item, counterpart)


def apply_attachments(path, state, pair, actions, list_files, download, upload):
    mappings = pair.setdefault("attachments", [])
    pages = {
        (source, entry["id"], target): other["id"]
        for mapping in pair["mappings"]
        for source, entry in mapping.items()
        for target, other in mapping.items() if source != target
    }
    failed_downloads = 0
    for change in actions:
        if change[0] not in {"CREATE", "UPDATE"}:
            continue
        source, target, item = change.source, change.target, change.item
        entry = attachment_entry(item)
        target_page = pages[source, entry["pageId"], target]
        counterpart = change.counterpart
        target_id = counterpart["id"] if counterpart else None
        expected = counterpart["version"] + 1 if counterpart else 1

        try:
            data = download(source, item)
        except AttachmentDownloadError as error:
            failed_downloads += 1
            print(f"  FAILED {change.description}: {error}", file=sys.stderr)
            continue
        fresh_source = {file["id"]: attachment_entry(file) for file in list_files(source, entry["pageId"])}
        if fresh_source.get(entry["id"]) != entry:
            raise ApplyError("The source attachment changed after planning. Run plan again.")
        fresh_target = list_files(target, target_page)
        if counterpart:
            if attachment_entry(counterpart) not in [attachment_entry(file) for file in fresh_target]:
                raise ApplyError("The destination attachment changed after planning. Run plan again.")
        elif any(file["title"].casefold() == entry["title"].casefold() for file in fresh_target):
            raise ApplyError("The destination filename is now in use. Run plan again.")

        pair["pending"] = {
            "action": change.action, "kind": "attachment", "source": source, "target": target,
            "sourceEntry": entry, "parentId": target_page, "title": entry["title"],
            "targetId": target_id, "targetVersion": expected,
        }
        save_state(path, state)
        try:
            result = upload(target, target_page, target_id, item, data)
        except WriteRejected:
            del pair["pending"]
            save_state(path, state)
            raise
        if result["version"] != expected or (target_id is not None and result["id"] != target_id):
            raise ApplyError("Confluence returned an unexpected attachment ID or version. Review the pending write.")
        target_entry = attachment_entry(result)
        if counterpart:
            existing = next(mapping for mapping in mappings if mapping[source]["id"] == entry["id"])
            existing.update({source: entry, target: target_entry})
        else:
            mappings.append({source: entry, target: target_entry})
        del pair["pending"]
        save_state(path, state)
        print(f"  DONE {change.description} [{result['id']}]")
    deferred_reviews = sum(isinstance(action, DeferredAttachmentReview) for action in actions)
    problems = []
    if failed_downloads:
        problems.append(f"{failed_downloads} attachment download(s) failed")
    if deferred_reviews:
        problems.append(f"{deferred_reviews} attachment(s) need review")
    if problems:
        raise ApplyError(f"Sync incomplete: {', '.join(problems)}.")
