"""Lossless channel-catalog parsing and conservative channel identities.

This module performs no I/O. Directive payloads, credentials, and inline URL
headers remain opaque. It deliberately does not parse HLS media manifests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import unicodedata
from urllib.parse import urljoin, urlsplit


_ATTRIBUTE = re.compile(
    r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s,]+))"
)
_DISPLAY_DIRECTIVES = frozenset(
    {
        "#EXTINF",
        "#EXTGRP",
        "#EXTIMG",
        "#EXTART",
        "#EXTALBUM",
        "#EXTALBUMARTURL",
        "#EXTARTIST",
        "#EXTGENRE",
        "#EXTBG",
        "#EXTSIZE",
    }
)
_PROTECTED_DIRECTIVES = frozenset(
    {
        "#KODIPROP",
        "#EXT-X-KEY",
        "#EXT-X-SESSION-KEY",
        "#EXTDRM",
        "#EXTLICENSE",
        "#EXTLICENSEURL",
        "#EXTKEY",
        "#DRM",
        "#LICENSE",
    }
)


def _directive_name(line: str) -> str:
    stripped = line.lstrip()
    if not stripped.startswith("#"):
        return ""
    return stripped.split(":", 1)[0].split(None, 1)[0].upper()


def _normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value.casefold())
    unaccented = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    return " ".join(unaccented.split())


def _extinf_parts(line: str) -> tuple[str, str]:
    quote = ""
    escaped = False
    for index, character in enumerate(line):
        if escaped:
            escaped = False
        elif character == "\\" and quote:
            escaped = True
        elif quote:
            if character == quote:
                quote = ""
        elif character in ("\"", "'"):
            quote = character
        elif character == ",":
            return line[:index], line[index + 1 :].strip()
    raise ValueError("Malformed EXTINF metadata: missing unquoted display separator")


def _is_transport_directive(line: str) -> bool:
    name = _directive_name(line)
    return bool(
        name
        and name not in _DISPLAY_DIRECTIVES
        and (name.startswith("#EXT") or name.startswith("#HTTP"))
    )


@dataclass(frozen=True)
class Entry:
    """One catalog entry; its original lines retain opaque directives."""

    lines: tuple[str, ...] = field(repr=False)

    @property
    def _metadata(self) -> tuple[dict[str, str], str]:
        for line in self.lines:
            if _directive_name(line) == "#EXTINF":
                attributes, name = _extinf_parts(line)
                values = {
                    match.group(1).casefold(): next(
                        value for value in match.groups()[1:] if value is not None
                    )
                    for match in _ATTRIBUTE.finditer(attributes)
                }
                return values, name
        raise ValueError("Entry has no EXTINF metadata")

    @property
    def name(self) -> str:
        attributes, display = self._metadata
        return display or attributes.get("tvg-name", "")

    @property
    def tvg_id(self) -> str:
        return self._metadata[0].get("tvg-id", "")

    @property
    def group(self) -> str:
        value = self._metadata[0].get("group-title", "")
        if value:
            return value
        for line in self.lines:
            if _directive_name(line) == "#EXTGRP":
                return line.split(":", 1)[1].strip() if ":" in line else ""
        return ""

    @property
    def logo(self) -> str:
        return self._metadata[0].get("tvg-logo", "")

    @property
    def url(self) -> str:
        urls = [line.strip() for line in self.lines if line.strip() and not line.lstrip().startswith("#")]
        if len(urls) != 1:
            raise ValueError("Entry must contain exactly one URL")
        return urls[0]

    @property
    def protected(self) -> bool:
        """Conservatively flag protection using directive names alone.

        All KODIPROP entries are opaque, even when their payload could be
        ordinary player configuration. No payload or URL is inspected.
        """
        return any(
            _directive_name(line) in _PROTECTED_DIRECTIVES
            or any(
                token in _directive_name(line)
                for token in ("DRM", "LICENSE", "WIDEVINE", "PLAYREADY", "CLEARKEY")
            )
            for line in self.lines
            if line.lstrip().startswith("#")
        )

    @property
    def normalized_name(self) -> str:
        return _normalize(self.name)

    def with_transport(self, candidate: Entry) -> Entry:
        """Retain display lines and replace the complete transport bundle.

        Display metadata, group directives, artwork, and original comments
        survive. Candidate player options and HTTP directives are copied
        together with its URL; stale original transport options disappear.
        Protected entries are never interpreted or changed.
        """
        if self.protected or candidate.protected:
            raise ValueError("Protected entries cannot have transport replaced")
        retained = tuple(
            line
            for line in self.lines
            if (not line.strip() or line.lstrip().startswith("#"))
            and not _is_transport_directive(line)
        )
        transport = tuple(line for line in candidate.lines if _is_transport_directive(line))
        return Entry(retained + transport + (candidate.url,))


@dataclass(frozen=True)
class Playlist:
    """An EXTM3U header (including initial comments) and channel entries."""

    header: str = field(repr=False)
    entries: tuple[Entry, ...]


def _resolve_url(line: str, base_url: str | None, number: int) -> str:
    value = line.strip()
    if any(character.isspace() for character in value):
        raise ValueError(f"Invalid whitespace in channel URL at line {number}")
    try:
        absolute = bool(urlsplit(value).scheme)
        if not absolute:
            if base_url is None:
                raise ValueError("Relative channel URL needs a base URL")
            value = urljoin(base_url, value)
            if not urlsplit(value).scheme:
                raise ValueError("Relative channel URL needs an absolute base URL")
    except ValueError:
        raise ValueError(f"Invalid or unresolved channel URL at line {number}") from None
    return line if absolute else value


def parse_playlist(text: str, base_url: str | None = None) -> Playlist:
    """Parse an extended M3U channel catalog without accessing its URLs.

    A BOM is accepted. Header attributes, comments, and directives are kept.
    Relative URLs require an absolute base URL and are resolved before they
    are returned. HLS manifests, repeated headers, orphan URLs, and entries
    with anything other than one URL raise ValueError without echoing data.
    """
    source = text.removeprefix("\ufeff").splitlines()
    first = next((index for index, line in enumerate(source) if line.strip()), None)
    if first is None or _directive_name(source[first]) != "#EXTM3U":
        raise ValueError("Playlist requires an EXTM3U header")
    header_lines = [source[first]]
    entries: list[Entry] = []
    current: list[str] | None = None
    url_count = 0

    def finish_entry() -> None:
        if current is not None:
            if url_count != 1:
                raise ValueError("Catalog entry must contain exactly one URL")
            entries.append(Entry(tuple(current)))

    for number, line in enumerate(source[first + 1 :], start=first + 2):
        name = _directive_name(line)
        if name.startswith("#EXT-X-"):
            raise ValueError(f"HLS media manifests are not channel catalogs (line {number})")
        if name == "#EXTM3U":
            raise ValueError(f"Repeated playlist header at line {number}")
        if name == "#EXTINF":
            finish_entry()
            _extinf_parts(line)
            current = [line]
            url_count = 0
        elif line.strip() and not line.lstrip().startswith("#"):
            if current is None:
                raise ValueError(f"Orphan channel URL at line {number}")
            url_count += 1
            if url_count > 1:
                raise ValueError(f"Multiple channel URLs in one entry at line {number}")
            current.append(_resolve_url(line, base_url, number))
        elif current is not None:
            current.append(line)
        else:
            header_lines.append(line)
    finish_entry()
    return Playlist("\n".join(header_lines), tuple(entries))


def render_playlist(playlist: Playlist) -> str:
    """Render preserved catalog lines with LF endings and one final newline."""
    lines = [playlist.header]
    for entry in playlist.entries:
        lines.extend(entry.lines)
    return "\n".join(lines) + "\n"


def repair_redundant_headers(text: str) -> str:
    """Remove only later literal ``#EXTM3U`` lines in legacy catalogs.

    The first nonblank line must already be a header. A subsequent header
    with attributes, whitespace, or alternate spelling raises ValueError
    rather than discarding possible metadata. All other bytes represented
    by the input string, including its BOM and newline style, are kept.
    Callers must still pass the result through the strict catalog parser.
    """
    lines = text.splitlines(keepends=True)
    first = next((index for index, line in enumerate(lines) if line.strip()), None)
    if first is None or _directive_name(lines[first].removeprefix("\ufeff")) != "#EXTM3U":
        raise ValueError("Header repair requires an existing first EXTM3U header")
    kept = lines[: first + 1]
    for line in lines[first + 1 :]:
        if _directive_name(line) == "#EXTM3U":
            if line.rstrip("\r\n") != "#EXTM3U":
                raise ValueError("Cannot discard a later header containing metadata or noncanonical text")
        else:
            kept.append(line)
    return "".join(kept)


def identity_key(entry: Entry) -> tuple[str, ...]:
    """Return an exact normalized ID/name key; variants remain distinct."""
    identifier = _normalize(entry.tvg_id)
    if identifier:
        return ("id", identifier, entry.normalized_name)
    return ("name", entry.normalized_name)


def compatible_entries(left: Entry, right: Entry) -> bool:
    """Match exact names, requiring matching IDs when both are present.

    There is no fuzzy matching, punctuation stripping, feed-number removal,
    regional aliasing, or quality-label removal. Missing IDs can only fall
    back to an exact nonempty normalized name.
    """
    name = left.normalized_name
    if not name or name != right.normalized_name:
        return False
    left_id, right_id = _normalize(left.tvg_id), _normalize(right.tvg_id)
    return not (left_id and right_id) or left_id == right_id
