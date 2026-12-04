"""Rewrite recognized Confluence page references while preserving storage markup."""

from html import escape, unescape
import re
from urllib.parse import parse_qs, quote, unquote_plus, urlsplit

# Treat comments and CDATA as opaque. Quoted attribute values may contain '>'.
TOKENS = re.compile(r"<!\[CDATA\[.*?\]\]>|<!--.*?-->|<(?:a|ri:page)\b(?:\"[^\"]*\"|'[^']*'|[^'\"<>])*>", re.DOTALL)
ATTRIBUTES = re.compile(r"(\s+)([\w:.-]+)(\s*=\s*)([\"'])(.*?)\4", re.DOTALL)
PAGE_PATH = re.compile(r"^/wiki/(?:spaces/[^/]+/)?pages/([0-9]+)(?:/|$)")


def rewrite_storage(body, source_site, source_space, target_site, target_space, targets):
    """Return rewritten storage and unresolved page references."""
    titles = {}
    for page_id, source_title, *_ in targets.values():
        titles.setdefault(source_title, []).append(page_id)
    unresolved = set()

    def find_title(title, space):
        matches = titles.get(title, []) if space == source_space else []
        return targets[matches[0]] if len(matches) == 1 else None

    def change_tag(match):
        tag = match[0]
        if tag.startswith("<!"):
            return tag
        attrs = {m[2]: unescape(m[5]) for m in ATTRIBUTES.finditer(tag)}
        updates = {}
        drop = set()
        if tag.startswith("<ri:page"):
            title = attrs.get("ri:content-title", "")
            space = attrs.get("ri:space-key", source_space)
            page_id = attrs.get("ri:content-id")
            mapped = targets.get(page_id) if page_id else find_title(title, space)
            if mapped is None:
                unresolved.add(f"page {space}/{title or page_id}")
                return tag
            _, _, target_id, target_title = mapped
            updates = {"ri:space-key": target_space, "ri:content-title": target_title}
            if page_id and target_id:
                updates["ri:content-id"] = target_id
            elif page_id:
                drop.add("ri:content-id")
        elif "href" in attrs:
            href = attrs["href"]
            try:
                link = urlsplit(href)
            except ValueError:
                return tag
            if (link.netloc and (link.hostname != urlsplit(source_site).hostname
                                 or link.scheme not in {"", "http", "https"})):
                return tag
            if not link.path.startswith("/wiki/") or (link.scheme and not link.netloc):
                return tag
            path_id = PAGE_PATH.match(link.path)
            query = parse_qs(link.query, keep_blank_values=True)
            mapped = None
            if path_id:
                mapped = targets.get(path_id[1])
            elif link.path == "/wiki/pages/viewpage.action":
                ids = query.get("pageId", [])
                if len(ids) == 1:
                    mapped = targets.get(ids[0])
            elif link.path.startswith("/wiki/display/"):
                parts = link.path.split("/", 4)
                if len(parts) == 5:
                    mapped = find_title(unquote_plus(parts[4]), unquote_plus(parts[3]))
            elif not link.path.startswith(("/wiki/x/", "/wiki/pages/", "/wiki/spaces/")):
                return tag
            if mapped is None:
                unresolved.add(f"URL {link.path}" + (f"?pageId={query['pageId'][0]}" if query.get("pageId") else ""))
                return tag
            _, _, target_id, target_title = mapped
            if target_id:
                href = f"{target_site}/wiki/pages/viewpage.action?pageId={target_id}"
            else:
                href = f"{target_site}/wiki/display/{quote(target_space, safe='')}/{quote(target_title, safe='')}"
            if link.fragment:
                href += f"#{link.fragment}"
            updates["href"] = href
        else:
            return tag

        def replace_attr(attr):
            name = attr[2]
            if name in drop:
                return ""
            if name not in updates:
                return attr[0]
            value = updates.pop(name)
            return f"{attr[1]}{name}{attr[3]}{attr[4]}{escape(value, quote=True)}{attr[4]}"

        updated = ATTRIBUTES.sub(replace_attr, tag)
        if updates:
            suffix = "/>" if updated.endswith("/>") else ">"
            extra = "".join(f' {name}="{escape(value, quote=True)}"' for name, value in updates.items())
            updated = updated[:-len(suffix)].rstrip() + extra + suffix
        return updated

    return TOKENS.sub(change_tag, body), sorted(unresolved)


def plan_links(sites, folders, inventories, mappings, actions, read):
    """Prepare rewrites for pages being transferred in this plan."""
    first, second = sites
    pages = {
        tenant: {item["id"]: item for item in inventory
                 if item["type"] == "page" and item.get("status", "current") == "current"}
        for tenant, inventory in inventories.items()
    }
    transfers = [change for change in actions
                 if change[0] in {"CREATE", "UPDATE"} and change.item["type"] == "page"]
    if not transfers:
        return {}, []
    bodies = {}
    for change in transfers:
        page_id = change.item["id"]
        page = read(change.source, f"pages/{page_id}", body=True)
        body = page["body"]["storage"]["value"]
        bodies[change.source, page_id] = body
    rewrites = {key: (body, body) for key, body in bodies.items()}
    bodies = {key: body for key, body in bodies.items() if re.search(r"<ri:page\b|\bhref\s*=", body)}
    if not bodies:
        return rewrites, []

    targets = {first: {}, second: {}}
    for mapping in mappings:
        a, b = mapping[first]["id"], mapping[second]["id"]
        if a in pages[first] and b in pages[second]:
            title_a, title_b = pages[first][a]["title"], pages[second][b]["title"]
            targets[first][a] = a, title_a, b, title_b
            targets[second][b] = b, title_b, a, title_a
    for change in transfers:
        item = change.item
        item_id, title = item["id"], item["title"]
        target_id = change.counterpart["id"] if change.counterpart else None
        targets[change.source][item_id] = item_id, title, target_id, title

    keys = {tenant: read(tenant, f"spaces/{folder['spaceId']}")["key"]
            for tenant, folder in folders.items()}
    notes = []
    for change in transfers:
        key = change.source, change.item["id"]
        if key not in bodies:
            continue
        body = bodies[key]
        updated, unresolved = rewrite_storage(
            body, sites[change.source], keys[change.source], sites[change.target],
            keys[change.target], targets[change.source],
        )
        label = f"{change.source} page {change.item['title']!r} [{key[1]}]"
        if updated != body:
            rewrites[key] = body, updated
            notes.append(f"{label}: rewrite links for {change.target}")
        for reference in unresolved:
            notes.append(f"{label}: unmatched {reference}; original reference retained")
    return rewrites, notes
