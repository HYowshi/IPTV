"""Public app catalog built from bounded reachability evidence.

The persisted state contains request hashes, fixed outcome codes and times only.
No URL, provider header, channel name or response body is written to it.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re

from .playlist import Playlist, parse_playlist, render_playlist
from .selection import channel_key, declared_quality, quality_better, same_channel

APP_PLAYLIST = "app_channels.m3u"
APP_STATUS = "catalog-status.json"
HEALTH_STATE = ".iptv-state/health.json"
_REASONS = frozenset(("ok", "http_success", "not_found", "gone", "unauthorized",
    "forbidden", "method_not_allowed", "rate_limited", "server_error", "http_error",
    "timeout", "network_error", "tls_error", "invalid_url", "unsupported_scheme",
    "invalid_headers", "redirect", "redirect_limit", "unsafe_redirect",
    "not_checked", "probe_failed", "error_content", "invalid_content_type"))


def request_key(entry, headers):
    payload = json.dumps([entry.url, sorted(headers(entry).items())],
                         ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _date(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def health_records(value, *, now):
    """Validate imported state and discard every unmodeled/private field."""
    if not isinstance(value, dict):
        return {}
    value = value.get("entries", value)
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, item in value.items():
        if not re.fullmatch(r"[a-f0-9]{64}", str(key)) or not isinstance(item, dict):
            continue
        state, status = item.get("state"), item.get("status")
        checked = _date(item.get("checked_at_utc"))
        if (state not in ("reachable", "unreachable", "unknown") or checked is None
                or checked > now + timedelta(minutes=5)
                or (status is not None and (type(status) is not int or not 100 <= status <= 599))
                or (state == "reachable" and (status is None or not 200 <= status < 300))
                or (state == "unreachable" and status not in (404, 410))):
            continue
        last_good = _date(item.get("last_reachable_utc"))
        if state == "reachable":
            last_good = checked
        if last_good is not None and (last_good > checked or last_good > now):
            last_good = None
        reason = item.get("reason")
        result[key] = {"state": state, "reason": reason if isinstance(reason, str) and reason in _REASONS else "not_checked",
                       "status": status, "checked_at_utc": checked.isoformat(timespec="seconds"),
                       "last_reachable_utc": last_good.isoformat(timespec="seconds") if last_good else None}
    return result


def load_health(path, *, now):
    try:
        path = Path(path)
        if path.stat().st_size > 16 * 1024 * 1024:
            return {}
        return health_records(json.loads(path.read_text(encoding="utf-8-sig")), now=now)
    except (OSError, UnicodeError, ValueError):
        return {}


def update_health(records, observations, *, headers, now):
    result = {key: value for key, value in health_records(records, now=now).items()
              if now - _date(value['checked_at_utc']) <= timedelta(days=30)}
    stamp = now.isoformat(timespec="seconds")
    for entry, outcome in observations:
        key = request_key(entry, headers)
        item = {"state": outcome.state, "reason": outcome.reason, "status": outcome.status,
                "checked_at_utc": stamp,
                "last_reachable_utc": result.get(key, {}).get("last_reachable_utc")}
        validated = health_records({key: item}, now=now)
        if validated:
            result.update(validated)
    return result


def settings(value):
    if not isinstance(value, dict) or not isinstance(value.get("enabled", False), bool):
        raise ValueError("invalid_app_feed_config")
    result = {"enabled": value.get("enabled", False), "fresh_days": value.get("fresh_days", 3),
              "stale_days": value.get("stale_days", 7), "hard_stale_days": value.get("hard_stale_days", 9),
              "max_drop_ratio": value.get("max_drop_ratio", 0.25)}
    for field in ("fresh_days", "stale_days", "hard_stale_days"):
        if type(result[field]) is not int or not 1 <= result[field] <= 30:
            raise ValueError("invalid_app_feed_config")
    ratio = result["max_drop_ratio"]
    if (type(ratio) not in (int, float) or not math.isfinite(ratio) or not 0 <= ratio <= 1
            or not result["fresh_days"] <= result["stale_days"] <= result["hard_stale_days"]):
        raise ValueError("invalid_app_feed_config")
    return result


def previous_entries(raw):
    try:
        return parse_playlist(raw.decode("utf-8-sig")).entries if raw else ()
    except (UnicodeError, ValueError):
        return ()


def build_feed(entries, previous, records, *, supported, headers, now, config, quality=None):
    """Select healthy transports, keeping uncertainty only for prior app entries.

    Input order supplies source priority. Every stale retention has a hard age
    bound. A drop guard may extend the normal grace within that hard bound,
    while confirmed 404/410 and unsupported/protected entries always disappear.
    """
    quality = quality or declared_quality
    records = health_records(records, now=now)
    prior_keys = {request_key(entry, headers) for entry in previous}
    counts = Counter()
    groups = []
    seen = set()
    emergency = []
    for entry in [*entries, *previous]:
        key = request_key(entry, headers)
        identity = (channel_key(entry), key)
        if identity in seen:
            continue
        seen.add(identity)
        if not channel_key(entry) or not supported(entry):
            counts["protected_or_unsupported"] += 1
            continue
        item = records.get(key, {})
        checked = _date(item.get("checked_at_utc"))
        last_good = _date(item.get("last_reachable_utc"))
        fresh = (item.get("state") == "reachable" and checked is not None
                 and timedelta(0) <= now - checked <= timedelta(days=config["fresh_days"]))
        if item.get("state") == "unreachable":
            counts["confirmed_unreachable"] += 1
            continue
        stale = (key in prior_keys and last_good is not None
                 and timedelta(0) <= now - last_good <= timedelta(days=config["stale_days"]))
        if not fresh and not stale:
            if (key in prior_keys and last_good is not None
                    and timedelta(0) <= now - last_good <= timedelta(days=config["hard_stale_days"])):
                emergency.append((entry, key))
            counts["stale_expired" if key in prior_keys else "never_confirmed"] += 1
            continue
        item = (entry, key, fresh)
        group = next((group for group in groups if all(same_channel(entry, row[0]) for row in group)), None)
        if group is None:
            groups.append([item])
        else:
            group.append(item)
    chosen = []
    for group in groups:
        best = group[0]
        for candidate in group[1:]:
            if candidate[2] and not best[2]:
                best = candidate
            elif candidate[2] == best[2]:
                new, old = quality(candidate[0]), quality(best[0])
                if quality_better(new, old) or (new.height is not None and old.height is None):
                    best = candidate
        chosen.append(best)
    # Limit unconfirmed removals during broad transient failures. Definite
    # failures and the hard stale cutoff override the cap; never resurrect them.
    previous_count = len(previous)
    minimum = max(0, previous_count - max(1, math.floor(previous_count * config["max_drop_ratio"])))
    guard_retained = 0
    for entry, key in emergency:
        if len(chosen) >= minimum:
            break
        if any(same_channel(entry, row[0]) for row in chosen):
            continue
        chosen.append((entry, key, False))
        guard_retained += 1
    output = tuple(row[0] for row in chosen)
    text = render_playlist(Playlist("#EXTM3U", output)).rstrip("\r\n") + "\n"
    if len(parse_playlist(text).entries) != len(output):
        raise ValueError("invalid_curated_playlist")
    status = {"version": 1, "updated_at_utc": now.isoformat(timespec="seconds"),
              "channel_count": len(output), "previous_channel_count": previous_count,
              "verification": "HTTP HEAD reachability; playback is not verified",
              "fresh_channels": sum(row[2] for row in chosen),
              "stale_channels": sum(not row[2] for row in chosen),
              "drop_guard_retained": guard_retained, "suppressed_transports": dict(sorted(counts.items())),
              "policy": {key: value for key, value in config.items() if key != "enabled"}}
    return text.encode("utf-8"), status


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")
