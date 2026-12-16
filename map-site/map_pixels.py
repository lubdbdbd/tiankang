"""Read background colours from the original raster tiles for map erasure."""
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
import struct
import zlib


def _paeth(a, b, c):
    p = a + b - c
    distances = abs(p - a), abs(p - b), abs(p - c)
    return (a, b, c)[distances.index(min(distances))]


@lru_cache(maxsize=12)
def _tile(path):
    raw = Path(path).read_bytes()
    width, height, depth, kind, compression, filtering, interlace = struct.unpack('>IIBBBBB', raw[16:29])
    if raw[:8] != b'\x89PNG\r\n\x1a\n' or depth != 8 or kind not in (2, 6) or compression or filtering or interlace or width * height > 1048576:
        raise ValueError('Unsupported map tile')
    offset, chunks = 8, []
    while offset + 12 <= len(raw):
        size = struct.unpack('>I', raw[offset:offset + 4])[0]
        if raw[offset + 4:offset + 8] == b'IDAT':
            chunks.append(raw[offset + 8:offset + 8 + size])
        offset += 12 + size
    channels = 3 if kind == 2 else 4
    stride = width * channels
    pixels = zlib.decompress(b''.join(chunks))
    if len(pixels) != (stride + 1) * height:
        raise ValueError('Invalid map tile')
    rows, prior = [], bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        mode, row = pixels[start], bytearray(pixels[start + 1:start + stride + 1])
        if mode not in range(5):
            raise ValueError('Invalid map filter')
        for x in range(stride):
            a, b, c = row[x - channels] if x >= channels else 0, prior[x], prior[x - channels] if x >= channels else 0
            predictor = 0 if mode == 0 else a if mode == 1 else b if mode == 2 else (a + b) // 2 if mode == 3 else _paeth(a, b, c)
            row[x] = (row[x] + predictor) & 255
        rows.append(bytes(row)); prior = row
    return width, height, channels, rows


def sample_background(public_root, rect, manifest):
    """Use the dominant light colour around a deletion rectangle."""
    root = Path(public_root)
    root = root / 'public' if (root / 'public').is_dir() else root
    x, y, width, height = rect
    tile_size, level = manifest.get('tileSize', 512), manifest.get('maxLevel', 14)
    groups, counts = defaultdict(list), Counter()
    points = []
    for padding in (10, 24):
        for index in range(17):
            f = index / 16.0
            points.extend(((x - padding, y + height * f), (x + width + padding, y + height * f),
                           (x + width * f, y - padding), (x + width * f, y + height + padding)))
    try:
        for px, py in points:
            px, py = int(px), int(py)
            if not 0 <= px < manifest['width'] or not 0 <= py < manifest['height']:
                continue
            tx, ty = px // tile_size, py // tile_size
            key = '{}/{}_{}'.format(level, tx, ty)
            url = manifest.get('presentation', {}).get('tileOverrides', {}).get(key)
            if not url:
                url = manifest.get('tileUrl', '/tiles/{level}/{x}_{y}.png').format(level=level, x=tx, y=ty)
            if not url.startswith('/') or '..' in url or ':' in url:
                continue
            w, h, channels, rows = _tile(str(root / url.lstrip('/')))
            ix, iy = px % tile_size, py % tile_size
            if ix >= w or iy >= h:
                continue
            rgb = tuple(rows[iy][ix * channels:ix * channels + 3])
            if min(rgb) < 130:
                continue
            bucket = tuple(value // 8 for value in rgb)
            counts[bucket] += 1; groups[bucket].append(rgb)
        if counts:
            pixels = groups[counts.most_common(1)[0][0]]
            return '#' + ''.join('{:02x}'.format(round(sum(p[c] for p in pixels) / len(pixels))) for c in range(3))
    except (OSError, ValueError, IndexError, struct.error, zlib.error):
        return None
    return None
