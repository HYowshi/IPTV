"""Remove repeated transports only when channel identity is preserved."""
from collections import Counter, defaultdict

from .selection import channel_key, same_channel


def deduplicate_transports(entries):
    kept, seen, removed = [], defaultdict(list), 0
    for entry in entries:
        if entry.protected or not channel_key(entry):
            kept.append(entry)
            continue
        transport = tuple(line for line in entry.lines if line.lstrip().startswith('#')
                          and line.lstrip().split(':', 1)[0].upper() not in ('#EXTINF', '#EXTGRP'))
        key = (channel_key(entry), entry.url, transport)
        if any(same_channel(entry, previous) for previous in seen[key]):
            removed += 1
            continue
        seen[key].append(entry)
        kept.append(entry)
    return tuple(kept), removed


def coverage_preserved(original, proposed):
    protected_before = Counter(e.lines for e in original if e.protected)
    protected_after = Counter(e.lines for e in proposed if e.protected)
    if protected_before - protected_after:
        return False
    by_channel = defaultdict(list)
    for entry in proposed:
        by_channel[channel_key(entry)].append(entry)
    return all(entry.protected or any(same_channel(entry, candidate)
               for candidate in by_channel[channel_key(entry)]) for entry in original)
