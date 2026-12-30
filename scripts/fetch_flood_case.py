"""Rebuild the example that ships with the app: 15 real fields in the August 2021 Ganga flood in Bihar. No account is needed.

Usage: python scripts/fetch_flood_case.py
Writes about 1.6 MB to watertrace/examples/flood-bihar-2021 and never replaces an existing case.
"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import rasterio

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from watertrace.data_integrity import fingerprint
from watertrace.field_input import parse_fields
from watertrace.flood import CASE_ID, UNKNOWN
from watertrace.flood_fetch import NETWORK_ERRORS, fetch_case

FIELDS = ROOT / 'watertrace/static/example-fields.geojson'
EXAMPLES = ROOT / 'watertrace/examples'
START, END = '2021-08-05', '2021-09-05'


def save_case(target, case):
    """Publish the whole case at once, so an interrupted download leaves nothing behind."""
    if target.exists():
        raise FileExistsError(f'{target} already exists; move it aside to fetch again.')
    target.parent.mkdir(parents=True, exist_ok=True)
    passes = case['passes']
    with TemporaryDirectory(dir=target.parent, prefix='.watertrace-', suffix='.tmp') as staging:
        folder = Path(staging) / 'case'
        folder.mkdir()
        for name, layers in (('flood.tif', passes), ('model.tif', case['model'])):
            with rasterio.open(folder / name, 'w', driver='GTiff', count=len(passes), height=passes.shape[1], width=passes.shape[2],
                               dtype='uint8', nodata=UNKNOWN, crs=case['crs'], transform=case['transform'], compress='deflate') as output:
                output.write(layers)
        (folder / 'fields.geojson').write_text(json.dumps(case['fields'], indent=1) + '\n')
        (folder / 'photo.jpg').write_bytes(case['photo'])
        files = {path.name: fingerprint(path) for path in sorted(folder.iterdir())}
        (folder / 'manifest.json').write_text(json.dumps({'case': CASE_ID, 'times': case['times'], 'photo_date': case['photo_date'],
                                                          'sources': case['sources'], 'files': files}, indent=1) + '\n')
        os.rename(folder, target)


def main():
    target = EXAMPLES / CASE_ID
    if target.exists():
        raise FileExistsError(f'{target} already exists; move it aside to fetch again.')
    case = fetch_case(parse_fields(FIELDS.read_bytes()), START, END)
    if not case['photo']:
        raise OSError('The background photo could not be downloaded.')
    if case['model'] is None:
        raise OSError('Our model could not run on this flood.')
    save_case(target, case)
    print(json.dumps({'case': str(target), 'passes': [time[:10] for time in case['times']], 'fields': len(case['fields']['features']),
                      'bytes': sum(path.stat().st_size for path in target.iterdir())}))


if __name__ == '__main__':
    try:
        main()
    except FileExistsError as exc:
        raise SystemExit(str(exc))
    except (*NETWORK_ERRORS, ValueError) as exc:
        print(f'Flood case download failed ({type(exc).__name__}: {exc}). Nothing was saved; run it again.', file=sys.stderr)
        raise SystemExit(2)
