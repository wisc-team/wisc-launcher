"""Bundle verified Wisc Client release artifacts for offline launches."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
from zipfile import ZipFile

import requests


DEST = Path(__file__).resolve().parents[1] / '.assets' / 'client-jars'
BASE = 'https://github.com/wisc-team/wisc-client/releases/download'


def download(url: str) -> bytes:
    with requests.get(url, timeout=45, stream=True) as response:
        response.raise_for_status()
        data = response.raw.read(32 * 1024 * 1024 + 1, decode_content=True)
    if len(data) > 32 * 1024 * 1024:
        raise ValueError('Oversized client release asset')
    return data


def bundle(refresh: bool = False) -> None:
    manifest = DEST / 'brackets.json'
    matrix = json.loads(manifest.read_bytes())
    version = matrix['mod_version']
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('Expected a stable client version')
    base = f'{BASE}/v{version}'
    if refresh:
        # Only import CI hashes when all target definitions match the local build.
        published = json.loads(download(f'{base}/brackets.json'))
        for entry, release in zip(matrix['brackets'], published['brackets'], strict=True):
            entry['sha256'] = release['sha256']
        if matrix != published:
            raise ValueError('Published client targets differ from the selected version')
    jars = {}
    for entry in matrix['brackets']:
        name = matrix['jar_name'].format(version=version, key=entry['key'])
        if not re.fullmatch(r'wisc-client-[0-9.]+\+mc[0-9.-]+\.jar', name):
            raise ValueError('Unexpected client file name')
        data = download(f'{base}/{name}')
        if hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise ValueError(f'Checksum mismatch for {name}')
        with ZipFile(io.BytesIO(data)) as archive:
            meta = json.loads(archive.read('fabric.mod.json'))
            if (meta['id'] != 'wisc-client' or meta['version'] != Path(name).stem.removeprefix('wisc-client-')
                    or meta['depends']['minecraft'] != entry['depends'] or archive.testzip()):
                raise ValueError(f'Invalid client artifact {name}')
        jars[name] = data
    if not jars:
        raise ValueError('No client targets')
    for name, data in jars.items():
        (DEST / name).write_bytes(data)
        print(f'Verified {name}')
    if refresh:
        manifest.write_bytes(json.dumps(matrix, indent=2).encode())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh', action='store_true', help='Pin hashes from the selected client release')
    bundle(parser.parse_args().refresh)
