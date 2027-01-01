"""Pure, conservative channel matching and declared catalog quality.

This module never accesses a network or reads media. Quality labels are
unverified declarations, not measured resolution, bitrate, or playability.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
import math
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from .playlist import Entry

if TYPE_CHECKING:
    from .network import HealthResult


_HEIGHT_LABEL = r'(?:8640|4320|2160|1440|1080|720|576|480|360|240|144)p(?:[1-9]\d?(?:\.\d+)?)?'
_QUALITY_LABEL = r'(?:' + _HEIGHT_LABEL + r'|8k|4k|uhd|fhd|hd|sd)'
_WRAPPED_QUALITY = re.compile(r'[([]\s*' + _QUALITY_LABEL + r'\s*[)\]]', re.IGNORECASE)
_QUALITY_TOKEN = re.compile(r'(?<![a-z0-9])' + _QUALITY_LABEL + r'(?![a-z0-9])', re.IGNORECASE)
_NUMBER_QUALITY_SUFFIX = re.compile(r'(?<=\d)' + _QUALITY_LABEL + r'$', re.IGNORECASE)
_ID_QUALITY_SUFFIX = re.compile(_QUALITY_LABEL + r'(?=$|[._-])', re.IGNORECASE)
_ID_REGIONAL_QUALITY = re.compile(r'(?<=\d)(?:uhd|fhd|hd|sd)(?=[a-z]{1,3}(?:$|[._-]))', re.IGNORECASE)
_ATTRIBUTE = re.compile(r'''([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s,]+))''')
_NAME_QUALITY = re.compile(r'(?<![a-z0-9])' + _QUALITY_LABEL + r'(?![a-z0-9])', re.IGNORECASE)
_LABEL_HEIGHTS = {'sd': 480, 'hd': 720, 'fhd': 1080, 'uhd': 2160, '4k': 2160, '8k': 4320}


@dataclass(frozen=True)
class Quality:
    """Unverified catalog declarations; bare HD means a 720-line minimum."""

    height: int | None
    fps: float | None
    bitrate: int | None
    codec: str | None
    label: str
    evidence: str


@dataclass(frozen=True)
class Selection:
    entry: Entry
    reason: str


def _unaccent(value: str) -> str:
    decomposed = unicodedata.normalize('NFD', value.casefold().replace('đ', 'd'))
    return ''.join(character for character in decomposed if not unicodedata.combining(character))


def _canonical_name(value: str) -> str:
    normalized = _unaccent(value)
    normalized = _WRAPPED_QUALITY.sub('', normalized)
    normalized = _QUALITY_TOKEN.sub('', normalized)
    normalized = _NUMBER_QUALITY_SUFFIX.sub('', normalized)
    return ''.join(normalized.split())


def channel_key(entry: Entry) -> str:
    """Normalize only case, accents, spacing, and known quality labels.

    Channel numbers, punctuation, regions, language, and signed timeshifts
    remain part of the identity. No broadcaster aliases are guessed.
    """
    return _canonical_name(entry.name)


def _identifier(value: str) -> str:
    normalized = _unaccent(value).strip()
    if normalized in {'', '-', '0', 'none', 'null', 'unknown', 'n/a'}:
        return ''
    normalized = _WRAPPED_QUALITY.sub('', normalized)
    normalized = _QUALITY_TOKEN.sub('', normalized)
    normalized = _ID_QUALITY_SUFFIX.sub('', normalized)
    normalized = _ID_REGIONAL_QUALITY.sub('', normalized)
    return ''.join(normalized.split())


def same_channel(left: Entry, right: Entry) -> bool:
    """Require an exact nonempty canonical name and no stable ID conflict.

    An identical ID cannot override a different channel name. When both IDs
    exist, quality suffixes may differ but country and regional IDs may not.
    """
    name = channel_key(left)
    if not name or name != channel_key(right):
        return False
    left_id, right_id = _identifier(left.tvg_id), _identifier(right.tvg_id)
    return not left_id or not right_id or left_id == right_id


def _catalog_metadata(entry: Entry) -> dict[str, str]:
    """Read EXTINF attributes only, respecting commas in quoted values."""
    for line in entry.lines:
        if not re.match(r'^\s*#EXTINF\s*:', line, re.IGNORECASE):
            continue
        quote = ''
        escaped = False
        end = len(line)
        for index, character in enumerate(line):
            if escaped:
                escaped = False
            elif character == '\\' and quote:
                escaped = True
            elif quote:
                if character == quote:
                    quote = ''
            elif character in ('"', "'"):
                quote = character
            elif character == ',':
                end = index
                break
        return {
            match.group(1).casefold(): next(value for value in match.groups()[1:] if value is not None)
            for match in _ATTRIBUTE.finditer(line[:end])
        }
    return {}


def _number(value: str, minimum: float, maximum: float) -> float | None:
    value = value.strip()
    if not re.fullmatch(r'\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?', value):
        return None
    numerator, separator, denominator = value.partition('/')
    try:
        result = float(numerator) / (float(denominator) if separator else 1)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return result if math.isfinite(result) and minimum <= result <= maximum else None


def _label(value: str) -> tuple[int | None, float | None, str]:
    normalized = value.casefold().strip()
    if normalized in _LABEL_HEIGHTS:
        return _LABEL_HEIGHTS[normalized], None, normalized.upper()
    match = re.fullmatch(r'(\d{3,4})p(\d+(?:\.\d+)?)?', normalized)
    if match and _number(match.group(1), 144, 8640) is not None:
        height = int(match.group(1))
        fps = _number(match.group(2), 1, 240) if match.group(2) else None
        return height, fps, f'{height}p'
    return None, None, 'unknown'


def _bitrate(value: str, multiplier: int = 1) -> int | None:
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(bps|b/s|kbps|kbit/s|mbps|mbit/s)?\s*', value, re.IGNORECASE)
    if not match:
        return None
    unit = (match.group(2) or '').casefold()
    multiplier *= 1000000 if unit.startswith('m') else 1000 if unit.startswith('k') else 1
    number = _number(match.group(1), 0, 200000000)
    if number is None:
        return None
    result = number * multiplier
    return int(result) if 10000 <= result <= 200000000 else None


def _codec(value: str) -> str | None:
    token = value.strip().casefold()
    for pattern, codec in (
        (r'(?:h\.?264|avc|avc1)(?:\.[a-z0-9]+)*', 'h264'),
        (r'(?:h\.?265|hevc|hvc1|hev1)(?:\.[a-z0-9]+)*', 'hevc'),
        (r'(?:av1|av01)(?:\.[a-z0-9]+)*', 'av1'),
        (r'(?:vp9|vp09)(?:\.[a-z0-9]+)*', 'vp9'),
        (r'(?:mpeg2|mpeg-2)', 'mpeg2'),
    ):
        if re.fullmatch(pattern, token):
            return codec
    return None


def declared_quality(entry: Entry) -> Quality:
    """Read declarations in EXTINF attributes or display-name labels.

    URLs, IDs, group titles, HLS manifests, comments, and player/protection
    directive payloads are never interpreted as quality evidence. Contradictory
    metadata heights remain unknown. No declaration verifies actual media.
    """
    attributes = _catalog_metadata(entry)
    heights: set[int] = set()
    metadata_fps = None
    for name in ('height', 'video-height', 'tvg-height'):
        number = _number(attributes.get(name, ''), 144, 8640)
        if number is not None and number.is_integer():
            heights.add(int(number))
    for name in ('resolution', 'video-resolution', 'tvg-resolution', 'quality', 'tvg-quality'):
        value = attributes.get(name, '').strip()
        dimensions = re.fullmatch(r'(\d+)\s*[xX]\s*(\d+)', value)
        if dimensions:
            width = _number(dimensions.group(1), 144, 16384)
            height = _number(dimensions.group(2), 144, 8640)
            if width is not None and height is not None:
                heights.add(int(height))
        else:
            height, rate, _ = _label(value)
            if height is not None:
                heights.add(height)
                metadata_fps = rate or metadata_fps
    for name in ('fps', 'frame-rate', 'framerate', 'tvg-fps'):
        metadata_fps = _number(attributes.get(name, ''), 1, 240) or metadata_fps
    bitrate = None
    for name in ('bitrate', 'bandwidth', 'average-bandwidth', 'video-bitrate', 'bitrate-kbps'):
        parsed = _bitrate(attributes.get(name, ''), 1000 if name == 'bitrate-kbps' else 1)
        bitrate = parsed or bitrate
    codec = None
    for name in ('codec', 'codecs', 'video-codec'):
        codec = _codec(attributes.get(name, '')) or codec
    labels = [_label(match.group()) for match in _NAME_QUALITY.finditer(entry.name)]
    name_quality = min(labels, key=lambda value: value[0]) if labels else (None, None, 'unknown')
    height = next(iter(heights)) if len(heights) == 1 else name_quality[0] if not heights else None
    fps = metadata_fps or name_quality[1]
    has_metadata = bool(heights or metadata_fps or bitrate or codec)
    label = f'{height}p' if heights and height is not None else name_quality[2] if height is not None else 'unknown'
    evidence = 'catalog_metadata' if has_metadata else 'name_label' if height is not None else 'unknown'
    return Quality(height, fps, bitrate, codec, label, evidence)


def quality_better(candidate: Entry | Quality, current: Entry | Quality) -> bool:
    """Prove a strict improvement using comparable declared values only.

    Height must be known on both sides. FPS compares only equal heights.
    Bitrate compares only equal known heights, FPS, and codecs; bitrate alone
    or across different codecs cannot establish better picture quality.
    """
    new = candidate if isinstance(candidate, Quality) else declared_quality(candidate)
    old = current if isinstance(current, Quality) else declared_quality(current)
    if new.height is None or old.height is None:
        return False
    if new.height != old.height:
        return new.height > old.height
    if new.fps is None or old.fps is None:
        return False
    if new.fps != old.fps:
        return new.fps > old.fps
    return bool(
        new.codec is not None and new.codec == old.codec
        and new.bitrate is not None and old.bitrate is not None
        and new.bitrate > old.bitrate
    )


def choose_candidate(
    current: Entry, candidates: Iterable[Entry], health_callback: Callable[[Entry], HealthResult],
    *, quality_callback: Callable[[Entry], Quality] | None = None,
) -> Selection:
    """Choose an entry from supplied health facts without performing I/O.

    Only a definitely unreachable current entry may be replaced without
    comparable quality. A reachable current entry needs a strict declared
    improvement. Unknown health preserves the current entry. Equal candidate
    quality preserves input order, allowing callers to define source priority.
    A reachable HEAD result is never represented as verified playback.
    An optional quality callback supplies independently obtained declarations
    (for example a publisher manifest); this function never obtains them itself.
    """
    if current.protected:
        return Selection(current, 'protected_current')
    state = health_callback(current).state
    if state not in {'reachable', 'unreachable'}:
        return Selection(current, 'current_unknown')
    quality = quality_callback or declared_quality
    best: Entry | None = None
    for candidate in candidates:
        if candidate.protected or not same_channel(current, candidate):
            continue
        if health_callback(candidate).state != 'reachable':
            continue
        if state == 'reachable' and not quality_better(quality(candidate), quality(current)):
            continue
        if best is None:
            best = candidate
        elif quality_better(quality(candidate), quality(best)):
            best = candidate
        elif state == 'unreachable':
            if quality(best).height is None and quality(candidate).height is not None:
                best = candidate
    if best is not None:
        reason = 'replace_unreachable' if state == 'unreachable' else 'upgrade_declared_quality'
        return Selection(best, reason)
    return Selection(current, 'no_reachable_candidate' if state == 'unreachable' else 'keep_current')
