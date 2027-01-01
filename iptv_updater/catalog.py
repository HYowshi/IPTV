"""Explicit adapters for channel catalogs, never for media manifests."""
import re

from .playlist import parse_playlist

_HEADER = re.compile(r'^#EXTM3U(?:\s|$)', re.I)
_ATTRIBUTE = re.compile(r"""([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s]+))""")


def parse_source_catalog(text, base_url=None, *, header_mode='strict'):
    """Merge attributed headers only in an explicitly opted-in preamble."""
    if header_mode == 'strict':
        return parse_playlist(text, base_url=base_url)
    if header_mode != 'merge_preamble':
        raise ValueError('Unknown source header mode')
    lines = text.removeprefix('\ufeff').splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None or not _HEADER.match(lines[first].strip()):
        raise ValueError('Source requires an initial catalog header')
    attributes, rest, inside_entries = {}, [], False
    for line in lines[first:]:
        if line.upper().startswith('#EXTINF:'):
            inside_entries = True
        if not _HEADER.match(line.strip()):
            rest.append(line)
            continue
        if inside_entries:
            raise ValueError('Source headers cannot occur inside channel blocks')
        payload = line.strip()[7:].strip()
        if _ATTRIBUTE.sub('', payload).strip():
            raise ValueError('Malformed source header attributes')
        for match in _ATTRIBUTE.finditer(payload):
            key = match.group(1).lower()
            value = next(v for v in match.groups()[1:] if v is not None)
            if key in attributes and attributes[key] != value:
                if key not in ('url-tvg', 'x-tvg-url'):
                    raise ValueError('Conflicting source header attributes')
                value = ','.join(dict.fromkeys((attributes[key] + ',' + value).split(',')))
            attributes[key] = value
    header = '#EXTM3U' + ''.join(f' {key}="{value}"' for key, value in attributes.items())
    return parse_playlist('\n'.join([header, *rest]) + '\n', base_url=base_url)
