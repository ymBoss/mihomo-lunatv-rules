#!/usr/bin/env python3
"""Collect public TVBox/LunaTV configuration domains and emit Mihomo domain rules.

Only configuration-identified API, playback, and image hosts are considered. This
program treats all remote content as data; it never executes downloaded code.
"""
from __future__ import annotations

import base64
import concurrent.futures
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "rules"
MAX_BYTES = 2_000_000
USER_AGENT = "mihomo-lunatv-rules/1.0 (+https://github.com/ymBoss/mihomo-lunatv-rules)"
URL_RE = re.compile(r"https?://[^\s\"'<>\\]+", re.I)
SENSITIVE = re.compile(r"token|access[_-]?key|secret|password|passwd|authorization|credential|session|cookie|sign(?:ature)?|api[_-]?key", re.I)

PLAY_KEYS = re.compile(r"play|parse|player|播放|线路|video|stream|m3u8|media", re.I)
IMAGE_KEYS = re.compile(r"img|image|pic|cover|logo|poster|thumb|图片|封面", re.I)
MEDIA_SUFFIX = (".m3u8", ".m3u", ".mp4", ".mkv", ".flv", ".ts", ".mpd", ".mp3", ".aac", ".webm")
IMAGE_SUFFIX = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".svg")
# Prevent common broad, unrelated consumer platforms from being added just because
# a config references them as a logo, redirect, or page link.
BLOCKED_ROOTS = {
    "youtube.com", "youtu.be", "google.com", "googleapis.com", "gstatic.com",
    "facebook.com", "instagram.com", "twitter.com", "x.com", "tiktok.com",
    "wikipedia.org", "github.com", "githubusercontent.com", "github.io",
    "baidu.com", "qq.com", "weibo.com", "bilibili.com", "douyin.com",
    "taobao.com", "jd.com", "alipay.com", "aliyun.com", "cloudflare.com",
    "gitee.com", "gitlab.com", "jsdelivr.net", "ghproxy.net", "gh-proxy.com",
}


def request(url: str, *, accept: str = "application/vnd.github+json") -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and "api.github.com/" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=25) as response:
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("response too large")
        return data


def github_file(repo: str, branch: str, path: str) -> tuple[str, bytes]:
    api = "https://api.github.com/repos/{}/contents/{}?ref={}".format(
        urllib.parse.quote(repo, safe="/"), urllib.parse.quote(path, safe="/"), urllib.parse.quote(branch, safe="")
    )
    data = json.loads(request(api))
    if data.get("type") != "file" or data.get("encoding") != "base64":
        raise ValueError("GitHub API did not return a file")
    content = base64.b64decode(data["content"], validate=False)
    if len(content) > MAX_BYTES:
        raise ValueError("configuration too large")
    return api, content


def discover_sources() -> list[dict[str, str]]:
    """Discover candidate config files through GitHub's public repository API."""
    found: dict[tuple[str, str], dict[str, str]] = {}
    queries = ("TVBox config", "LunaTV config", "影视源 TVBox")
    for query in queries:
        url = "https://api.github.com/search/repositories?q={}&sort=updated&per_page=12".format(urllib.parse.quote(query))
        try:
            repos = json.loads(request(url)).get("items", [])
        except Exception as exc:
            print(f"Discovery query skipped ({query}): {type(exc).__name__}", file=sys.stderr)
            continue
        for repo_info in repos[:8]:
            if len(found) >= 12:
                break
            full_name = repo_info.get("full_name", "")
            branch = repo_info.get("default_branch", "")
            if not full_name or not branch or repo_info.get("archived"):
                continue
            tree_url = f"https://api.github.com/repos/{full_name}/git/trees/{urllib.parse.quote(branch, safe='')}?recursive=1"
            try:
                tree = json.loads(request(tree_url)).get("tree", [])
            except Exception:
                continue
            candidates = []
            for item in tree:
                path = item.get("path", "")
                lower = path.lower()
                base = lower.rsplit("/", 1)[-1]
                if (item.get("type") == "blob" and item.get("size", MAX_BYTES + 1) <= MAX_BYTES
                    and lower.endswith((".json", ".txt"))
                    and (base in {"tvbox.json", "sources.json", "source.json", "config.json", "luna.json"}
                         or ("tvbox" in lower and base.endswith(".json"))
                         or ("lunatv" in lower and base.endswith(".json")))):
                    candidates.append(path)
            for path in candidates[:2]:
                found[(full_name, path)] = {"repo": full_name, "branch": branch, "path": path}
            if len(found) >= 30:
                return list(found.values())
    return list(found.values())


def clean_url(raw: str) -> tuple[str, str] | None:
    raw = raw.strip().rstrip(".,;:!?)]}>")
    try:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.port is not None:
            return None
        # Avoid retaining or emitting credential-bearing source URLs.
        if parsed.username or parsed.password or SENSITIVE.search(parsed.query + " " + parsed.fragment):
            return None
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if not host or len(host) > 253 or "." not in host or ".." in host:
            return None
        try:
            ipaddress.ip_address(host.strip("[]"))
            return None
        except ValueError:
            pass
        if any(c in host for c in " _%:/") or host.startswith("."):
            return None
        # Require a plausible public DNS name, excluding localhost/reserved suffixes.
        labels = host.split(".")
        if len(labels) < 2 or any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-") for label in labels):
            return None
        if labels[-1] in {"local", "localhost", "test", "invalid", "example", "onion"}:
            return None
        return host, parsed.path.lower()
    except (ValueError, UnicodeError):
        return None


def classify(host: str, path: str, key_path: str) -> str | None:
    key = key_path.lower()
    leaf = urllib.parse.unquote(path).lower()
    if IMAGE_KEYS.search(key) or leaf.endswith(IMAGE_SUFFIX):
        return "image"
    if PLAY_KEYS.search(key) or leaf.endswith(MEDIA_SUFFIX) or re.search(r"/(?:play|vodplay|stream|hls|dash)(?:/|$)", leaf):
        return "playback"
    # Only accept explicit API/source fields. A generic `url` is an API endpoint
    # only inside a recognized TVBox site/source record; generic URLs elsewhere
    # (links, docs, repo pages) are intentionally ignored.
    parts = [re.sub(r"\[\d+\]$", "", part).lower() for part in key.split(".") if part]
    leaf_key = parts[-1] if parts else ""
    parents = set(parts[:-1])
    api_fields = {"api", "apis", "接口", "source", "sources"}
    if (leaf_key in api_fields
        or (leaf_key in {"url", "地址"} and parents.intersection({"site", "sites", "source", "sources", "api", "apis"}))
        or re.search(r"/(?:api|provide|vod|cms|json)(?:/|$)", leaf)):
        return "api"
    return None


def walk_values(value, key_path=""):
    if isinstance(value, dict):
        for key, child in value.items():
            if SENSITIVE.search(str(key)):
                continue
            yield from walk_values(child, f"{key_path}.{key}" if key_path else str(key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk_values(child, f"{key_path}[{index}]")
    elif isinstance(value, str):
        # URL strings are parsed without retaining query strings or credentials.
        for match in URL_RE.finditer(value):
            yield key_path, match.group(0)


def parse_config(raw: bytes) -> list[tuple[str, str, str]]:
    text = raw.decode("utf-8-sig", errors="replace")
    try:
        obj = json.loads(text)
        values = walk_values(obj)
    except (json.JSONDecodeError, RecursionError):
        values = (("text", match.group(0)) for match in URL_RE.finditer(text))
    collected = []
    for key_path, url in values:
        parsed = clean_url(url)
        if not parsed:
            continue
        host, path = parsed
        kind = classify(host, path, key_path)
        if not kind:
            continue
        # Avoid top-level domains and obviously broad general-purpose roots.
        if host in BLOCKED_ROOTS or any(host == root or host.endswith("." + root) for root in BLOCKED_ROOTS):
            continue
        collected.append((host, kind, key_path or "text"))
    return collected


def domain_ok(domain: str) -> bool:
    try:
        socket.setdefaulttimeout(4)
        socket.getaddrinfo(domain, None, type=socket.SOCK_STREAM)
        return True
    except (OSError, UnicodeError):
        return False


def format_rule(host: str, kind: str, manual_exact_hosts: set[str]) -> str:
    prefix = "DOMAIN," if kind == "api" or host in manual_exact_hosts else "DOMAIN-SUFFIX,"
    return prefix + host


def write_atomic(path: Path, content: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, path)


def main() -> int:
    config = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    seeds = list(config.get("seeds", []))
    discovered = discover_sources()
    entries: dict[tuple[str, str], dict[str, str]] = {}
    for item in seeds + discovered:
        repo, branch, path = item.get("repo", ""), item.get("branch", ""), item.get("path", "")
        if repo and branch and path:
            entries[(repo, path)] = {"repo": repo, "branch": branch, "path": path}

    seed_keys = {(item["repo"], item["path"]) for item in seeds}
    successes: list[tuple[str, bytes]] = []
    failures = []
    seed_failures = []
    for key, item in entries.items():
        label = f"{item['repo']}/{item['path']}"
        try:
            source_url, content = github_file(item["repo"], item["branch"], item["path"])
            successes.append((label, content))
            item["url"] = source_url
            item["status"] = "ok"
        except urllib.error.HTTPError as exc:
            item["url"] = f"https://github.com/{item['repo']}/blob/{item['branch']}/{item['path']}"
            if exc.code == 404 and key not in seed_keys:
                # A discovered file was removed/renamed; treat it as stale discovery,
                # not as a transient fetch failure.
                item["status"] = "gone (404)"
                continue
            failures.append(label)
            if key in seed_keys:
                seed_failures.append(label)
            item["status"] = f"unavailable (HTTP {exc.code})"
        except Exception as exc:
            failures.append(label)
            if key in seed_keys:
                seed_failures.append(label)
            item["url"] = f"https://github.com/{item['repo']}/blob/{item['branch']}/{item['path']}"
            item["status"] = f"unavailable ({type(exc).__name__})"
    # Fail closed on any transient error or missing curated seed so a partial scan
    # cannot silently remove domains from the previous valid rule set.
    if failures or seed_failures:
        raise RuntimeError(f"Source fetch errors ({len(failures)}); keeping previous rules")
    if len(successes) < 2:
        raise RuntimeError(f"Insufficient source coverage: {len(successes)}/{len(entries)} succeeded")

    provenance: dict[tuple[str, str], set[str]] = defaultdict(set)
    discovered_hosts: set[str] = set()
    manual_exact_hosts: set[str] = set()
    for label, raw in successes:
        for host, kind, key_path in parse_config(raw):
            provenance[(host, kind)].add(label)
            discovered_hosts.add(host)
    for item in config.get("manual_domains", []):
        raw_host = str(item.get("domain", "")).strip()
        parsed = clean_url("https://" + raw_host)
        kind = item.get("kind", "playback")
        if not parsed or parsed[1] or kind not in {"api", "playback", "image"}:
            raise ValueError(f"Invalid manual domain entry: {raw_host!r}")
        host = parsed[0]
        provenance[(host, kind)].add("manual:user-request")
        discovered_hosts.add(host)
        manual_exact_hosts.add(host)
    if not provenance:
        raise RuntimeError("No valid API, playback, or image domains extracted; keeping previous rules")

    # Check DNS for every newly generated host. Reject bad candidates; require at least
    # one validated result and a healthy validation ratio to prevent poisoned updates.
    checked: set[str] = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        futures = {pool.submit(domain_ok, host): host for host in discovered_hosts}
        for future in concurrent.futures.as_completed(futures):
            host = futures[future]
            try:
                if future.result():
                    checked.add(host)
            except Exception:
                pass
    if not checked or len(checked) / len(discovered_hosts) < 0.5:
        raise RuntimeError(f"Domain validation failed ({len(checked)}/{len(discovered_hosts)} resolved); keeping previous rules")
    provenance = {key: sources for key, sources in provenance.items() if key[0] in checked}
    if not provenance:
        raise RuntimeError("All extracted domains failed validation; keeping previous rules")

    OUT.mkdir(parents=True, exist_ok=True)
    rules = []
    for (host, kind), _ in sorted(provenance.items()):
        # API hosts and user-requested exact hosts stay exact; other resource hosts
        # use suffix matching only at the observed hostname, not the registrable root.
        rules.append(format_rule(host, kind, manual_exact_hosts))
    domain_lines = []
    for (host, kind), source_labels in sorted(provenance.items()):
        domain_lines.append(f"{host}\t{kind}\t" + ", ".join(sorted(source_labels)))
    source_lines = ["# Public source configuration records (no credentials or tokens)"]
    for item in config.get("manual_domains", []):
        source_lines.append(f"manual\t{item['kind']}\t{item['domain']}\tuser-request")
    for item in sorted(entries.values(), key=lambda row: (row["repo"], row["path"])):
        # Deliberately record repo file references, never content URLs/query credentials.
        source_lines.append(f"{item['status']}\t{item['repo']}\t{item['path']}\t{item['url']}")

    write_atomic(OUT / "lunatv.list", "\n".join(rules) + "\n")
    write_atomic(OUT / "domains.txt", "\n".join(domain_lines) + "\n")
    write_atomic(OUT / "sources.txt", "\n".join(source_lines) + "\n")
    print(f"Wrote {len(rules)} rules from {len(successes)} successful configurations; {len(failures)} source fetches failed.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Update aborted; existing generated files were not intentionally replaced: {exc}", file=sys.stderr)
        raise SystemExit(1)
