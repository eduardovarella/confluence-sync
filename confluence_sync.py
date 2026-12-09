"""Discover and preview changes for a Confluence Cloud folder pair."""

import argparse
from collections import Counter
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urljoin, urlsplit

from dotenv import load_dotenv
import requests
from sync_apply import ApplyError, WriteRejected, apply_changes, check_pending, lock_state, read_state
from sync_attachments import AttachmentDownloadError, DeferredAttachmentReview, apply_attachments, plan_attachments
from sync_links import plan_links
from sync_plan import build_plan, load_mappings, print_plan

ROOT = Path(__file__).resolve().parent


class DiscoveryError(Exception):
    """An error that can be reported without exposing credentials."""


def load_pair(config_path, pair_name):
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    tenants = config["tenants"]
    pair = config["pairs"].get(pair_name)
    if not isinstance(pair, dict) or len(pair) != 2:
        raise DiscoveryError(f"Pair {pair_name!r} must specify two tenants and folder IDs.")

    endpoints = []
    for name, folder_id in pair.items():
        tenant = tenants[name]
        site = tenant["siteUrl"]
        if not re.fullmatch(r"https://[a-zA-Z0-9-]+\.atlassian\.net/?", site):
            raise DiscoveryError(f"Tenant {name!r} needs an HTTPS atlassian.net site URL.")
        if not isinstance(folder_id, str) or not re.fullmatch(r"[0-9]+", folder_id):
            raise DiscoveryError(f"Tenant {name!r} needs a numeric folder ID as a string.")

        email = tenant["email"]
        token_env = tenant["tokenEnv"]
        if not re.fullmatch(r"[^\s:@]+@[^\s:@]+", email):
            raise DiscoveryError(f"Tenant {name!r} needs an account email.")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
            raise DiscoveryError(f"Tenant {name!r} needs a valid token environment-variable name.")
        token = os.environ.get(token_env, "").strip()
        if not token:
            raise DiscoveryError(f"Tenant {name!r} is missing token variable {token_env}.")

        api_root = site.rstrip("/")
        if "cloudId" in tenant:
            cloud_id = tenant["cloudId"]
            if not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", cloud_id):
                raise DiscoveryError(f"Tenant {name!r} needs a valid cloudId for its scoped token.")
            api_root = f"https://api.atlassian.com/ex/confluence/{cloud_id}"
        endpoints.append((name, folder_id, api_root, email, token, site.rstrip("/")))

    if endpoints[0][2].lower() == endpoints[1][2].lower():
        raise DiscoveryError(f"Pair {pair_name!r} must use two different tenants.")
    return endpoints


def get_json(session, url, params=None):
    try:
        response = session.get(url, params=params, timeout=30, allow_redirects=False)
    except requests.RequestException:
        raise DiscoveryError("Could not reach the Confluence API.") from None
    if response.status_code != 200:
        hints = {
            401: "Check the account email, token, and scoped-token Cloud ID.",
            403: "Check token scopes and the account's permissions.",
            404: "Check the folder ID and whether the account can view it.",
            429: "Confluence rate limited the request. Try again later.",
        }
        hint = hints.get(response.status_code, "Check the tenant configuration or try again later.")
        raise DiscoveryError(f"Confluence returned HTTP {response.status_code}. {hint}")
    try:
        return response.json()
    except ValueError:
        raise DiscoveryError("Confluence returned invalid JSON.") from None


def open_session(email, token):
    session = requests.Session()
    session.auth = (email, token)
    session.headers["Accept"] = "application/json"
    return session


def write_json(session, method, url, **kwargs):
    try:
        response = session.request(method, url, timeout=90, allow_redirects=False, **kwargs)
    except requests.RequestException:
        raise ApplyError("Confluence write outcome is unknown. A pending write was saved.") from None
    status = response.status_code
    if status in {400, 401, 403, 404, 405, 409, 412, 413, 415, 422, 429}:
        raise WriteRejected(f"Confluence rejected the write (HTTP {status}).")
    if status not in {200, 201}:
        raise ApplyError(f"Confluence returned HTTP {status}. A pending write was saved.")
    try:
        return response.json()
    except ValueError:
        raise ApplyError("Confluence returned invalid JSON. A pending write was saved.") from None


def paginate(session, url, **filters):
    params = {"limit": 100, **filters}
    seen_cursors = set()
    while True:
        batch = get_json(session, url, params.copy())
        yield from batch["results"]
        next_link = batch.get("_links", {}).get("next")
        if not next_link:
            return

        # Use the cursor only. Keep requests on the configured tenant API route.
        cursors = parse_qs(urlsplit(next_link).query).get("cursor", [])
        if len(cursors) != 1 or cursors[0] in seen_cursors:
            raise DiscoveryError("Confluence returned an invalid or repeated pagination cursor.")
        cursor = cursors[0]
        seen_cursors.add(cursor)
        params["cursor"] = cursor


def list_attachments(session, api_root, page_id):
    url = f"{api_root}/wiki/api/v2/pages/{page_id}/attachments"
    return [attachment_metadata(item, page_id) for item in paginate(session, url, status="current")
            if item.get("status", "current") == "current"]


def attachment_metadata(item, page_id):
    item_id = str(item["id"]).removeprefix("att")
    if not re.fullmatch(r"[0-9]+", item_id):
        raise ValueError("Invalid attachment ID")
    version = item["version"]["number"]
    if type(version) is not int or version < 1:
        raise ValueError("Invalid attachment version")
    return {"id": item_id, "parentId": page_id, "title": item["title"], "version": version,
            "size": item.get("fileSize"), "type": "attachment"}


def download_attachment(session, api_root, item):
    url = f"{api_root}/wiki/rest/api/content/{item['parentId']}/child/attachment/{item['id']}/download"
    try:
        response = session.get(url, params={"version": item["version"]}, timeout=90,
                               allow_redirects=False)
        # Signed media URLs carry their own authorization. Never forward the tenant token.
        with requests.Session() as media:
            media.trust_env = False
            for _ in range(5):
                if not response.is_redirect:
                    break
                url = urljoin(response.url, response.headers["Location"])
                parsed = urlsplit(url)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
                    raise AttachmentDownloadError("Confluence returned an invalid attachment download URL.")
                response = media.get(url, timeout=90, allow_redirects=False)
        if response.status_code != 200:
            raise AttachmentDownloadError(f"Attachment download failed (HTTP {response.status_code}).")
        if item["size"] is not None and len(response.content) != item["size"]:
            raise AttachmentDownloadError("Downloaded attachment size differs from the planned file.")
        return response.content
    except requests.RequestException:
        raise AttachmentDownloadError("Could not download the source attachment.") from None


def upload_attachment(session, api_root, page_id, target_id, item, data):
    url = f"{api_root}/wiki/rest/api/content/{page_id}/child/attachment"
    if target_id is not None:
        url += f"/{target_id}/data"
    payload = write_json(session, "POST", url, headers={"X-Atlassian-Token": "nocheck"},
                         files={"file": (item["title"], data)}, data={"minorEdit": "true"})
    if "results" in payload:
        (payload,) = payload["results"]
    result = attachment_metadata(payload, page_id)
    if result["title"] != item["title"]:
        raise ApplyError("Confluence returned an unexpected attachment filename. Review the pending write.")
    return result


def walk_children(session, api_url, root_id):
    child_routes = {
        "database": "databases",
        "embed": "embeds",
        "folder": "folders",
        "page": "pages",
        "whiteboard": "whiteboards",
    }

    def children(kind, parent_id, depth):
        route = child_routes[kind]
        url = f"{api_url}/{route}/{parent_id}/direct-children"
        return (dict(item, parentId=parent_id, depth=depth) for item in paginate(session, url))

    stack = [children("folder", root_id, 1)]
    seen = {root_id}
    while stack:
        item = next(stack[-1], None)
        if item is None:
            stack.pop()
            continue
        item_id = item["id"]
        if not re.fullmatch(r"[0-9]+", item_id) or item_id in seen:
            raise DiscoveryError("Confluence returned an invalid or repeated child ID.")
        seen.add(item_id)
        yield item
        if item["type"] in child_routes and item.get("status", "current") == "current":
            stack.append(children(item["type"], item_id, item["depth"] + 1))


def inventory(endpoint, versioned_ids=()):
    name, folder_id, api_root, email, token, _ = endpoint
    api_url = f"{api_root}/wiki/api/v2"
    with open_session(email, token) as session:
        folder = get_json(session, f"{api_url}/folders/{folder_id}")
        items = list(walk_children(session, api_url, folder_id))
        for item in items:
            if (item["type"] == "page" and item["id"] in versioned_ids
                    and item.get("status", "current") == "current"):
                page = get_json(session, f"{api_root}/wiki/api/v2/pages/{item['id']}")
                item["version"] = page["version"]["number"]
    return folder, items


def print_inventory(endpoint, folder, items):
    name, folder_id, *_ = endpoint
    counts = Counter(item["type"] for item in items)
    print(f"{name}: {folder['title']} [{folder_id}]")
    for item in items:
        indent = "  " * max(1, item["depth"])
        print(f"{indent}{item['type']}: {item['title']} [{item['id']}] (parent {item['parentId']})")
    print("  " + (", ".join(f"{kind}: {count}" for kind, count in sorted(counts.items()))
                   or "No visible descendants"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["discover", "plan", "apply"])
    parser.add_argument("pair", help="Name of the folder pair in config.json")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--state", type=Path, help="State file for plan and apply (defaults to state.json beside config)")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env", override=False, interpolate=False)
    try:
        endpoints = load_pair(args.config, args.pair)
        roots = {name: folder_id for name, folder_id, *_ in endpoints}
    except DiscoveryError as error:
        print(f"Configuration: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(f"Could not read the expected configuration from {args.config}.", file=sys.stderr)
        return 2
    state_path = (args.state or args.config.with_name("state.json")).resolve()
    try:
        with ExitStack() as stack:
            if args.command == "apply":
                stack.enter_context(lock_state(state_path))
            return run(args, endpoints, roots, state_path)
    except ApplyError as error:
        print(f"{args.command}: {error}", file=sys.stderr)
        return 1
    except OSError:
        print(f"Could not access sync state at {state_path}.", file=sys.stderr)
        return 2


def run(args, endpoints, roots, state_path):
    mappings = []
    if args.command != "discover":
        try:
            state = read_state(state_path)
            mappings = load_mappings(args.pair, roots, state)
            pair = state["pairs"].setdefault(args.pair, {"folders": roots, "mappings": mappings})
            check_pending(pair)
        except (ValueError, KeyError, TypeError, AttributeError):
            print(f"Could not read valid mappings for {args.pair!r} from {state_path}.", file=sys.stderr)
            return 2

    folders = {}
    inventories = {}
    for endpoint in endpoints:
        name = endpoint[0]
        try:
            versioned_ids = {mapping[name]["id"] for mapping in mappings}
            folder, items = inventory(endpoint, versioned_ids)
            if args.command == "discover":
                print_inventory(endpoint, folder, items)
            folders[name] = folder
            inventories[name] = items
        except DiscoveryError as error:
            print(f"{name}: {error}", file=sys.stderr)
        except (ValueError, KeyError, TypeError, AttributeError):
            print(f"{name}: Unexpected response from Confluence.", file=sys.stderr)
    if len(inventories) != len(endpoints):
        return 1
    if args.command != "discover":
        try:
            actions = build_plan(roots, inventories, mappings)
        except (KeyError, TypeError, AttributeError):
            print("Unexpected content metadata from Confluence.", file=sys.stderr)
            return 1
        return process_plan(args, endpoints, folders, inventories, actions, state_path, state, pair)
    return 0


def process_plan(args, endpoints, folders, inventories, actions, path, state, pair):
    with ExitStack() as stack:
        sessions = {}
        api_urls = {}
        sites = {}
        for name, _, api_root, email, token, site in endpoints:
            sessions[name] = stack.enter_context(open_session(email, token))
            api_urls[name] = api_root
            sites[name] = site

        def read(tenant, route, *, body=False):
            params = {"body-format": "storage"} if body else None
            return get_json(sessions[tenant], f"{api_urls[tenant]}/wiki/api/v2/{route}", params)

        def write(tenant, method, route, payload):
            return write_json(sessions[tenant], method, f"{api_urls[tenant]}/wiki/api/v2/{route}", json=payload)

        def list_files(tenant, page_id):
            return list_attachments(sessions[tenant], api_urls[tenant], page_id)

        def download(tenant, item):
            return download_attachment(sessions[tenant], api_urls[tenant], item)

        def upload(tenant, page_id, target_id, item, data):
            return upload_attachment(sessions[tenant], api_urls[tenant], page_id, target_id, item, data)

        try:
            attachment_actions = plan_attachments(
                tuple(folders), inventories, pair["mappings"], actions, pair.get("attachments", []), list_files,
            )
            page_bodies, link_notes = plan_links(sites, folders, inventories, pair["mappings"], actions, read)
            applying = args.command == "apply"
            print_plan(args.pair, actions + attachment_actions, applying=applying)
            for note in link_notes:
                print(f"  LINK {note}")
            if not applying:
                return 0
            if any(action[0] == "REVIEW" and not isinstance(action, DeferredAttachmentReview)
                   for action in actions + attachment_actions):
                raise ApplyError("Resolve the flagged items before applying changes.")

            def after_pages():
                apply_attachments(path, state, pair, attachment_actions, list_files, download, upload)

            return apply_changes(path, state, pair, folders, inventories, actions, read, write,
                                 after_pages=after_pages, page_bodies=page_bodies)
        except DiscoveryError as error:
            raise ApplyError(str(error)) from None
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ApplyError("Confluence returned unexpected metadata. Check the plan and any pending write.") from None


if __name__ == "__main__":
    raise SystemExit(main())
