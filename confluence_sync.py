"""Read-only inventory of a configured Confluence Cloud folder pair."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit

from dotenv import load_dotenv
import requests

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
        endpoints.append((name, folder_id, api_root, email, token))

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


def descendants(session, folder_url):
    params = {"limit": 100}
    seen_cursors = set()
    while True:
        batch = get_json(session, f"{folder_url}/descendants", params)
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


def inventory(endpoint):
    name, folder_id, api_root, email, token = endpoint
    folder_url = f"{api_root}/wiki/api/v2/folders/{folder_id}"
    with requests.Session() as session:
        session.auth = (email, token)
        session.headers["Accept"] = "application/json"
        folder = get_json(session, folder_url)
        items = list(descendants(session, folder_url))

    counts = Counter(item["type"] for item in items)
    print(f"{name}: {folder['title']} [{folder_id}]")
    for item in items:
        indent = "  " * max(1, item["depth"])
        print(f"{indent}{item['type']}: {item['title']} [{item['id']}] (parent {item['parentId']})")
    print("  " + (", ".join(f"{kind}: {count}" for kind, count in sorted(counts.items()))
                   or "No visible descendants"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["discover"])
    parser.add_argument("pair", help="Name of the folder pair in config.json")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env", override=False, interpolate=False)
    try:
        endpoints = load_pair(args.config, args.pair)
    except DiscoveryError as error:
        print(f"Configuration: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(f"Could not read the expected configuration from {args.config}.", file=sys.stderr)
        return 2

    failed = False
    for endpoint in endpoints:
        try:
            inventory(endpoint)
        except DiscoveryError as error:
            print(f"{endpoint[0]}: {error}", file=sys.stderr)
            failed = True
        except (ValueError, KeyError, TypeError, AttributeError):
            print(f"{endpoint[0]}: Unexpected response from Confluence.", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
