"""Keep the VDstudio Shorts queue stocked without a person: find public footage, write, gate, queue."""
import argparse
import base64
import datetime as dt
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import media_mcp
import render
import screen
import sources

ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / 'catalog.json'
QUEUE = ROOT / 'reviewed_queue.json'
PERFORMANCE = ROOT / 'performance.json'
REJECTED = ROOT / 'rejected.json'   # footage that failed, so no later run spends quota on it again
FOLLOWUPS = ROOT / 'followups.json'  # the writer model's reading of the view counts, refreshed daily
USAGE = ROOT / 'ai_usage.json'      # measured free-allocation use of each refill run
SEARCH = 'https://images-api.nasa.gov/search'
WRITER_URL = os.environ.get('SPACE_WRITER_URL') or 'https://vdstudio-writer.budystory.workers.dev'
AGENT = 'vdstudio-refill/1.0'
# The vision model judges the same centre crop the viewer will see, so labels in the cut-off sides do not count.
SHOWN = "crop='min(iw,ih*9/16)':ih,scale=360:-2"

DAILY = render.BASE_UPLOADS_PER_24H   # stock targets count in days of ten; the extra slots use any surplus
LOW_STOCK = DAILY * 3      # the queue is healthy from three days
FULL_STOCK = DAILY * 7     # spare stories made on good days keep the queue from running empty
PER_RUN = 12
TRIES_PER_RUN = 80         # most failures are found by the free local checks
AI_TRIES_PER_RUN = 30
MAX_FRAMES = 8             # sent to the vision model per video, after the local checks
NEURONS = (9091, 27273)    # per million input and output tokens of the writer model
FOLLOW_SLOTS = (0, 3, 6)   # three stories in every ten follow up a Short that drew views
RESULT_AGE = 48            # hours before a Short's views are recorded

# Prior weight per category, favouring the strange and visual stories that led the first batch.
# Measured 48-hour views move these weights as results arrive.
CATEGORIES = {
    'cosmic-mysteries': (1.0, ['black hole simulation', 'black hole visualization', 'neutron star merger',
                               'supernova animation', 'gamma ray burst', 'black hole tears star', 'magnetar']),
    'solar-system': (1.0, ['mars flyover', 'jupiter flyover juno', 'saturn rings cassini', 'moon visualization',
                           'asteroid bennu', 'comet close up', 'pluto flyover', 'titan', 'europa visualization',
                           'dust devil mars', 'ingenuity helicopter flight']),
    'sun': (0.9, ['solar flare SDO', 'coronal mass ejection', 'solar eruption', 'solar prominence', 'coronal rain',
                  'sunspot timelapse', 'venus transit']),
    'deep-universe': (0.7, ['nebula visualization', 'galaxy collision simulation', 'exoplanet animation',
                            'pulsar animation', 'hubble flythrough', 'webb visualization']),
    'earth-observation': (0.6, ['aurora time-lapse space station', 'hurricane from space station', 'lightning from space',
                                'earth at night time-lapse', 'volcano eruption satellite', 'moon shadow on earth']),
    'missions-and-instruments': (0.5, ['DART impact asteroid', 'rover landing animation', 'asteroid sample touchdown',
                                       'parker solar probe animation', 'juno animation']),
}
SKIP_TITLE = re.compile(
    r'we asked|interview|expert|briefing|conference|live\b|podcast|q&a|question|behind the|meet |episode|'
    r'this week|report|trailer|teaser|promo|message|remarks|ceremony|how can|explains|narrat|b-roll|'
    r'trivia|quiz|recap|highlights|student|kids|español|\bday in\b|anniversary|tribute|webinar|'
    r'cast\b|space sparks|esoblog|skywatching|what\'s up|mission video|mission overview|observe the moon|launcher|\btips\b|update', re.I)
# Footage that is mostly pure picture is far more likely to survive the frame check.
VISUAL_TITLE = re.compile(r'simulat|visualiz|time.?lapse|animation|flare|eruption|flyover|flyby|close.?up|'
                          r'storm|aurora|transit|collision|impact|black hole|supernova|\bzoom|\bpan\b|fly.?through', re.I)
# Textbook wording that the first clips showed nobody stops for.
BLAND_TITLE = re.compile(r'^(what (is|are|was|were|does|do|can)\b|why\b|how (do|does|did|is|are|can|nasa|scientists)\b|'
                         r'can you see|do you know|did you know|have you|is there)', re.I)
BLAND_OPENING = re.compile(r'^(this (animation|video|image|visualization|simulation|footage|is)\b|in this|here (is|we)|'
                           r'scientists|nasa|did you know|have you|there (is|are)|welcome|today|space is)', re.I)
# Pre-launch and breaking-news text would be retold as if it were happening now.
STALE_SOURCE = re.compile(r'scheduled to|set to launch|upcoming|is expected to|forecast|advisory|is journeying|'
                          r'aims to|\bwill\b.{0,400}\bwill\b', re.I | re.S)
SUBJECT = re.compile(r'\b(star|sun|solar|moon|lunar|planet|earth|mars|mercury|venus|jupiter|saturn|titan|europa|pluto|'
                     r'black hole|galaxy|nebula|supernova|pulsar|storm|hurricane|aurora|comet|asteroid|crater|'
                     r'flare|eruption|ring|ice|ocean|volcano|lightning|spacecraft|rover|probe)s?\b', re.I)
# Engineering and site work films people and hangars, not space.
SKIP_WORK = re.compile(r'inside ksc|recovery|assessment|facility|rollout|assembly|install|range of motion|michoud|'
                       r'kennedy|testing|hardware|clean ?room|hot fire|rehearsal', re.I)
SKIP_RIGHTS = re.compile(r'©|\(c\)|copyright|all rights reserved|used with permission|courtesy of (?!nasa)', re.I)


class WriterQuota(RuntimeError):
    pass


class Unusable(ValueError):
    """This footage cannot make a story; remember it."""


calls = {}   # step: [requests, neurons]


def get_json(url, timeout=30):
    with urlopen(Request(url, headers={'User-Agent': AGENT}), timeout=timeout) as response:
        return json.load(response)


# ---------------------------------------------------------------- writer (Workers AI, free plan)
def writer_token():
    url = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'] + '&audience=vdstudio-writer'
    request = Request(url, headers={'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})
    with urlopen(request, timeout=30) as response:
        return json.load(response)['value']


def spend(step, usage):
    tally = calls.setdefault(step, [0, 0.0])
    tally[0] += 1
    tally[1] += sum(rate * (usage or {}).get(key, 0) / 1e6
                    for rate, key in zip(NEURONS, ('prompt_tokens', 'completion_tokens')))


def neurons():
    return sum(total for _, total in calls.values())


def ask(content, step):
    body = json.dumps({'messages': [{'role': 'user', 'content': content}]}).encode()
    for attempt in range(3):
        request = Request(WRITER_URL + '/ai', data=body, headers={
            'Authorization': 'Bearer ' + writer_token(), 'Content-Type': 'application/json', 'User-Agent': AGENT})
        try:
            with urlopen(request, timeout=150) as response:
                answer = json.load(response)
            spend(step, answer.get('usage'))
            text = answer['text']
            return json.loads(text[text.index('{'):text.rindex('}') + 1])
        except HTTPError as error:
            detail = ' '.join(error.read(400).decode('utf-8', 'ignore').split())   # Cloudflare's own words, no secrets
            if error.code == 429:
                raise WriterQuota(f'HTTP 429 from the writer: {detail}') from None
            if error.code in (401, 403, 404):
                raise RuntimeError(f'Writer returned HTTP {error.code}: {detail}') from None
            last = f'HTTP {error.code}: {detail}'
            print(f'  writer error: {last[:300]}', flush=True)
        except (URLError, TimeoutError, ValueError, KeyError) as error:
            last = type(error).__name__
        time.sleep(5 * (attempt + 1))
    raise ValueError(f'Writer gave no usable answer ({last})')


# ---------------------------------------------------------------- queue and results
def load(path, default):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def append_entries(path, entries):
    """Append to a hand-formatted JSON array without rewriting the existing lines."""
    text = path.read_text(encoding='utf-8').rstrip()
    if not text.endswith(']'):
        raise ValueError(f'{path.name} is not a JSON array')
    body = ',\n'.join('\n'.join('  ' + line for line in json.dumps(entry, indent=2).splitlines()) for entry in entries)
    updated = text[:-1].rstrip() + ',\n' + body + '\n]\n'
    json.loads(updated)
    path.write_text(updated, encoding='utf-8', newline='\n')


def channel_videos():
    playlist = render.verified_uploads_playlist()
    videos, token = [], None
    while True:
        query = {'part': 'snippet,contentDetails', 'playlistId': playlist, 'maxResults': 50}
        if token:
            query['pageToken'] = token
        page = render.youtube('youtube/v3/playlistItems', query)
        for record in page['items']:
            lines = record['snippet'].get('description', '').splitlines()
            published = record['contentDetails'].get('videoPublishedAt')
            if published and lines and lines[-1].startswith(render.TOPIC_MARKER):
                videos.append({'id': record['contentDetails']['videoId'], 'published': published,
                               'topic_id': lines[-1].removeprefix(render.TOPIC_MARKER).strip(),
                               'title': record['snippet']['title']})
        token = page.get('nextPageToken')
        if not token:
            return videos


def record_results(videos, catalog, now):
    """Store each Short's views once, at the first check after it is 48 hours old."""
    results = load(PERFORMANCE, {})
    categories = {topic['id']: topic['category'] for topic in catalog}
    due = {}
    for video in videos:
        age = (now - dt.datetime.fromisoformat(video['published'])).total_seconds() / 3600
        if age >= RESULT_AGE and video['id'] not in results:
            due[video['id']] = (video, age)
    ids = list(due)
    for start in range(0, len(ids), 50):
        page = render.youtube('youtube/v3/videos', {'part': 'statistics', 'id': ','.join(ids[start:start + 50])})
        for item in page['items']:
            video, age = due[item['id']]
            results[item['id']] = {'topic_id': video['topic_id'], 'title': video['title'],
                                   'category': categories.get(video['topic_id'], 'unknown'),
                                   'views': int(item['statistics'].get('viewCount', 0)), 'age_hours': round(age)}
    if due:
        PERFORMANCE.write_text(json.dumps(results, indent=1) + '\n', encoding='utf-8', newline='\n')
        print(f'Recorded views for {len(due)} Shorts', flush=True)
    return results


def category_weights(results):
    """Prior weight, scaled by how a category's median views compare with the channel's median."""
    comparable = [r for r in results.values() if r['age_hours'] <= 120]
    overall = statistics.median(math.log1p(r['views']) for r in comparable) if comparable else 0
    weights = {}
    for name, (prior, _) in CATEGORIES.items():
        values = [math.log1p(r['views']) for r in comparable if r['category'] == name]
        if not values or not overall:
            weights[name] = prior
            continue
        ratio = statistics.median(values) / overall
        trust = len(values) / (len(values) + 5)
        weights[name] = prior * max(0.6, min(1.6, 1 + trust * (ratio - 1)))
    return weights


def follow_ups(results, today):
    """Ask the writer model what the most watched Shorts share and which new stories could follow them."""
    saved = load(FOLLOWUPS, {})
    if saved.get('date') == today.isoformat():
        return saved['ideas']
    ranked = sorted(results.values(), key=lambda r: r['views'], reverse=True)
    if len(ranked) < 10:
        return []
    winners = ranked[:8]
    line = lambda r: f"{r['views']} views: {r['title']}"
    answer = ask(
        'These are the view counts of our space YouTube Shorts.\nMOST WATCHED:\n' + '\n'.join(map(line, winners))
        + '\nLEAST WATCHED:\n' + '\n'.join(map(line, ranked[-6:]))
        + '\nSay in two sentences what the most watched share. Then give 8 follow-ups: a NEW story close to one of '
        'the most watched (a different object, event or angle, never the same story again). For each give "query" '
        '(2 to 4 words to search NASA video footage), "category" (one of ' + ', '.join(CATEGORIES) + ') and "from" '
        '(the exact title it follows). Return JSON {"insight":"","followups":[{"query":"","category":"","from":""}]}',
        'followups')
    titles = {r['title'] for r in winners}
    ideas = [{'query': ascii_text(str(i.get('query', '')))[:60], 'category': i.get('category'), 'from': i.get('from')}
             for i in answer['followups']]
    ideas = [i for i in ideas if i['query'] and i['category'] in CATEGORIES and i['from'] in titles][:8]
    FOLLOWUPS.write_text(json.dumps({'date': today.isoformat(), 'insight': str(answer.get('insight', ''))[:600],
                                     'ideas': ideas}, indent=1) + '\n', encoding='utf-8', newline='\n')
    print(f"What the most watched share: {answer.get('insight', '')}", flush=True)
    for idea in ideas:
        print(f"  follow-up '{idea['query']}' after '{idea['from']}'", flush=True)
    return ideas


def follow_pool(ideas, rng):
    pool = []
    for idea in ideas:
        for fetch in (lambda q: [nasa_item(r) for r in search(q, rng)[:12]], lambda q: sources.svs_items(q, rng)[:6]):
            try:
                pool += [{**item, 'category': idea['category'], 'follow_up_of': idea['from']}
                         for item in fetch(idea['query'])]
            except (OSError, ValueError, KeyError, TypeError) as error:
                print(f"Search failed for {idea['query']}: {type(error).__name__}", flush=True)
    rng.shuffle(pool)
    return pool


def mix(weights, rng):
    """An endless weighted sequence of categories that does not repeat one twice in a row."""
    previous = None
    while True:
        names = [name for name in weights if name != previous]
        previous = rng.choices(names, [weights[name] for name in names])[0]
        yield previous


# ---------------------------------------------------------------- footage
def words(text):
    return {w for w in re.findall(r'[a-z]{4,}', text.lower())}


def similar(title, others):
    mine = words(title)
    return any(mine and len(mine & words(other)) / len(mine | words(other)) >= 0.5 for other in others)


def clean_description(text):
    text = re.sub(r'<[^>]+>|https?://\S+', ' ', text)
    text = re.split(r'(?i)\b(?:credits?:|music (?:credit|by|:)|download this|follow nasa|watch this video on|for more info)', text)[0]
    return ' '.join(text.split())[:2400]


def search(query, rng):
    url = SEARCH + '?' + urlencode({'q': query, 'media_type': 'video', 'year_start': 2014, 'page_size': 60})
    items = get_json(url)['collection']['items']
    rng.shuffle(items)
    return items


def pick_file(manifest_url):
    files = get_json(quote(manifest_url, safe=':/~%'))
    for suffix in ('~medium.mp4', '~large.mp4', '~mobile.mp4', '~small.mp4'):
        for name in files:
            if not name.endswith(suffix):
                continue
            url = quote(name.replace('http://', 'https://'), safe=':/~%')
            with urlopen(Request(url, method='HEAD', headers={'User-Agent': AGENT}), timeout=30) as response:
                size = int(response.headers.get('Content-Length') or 0)
            if 0 < size <= 39 * 1024 * 1024:
                return url
    return None


def nasa_item(record):
    data = record['data'][0]
    center = data.get('center', '')
    return {'key': data['nasa_id'], 'title': data.get('title', ''), 'description': data.get('description', ''),
            'raw': data.get('description', ''), 'manifest': record['href'], 'label': 'NASA',
            'page': 'https://images.nasa.gov/details/' + quote(data['nasa_id'], safe=''),
            'credit': 'NASA' + (f'/{center}' if center else '')}


def candidate(item, known):
    """The text gates, the same for every library. Returns a source to try, or None."""
    title = item['title']
    if item['key'] in known['sources'] or SKIP_TITLE.search(title) or SKIP_WORK.search(title) or similar(title, known['titles']):
        return None
    if 'svs' in item:
        item = sources.svs_detail(item)
    description = clean_description(item['description'])
    if (len(description) < 600 or SKIP_RIGHTS.search(item['raw']) or STALE_SOURCE.search(description)
            or not (VISUAL_TITLE.search(title) or SUBJECT.search(title + ' ' + description[:200]))):
        return None
    # 'nasa_id' is the footage key for every library; the name is kept for stories already queued.
    return {'nasa_id': item['key'], 'title': title, 'description': description, 'page': item['page'],
            'credit': item['credit'], 'label': item['label'], 'manifest': item.get('manifest'),
            'files': item.get('files')}


def library(category, rng):
    """Candidates for one category from NASA's image library, its visualization studio and the observatories."""
    pool = []
    queries = rng.sample(CATEGORIES[category][1], len(CATEGORIES[category][1]))
    fetches = [(q, lambda q=q: [nasa_item(r) for r in search(q, rng)[:12]]) for q in queries]
    fetches += [('SVS ' + q, lambda q=q: sources.svs_items(q, rng)[:8]) for q in queries[:3]]
    if category in ('deep-universe', 'cosmic-mysteries'):
        fetches += [(n, lambda n=n: sources.observatory_items(n, rng)[:40]) for n in sources.OBSERVATORIES]
    for name, fetch in fetches:
        try:
            pool.extend(fetch())
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f'Search failed for {name}: {type(error).__name__}', flush=True)
    rng.shuffle(pool)
    # Candidates are taken from the end, so the most visual titles go last.
    pool.sort(key=lambda item: bool(VISUAL_TITLE.search(item['title'])))
    return pool


def sample_frames(path, directory, duration):
    count = max(12, min(40, int(duration // 4)))   # local checks are free; more samples, more clean cuts
    first, last = duration * 0.03, duration * 0.90 - 8
    times = [first + (last - first) * i / (count - 1) for i in range(count)]
    frames = []
    for index, moment in enumerate(times):
        image = directory / f'frame{index}.jpg'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', f'{moment:.2f}', '-i', str(path), '-frames:v', '1',
                        '-vf', SHOWN, '-q:v', '6', str(image)], check=True, timeout=60)
        frames.append((moment, image))
    return frames


def lit(image):
    """A vertical frame that is nearly all black reads as a broken video, however the model describes it."""
    pixels = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(image), '-vf', 'scale=36:64,format=gray', '-f', 'rawvideo',
                             '-'], check=True, capture_output=True, timeout=60).stdout
    return bool(pixels) and sum(value > 45 for value in pixels) / len(pixels) >= 0.04


def prefilter(frames):
    """Drop dark frames, writing and faces for free, so only plausible footage costs AI quota."""
    kept, people = [], 0
    for moment, image in frames:
        found = screen.look(image)
        people += found['person']
        if lit(image) and not found['text'] and not found['person']:
            kept.append((moment, image))
    # Scenes with people are cut; only footage that is mostly people is dropped whole.
    if people > len(frames) // 2:
        raise Unusable('people on camera (local check)')
    starts = []
    for moment, _ in kept:
        if all(abs(moment - other) >= 5 for other in starts):
            starts.append(moment)
    if len(starts) < 6:
        raise Unusable(f'only {len(starts)} frames without writing, faces or darkness (local check)')
    return kept


def still(footage, moment, image):
    image.unlink(missing_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', f'{moment:.2f}', '-i', str(footage), '-frames:v', '1',
                    '-vf', SHOWN, '-q:v', '6', str(image)], check=True, timeout=60)
    return image.exists()   # nothing is written past the last frame


def clean_segments(footage, directory, frames):
    """Look through the whole stretch each shot would play, for free, before any of it is offered to the writer."""
    chosen, probe = [], directory / 'segment.jpg'
    for moment, image in frames[::2] + frames[1::2]:   # spread over the video first
        start = max(0.0, moment - 2)
        if any(abs(start - max(0.0, other - 2)) < 5 for other, _ in chosen):
            continue
        if all(not still(footage, start + offset, probe) or (lit(probe) and not any(screen.look(probe).values()))
               for offset in (0.5, 4, 7.5)):
            chosen.append((moment, image))
        if len(chosen) == MAX_FRAMES:
            break
    if len(chosen) < 6:
        raise Unusable(f'only {len(chosen)} clean segments (local check)')
    return sorted(chosen)


def inspect(frames):
    """Ask the vision model what is on screen so talking heads and text cards never reach a Short."""
    seen = []
    for start in range(0, len(frames), 4):
        group = frames[start:start + 4]
        content = [{'type': 'text', 'text':
                    f'{len(group)} frames from one video follow, in order. For every frame report what is visible. '
                    'Return JSON {"frames":[{"shows":"one plain sentence","person":true if a person is a main subject '
                    '(talking, posing, presenting),"text":true if there is a title, caption, label, chart or other large '
                    'writing a viewer would read (ignore tiny timestamps, watermarks and corner logos),"dull":true if nearly blank or black,"striking":1 to 10 for '
                    'how eye-catching it is}]}'}]
        for _, image in group:
            content.append({'type': 'image_url', 'image_url': {
                'url': 'data:image/jpeg;base64,' + base64.b64encode(image.read_bytes()).decode()}})
        for _attempt in range(2):
            answer = ask(content, 'vision')['frames']
            if len(answer) == len(group):
                break
        else:
            raise ValueError('The frame report does not match the frames')
        seen.extend({**report, 'time': moment, 'dull': bool(report.get('dull')) or not lit(image)}
                    for (moment, image), report in zip(group, answer))
    return seen


def clean(frame):
    return not (frame.get('person') or frame.get('text') or frame.get('dull'))


def usable_shots(report):
    if sum(bool(f.get('person')) for f in report) > len(report) // 2:
        raise Unusable('people on camera')
    shots = []
    for frame in report:
        if not clean(frame):
            continue
        start = max(0.0, frame['time'] - 2)
        if all(abs(start - shot['start']) >= 5 for shot in shots):
            shots.append({'start': round(start, 1), 'shows': str(frame.get('shows', ''))[:160],
                          'striking': float(frame.get('striking') or 5)})
    if len(shots) < 6:
        raise Unusable(f'only {len(shots)} clean shots in {len(report)} frames')
    return shots


# ---------------------------------------------------------------- script and gates
def write_script(source, shots, feedback):
    listing = '\n'.join(f"{i}: {s['shows']} (striking {s['striking']:.0f}/10)" for i, s in enumerate(shots))
    return ask(
        'Write a 57-second English YouTube Short about space. Use ONLY facts stated in the SOURCE. Never add numbers, '
        'dates, names or claims that the SOURCE does not state. If the footage is a simulation or animation, say so.\n'
        'Rules:\n'
        '- title: a question ending with "?", at most 70 characters, no clickbait lies. It must put a concrete picture '
        'or a mystery in the viewer\'s head by naming the thing and what it does, in the style of "Is that a dust '
        'devil hunting across Mars?" or "Can a black hole really tear a star apart?". Never start with "What is", '
        '"What does", "Why", "How does" or "Can you see".\n'
        '- exactly 6 scenes. Each scene: "shot" (a number from SHOTS, different every time, matching the words), '
        '"caption" (8 to 40 characters, capital letters), "voice" (23 to 26 words, plain spoken English).\n'
        '- Stay close to the wording of the SOURCE. Describing what the shot shows is fine; explaining causes or '
        'effects the SOURCE does not state is not.\n'
        '- Scene 1 uses the most striking shot. Its first sentence is at most 10 words: a vivid action the viewer '
        'can see right now, like "Something is ripping this star to pieces." Never open with "This animation", '
        '"This video", "Scientists", "NASA" or a greeting; mention a simulation in a later scene.\n'
        '- Each scene adds one new fact and makes the viewer want the next. Never repeat a sentence or idea.\n'
        '- Anything that happened on a date in the past is told in the past tense with its year.\n'
        '- The last sentence leads back to the opening sentence so a replay feels continuous.\n'
        '- ASCII only. Spell out units and symbols.\n'
        'Also give "summary" (one sentence from the SOURCE), "tags" (4 short strings) and "hashtags" (2 words '
        'without #).\n'
        'Return JSON {"title":"","scenes":[{"shot":0,"caption":"","voice":""}],"summary":"","tags":[],"hashtags":[]}\n'
        + (f'Your previous attempt was rejected: {feedback}. Fix that.\n' if feedback else '')
        + f"\nSOURCE TITLE: {source['title']}\nSOURCE: {source['description']}\n\nSHOTS:\n{listing}", 'script')


def ascii_text(text):
    for old, new in (('‘', "'"), ('’', "'"), ('“', '"'), ('”', '"'), ('–', '-'),
                     ('—', ', '), ('…', '...')):
        text = text.replace(old, new)
    text = text.replace('<', ' ').replace('>', ' ')  # YouTube rejects angle brackets
    return ' '.join(text.encode('ascii', 'ignore').decode().split())


def numbers(text):
    return {n.replace(',', '') for n in re.findall(r'\d[\d,]*(?:\.\d+)?', text)}


def repeats(first, second):
    """True when two narration lines share a long phrase or mostly the same words."""
    a, b = (re.findall(r'[a-z]+', text.lower()) for text in (first, second))
    phrases = {tuple(a[i:i + 6]) for i in range(len(a) - 5)}
    if any(tuple(b[i:i + 6]) in phrases for i in range(len(b) - 5)):
        return True
    x, y = words(first), words(second)
    return bool(x and y) and len(x & y) / len(x | y) >= 0.45


def build(source, shots, draft, today):
    """Turn a draft into catalog and queue entries, or raise ValueError with the reason."""
    slug = re.sub(r'[^a-z0-9]+', '-', source['title'].lower()).strip('-')[:40].strip('-')
    topic_id = f"auto-{slug}-{today:%m%d}"
    title = ascii_text(draft['title'])
    if not title.endswith('?') or len(title) > 80:
        raise ValueError('title must be a question of at most 70 characters')
    if BLAND_TITLE.search(title):
        raise ValueError('the title is a textbook question; name a vivid thing or mystery instead')
    opening = re.split(r'(?<=[.!?]) ', ascii_text(draft['scenes'][0]['voice']))[0]
    if len(opening.split()) > 12 or BLAND_OPENING.search(opening):
        raise ValueError('the first sentence must be a vivid visible action of at most 10 words')
    if not SUBJECT.search(title):
        raise ValueError('the title must name the thing on screen, such as the star, storm or planet')
    voices = [ascii_text(scene['voice']) for scene in draft['scenes']]
    for later, voice in enumerate(voices):
        for earlier in range(later):
            if repeats(voices[earlier], voice):
                raise ValueError(f'scene {later + 1} repeats scene {earlier + 1}; every scene needs a new fact')
    used = [scene['shot'] for scene in draft['scenes']]
    if len(used) != 6 or len(set(used)) != 6 or not all(isinstance(i, int) and 0 <= i < len(shots) for i in used):
        raise ValueError('use six different shot numbers from the list')
    scenes = [{'asset_id': topic_id + '-v', 'in_point': shots[scene['shot']]['start'],
               'focus_x': 0.5, 'caption': ascii_text(scene['caption'])[:45],
               'voice': ascii_text(scene['voice'])} for scene in draft['scenes']]
    spoken = ' '.join([title] + [s['voice'] + ' ' + s['caption'] for s in scenes])
    invented = numbers(spoken) - numbers(source['title'] + ' ' + source['description'])
    if invented:
        raise ValueError(f'numbers not in the source: {", ".join(sorted(invented))}')
    page, credit, label = source['page'], source['credit'], source['label']
    illustration = bool(re.search(r'simulat|animat|visualiz|artist|illustrat|concept', source['title'] + source['description'], re.I))
    hashtags = [re.sub(r'\W', '', str(h)) for h in draft.get('hashtags', [])][:2]
    topic = {
        'id': topic_id, 'category': source['category'], 'question': title,
        'hashtags': ' '.join(['#Shorts', '#Space'] + ['#' + h for h in hashtags if h and h.lower() not in ('shorts', 'space')]),
        'summary': ascii_text(draft.get('summary') or title)[:300],
        'tags': [tag for tag in (ascii_text(str(t))[:30] for t in draft.get('tags', [])) if tag][:6] or ['space', 'astronomy'],
        'facts': [source['description']], 'sources': [page], 'nasa_id': source['nasa_id'],
        'assets': [{'id': topic_id + '-v', 'source': page, 'download': source['download'], 'credit': credit,
                    'description': source['title'],
                    'source_label': label + ' VISUALIZATION' if illustration else label}],
    }
    plan = {'topic_id': topic_id, 'available_from': today.isoformat(), 'title': title, 'scenes': scenes}
    render.validate_plan(plan, topic, reviewed=True)
    return topic, plan


def sharpen_hook(source, shots, draft):
    """Brainstorm several titles and opening lines and keep the one a harsh judge rates highest."""
    first = draft['scenes'][0]
    shot = shots[first['shot']]['shows'] if 0 <= first['shot'] < len(shots) else ''
    ideas = ask(
        'Write 8 different hooks for a YouTube Short. Each hook has a "title" (question, under 60 characters) and an '
        '"opening" (spoken first sentence, 4 to 9 words). The viewer sees this on screen: ' + shot + '\n'
        'Make them physical and mysterious: name the thing (star, storm, planet), use a strong literal verb and an '
        'open mystery. No metaphor that gives intentions to objects (hunting, attacking, seeding). Stay truthful to '
        'the SOURCE; add no numbers or events it does not state. Never start a title with What is, What does, Why, How does or Can you see. Never '
        'start an opening with This animation, This video, Scientists or NASA.\n'
        'Good: title "Is this black hole eating a star alive?", opening "Something is ripping this star apart."\n'
        'Return JSON {"hooks":[{"title":"","opening":""}]}\n\n'
        f"SOURCE: {source['title']}. {source['description']}", 'hook')['hooks']
    allowed = numbers(source['title'] + ' ' + source['description'])
    usable = []
    for idea in ideas:
        title, opening = ascii_text(str(idea.get('title', ''))), ascii_text(str(idea.get('opening', '')))
        if (title.endswith('?') and len(title) <= 70 and 3 <= len(opening.split()) <= 12
                and not BLAND_TITLE.search(title) and not BLAND_OPENING.search(opening)
                and not numbers(title + ' ' + opening) - allowed):
            usable.append((title, opening.rstrip('.!?') + ('?' if opening.endswith('?') else '.')))
    if not usable:
        raise ValueError('no usable hook')
    listing = '\n'.join(f'{i}: TITLE "{t}" OPENING "{o}"' for i, (t, o) in enumerate(usable))
    answer = ask(
        'You judge YouTube Shorts hooks for a viewer who is about to swipe away. Score each hook 1 to 10. High: a '
        'concrete moving picture, danger, or an unsolved mystery, truthful to the SOURCE. Low: a school lesson, a '
        'definition, a vague phrase, a title that does not say what the thing is, a silly or nonsensical metaphor, '
        'or a claim the SOURCE does not support. Return JSON {"scores":[n]} in order.\n\n'
        f"SOURCE: {source['description'][:1200]}\n\n{listing}", 'hook')['scores']
    score, best = max(zip((float(n) for n in answer), range(len(usable))))
    if score < 6:
        raise ValueError(f'the best hook scored only {score:.0f}/10')
    title, opening = usable[best]
    rest = re.split(r'(?<=[.!?]) ', first['voice'], maxsplit=1)
    first['voice'] = opening + (' ' + rest[1] if len(rest) > 1 else '')
    draft['title'] = title


def unsupported_claims(source, plan):
    script = plan['title'] + '\n' + '\n'.join(scene['voice'] for scene in plan['scenes'])
    return [str(claim) for claim in ask(
        'You are a strict science fact checker. Compare the SCRIPT with the SOURCE. List every factual claim in the '
        'script that the source does not support or that contradicts it. Descriptions of what is visibly on screen, '
        'questions, teasers and transitions are not claims. Return JSON {"unsupported":["claim"]} with an empty list '
        f"if all claims are supported.\n\nSOURCE: {source['title']}. {source['description']}\n\nSCRIPT:\n{script}", 'factcheck')['unsupported']]


def repair(source, draft, problem, length='23 to 26'):
    """Rewrite the narration only, keeping the hook and the shot choices."""
    voices = [scene['voice'] for scene in draft['scenes']]
    fixed = ask(
        'Rewrite this narration to fix the PROBLEM. Every claim must be stated in the SOURCE, using its wording '
        'closely; remove rejected ideas instead of rephrasing them. Keep exactly 6 entries of ' + length + ' words '
        'each, and keep the first sentence of the first entry unchanged. ASCII only. '
        'Return JSON {"voices":["","","","","",""]}\n\n'
        f"PROBLEM: {problem[:900]}\n\nSOURCE: {source['title']}. {source['description']}\n\n"
        f"NARRATION: {json.dumps(voices)}", 'repair')['voices']
    if len(fixed) != 6:
        raise ValueError('the repair lost a scene')
    for scene, voice in zip(draft['scenes'], fixed):
        scene['voice'] = str(voice)


def checked_script(source, shots, draft, today):
    for attempt in range(3):
        topic, plan = build(source, shots, draft, today)
        claims = unsupported_claims(source, plan)
        if not claims:
            return topic, plan
        print(f"  fact check {attempt + 1}: {'; '.join(claims)[:200]}", flush=True)
        if attempt < 2:
            repair(source, draft, 'unsupported claims: ' + '; '.join(claims))
    raise ValueError('unsupported claims remain: ' + '; '.join(claims)[:300])


def timing_check(narrator, plan):
    tracks = [render.reviewed_audio(narrator, scene) for scene in plan['scenes']]
    seconds = [len(samples) / rate for samples, rate in tracks]
    total = sum(seconds)
    try:
        render.narration_timing(seconds, reviewed=True)
    except RuntimeError:
        count = sum(len(scene['voice'].split()) for scene in plan['scenes'])
        raise ValueError(f'narration lasts {total:.0f}s but must last 47 to 62s; you wrote {count} words, '
                         f'write about {round(count * 54 / total)} words in total') from None


def make_story(source, narrator, today):
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        # The same origin, type and size rules that the publisher applies.
        footage = media_mcp.download({'id': 'source', 'download': source['download'], 'credit': source['credit'],
                                      'source': source['download']}, directory)['path']
        duration = float(render.probe(footage)['format']['duration'])
        if not 36 <= duration <= 600:
            raise Unusable(f'footage lasts {duration:.0f}s')
        frames = clean_segments(footage, directory, prefilter(sample_frames(footage, directory, duration)))
        source['used_ai'] = True
        shots = usable_shots(inspect(frames))
        feedback = None
        for _attempt in range(3):
            try:
                draft = write_script(source, shots, feedback)
                sharpen_hook(source, shots, draft)
                return fitted_script(source, shots, draft, narrator, today)
            except Unusable:
                raise
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                feedback = str(error)[:400]
                print(f'  draft rejected: {feedback}', flush=True)
        raise Unusable('no draft passed the gates')


def fitted_script(source, shots, draft, narrator, today):
    for attempt in range(3):
        topic, plan = checked_script(source, shots, draft, today)
        try:
            timing_check(narrator, plan)
            return topic, plan
        except ValueError as error:
            if attempt == 2:
                raise
            print(f'  {error}', flush=True)
            each = round(int(re.search(r'about (\d+) words', str(error))[1]) / 6)
            repair(source, draft, str(error), f'{each - 1} to {each + 1}')


def report_usage(now, added):
    if not calls:
        return
    total = neurons()
    for step, (count, used) in sorted(calls.items()):
        print(f'AI {step}: {count} requests, {used:.0f} neurons', flush=True)
    per_story = f'{total / added:.0f}' if added else 'none added'
    print(f'AI total: {total:.0f} of 10000 free daily neurons; per queued story: {per_story}', flush=True)
    history = load(USAGE, [])[-59:]
    history.append({'at': now.isoformat(timespec='minutes'), 'added': added, 'neurons': round(total),
                    'steps': {step: [count, round(used)] for step, (count, used) in calls.items()}})
    USAGE.write_text(json.dumps(history, indent=1) + '\n', encoding='utf-8', newline='\n')


def output(**values):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.writelines(f'{key}={value}\n' for key, value in values.items())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--add', type=int, help='add this many stories even if the queue is not low')
    parser.add_argument('--minutes', type=int, default=40, help='stop searching after this long')
    args = parser.parse_args()

    now = dt.datetime.now(render.THAI_ZONE)
    today = now.date()
    catalog, queue = load(CATALOG, []), load(QUEUE, [])
    videos = channel_videos()
    results = record_results(videos, catalog, now)
    published = {video['topic_id'] for video in videos}
    stock = sum(plan['topic_id'] not in published for plan in queue)
    wanted = args.add if args.add is not None else max(0, min(PER_RUN, FULL_STOCK - stock))
    print(f'Unpublished stories in the queue: {stock}; adding {wanted}', flush=True)
    added = 0
    if wanted > 0:
        weights = category_weights(results)
        print('Category weights: ' + ', '.join(f'{k} {v:.2f}' for k, v in weights.items()), flush=True)
        rejected = load(REJECTED, {})
        known = {'sources': {t.get('nasa_id') for t in catalog} | set(rejected),
                 'titles': [p['title'] for p in queue] + [t['assets'][0]['description'] for t in catalog if t.get('nasa_id')]}
        narrator = render.reviewed_narrator()
        rng = random.Random()
        pools = {}
        deadline = time.monotonic() + args.minutes * 60
        tried = ai_tried = 0
        used_files = {asset.get('download') for topic in catalog for asset in topic['assets']}
        follows = []
        try:
            follows = follow_pool(follow_ups(results, today), rng)
        except WriterQuota as error:
            print(error, flush=True)
            wanted = 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:
            print(f'No follow-up ideas this run: {str(error)[:200]}', flush=True)
        for category in mix(weights, rng):
            if added >= wanted or tried >= TRIES_PER_RUN or ai_tried >= AI_TRIES_PER_RUN or time.monotonic() > deadline:
                break
            follow = bool(follows) and (len(queue) + added) % 10 in FOLLOW_SLOTS
            if not follow:
                if category not in pools:
                    pools[category] = library(category, rng)
                if not pools[category]:
                    if all(not pools.get(name, True) for name in CATEGORIES):
                        break
                    continue
            item = follows.pop() if follow else pools[category].pop()
            category = item.get('category', category)
            source = None
            try:
                source = candidate(item, known)
                if not source:
                    continue
                source['download'] = (sources.fitting(source['files']) if source['files'] is not None
                                      else pick_file(source['manifest']))
                if not source['download'] or source['download'] in used_files:
                    continue
                source['category'] = category
                print(f"Trying [{category}] {source['nasa_id']}: {source['title']}", flush=True)
                known['sources'].add(source['nasa_id'])
                tried += 1
                topic, plan = make_story(source, narrator, today)
                if similar(plan['title'], known['titles']):
                    raise Unusable('title repeats an earlier story')
                if item.get('follow_up_of'):
                    told = [scene['voice'] for old in queue for scene in old['scenes']]
                    if any(repeats(old, scene['voice']) for old in told for scene in plan['scenes']):
                        raise ValueError('the follow-up retells an earlier story')
                    topic['follow_up_of'] = item['follow_up_of']
            except WriterQuota as error:
                print(error, flush=True)
                break
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError) as error:
                print(f'  skipped: {str(error)[:200]}', flush=True)
                if isinstance(error, Unusable):
                    rejected[source['nasa_id']] = str(error)[:120]
                    REJECTED.write_text(json.dumps(rejected, indent=1) + '\n', encoding='utf-8', newline='\n')
                continue
            finally:
                ai_tried += bool(source and source.pop('used_ai', False))
            # Saved one at a time: a later failure never loses finished stories.
            append_entries(CATALOG, [topic])
            append_entries(QUEUE, [plan])
            known['titles'] += [plan['title'], source['title']]
            added += 1
            print(f"  QUEUED {plan['topic_id']}: {plan['title']} (run total {neurons():.0f} neurons)", flush=True)
    stock += added
    report_usage(now, added)
    print(f'Queue now holds {stock} unpublished stories ({stock / DAILY:.1f} days); added {added}', flush=True)
    output(stock=stock, added=added, low=str(stock < DAILY).lower(), healthy=str(stock >= LOW_STOCK).lower())


if __name__ == '__main__':
    main()
