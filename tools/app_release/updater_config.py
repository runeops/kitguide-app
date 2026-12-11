"""The App's updater settings, checked offline (unified rollout #2: the pin).

The App trusts one updater key and one update host. `problems(config)` takes the parsed tauri.conf.json and names every
way it strays from that. It reads no file, key or network; the release owner's PRIVATE key is not here.
"""
from __future__ import annotations

from urllib.parse import urlsplit

# The release owner's PUBLIC key file, as Tauri takes it (minisign key id 4F956AA2048203C9). Change it only to rotate keys.
PINNED_PUBKEY = ("dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDRGOTU2QUEyMDQ4MjAzQzkKUldUSkE0SUVvbXFWVDhubzRoVy9ERFVt"
                 "YlFjdGoxYmVIZTlxd2lnNU16TXp2YWxOUzdMV202QmYK")
ALLOWED_HOST = "github.com"
ALLOWED_PATH = "/runeops/kitguide-app/releases/"


def _endpoint_problem(url):
    # WHATWG parsers (Tauri's) decode %2e%2e to "..", read "\" as "/" and drop tabs and newlines: refuse them all. A bare
    # "?" or "#" splits to an empty query or fragment, which a falsy check would miss: refuse the delimiters themselves.
    if not isinstance(url, str) or not url.isprintable() or any(ch in url for ch in " %\\?#"):
        return "endpoint must be a plain URL string (no spaces, control characters, % escapes, backslashes, ? or #)"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "endpoint is not a URL"
    if parts.scheme != "https" or parts.netloc != ALLOWED_HOST or port is not None:
        return f"endpoint must be https://{ALLOWED_HOST}/ exactly"
    if not parts.path.startswith(ALLOWED_PATH) or ".." in parts.path or parts.query or parts.fragment:
        return f"endpoint must be a plain path under {ALLOWED_PATH}"
    return ""


def problems(config):
    """Every way `config` strays from the pinned key, the allowed host and the no-CI-signing rule; [] means it is fine."""
    plugins = config.get("plugins") if isinstance(config, dict) else None
    updater = plugins.get("updater") if isinstance(plugins, dict) else None
    if not isinstance(updater, dict) or list(plugins) != ["updater"]:
        return ["plugins must hold the updater alone"]
    found = []
    if updater.get("pubkey") != PINNED_PUBKEY:
        found.append("pubkey is not the pinned updater key")
    endpoints = updater.get("endpoints")
    if not isinstance(endpoints, list) or not endpoints:
        found.append("endpoints must be a non-empty list")
    else:
        found += [problem for url in endpoints if (problem := _endpoint_problem(url))]
    found += [f"updater setting {name} is not allowed" for name in sorted(set(updater) - {"pubkey", "endpoints"})]
    bundle = config.get("bundle")
    if isinstance(bundle, dict) and "createUpdaterArtifacts" in bundle:
        found.append("CI must not sign: bundle.createUpdaterArtifacts stays unset (the owner signs offline)")
    return found
