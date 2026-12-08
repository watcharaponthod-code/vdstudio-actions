"""Private stdio MCP tool run by GitHub Actions for reviewed source footage."""
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

CATALOG = Path(__file__).with_name('catalog.json')
HOSTS = {'assets.science.nasa.gov', 'svs.gsfc.nasa.gov', 'images-assets.nasa.gov'}
PUBLIC_VIDEO_PATHS = {
    'usgs-ocapsv2-public-input-media.s3.us-west-2.amazonaws.com': '/assets/palladium/production/s3fs-public/media/video/',
    'oceanexplorer.noaa.gov': '/wp-content/uploads/',
    'cdn.eso.org': '/videos/',
    'cdn.esahubble.org': '/archives/videos/',
    'cdn.esawebb.org': '/archives/videos/',
}
TOOLS = [
    {'name': 'search_footage', 'description': 'List reviewed documentary topics and their permitted visual assets',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'download_footage', 'description': 'Download the original file of a reviewed asset by its catalog ID',
     'inputSchema': {'type': 'object', 'properties': {'asset_id': {'type': 'string'}}, 'required': ['asset_id']}},
]


def approved_origin(url):
    path = PUBLIC_VIDEO_PATHS.get(url.netloc)
    return url.scheme == 'https' and (url.netloc in HOSTS or (path is not None and url.path.startswith(path)))


def download(asset, directory):
    url = urlsplit(asset['download'])
    if not approved_origin(url):
        raise ValueError('Footage origin is outside the approved source list')
    destination = directory / (asset['id'] + '.mp4')
    with urlopen(Request(url.geturl(), headers={'User-Agent': 'VDstudio-space-shorts/1.0'}), timeout=30) as response:
        target = urlsplit(response.geturl())
        if not approved_origin(target) or response.headers.get_content_type() not in ('video/mp4', 'application/octet-stream'):
            raise ValueError('Expected a video from an approved source')
        with destination.open('wb') as stream:
            size = 0
            for chunk in iter(lambda: response.read(1024 * 1024), b''):
                size += len(chunk)
                if size > 40 * 1024 * 1024:
                    raise ValueError('Footage exceeds 40 MiB')
                stream.write(chunk)
    return {'path': str(destination), 'credit': asset['credit'], 'source': asset['source'],
            'framing': asset.get('framing'), 'illustration': asset.get('illustration', False),
            'source_label': asset.get('source_label'), 'in_point': asset.get('in_point', 0.0),
            'focus_x': asset.get('focus_x', 0.5)}


def serve(directory):
    topics = json.loads(CATALOG.read_text(encoding='utf-8'))
    assets = {a['id']: a for topic in topics for a in topic['assets']}
    for line in sys.stdin:
        request = json.loads(line)
        if 'id' not in request:
            continue
        message = {'jsonrpc': '2.0', 'id': request['id']}
        try:
            method = request['method']
            if method == 'initialize':
                result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}},
                          'serverInfo': {'name': 'vdstudio-footage', 'version': '1.0.0'}}
            elif method == 'tools/list':
                result = {'tools': TOOLS}
            elif method == 'tools/call':
                params = request['params']
                if params['name'] == 'search_footage':
                    value = topics
                elif params['name'] == 'download_footage':
                    value = download(assets[params['arguments']['asset_id']], directory)
                else:
                    raise ValueError('Unrecognized footage tool')
                result = {'content': [{'type': 'text', 'text': json.dumps(value)}]}
            else:
                raise ValueError('Unrecognized MCP method')
            message['result'] = result
        except (ValueError, KeyError, OSError) as error:
            message['result'] = {'isError': True, 'content': [{'type': 'text', 'text': str(error)}]}
        print(json.dumps(message), flush=True)


if __name__ == '__main__':
    serve(Path(sys.argv[1]))
