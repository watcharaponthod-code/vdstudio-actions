"""Scheduled VDstudio Shorts production, on GitHub-hosted runners."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import uuid

ROOT = Path(__file__).resolve().parent
VIDEO_API = 'https://gateway.maton.ai/youtube/'
CHANNEL = 'UCovwtNBSLDVNAhOVuRduTew'
MUSIC = 'Music: Dreamy Soundscape for Meditation, Relaxing Ambient Soundscape, Weightless Soundscape for Sleep by AmbiNet (Pixabay Content License).'
THAI_ZONE = dt.timezone(dt.timedelta(hours=7))
DAILY_LIMIT = 15           # slots a day; five are extras that need YouTube's higher upload limit
BASE_UPLOADS_PER_24H = 10  # what YouTube has always accepted from this channel
# Bangkok times when each of the day's Shorts opens, two to three hours apart. 05:00 to 13:00 is the
# American afternoon to night (17:00 to 01:00 in New York).
PUBLISH_SLOTS = ((0, 30), (2, 0), (3, 30), (5, 0), (6, 0), (7, 0), (8, 0), (9, 0), (10, 0), (11, 0), (13, 0),
                 (15, 30), (18, 0), (20, 30), (23, 0))
SLOT_WINDOW = dt.timedelta(minutes=105)   # a slot missed for longer is skipped, never made up in a burst
MIN_GAP = dt.timedelta(minutes=55)
STORY_ATTEMPTS = 3
# YouTube refused the eleventh upload within a day. The window is a little under 24 hours so that
# yesterday's upload at the same slot does not push today's one later every day.
CHANNEL_UPLOADS_PER_24H = 15
UPLOAD_WINDOW = dt.timedelta(hours=23, minutes=30)
UPLOAD_PAUSE = Path('space-shorts-upload-pause/until.txt')
EXTRAS_PAUSE = Path('space-shorts-upload-pause/extras.txt')   # set when YouTube refuses upload number eleven
EXTRAS_RETRY = dt.timedelta(hours=23, minutes=30)
UPLOAD_MAX_BYTES = 14 * 1024 * 1024
MATON_UPLOAD_RESERVE = 110
TOPIC_MARKER = 'VDstudio Short: '
SCENE_COUNT = 6
REVIEWED_MODES = {'reviewed-preview', 'queue-preview', 'queue-publish'}


YOUTUBE_ERROR_REASONS = {
    'backendError', 'badRequest', 'dailyLimitExceeded', 'forbidden',
    'insufficientPermissions', 'invalidCategoryId', 'invalidDescription',
    'invalidTags', 'invalidTitle', 'invalidVideoMetadata', 'quotaExceeded',
    'rateLimitExceeded', 'uploadLimitExceeded', 'uploadTooLarge',
    'userRateLimitExceeded', 'videoAlreadyInAnotherSeriesPlaylist',
}


class UploadRejected(RuntimeError):
    def __init__(self, status, reasons):
        self.status = status
        self.reasons = reasons
        detail = f" ({', '.join(reasons)})" if reasons else ''
        super().__init__(f'YouTube upload returned HTTP {status}{detail}')


class MatonDailyQuotaExceeded(RuntimeError):
    pass


def maton_daily_allowance(headers):
    rate_limit = ','.join(value for name, value in headers.items() if name.lower() == 'ratelimit')
    daily = next((entry for entry in rate_limit.split(',') if entry.strip().startswith('"maton-daily"')), '')
    remaining = re.search(r';\s*r=(\d+)\b', daily)
    reset = re.search(r';\s*t=(\d+)\b', daily)
    return int(remaining[1]) if remaining else None, int(reset[1]) if reset else None


def maton_wait_message(remaining, reset):
    detail = f'{remaining} remaining'
    if reset is not None:
        detail += f'; reset in {reset} seconds'
    return f'Waiting for Maton daily allowance before rendering ({detail})'


def youtube_error_reasons(error):
    # Maton can forward YouTube JSON directly or wrap it as a nested error.
    # Log only recognized reason codes, never upstream messages or headers.
    try:
        pending = [json.loads(error.read(8192))]
    except (ValueError, OSError, RecursionError):
        return []
    reasons = set()
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            reason = value.get('reason')
            if isinstance(reason, str) and reason in YOUTUBE_ERROR_REASONS:
                reasons.add(reason)
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return sorted(reasons)


def request(url, *, data=None, headers=None, limit=4_000_000, timeout=45, response_headers=None):
    try:
        with urlopen(Request(url, data=data, headers=headers or {}), timeout=timeout) as response:
            if response_headers is not None:
                response_headers.update(response.headers.items())
            body = response.read(limit + 1)
            if len(body) > limit:
                raise RuntimeError('Response exceeds size limit')
            return body
    except HTTPError as error:
        hostname = urlsplit(url).hostname
        with error:
            is_maton = url.startswith(VIDEO_API)
            if is_maton and error.code == 429:
                proxy = error.headers.get('Proxy-Status', '')
                remaining, reset = maton_daily_allowance(error.headers)
                if 'error=http_request_error' in proxy and remaining is not None:
                    raise MatonDailyQuotaExceeded(maton_wait_message(remaining, reset)) from None
            reasons = youtube_error_reasons(error) if is_maton else []
        if is_maton and urlsplit(url).path.endswith('/upload/youtube/v3/videos'):
            raise UploadRejected(error.code, reasons) from None
        detail = f" ({', '.join(reasons)})" if reasons else ''
        raise RuntimeError(f'{hostname} returned HTTP {error.code}{detail}') from None


class Media:
    def __init__(self, directory):
        self.process = subprocess.Popen([sys.executable, str(ROOT / 'media_mcp.py'), str(directory)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding='utf-8',
                                        env={'SYSTEMROOT': os.environ['SYSTEMROOT']} if 'SYSTEMROOT' in os.environ else {})
        self.number = 0

    def __enter__(self):
        self.call('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {},
                                 'clientInfo': {'name': 'vdstudio-render', 'version': '1'}})
        self.process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.process.stdin.flush()
        return self

    def __exit__(self, *_exception):
        self.process.stdin.close()
        self.process.wait(timeout=10)

    def call(self, method, params):
        self.number += 1
        self.process.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': self.number, 'method': method, 'params': params}) + '\n')
        self.process.stdin.flush()
        response = json.loads(self.process.stdout.readline())
        if response['id'] != self.number or response['result'].get('isError'):
            raise RuntimeError(f'MCP request failed: {method}, {params.get("name", "")}, {params.get("arguments", {})}')
        return response['result']

    def tool(self, name, arguments=None):
        result = self.call('tools/call', {'name': name, 'arguments': arguments or {}})
        return json.loads(result['content'][0]['text'])


def cloudflare(route, payload):
    url = os.environ['SPACE_AI_URL'].rstrip('/')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc.endswith('.workers.dev') or parsed.path:
        raise ValueError('Expected the dedicated HTTPS Cloudflare Worker URL')
    return request(url + route, data=json.dumps(payload).encode(), timeout=80,
                   headers={'Authorization': 'Bearer ' + os.environ['SPACE_AI_KEY'], 'Content-Type': 'application/json'})


def plan_episode(topic):
    visual_index = [{k: a[k] for k in ('id', 'description')} for a in topic['assets']]
    brief = {'question': topic['question'], 'facts': topic['facts'], 'available_assets': visual_index}
    plan = json.loads(cloudflare('/plan', brief))
    validate_plan(plan, topic)
    return plan


def validate_plan(plan, topic, *, reviewed=False):
    allowed = {asset['id'] for asset in topic['assets']}
    if not isinstance(plan['title'], str) or not 8 <= len(plan['title']) <= 88:
        raise ValueError('Invalid short title')
    shots = [scene['asset_id'] for scene in plan['scenes']]
    # A story built from one long master cuts between its own timestamps instead of between files.
    single_master = reviewed and len(allowed) == 1 and all('in_point' in scene for scene in plan['scenes'])
    if (len(shots) != SCENE_COUNT or len(set(shots)) < min(SCENE_COUNT, len(allowed))
            or (not single_master and any(a == b for a, b in zip(shots, shots[1:])))):
        raise ValueError('Use six scenes, as many distinct source clips as possible, and no adjacent repeats')
    voices = []
    for scene in plan['scenes']:
        if scene['asset_id'] not in allowed or not 8 <= len(scene['caption']) <= 45:
            raise ValueError('The plan contains an unknown asset or a caption outside the screen budget')
        if not scene['voice'].isascii() or not 12 <= len(scene['voice'].split()) <= 32:
            raise ValueError('Narration must be English and fit its scene')
        if 'speech' in scene and (not reviewed or not 45 <= len(scene['speech']) <= 270 or not scene['speech'].isascii()):
            raise ValueError('A pronunciation guide must be reviewed English text')
        if 'in_point' in scene and (not reviewed or not isinstance(scene['in_point'], (int, float))
                                    or not 0 <= scene['in_point'] <= 600):
            raise ValueError('A shot start must be a reviewed timestamp in seconds')
        if 'focus_x' in scene and (not reviewed or not isinstance(scene['focus_x'], (int, float))
                                   or not 0 <= scene['focus_x'] <= 1):
            raise ValueError('A shot focus must be a reviewed fraction of the frame width')
        voices.append(scene['voice'])
    if not reviewed and sum(len(voice) for voice in voices) > 610:
        raise ValueError('Narration exceeds the daily TTS budget')


def ffmpeg(*args, cwd):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True, cwd=cwd, timeout=145)


def probe(path):
    return json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
        'format=duration:stream=codec_type,width,height', '-of', 'json', str(path)], timeout=20))


def music_for(directory):
    url = os.environ['WORKER_URL'].rstrip('/')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc.endswith('.workers.dev'):
        raise ValueError('Music worker URL must be an existing workers.dev endpoint')
    path = directory / 'bg.mp3'
    # Use the same client and access path as the longform workflow.
    download = url + '/asset?' + urlencode({'k': 'bg.mp3', 'key': os.environ['CF_RUN_KEY']})
    result = subprocess.run(['curl', '-fsS', '--retry', '2', '--retry-all-errors', '--retry-delay', '3',
                             '--max-time', '40', '--max-filesize', '28000000', download, '-o', str(path)],
                            capture_output=True, timeout=130)
    if result.returncode:
        error = re.search(rb'error: (\d{3})', result.stderr)
        status = f'HTTP {error[1].decode()}' if error else f'curl exit {result.returncode}'
        raise RuntimeError(f'Could not retrieve the longform score ({status})')
    audio = probe(path)
    print(f"Longform score retrieved and validated ({float(audio['format']['duration']):.1f} seconds)", flush=True)
    return path


def caption(line):
    return ' '.join(re.sub(r'[{}\\\r\n]', ' ', line).split())


def subtitles(path, heading, text, duration, source_label, opening):
    words = text.split()
    groups = []
    phrase = []
    for word in words:
        phrase.append(word)
        if len(phrase) == 6 or (len(phrase) >= 3 and word.endswith(('.', '?', '!'))):
            groups.append(phrase)
            phrase = []
    if phrase:
        groups.append(phrase)
    def timestamp(seconds):
        return f'0:{int(seconds // 60):02}:{seconds % 60:05.2f}'
    def event(start, end, style, line):
        return f'Dialogue: 0,{timestamp(start)},{timestamp(end)},{style},,0,0,0,,{caption(line)}\n'
    content = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Hook,DejaVu Sans,88,&H005CB9FF,&H00FFFFFF,&H00140C08,&H50000000,-1,0,0,0,100,100,-1,0,1,6,2,7,76,156,278,1
Style: Header,DejaVu Sans,56,&H005CB9FF,&H00FFFFFF,&H00140C08,&H50000000,-1,0,0,0,100,100,0,0,1,5,1,7,76,148,228,1
Style: Source,DejaVu Sans,31,&H00FFFFFF,&H00FFFFFF,&H9B130F0E,&H9B130F0E,-1,0,0,0,100,100,1,0,3,8,0,7,76,152,166,1
Style: Say,DejaVu Sans,58,&H00FFFFFF,&H00FFFFFF,&H00140C08,&H50000000,-1,0,0,0,100,100,0,0,1,5,1,2,108,176,403,1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    content += event(0, min(duration, 3.6 if opening else 2.7), 'Hook' if opening else 'Header', heading)
    if source_label:
        content += event(0, duration, 'Source', source_label)
    offset = 0.0
    for phrases in groups:
        end = offset + duration * len(phrases) / len(words)
        content += event(offset, end, 'Say', ' '.join(phrases))
        offset = end
    path.write_text(content, encoding='utf-8')


def reviewed_narrator():
    from kokoro_onnx import Kokoro
    model = Path(os.environ['SPACE_VOICE_DIR'])
    return Kokoro(str(model / 'voice.onnx'), str(model / 'voices.bin'))


def reviewed_audio(narrator, scene):
    samples, rate = narrator.create(scene.get('speech', scene['voice']), voice='af_heart', speed=0.90, lang='en-us')
    if not samples.size or abs(samples).max() < 0.02:
        raise RuntimeError('The reviewed narration is silent')
    return samples, rate


def narration_timing(durations, reviewed):
    spoken = sum(durations)
    if reviewed:
        target = min(59.3, spoken / 0.94 + 0.9 * SCENE_COUNT)
        speed = max(0.94, spoken / (target - 0.4 * SCENE_COUNT))
        pause = (target - spoken / speed) / SCENE_COUNT
    else:
        target = min(59.3, max(54.0, spoken / 0.78))
        pause = min(0.35, max(0, (target - spoken) / len(durations)))
        speed = spoken / (target - pause * len(durations))
    if target < 54 or not 0.76 <= speed <= (1.12 if reviewed else 1.24) or min(durations) < 3:
        raise RuntimeError(f'Narration does not fit a one-minute Short at a natural speed: {spoken:.2f}s')
    return target, speed, pause


def assemble(directory, plan, assets, music, mode):
    durations = []
    reviewed = mode in REVIEWED_MODES
    extension = 'wav' if reviewed else 'mp3'
    if reviewed:
        import soundfile
        narrator = reviewed_narrator()
    for index, scene in enumerate(plan['scenes']):
        voice = directory / f'voice{index}.{extension}'
        if mode == 'preview':
            ffmpeg('-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', 9.8, voice, cwd=directory)
        elif reviewed:
            samples, sample_rate = reviewed_audio(narrator, scene)
            soundfile.write(voice, samples, sample_rate, subtype='PCM_16')
        else:
            voice.write_bytes(cloudflare('/voice', {'text': scene['voice']}))
        durations.append(float(probe(voice)['format']['duration']))
    spoken_length = sum(durations)
    target_length, speed, pause = narration_timing(durations, reviewed)
    print(f'Narration duration: {spoken_length:.2f}s before tempo adjustment ({mode})', flush=True)
    footage_lengths = {key: float(probe(asset['path'])['format']['duration']) for key, asset in assets.items()}
    remaining_shots = {key: sum(scene['asset_id'] == key for scene in plan['scenes']) for key in assets}
    offsets = {key: asset.get('in_point', 0.0) for key, asset in assets.items()}
    for index, (seconds, scene) in enumerate(zip(durations, plan['scenes'])):
        spoken_scene = seconds / speed
        length = spoken_scene + pause
        asset_id = scene['asset_id']
        asset = assets[asset_id]
        source_label = asset['source_label'] or ('NASA visualization' if asset['illustration'] else '')
        subtitles(directory / f'scene{index}.ass', scene['caption'], scene['voice'], spoken_scene, source_label, index == 0)
        start = scene.get('in_point', offsets[asset_id])
        reserved_shots = 1 if 'in_point' in scene else remaining_shots[asset_id]
        available = (footage_lengths[asset_id] - start) / reserved_shots
        if available <= 0:
            raise ValueError(f'Footage starts after the last frame: {asset_id}')
        footage = min(available, length)
        offsets[asset_id] = start + footage
        remaining_shots[asset_id] -= 1
        expansion = min(2, length / footage)
        focus = scene.get('focus_x', asset.get('focus_x', 0.5))
        cover = ('scale=1080:1920:force_original_aspect_ratio=increase:force_divisible_by=2,'
                 f"crop=1080:1920:x='max(0,min(iw-ow,iw*{focus:.3f}-ow/2))':y=(ih-oh)/2")
        if asset.get('framing') == 'fit':
            frame = ('split[background][original];'
                     f'[background]{cover},gblur=sigma=26,eq=brightness=-0.12[canvas];'
                     '[original]scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2[foreground];'
                     '[canvas][foreground]overlay=(W-w)/2:(H-h)/2')
        else:
            frame = cover
        filters = (f'[0:v]trim=duration={footage:.4f},setpts={expansion:.6f}*(PTS-STARTPTS),'
                   f'{frame},setsar=1,fps=30,tpad=stop_mode=clone:stop_duration={length:.3f},ass=scene{index}.ass[v]')
        print(f'Shot {index + 1}: {asset_id}, {length:.2f}s on screen from {footage:.2f}s of source footage', flush=True)
        ffmpeg('-threads', 2, '-ss', f'{start:.4f}', '-i', asset['path'], '-i', f'voice{index}.{extension}',
               '-filter_complex_threads', 2, '-filter_complex', filters, '-map', '[v]', '-map', '1:a:0',
               '-af', f'atempo={speed:.5f},apad',
               '-t', f'{length:.3f}', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', 22, '-pix_fmt', 'yuv420p',
               '-c:a', 'aac', '-ar', 48000, '-ac', 2, f'part{index}.mp4', cwd=directory)
    with (directory / 'parts.txt').open('w', encoding='utf-8') as stream:
        stream.writelines(f"file 'part{i}.mp4'\n" for i in range(len(durations)))
    final = directory / 'final.mp4'
    ffmpeg('-f', 'concat', '-safe', 1, '-i', 'parts.txt', '-stream_loop', -1, '-i', music,
           '-filter_complex', f'[0:a]volume=1.0[v];[1:a]volume=-22dB,afade=t=in:d=0.6,afade=t=out:st={target_length - 2:.2f}:d=2[m];'
                              '[v][m]amix=inputs=2:duration=first:normalize=0,'
                              'loudnorm=I=-17:TP=-1.5:LRA=11,aresample=48000[a]',
           '-map', '0:v:0', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '160k',
           '-movflags', '+faststart', final, cwd=directory)
    verify_video(final)
    return final


def verify_video(final):
    info = probe(final)
    width_height = [(s['width'], s['height']) for s in info['streams'] if s['codec_type'] == 'video']
    length = float(info['format']['duration'])
    if width_height != [(1080, 1920)] or not 53.8 <= length < 60 or not any(s['codec_type'] == 'audio' for s in info['streams']):
        raise RuntimeError('Final video failed media verification')
    print(f'Render verified: 1080x1920, {length:.2f}s, {final.stat().st_size:,} bytes with audio', flush=True)


def youtube(route, query, data=None, content_type=None, response_headers=None):
    headers = {'Authorization': 'Bearer ' + os.environ['MATON_API_KEY'],
               'Maton-Connection': os.environ['MATON_VD_CONNECTION']}
    if content_type:
        headers['Content-Type'] = content_type
    return json.loads(request(VIDEO_API + route + '?' + urlencode(query), data=data, headers=headers, timeout=180,
                              response_headers=response_headers))


def verified_uploads_playlist(response_headers=None):
    result = youtube('youtube/v3/channels', {'part': 'contentDetails', 'mine': 'true'}, response_headers=response_headers)
    if [item['id'] for item in result['items']] != [CHANNEL]:
        raise RuntimeError('Maton connection did not resolve to VDstudio')
    return result['items'][0]['contentDetails']['relatedPlaylists']['uploads']


def fit_upload(final):
    if final.stat().st_size <= UPLOAD_MAX_BYTES:
        return final
    compact = final.with_name('upload.mp4')
    ffmpeg('-i', final, '-map', '0:v:0', '-map', '0:a:0', '-c:v', 'libx264',
           '-preset', 'veryfast', '-crf', 22, '-maxrate', '1600k', '-bufsize', '1600k',
           '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k',
           '-movflags', '+faststart', compact, cwd=final.parent)
    verify_video(compact)
    if compact.stat().st_size > UPLOAD_MAX_BYTES:
        raise RuntimeError('The upload render exceeds its transport size budget')
    return compact


def pause_active(now):
    try:
        return dt.datetime.fromisoformat(UPLOAD_PAUSE.read_text(encoding='utf-8')) > now
    except (OSError, ValueError, TypeError):
        return False


def mark_pause(path, until):
    path.parent.mkdir(exist_ok=True)
    path.write_text(until.isoformat(), encoding='utf-8')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
        stream.write('upload_pause=true\n')


def mark_upload_pause(now):
    mark_pause(UPLOAD_PAUSE, now + dt.timedelta(hours=2))


def extras_open(now):
    """Uploads beyond the tenth are tried unless YouTube refused one in the last day; then once a day again."""
    try:
        return dt.datetime.fromisoformat(EXTRAS_PAUSE.read_text(encoding='utf-8')) <= now
    except (OSError, ValueError, TypeError):
        return True


def upload_blocked(recent_uploads, extras):
    if recent_uploads >= CHANNEL_UPLOADS_PER_24H:
        return True
    return recent_uploads >= BASE_UPLOADS_PER_24H and not extras


def limit_hit(error, recent_uploads):
    """True when YouTube refused an upload because of the channel's daily upload limit, not because of the story."""
    return 'uploadLimitExceeded' in error.reasons or (
        error.status == 400 and not error.reasons and recent_uploads >= BASE_UPLOADS_PER_24H)


def upload(final, topic, title, assets):
    credits = dict.fromkeys(f"{asset['credit']} — {asset['source']}" for asset in assets.values())
    hashtags = topic.get('hashtags', '#Shorts #Space #Astronomy')
    tags = topic.get('tags') or [topic['question'], *(word[1:] for word in hashtags.split() if word.startswith('#'))]
    description = '\n'.join([topic.get('summary', title), '', 'Sources and footage credits',
                             *topic['sources'], *credits, MUSIC, '', hashtags, TOPIC_MARKER + topic['id']])
    metadata = {'snippet': {'title': title, 'description': description, 'defaultLanguage': 'en',
                            'defaultAudioLanguage': 'en', 'categoryId': '28', 'tags': tags},
                'status': {'privacyStatus': 'public', 'selfDeclaredMadeForKids': False}}
    boundary = uuid.uuid4().hex
    message = (f'--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n'
               f'--{boundary}\r\nContent-Type: video/mp4\r\n\r\n').encode()
    result = youtube('upload/youtube/v3/videos', {'part': 'snippet,status', 'uploadType': 'multipart'},
                     message + final.read_bytes() + f'\r\n--{boundary}--\r\n'.encode(),
                     'multipart/related; boundary=' + boundary)
    if result.get('snippet', {}).get('channelId') != CHANNEL or not re.fullmatch(r'[\w-]{11}', result.get('id', '')):
        raise RuntimeError('Upload result did not verify VDstudio and video ID')
    print('Uploaded https://youtube.com/shorts/' + result['id'], flush=True)


def publish_rendered(final, topic, plan, assets, now, recent_uploads):
    try:
        upload(fit_upload(final), topic, plan['title'], assets)
    except UploadRejected as error:
        if limit_hit(error, recent_uploads):
            if recent_uploads >= BASE_UPLOADS_PER_24H:
                mark_pause(EXTRAS_PAUSE, now + EXTRAS_RETRY)   # the story stays queued; the extra slots rest a day
            else:
                mark_upload_pause(now)
        raise


def published_shorts(playlist, now):
    used, today_count, recent_uploads = {}, 0, 0
    today = now.astimezone(THAI_ZONE).date()
    cutoff = now - UPLOAD_WINDOW
    token = None
    while True:
        query = {'part': 'snippet,contentDetails', 'playlistId': playlist, 'maxResults': 50}
        if token:
            query['pageToken'] = token
        page = youtube('youtube/v3/playlistItems', query)
        for record in page['items']:
            published = record['contentDetails'].get('videoPublishedAt')
            date = dt.datetime.fromisoformat(published) if published else dt.datetime.min.replace(tzinfo=dt.timezone.utc)
            if date > cutoff:
                recent_uploads += 1
            lines = record['snippet'].get('description', '').splitlines()
            if not lines or not lines[-1].startswith(TOPIC_MARKER):
                continue
            topic_id = lines[-1].removeprefix(TOPIC_MARKER).strip()
            if topic_id not in used or date > used[topic_id]:
                used[topic_id] = date
            if published and date.astimezone(THAI_ZONE).date() == today:
                today_count += 1
        token = page.get('nextPageToken')
        if not token:
            return used, today_count, recent_uploads


def next_topic(topics, used):
    oldest = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    last_publication = {}
    for topic in topics:
        if topic['id'] in used:
            category = topic['category']
            last_publication[category] = max(last_publication.get(category, oldest), used[topic['id']])
    return min((topic for topic in topics if topic['id'] not in used),
               key=lambda topic: last_publication.get(topic['category'], oldest), default=None)


def reviewed_stories_due(used, today):
    plans = json.loads((ROOT / 'reviewed_queue.json').read_text(encoding='utf-8'))
    return [plan for plan in plans
            if plan['topic_id'] not in used and dt.date.fromisoformat(plan['available_from']) <= today]


def slot_open(used, today_count, now):
    """One queued Short per slot; nothing is made up later and never two close together."""
    local = now.astimezone(THAI_ZONE)
    opened = max(moment for days in (0, 1) for hour, minute in PUBLISH_SLOTS
                 if (moment := local.replace(hour=hour, minute=minute, second=0, microsecond=0)
                     - dt.timedelta(days=days)) <= local)
    if today_count >= DAILY_LIMIT or local - opened > SLOT_WINDOW:
        return False
    latest = max(used.values(), default=None)
    return latest is None or (latest < opened and local - latest >= MIN_GAP)


def produce(media, directory, topic, plan, mode):
    assets = {}
    for key in dict.fromkeys(scene['asset_id'] for scene in plan['scenes']):
        assets[key] = media.tool('download_footage', {'asset_id': key})
        print(f'Downloaded reviewed footage {key} through MCP', flush=True)
    return assemble(directory, plan, assets, music_for(directory), mode), assets


def publish_due_story(media, directory, topics, used, today, now, recent_uploads):
    """Publish the first due story that works, so one broken story cannot block the queue."""
    catalog = {topic['id']: topic for topic in topics}
    plans = reviewed_stories_due(used, today)
    # Retries are drawn at random so several broken stories at the head cannot stop publishing for good.
    order = plans[:1] + random.sample(plans[1:], min(len(plans[1:]), STORY_ATTEMPTS - 1))
    failure = None
    for plan in order:
        try:
            topic = catalog[plan['topic_id']]
            validate_plan(plan, topic, reviewed=True)
            print(f"Topic: {topic['id']}", flush=True)
            final, assets = produce(media, directory, topic, plan, 'queue-publish')
        except Exception as error:
            failure = error
            print(f"::warning::Skipping {plan['topic_id']}: {type(error).__name__}: {str(error)[:200]}", flush=True)
            continue
        try:
            publish_rendered(final, topic, plan, assets, now, recent_uploads)
            return True
        except UploadRejected as error:
            if limit_hit(error, recent_uploads):
                # publish_rendered has set the pause and the story is still unpublished; this slot ends quietly.
                print(f'YouTube daily upload limit reached after {recent_uploads} uploads; the story stays queued', flush=True)
                return True
            # Only a rejection of this story's own text is safe to retry with another story.
            if not error.reasons or not all(reason.startswith('invalid') for reason in error.reasons):
                raise
            failure = error
            print(f"::warning::YouTube rejected {plan['topic_id']}: {', '.join(error.reasons)}", flush=True)
    if failure:
        raise failure
    return False


def next_reviewed_story(topics, used, today):
    catalog = {topic['id']: topic for topic in topics}
    plans = reviewed_stories_due(used, today)
    if not plans:
        return None
    plan = plans[0]
    topic = catalog[plan['topic_id']]
    validate_plan(plan, topic, reviewed=True)
    return topic, plan


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Production renders run on GitHub Actions')
    mode = os.environ['SPACE_MODE']
    if mode == 'queue-audit':
        catalog = {topic['id']: topic for topic in json.loads((ROOT / 'catalog.json').read_text(encoding='utf-8'))}
        plans = json.loads((ROOT / 'reviewed_queue.json').read_text(encoding='utf-8'))
        narrator = reviewed_narrator()
        for plan in plans:
            validate_plan(plan, catalog[plan['topic_id']], reviewed=True)
            tracks = [reviewed_audio(narrator, scene) for scene in plan['scenes']]
            print(f"Checking {plan['topic_id']}", flush=True)
            target, _, _ = narration_timing([len(samples) / rate for samples, rate in tracks], reviewed=True)
            print(f"Verified {plan['topic_id']}: {target:.2f}s", flush=True)
        return
    if mode not in ('preview', 'reviewed-preview', 'reviewed-publish',
                    'queue-preview', 'queue-publish', 'queue-check', 'dry-run', 'publish'):
        raise SystemExit('Unsupported workflow mode')
    publish = mode in ('publish', 'reviewed-publish', 'queue-publish')
    now = dt.datetime.now(THAI_ZONE)
    if (publish or mode == 'queue-check') and pause_active(now):
        print('Upload is paused after a recent YouTube rejection', flush=True)
        if mode == 'queue-check':
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
                stream.write('ready=false\n')
        return
    directory = Path('space-shorts-output').resolve()
    directory.mkdir(exist_ok=True)
    with Media(directory) as media:
        topics = media.tool('search_footage')
        used, today_count, recent_uploads = {}, 0, 0
        now = dt.datetime.now(THAI_ZONE)
        today = now.date()
        if publish or mode in ('dry-run', 'queue-preview', 'queue-check'):
            headers = {}
            try:
                playlist = verified_uploads_playlist(headers)
                remaining, reset = maton_daily_allowance(headers)
                if (publish or mode == 'queue-check') and remaining is not None and remaining < MATON_UPLOAD_RESERVE:
                    raise MatonDailyQuotaExceeded(maton_wait_message(remaining, reset))
                print('Maton authorization resolves to VDstudio', flush=True)
                used, today_count, recent_uploads = published_shorts(playlist, now)
                print(f'VDstudio Shorts today: {today_count}/{DAILY_LIMIT}; all channel uploads in the last day: {recent_uploads}', flush=True)
            except MatonDailyQuotaExceeded as error:
                if mode == 'queue-check':
                    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as stream:
                        stream.write('ready=false\n')
                print(error, flush=True)
                return
        upload_guard = upload_blocked(recent_uploads, extras_open(now))
        if upload_guard and (publish or mode == 'queue-check'):
            print(f'Waiting for the daily upload window ({recent_uploads} channel uploads)', flush=True)
        if mode == 'queue-check':
            plans = reviewed_stories_due(used, today)
            print(f'Reviewed stories ready to publish: {len(plans)}', flush=True)
            due = not upload_guard and slot_open(used, today_count, now) and bool(plans)
            with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as stream:
                stream.write(f"ready={'true' if due else 'false'}\n")
                stream.write(f"low={'true' if len(plans) < BASE_UPLOADS_PER_24H else 'false'}\nstock={len(plans)}\n")
            if not upload_guard:
                print('A story is due' if due else 'No story or publishing slot is due now', flush=True)
            return
        if publish and upload_guard:
            return
        if publish and today_count >= DAILY_LIMIT:
            print(f'Daily limit reached: {today_count} VDstudio space Shorts')
            return
        if mode == 'queue-publish':
            if not slot_open(used, today_count, now):
                print('No publishing slot is open now', flush=True)
                return
            if not publish_due_story(media, directory, topics, used, today, now, recent_uploads):
                print('No approved story is due today', flush=True)
            return
        if mode in ('preview', 'reviewed-preview', 'reviewed-publish'):
            plan = json.loads((ROOT / 'reviewed_story.json').read_text(encoding='utf-8'))
            topic = next(item for item in topics if item['id'] == plan['topic_id'])
            validate_plan(plan, topic, reviewed=True)
        elif mode == 'queue-preview':
            queued = next_reviewed_story(topics, used, dt.date.max)
            if queued is None:
                print('No unpublished reviewed story is queued; nothing to preview', flush=True)
                return
            topic, plan = queued
        else:
            topic = next_topic(topics, used)
            if topic is None:
                raise RuntimeError('All reviewed astronomy topics were published')
            plan = plan_episode(topic)
        print(f"Topic: {topic['id']}", flush=True)
        asset_ids = tuple(dict.fromkeys(scene['asset_id'] for scene in plan['scenes']))
        if mode == 'reviewed-publish':
            if topic['id'] in used:
                print('The reviewed story is already published', flush=True)
                return
            final = directory / 'final.mp4'
            if hashlib.sha256(final.read_bytes()).hexdigest() != os.environ.get('SPACE_APPROVED_SHA256'):
                raise RuntimeError('Video does not match the approved preview')
            verify_video(final)
            assets = {asset['id']: asset for asset in topic['assets'] if asset['id'] in asset_ids}
            upload(final, topic, plan['title'], assets)
            return
        final, assets = produce(media, directory, topic, plan, mode)
        if publish:
            publish_rendered(final, topic, plan, assets, now, recent_uploads)


if __name__ == '__main__':
    main()
