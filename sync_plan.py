"""Read and compare folder-pair inventories without writing sync state."""

from typing import NamedTuple


class Change(NamedTuple):
    action: str
    description: str
    source: str
    target: str
    item: dict
    counterpart: dict | None = None


def load_mappings(pair_name, roots, state):
    try:
        pair = state["pairs"].get(pair_name)
        if pair is None:
            return []
        mappings = pair["mappings"]
        if pair["folders"] != roots or not isinstance(mappings, list):
            raise ValueError
        for tenant, root_id in roots.items():
            seen = {root_id}
            for mapping in mappings:
                entry = mapping[tenant]
                item_id = entry["id"]
                if not isinstance(item_id, str) or not item_id.isdecimal() or item_id in seen:
                    raise ValueError
                version = entry.get("version")
                if version is not None and (type(version) is not int or version < 1):
                    raise ValueError
                seen.add(item_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("Invalid mappings or folder pair changed.") from None
    return mappings


def describe(tenant, item):
    return f"{tenant} {item['type']} {item['title']!r} [{item['id']}]"


def build_plan(roots, inventories, mappings):
    first, second = roots
    items = {
        tenant: {item["id"]: item for item in inventory}
        for tenant, inventory in inventories.items()
    }
    matched = {first: {roots[first]: roots[second]}, second: {roots[second]: roots[first]}}
    actions = []
    for mapping in mappings:
        left, right = mapping[first], mapping[second]
        matched[first][left["id"]] = right["id"]
        matched[second][right["id"]] = left["id"]

    for mapping in mappings:
        left, right = mapping[first], mapping[second]
        a, b = items[first].get(left["id"]), items[second].get(right["id"])
        label = f"{first} [{left['id']}] / {second} [{right['id']}]"
        if a is None or b is None:
            actions.append(("REVIEW", f"{label} is missing from one or both visible trees"))
        elif a["type"] != b["type"] or a["type"] not in {"page", "folder"}:
            actions.append(("REVIEW", f"{label} has unsupported or mismatched content types"))
        elif any(item.get("status", "current") != "current" for item in (a, b)):
            actions.append(("REVIEW", f"{label} includes content that is no longer current"))
        elif matched[first].get(a["parentId"]) != b["parentId"]:
            actions.append(("REVIEW", f"{label} has different parents"))
        elif a["type"] == "folder":
            status = "REVIEW" if a["title"] != b["title"] else "SKIP"
            actions.append((status, f"{label} folder titles differ" if status == "REVIEW" else f"{label} unchanged"))
        elif left.get("version") is None or right.get("version") is None:
            actions.append(("REVIEW", f"{label} has no saved version baseline"))
        else:
            changed = a["version"] != left["version"], b["version"] != right["version"]
            if changed == (True, True):
                actions.append(("REVIEW", f"{label} changed on both tenants"))
            elif changed == (True, False):
                actions.append(Change("UPDATE", f"{describe(first, a)} -> {second} [{b['id']}]", first, second, a, b))
            elif changed == (False, True):
                actions.append(Change("UPDATE", f"{describe(second, b)} -> {first} [{a['id']}]", second, first, b, a))
            else:
                actions.append(("SKIP", f"{label} unchanged"))

    for source, target in ((first, second), (second, first)):
        would_create = set()
        for item in inventories[source]:
            item_id, parent, kind = item["id"], item["parentId"], item["type"]
            if item_id in matched[source]:
                continue
            label = describe(source, item)
            if kind not in {"page", "folder"}:
                actions.append(("SKIP", f"{label} is an unsupported content type"))
                continue
            status = item.get("status", "current")
            if status != "current":
                actions.append(("SKIP", f"{label} has status {status!r}; only current content is copied"))
                continue

            target_parent = matched[source].get(parent)
            if target_parent is None and parent not in would_create:
                actions.append(("REVIEW", f"{label} has no mapped or planned parent"))
                continue
            if target_parent is not None and target_parent != roots[target] and target_parent not in items[target]:
                actions.append(("REVIEW", f"{label} has a missing counterpart parent on {target}"))
                continue

            candidates = [
                other["id"] for other in inventories[target]
                if other["title"].casefold() == item["title"].casefold()
                and other["type"] == kind
                and (kind == "page" or other["parentId"] == target_parent)
            ]
            if candidates:
                ids = ", ".join(candidates)
                actions.append(("REVIEW", f"{label} has a possible match or title collision on {target} [{ids}]"))
                continue

            location = f"under [{target_parent}]" if target_parent is not None else f"under planned copy of [{parent}]"
            actions.append(Change("CREATE", f"{label} -> {target} {location}", source, target, item))
            would_create.add(item_id)
    return actions


def print_plan(pair_name, actions, *, applying=False):
    mode = "apply" if applying else "read-only"
    print(f"Plan for {pair_name} ({mode})")
    for action, description, *_ in actions:
        print(f"  {action} {description}")
    counts = {action: 0 for action in ("CREATE", "UPDATE", "SKIP", "REVIEW")}
    for action, *_ in actions:
        counts[action] += 1
    print("Summary: " + ", ".join(f"{count} {action.lower()}" for action, count in counts.items()))
