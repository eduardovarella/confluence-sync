"""Apply planned changes and checkpoint each confirmed remote write."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import msvcrt
import os
from pathlib import Path
import tempfile


class ApplyError(Exception):
    """A safe message for an apply failure."""


class WriteRejected(ApplyError):
    """Confluence definitively rejected a write."""


@contextmanager
def lock_state(path):
    lock_path = path.with_name(path.name + ".lock")
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ApplyError(f"Another apply is using {path}.") from None
        yield


def read_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"pairs": {}}


def save_state(path, state):
    fd, filename = tempfile.mkstemp(prefix=".confluence-sync-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(state, file, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def check_pending(pair):
    pending = pair.get("pending")
    if pending:
        raise ApplyError(
            f"Review unfinished {pending['action']} of {pending['kind']} "
            f"{pending['source']} [{pending['sourceEntry']['id']}] on "
            f"{pending['target']} under [{pending['parentId']}]. "
            "The previous write may have succeeded. Check the target before retrying."
        )


def prepare_write(change, parents, roots, read, page_bodies):
    source, target, item = change.source, change.target, change.item
    kind = item["type"]
    route = f"{kind}s"
    current = read(source, f"{route}/{item['id']}", body=(kind == "page"))
    if current["parentId"] != item["parentId"] or current["title"] != item["title"]:
        raise ApplyError("The source changed after planning. Run plan again.")
    if kind == "page" and current["status"] != "current":
        raise ApplyError("The source page is no longer current. Run plan again.")

    source_entry = {"id": item["id"]}
    payload = {"title": current["title"]}
    if kind == "page":
        source_entry["version"] = current["version"]["number"]
        body = current["body"]["storage"]["value"]
        original, rewritten = page_bodies.get((source, item["id"]), (body, body))
        if body != original:
            raise ApplyError("The source page body changed after planning. Run plan again.")
        payload.update(status="current", body={
            "representation": "storage",
            "value": rewritten,
        })

    if change.action == "UPDATE":
        other = change.counterpart
        destination = read(target, f"pages/{other['id']}")
        if (source_entry["version"] != item["version"]
                or destination["version"]["number"] != other["version"]
                or destination["parentId"] != other["parentId"]
                or destination["status"] != "current"):
            raise ApplyError("A mapped page changed after planning. Run plan again.")
        payload.update(id=other["id"], version={"number": other["version"] + 1})
        return f"pages/{other['id']}", payload, source_entry, other["parentId"]

    parent_kind, parent_id = parents[source][item["parentId"]]
    parent = read(target, f"{parent_kind}s/{parent_id}")
    if parent["spaceId"] != roots[target]["spaceId"] or parent["status"] != "current":
        raise ApplyError("The destination parent changed after planning. Run plan again.")
    payload.update(spaceId=parent["spaceId"], parentId=parent_id)
    return route, payload, source_entry, parent_id


def apply_changes(path, state, pair, roots, inventories, actions, read, write, *,
                  after_pages=None, page_bodies=None):
    first, second = roots
    directions = ((first, second), (second, first))
    parents = {
        source: {roots[source]["id"]: ("folder", roots[target]["id"])}
        for source, target in directions
    }
    kinds = {tenant: {item["id"]: item["type"] for item in items}
             for tenant, items in inventories.items()}
    for mapping in pair["mappings"]:
        for source, target in directions:
            item_id = mapping[source]["id"]
            parents[source][item_id] = kinds[source][item_id], mapping[target]["id"]

    for change in actions:
        if change[0] not in {"CREATE", "UPDATE"}:
            continue
        source, target, item = change.source, change.target, change.item
        kind = item["type"]
        route, payload, source_entry, parent_id = prepare_write(change, parents, roots, read, page_bodies or {})
        source_entry["kind"] = kind
        pair["pending"] = {
            "action": change.action, "kind": kind, "source": source, "target": target,
            "sourceEntry": source_entry, "parentId": parent_id, "title": payload["title"],
            "targetId": payload.get("id"), "targetVersion": payload.get("version", {}).get("number"),
        }
        save_state(path, state)
        try:
            result = write(target, "POST" if change.action == "CREATE" else "PUT", route, payload)
        except WriteRejected:
            del pair["pending"]
            save_state(path, state)
            raise

        target_id = str(result["id"])
        if not target_id.isdecimal() or (change.counterpart and target_id != change.counterpart["id"]):
            raise ApplyError("Confluence returned an unexpected content ID. Review the pending write.")
        target_entry = {"id": target_id, "kind": kind}
        if kind == "page":
            version = result["version"]["number"]
            expected = payload.get("version", {}).get("number", 1)
            if type(version) is not int or version != expected:
                raise ApplyError("Confluence returned an unexpected page version. Review the pending write.")
            target_entry["version"] = version
        if change.action == "UPDATE":
            existing = next(mapping for mapping in pair["mappings"] if mapping[source]["id"] == item["id"])
            existing.update({source: source_entry, target: target_entry})
        else:
            pair["mappings"].append({source: source_entry, target: target_entry})
        parents[source][item["id"]] = kind, target_id
        del pair["pending"]
        save_state(path, state)
        print(f"  DONE {change.description} [{target_id}]")

    if after_pages is not None:
        after_pages()
    pair["lastSuccessfulSync"] = datetime.now(timezone.utc).isoformat()
    save_state(path, state)
    return 0
