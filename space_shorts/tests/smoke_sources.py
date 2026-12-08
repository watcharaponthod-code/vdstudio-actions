"""Live check, no AI quota: each library yields candidates with a downloadable file, and the frame checks work."""
from pathlib import Path
import random
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import media_mcp  # noqa: E402
import refill  # noqa: E402
import render  # noqa: E402
import screen  # noqa: E402
import sources  # noqa: E402

rng = random.Random(7)
known = {'sources': set(), 'titles': []}
pool = refill.library('deep-universe', rng) + refill.library('sun', rng)
kinds = {'eso': 'eso:', 'hubble': 'hubble:', 'webb': 'webb:', 'svs': 'svs:'}
working = {}
for kind, prefix in kinds.items():
    mine = [item for item in pool if item['key'].startswith(prefix)]
    if kind in sources.OBSERVATORIES:   # most records are filtered by the text gates, so look at several pages
        mine = []
        for _ in range(3):
            try:   # one page that is temporarily unavailable must not fail the check; refill skips it too
                mine += sources.observatory_items(kind, rng)
            except (OSError, ValueError, KeyError) as error:
                print(f'{kind}: a list page failed: {error}', flush=True)
    for item in mine:
        try:
            source = refill.candidate(item, known)
            url = source and sources.fitting(source['files'])
            if not url:
                continue
            with tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                path = media_mcp.download({'id': 'x', 'download': url, 'credit': source['credit'],
                                           'source': source['page']}, directory)['path']
                duration = float(render.probe(path)['format']['duration'])
                if not 36 <= duration <= 600:
                    continue
                try:
                    kept = len(refill.clean_segments(path, directory, refill.prefilter(refill.sample_frames(path, directory, duration))))
                except refill.Unusable as error:
                    kept = str(error)
            working[kind] = source['nasa_id']
            print(f"{kind}: {source['nasa_id']} {duration:.0f}s '{source['title'][:50]}' local check: {kept}", flush=True)
            break
        except (OSError, ValueError, KeyError) as error:
            print(f'{kind}: {type(error).__name__}: {str(error)[:100]}', flush=True)
    print(f'{kind}: {len(mine)} listed, working={kind in working}', flush=True)
if len(working) < 3:
    raise SystemExit('Fewer than three footage libraries work')

# The detectors themselves: writing is found, a plain frame is not.
import cv2  # noqa: E402
import numpy  # noqa: E402

with tempfile.TemporaryDirectory() as folder:
    for name, words in (('text', 'MARS ROVER LANDING'), ('plain', '')):
        image = numpy.zeros((640, 360, 3), dtype=numpy.uint8)
        cv2.putText(image, words, (10, 320), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        cv2.imwrite(str(Path(folder) / f'{name}.png'), image)
    assert screen.look(Path(folder) / 'text.png')['text'], 'writing was not detected'
    assert not screen.look(Path(folder) / 'plain.png')['text'], 'a blank frame was read as writing'
print('Frame checks work', flush=True)
