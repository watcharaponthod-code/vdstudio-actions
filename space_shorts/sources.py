"""Public footage libraries the refill may draw from, each with its own credit and page link."""
import html
import re
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen
import json

AGENT = 'vdstudio-refill/1.0'
MAX_BYTES = 39 * 1024 * 1024
CC_BY = 'Creative Commons Attribution 4.0 International License'
# name: (listing, pages to draw from, files in order of preference, on-screen label)
OBSERVATORIES = {
    'eso': ('https://www.eso.org/public/videos/d2d/', 14,   # older pages are not CC BY 4.0
            ('https://cdn.eso.org/videos/hd_1080p25_screen/{}.mp4', 'https://cdn.eso.org/videos/hd_and_apple/{}.m4v'), 'ESO'),
    'hubble': ('https://esahubble.org/videos/d2d/', 14,
               ('https://cdn.esahubble.org/archives/videos/hd_1080p25_screen/{}.mp4',
                'https://cdn.esahubble.org/archives/videos/m_hd_1080p_screen/{}.mp4'), 'ESA/HUBBLE'),
    'webb': ('https://esawebb.org/videos/d2d/', 3,
             ('https://cdn.esawebb.org/archives/videos/hd_1080p25_screen/{}.mp4',
              'https://cdn.esawebb.org/archives/videos/m_hd_1080p_screen/{}.mp4'), 'ESA/WEBB'),
}
SVS = 'https://svs.gsfc.nasa.gov/api/'
SVS_TYPES = {'Visualization', 'Produced Video', 'Animation'}


def get_json(url, timeout=30):
    with urlopen(Request(url, headers={'User-Agent': AGENT}), timeout=timeout) as response:
        return json.load(response)


def plain(text):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', text or '')).split())


def fitting(urls):
    """The first file that exists and is small enough for the publisher, else None."""
    for url in urls:
        try:
            with urlopen(Request(url, method='HEAD', headers={'User-Agent': AGENT}), timeout=30) as response:
                size = int(response.headers.get('Content-Length') or 0)
        except OSError:
            continue
        if 0 < size <= MAX_BYTES:
            return url
    return None


def observatory_items(name, rng):
    """One random page of a CC BY 4.0 video archive."""
    listing, pages, files, label = OBSERVATORIES[name]
    items = []
    for record in get_json(f'{listing}?page={rng.randint(1, pages)}', timeout=60)['Collections']:
        if record.get('Rights') != CC_BY or not re.fullmatch(r'[\w-]+', record.get('ID', '')):
            continue
        credit = plain(record.get('Credit'))[:400] or label
        items.append({'key': f"{name}:{record['ID']}", 'title': plain(record.get('Title')),
                      'raw': plain(record.get('Description')) + ' ' + credit, 'description': record.get('Description', ''),
                      'page': record.get('ReferenceURL'), 'credit': f'{credit} (CC BY 4.0, cropped and edited)',
                      'label': label, 'files': [pattern.format(record['ID']) for pattern in files]})
    rng.shuffle(items)
    return items


def svs_items(query, rng):
    """Search results from NASA's Scientific Visualization Studio; files are looked up only when tried."""
    results = get_json(SVS + 'search/?' + urlencode({'search': query, 'limit': 60}), timeout=60)['results']
    items = [{'key': f"svs:{int(r['id'])}", 'title': plain(r.get('title')), 'svs': int(r['id'])}
             for r in results if r.get('result_type') in SVS_TYPES]
    rng.shuffle(items)
    return items


def svs_detail(item):
    record = get_json(f"{SVS}{item['svs']}/", timeout=60)
    movies = []
    for group in record.get('media_groups') or []:
        for entry in group.get('items') or []:
            file = entry.get('instance') or {}
            url = str(file.get('url', '')).replace('http://', 'https://')
            width, height = file.get('width') or 0, file.get('height') or 0
            # Square or landscape frames of at least 720p; 360-degree panoramas (2:1) look wrong when cropped.
            if (file.get('media_type') == 'Movie' and url.lower().endswith('.mp4') and height >= 720
                    and 1 <= width / height <= 1.9 and urlsplit(url).netloc == 'svs.gsfc.nasa.gov'):
                movies.append((abs(height - 1080), quote(url, safe=':/~%')))
    credits = plain(str(record.get('main_credits') or ''))
    description = record.get('description') or ''
    return {**item, 'description': description, 'raw': description + ' ' + credits,
            'page': f"https://svs.gsfc.nasa.gov/{item['svs']}/", 'label': 'NASA',
            'credit': "NASA's Scientific Visualization Studio", 'files': [url for _, url in sorted(movies)[:5]]}
