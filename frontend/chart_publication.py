"""Bind a scanner release to validated chart objects before exposing current.json.

The release authority is current.json, which site_data.py publishes to R2 (site/data/current.json) last.
Modern objects/ and releases/ prefixes persist; legacy daily/ expires at 90 days.
"""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import re
import time
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'DO NOT DELETE EDL PIPELINE' / 'src'))
from edl_pipeline.config import env_bool


# Rotation history is replaced every day, so it lives where the bucket's 90-day lifecycle rule cleans up.
ROTATION_PREFIX = 'daily/rotation'


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(payload, separators=(',', ':'), allow_nan=False))
    temporary.replace(path)


R2_SETTINGS = ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_PUBLIC_BASE_URL')
OBJECT_NAME = re.compile(r'[a-f0-9]{64}\.json\.gz\Z')
R2_VERIFY_BATCH_SIZE = 2048
R2_COMMAND_SECONDS = 2700


def inventory_bytes(names):
    names = sorted(set(names))
    if any(not OBJECT_NAME.fullmatch(name) for name in names):
        raise RuntimeError('Invalid object name in R2 verification inventory')
    return ''.join(name + '\n' for name in names).encode('ascii')


def inventory_names(data, digest=None):
    if digest is None:
        header, separator, data = data.partition(b'\n')
        digest = header.decode('ascii') if separator else ''
    if not re.fullmatch(r'[a-f0-9]{64}', digest) or hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError('R2 verification inventory checksum mismatch')
    try:
        names = data.decode('ascii').splitlines()
    except UnicodeDecodeError as error:
        raise RuntimeError('Invalid R2 verification inventory') from error
    if inventory_bytes(names) != data:
        raise RuntimeError('Invalid R2 verification inventory')
    return set(names)


def missing_r2_settings():
    return [key for key in R2_SETTINGS if not os.environ.get(key, '').strip()]


def charts_enabled():
    mode = os.environ.get('EDL_CHART_STORAGE', 'local')
    if mode not in ('local', 'r2'):
        raise RuntimeError('EDL_CHART_STORAGE must be "local" or "r2", got: ' + mode)
    return mode == 'local' or not missing_r2_settings()


def filing_lookup(root, index):
    """The filing lookup, inline in older indexes or stored as its own object."""
    if 'filingLookupObject' in index:
        digest = str(index['filingLookupObject'])
        if not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise RuntimeError('Invalid filing lookup hash')
        return json.loads(gzip.decompress((root / 'objects' / f'{digest}.json.gz').read_bytes()))
    return index.get('filingLookup')


def chart_preflight(root, session):
    if not (root / 'index.json').is_file():
        raise RuntimeError('Chart artifacts are missing; run build_chart_artifacts.py before publishing the snapshot')
    index = json.loads((root / 'index.json').read_text())
    if index.get('schemaVersion') == 2:
        hashes = index.get('chartObjects', {})
        files = [root / 'objects' / f'{digest}.json.gz' for digest in hashes.values()]
        if not re.fullmatch(r'[a-f0-9]{64}', str(index.get('announcements', ''))):
            raise RuntimeError('Announcement catalog missing')
        if any(not re.fullmatch(r'[a-f0-9]{64}', str(h)) for h in hashes.values()):
            raise RuntimeError('Invalid chart object hash')
        if any(not file.is_file() for file in files):
            raise RuntimeError('Chart object missing')
    else:
        files = sorted(root.glob('*.json.gz'))
    if index.get('asOfDate') != session or index.get('symbols') != len(files) or not files:
        raise RuntimeError('Chart count/session does not match the scanner release')
    return files


def chart_revision(root, session):
    files = chart_preflight(root, session)
    index = json.loads((root / 'index.json').read_text())
    if index.get('schemaVersion') == 2:
        revision = index.pop('revision')
        computed = hashlib.sha256(json.dumps(index, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if computed != revision:
            raise RuntimeError('Chart index content does not match its revision')
        for file in (root / 'objects').glob('*.json.gz'):
            if file.stem.removesuffix('.json') != file_digest(file):
                raise RuntimeError('Object content does not match its hash: ' + file.name)
        for symbol, digest in index['chartObjects'].items():
            chart = json.loads(gzip.decompress((root / 'objects' / f'{digest}.json.gz').read_bytes()))
            if chart.get('symbol') != symbol or chart.get('schemaVersion') not in (2, 3):
                raise RuntimeError('Chart object symbol/schema mismatch')
            if chart['schemaVersion'] == 3:
                references = chart.get('candleChunks')
                if not isinstance(references, list) or len(references) > 2 or len(set(references)) != len(references):
                    raise RuntimeError('Invalid chart chunk references')
                if 'chartChunks' in index and index['chartChunks'].get(symbol) != references:
                    raise RuntimeError('Index chart chunks do not match the chart object: ' + symbol)
                candles = []
                for reference in references:
                    if not re.fullmatch(r'[a-f0-9]{64}', str(reference)):
                        raise RuntimeError('Invalid chart chunk hash')
                    chunk = json.loads(gzip.decompress((root / 'objects' / f'{reference}.json.gz').read_bytes()))
                    if chunk.get('symbol') != symbol or chunk.get('schemaVersion') != 1 or not isinstance(chunk.get('candles'), list):
                        raise RuntimeError('Chart chunk symbol/schema mismatch')
                    candles.extend(chunk['candles'])
                dates = [row['date'] for row in candles]
                if (dates != sorted(set(dates)) or any(date > session for date in dates)
                        or chart.get('historyStartDate') != (dates[0] if dates else None)):
                    raise RuntimeError('Chart chunk dates do not match release')
        validate_announcement_objects(root / 'objects', index['announcements'], session, set(index['chartObjects']), filing_lookup(root, index))
        return revision
    digest = hashlib.sha256()
    for file in files:
        data = file.read_bytes()
        chart = json.loads(gzip.decompress(data))
        if chart.get('symbol') != file.name.removesuffix('.json.gz') or chart.get('asOfDate') != session:
            raise RuntimeError('Chart payload symbol/session mismatch: ' + file.name)
        digest.update(file.name.encode())
        digest.update(data)
    revision = digest.hexdigest()
    if index.get('revision') and index['revision'] != revision:
        raise RuntimeError('Chart content does not match its revision')
    return revision


def validate_announcement_objects(objects, catalog_hash, session, symbols, lookup=None):
    def read(digest):
        if not re.fullmatch(r'[a-f0-9]{64}', str(digest)):
            raise RuntimeError('Invalid announcement object reference')
        path = objects / f'{digest}.json.gz'
        if not path.is_file():
            raise RuntimeError('Announcement object missing: ' + digest)
        with gzip.open(path, 'rt') as handle:
            return json.load(handle)
    catalog = read(catalog_hash)
    if catalog.get('referenceSession') != session or set(catalog.get('symbols', {})) != symbols:
        raise RuntimeError('Announcement catalog universe/session mismatch')
    if lookup is not None:
        if (any(lookup.get(key) != catalog[key] for key in ('publishedAt', 'taxonomy', 'index'))
                or set(lookup.get('symbols', {})) != symbols):
            raise RuntimeError('Filing lookup does not match announcement catalog')
        for symbol, entry in catalog['symbols'].items():
            reference = lookup['symbols'][symbol]
            if (reference.get('recent') != entry['recent']
                    or reference.get('years') != sorted(map(int, entry['years']), reverse=True)
                    or reference.get('fetchStatus') != entry.get('fetchStatus', {})
                    or read(reference.get('history')) != {'symbol': symbol,
                                                          'recent': entry['recent'], 'years': entry['years']}):
                raise RuntimeError('Filing lookup history mismatch')
    read(catalog['taxonomy'])
    index = read(catalog['index'])
    if index.get('referenceSession') != session or index.get('publishedAt') != catalog.get('publishedAt'):
        raise RuntimeError('Announcement index session/time mismatch')
    for symbol, entry in catalog['symbols'].items():
        recent = read(entry['recent'])
        if recent.get('symbol') != symbol:
            raise RuntimeError('Recent announcements symbol mismatch')
        for year, pages in entry['years'].items():
            for page in pages:
                summaries, details = read(page['summary']), read(page['details'])
                if summaries.get('symbol') != symbol or str(summaries.get('year')) != year or details.get('symbol') != symbol:
                    raise RuntimeError('Announcement history symbol/year mismatch')
                rows = summaries.get('records', [])
                if len(rows) != page['count'] or any(row['id'] not in details.get('records', {}) or row['detailPage'] != page['details'] for row in rows):
                    raise RuntimeError('Announcement summary/evidence mismatch')
        detail_hashes = {page['details'] for pages in entry['years'].values() for page in pages}
        if any(row['detailPage'] not in detail_hashes for row in recent.get('records', [])):
            raise RuntimeError('Recent announcement evidence unavailable')
    if any(row.get('symbol') not in symbols for row in index.get('records', [])):
        raise RuntimeError('Announcement index contains a different universe')


def file_digest(path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_archives(chart_root):
    """Back up complete histories without loading another full archive in memory."""
    root = chart_root.parent
    archives = {}
    prepared = chart_root / '.prepared_archives'
    if (prepared / 'index.json').is_file():
        archives = json.loads((prepared / 'index.json').read_text())
        if not isinstance(archives, dict) or set(archives) - {'classified', 'raw'}:
            raise RuntimeError('Invalid prepared filing archives')
        for digest in archives.values():
            if not re.fullmatch(r'[a-f0-9]{64}', str(digest)):
                raise RuntimeError('Invalid prepared archive hash')
            source = prepared / (digest + '.json.gz')
            if file_digest(source) != digest:
                raise RuntimeError('Prepared archive content does not match its hash')
        for digest in archives.values():
            destination = chart_root / 'objects' / (digest + '.json.gz')
            destination.parent.mkdir(exist_ok=True)
            # Whole or absent: the background upload may be listing this folder (start_object_upload).
            temporary = destination.with_name(destination.name + '.tmp')
            shutil.copyfile(prepared / destination.name, temporary)
            temporary.replace(destination)
    inputs = {'classified': root / 'filing_history.json.gz',
              'raw': root / 'filing_history_data' / 'filing_history.json'}
    def pack(item):
        name, source = item
        if not source.is_file():
            return name, None  # Diagnostic/fixture builds may lack an archive.
        with tempfile.TemporaryDirectory(dir=chart_root) as folder:
            temporary = Path(folder) / 'archive.json.gz'
            opener = gzip.open if source.suffix == '.gz' else open
            with opener(source, 'rb') as incoming, temporary.open('wb') as outgoing:
                with gzip.GzipFile(fileobj=outgoing, mode='wb', mtime=0, filename='',
                                   compresslevel=6 if name == 'raw' else 9) as packed:
                    shutil.copyfileobj(incoming, packed)
            digest = file_digest(temporary)
            destination = chart_root / 'objects' / f'{digest}.json.gz'
            if not destination.exists():
                destination.parent.mkdir(exist_ok=True)
                temporary.replace(destination)
            return name, digest
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [(name, executor.submit(pack, (name, source)))
                   for name, source in inputs.items() if name not in archives]
        errors = []
        for name, future in futures:
            try:
                _, digest = future.result()
                if digest is not None:
                    archives[name] = digest
            except Exception as error:
                print(f'Filing archive {name} failed: {error}', flush=True)
                errors.append(error)
        if errors:
            raise errors[0]
    return archives


class R2Store:
    # India's verified-object inventory; the US release keeps its own (publish_us.US_INVENTORY).
    inventory = 'verified-objects/current.txt'
    # Set on a store that uploads in the background: once the event is set, its rclone commands stop.
    cancelled = None

    def __init__(self, inventory=inventory):
        # Each market keeps its own record of verified objects; India's is the default.
        self.inventory = inventory
        missing = missing_r2_settings()
        if missing:
            raise RuntimeError('R2 publication requires: ' + ', '.join(missing))
        self.base_url = os.environ['R2_PUBLIC_BASE_URL'].rstrip('/')
        if urlparse(self.base_url).scheme != 'https':
            raise RuntimeError('R2_PUBLIC_BASE_URL must be an HTTPS delivery URL')
        self.bucket = os.environ.get('R2_BUCKET', 'nexus-screener-chart-data')
        # rclone reads credentials from environment; no credential file or CLI arguments.
        self.env = dict(os.environ, RCLONE_CONFIG_CHARTS_TYPE='s3',
                        RCLONE_CONFIG_CHARTS_PROVIDER='Cloudflare',
                        RCLONE_CONFIG_CHARTS_ACCESS_KEY_ID=os.environ['R2_ACCESS_KEY_ID'],
                        RCLONE_CONFIG_CHARTS_SECRET_ACCESS_KEY=os.environ['R2_SECRET_ACCESS_KEY'],
                        RCLONE_CONFIG_CHARTS_ENDPOINT='https://' + os.environ['R2_ACCOUNT_ID'] + '.r2.cloudflarestorage.com',
                        RCLONE_CONFIG_CHARTS_REGION='auto')

    def run(self, *args):
        # R2 can return 501 to rclone's post-PUT HEAD; bulk uploads get a download check.
        started = time.perf_counter()
        command = ['rclone', *args, '--s3-no-check-bucket', '--s3-no-head',
                   '--contimeout', '15s', '--timeout', '1m', '--retries', '3', '--low-level-retries', '5',
                   '--max-duration', '40m', '--cutoff-mode', 'HARD',
                   '--stats', '30s', '--stats-one-line', '--stats-log-level', 'NOTICE']
        try:
            self.raise_if_cancelled(args[0])
            with subprocess.Popen(command, env=self.env) as process:
                try:
                    while process.poll() is None:
                        try:
                            process.wait(timeout=0.5)
                        except subprocess.TimeoutExpired:
                            self.raise_if_cancelled(args[0])
                            if time.perf_counter() - started > R2_COMMAND_SECONDS:
                                raise RuntimeError(f'R2 {args[0]} exceeded the 45-minute subprocess limit; release was not completed')
                except BaseException:
                    process.kill()
                    raise
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, command)
        finally:
            print(f'R2 {args[0]} elapsed: {time.perf_counter() - started:.2f}s', flush=True)

    def raise_if_cancelled(self, command):
        if self.cancelled is not None and self.cancelled.is_set():
            raise RuntimeError(f'R2 {command} cancelled: the publication failed')

    def remote(self, key):
        return f'charts:{self.bucket}/{key}'

    def upload_charts(self, source, key):
        # Application/gzip bytes are explicitly decompressed by the browser.
        self.run('copy', str(source), self.remote(key), '--include', '*.json.gz',
                 '--transfers', '16', '--metadata', '--metadata-set', 'content-type=application/gzip',
                 '--metadata-set', 'cache-control=public,max-age=31536000,immutable', '--immutable', '--checksum')
        self.run('check', str(source), self.remote(key), '--include', '*.json.gz', '--one-way', '--download', '--checkers', '16')
        self.run('copyto', str(source / 'index.json'), self.remote(key + '/index.json'), '--immutable', '--checksum')

    def cache_command(self, *args, data=None):
        return subprocess.run(['rclone', *args, '--s3-no-check-bucket', '--s3-no-head',
                               '--contimeout', '10s', '--timeout', '30s', '--retries', '2',
                               '--low-level-retries', '2'], env=self.env, check=True,
                              capture_output=True, input=data, timeout=120).stdout

    def load_inventory(self, previous):
        # This is an acceleration cache, not a prerequisite for publication.
        try:
            return inventory_names(self.cache_command('cat', self.remote(self.inventory)))
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError, UnicodeError) as error:
            print(f'R2 verification cache unavailable; checking current objects: {error}', flush=True)
        # A release published by the previous implementation may carry a receipt.
        digest = previous.get('verifiedObjectsSha256') if previous else None
        if digest and re.fullmatch(r'[a-f0-9]{64}', digest):
            try:
                return inventory_names(self.cache_command('cat', self.remote(f'verified-objects/{digest}.txt')), digest)
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError, UnicodeError):
                pass
        return set()

    def write_inventory(self, names):
        data = inventory_bytes(names)
        record = hashlib.sha256(data).hexdigest().encode('ascii') + b'\n' + data
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'current.txt'
            path.write_bytes(record)
            self.cache_command('copyto', str(path), self.remote(self.inventory), '--ignore-times')
        if self.cache_command('cat', self.remote(self.inventory)) != record:
            raise RuntimeError('R2 verification inventory read-back mismatch')

    def upload_objects(self, source, known_verified=()):
        """Upload and read back objects absent from the prior verified release."""
        remote = self.remote('objects')
        files = sorted(path.name for path in source.glob('*.json.gz'))
        verified = set(files).intersection(known_verified)
        pending = [name for name in files if name not in verified]
        print(f'R2 objects: {len(pending)} unverified of {len(files)} current', flush=True)
        if not pending:
            return files
        # R2 already holds years of immutable objects. A full lsf of that prefix
        # exceeded the five-minute timeout before the daily upload even began.
        # --files-from with --no-traverse addresses only unverified paths.
        # Immutable copy rejects conflicts; download check verifies their bytes.
        # Small objects are latency-bound, so 64 run at once. Each batch's check
        # runs while the next batch uploads; a batch counts as verified, and is
        # checkpointed, only once its own check has passed, in batch order.
        checkpointing = len(pending) > R2_VERIFY_BATCH_SIZE

        def settle(check, batch):
            nonlocal checkpointing
            check.result()
            verified.update(batch)
            if checkpointing:
                try:
                    self.write_inventory(verified)
                except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as error:
                    print(f'WARNING: R2 verification checkpoint not saved: {error}', flush=True)
                    checkpointing = False

        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=1) as checker:
            checking = None
            for start in range(0, len(pending), R2_VERIFY_BATCH_SIZE):
                batch = pending[start:start + R2_VERIFY_BATCH_SIZE]
                print(f'R2 verifying objects {start + 1}-{start + len(batch)} of {len(pending)}', flush=True)
                names = Path(folder) / f'objects-{start}.txt'
                names.write_text('\n'.join(batch) + '\n')
                try:
                    self.run('copy', str(source), remote, '--files-from', str(names), '--no-traverse',
                             '--transfers', '64', '--checkers', '64',
                             '--immutable', '--checksum', '--metadata', '--metadata-set', 'content-type=application/gzip',
                             '--metadata-set', 'cache-control=public,max-age=31536000,immutable')
                finally:
                    # A failed upload still keeps the previous batch's checkpoint for the retry.
                    if checking:
                        settle(*checking)
                        checking = None
                checking = (checker.submit(self.run, 'check', str(source), remote, '--files-from', str(names),
                                           '--no-traverse', '--one-way', '--download', '--checkers', '64'), batch)
            if checking:
                settle(*checking)
        return files

    def archive(self, previous, month):
        source = previous['chartObjectPrefix']
        target = f'monthly/{month}/{previous["chartRevision"]}/charts'
        self.run('copy', self.remote(source), self.remote(target), '--immutable', '--checksum')
        self.run('check', self.remote(source), self.remote(target), '--one-way', '--download', '--checkers', '16')
        archived = dict(previous, chartObjectPrefix=target,
                        chartUrlTemplate=f'{self.base_url}/{target}/{{symbol}}.json.gz')
        self.write_release(archived, f'monthly/{month}/{previous["chartRevision"]}/releases/{previous["revision"]}.json')
        return archived

    def upload_rotation(self, source):
        """Rotation history goes under daily/, where the bucket's lifecycle rule expires it after 90 days."""
        # Four small objects: use the bounded transport, not the bulk upload's 45-minute timeout.
        self.cache_command('copy', str(source), self.remote(ROTATION_PREFIX), '--include', '*.json.gz', '--immutable', '--checksum',
                 '--metadata', '--metadata-set', 'content-type=application/gzip')
        self.cache_command('check', str(source), self.remote(ROTATION_PREFIX), '--include', '*.json.gz', '--one-way', '--download', '--checkers', '4')

    def write_release(self, manifest, key):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'release.json'
            write_json(file, manifest)
            self.run('copyto', str(file), self.remote(key), '--immutable', '--checksum')


def start_object_upload(chart_root, output, session, store=None):
    """Validate charts once and, for R2 object releases, upload immutable objects in the background.

    Setting `store.cancelled` stops that upload, and the rclone command it is running.
    """
    started = time.perf_counter()
    revision = chart_revision(chart_root, session)
    print(f'Chart validation elapsed: {time.perf_counter() - started:.2f}s', flush=True)
    index = json.loads((chart_root / 'index.json').read_text()) if (chart_root / 'index.json').exists() else {}
    if index.get('schemaVersion') != 2:
        return revision, store, None, None
    if store is None and os.environ.get('EDL_CHART_STORAGE', 'local') == 'r2':
        store = R2Store()
    if not store:
        return revision, None, None, None
    previous_path = output / 'current.json'
    previous = json.loads(previous_path.read_text()) if previous_path.exists() else None
    if previous and previous['sessionDate'] > session:
        raise RuntimeError('Refusing to publish an older session over the current release')
    store.cancelled = threading.Event()

    def upload():
        started = time.perf_counter()
        try:
            return store.upload_objects(chart_root / 'objects', store.load_inventory(previous))
        finally:
            print(f'Background object upload elapsed: {time.perf_counter() - started:.2f}s', flush=True)
    executor = ThreadPoolExecutor(max_workers=1)
    return revision, store, executor, executor.submit(upload)


def complete_release(chart_root, output, manifest, store=None, *, validated_revision=None, uploaded_objects_future=None):
    """Failed uploads/archival leave the previous browser pointer intact."""
    if store is None and not charts_enabled():
        print('WARNING: R2 configuration missing (' + ', '.join(missing_r2_settings()) + '); publishing scanner data without charts.', flush=True)
        manifest = dict(manifest, schemaVersion=4)
        for key in ('chartRevision', 'chartUrlTemplate', 'chartObjectPrefix', 'dataIndexUrl', 'objectUrlTemplate', 'rotationHistoryObject', 'rotationUrlTemplate'):
            manifest.pop(key, None)
        write_json(output / 'revisions' / manifest['revision'] / 'release.json', manifest)
        write_json(output / 'current.json', manifest)
        return manifest
    index = json.loads((chart_root / 'index.json').read_text()) if (chart_root / 'index.json').exists() else {}
    if index.get('schemaVersion') == 2:
        return complete_object_release(
            chart_root, output, manifest, store,
            validated_revision=validated_revision, uploaded_objects_future=uploaded_objects_future,
        )
    revision = validated_revision or chart_revision(chart_root, manifest['sessionDate'])
    manifest = dict(manifest, schemaVersion=6, chartRevision=revision)
    manifest.pop('rotationHistoryObject', None)  # Legacy chart releases publish no rotation history.
    existing_release = output / 'revisions' / manifest['revision'] / 'release.json'
    if existing_release.exists():
        existing = json.loads(existing_release.read_text())
        if existing.get('sessionDate') != manifest['sessionDate'] or existing.get('chartRevision') != revision:
            raise RuntimeError('Scanner revision already binds different chart data')
        if existing.get('publishedAt'):
            manifest['publishedAt'] = existing['publishedAt']
    if store is None and os.environ.get('EDL_CHART_STORAGE', 'local') == 'r2':
        store = R2Store()
    if store:
        previous_path = output / 'current.json'
        previous = json.loads(previous_path.read_text()) if previous_path.exists() else None
        if previous and previous['sessionDate'] > manifest['sessionDate']:
            raise RuntimeError('Refusing to publish an older session over the current release')
        if previous and previous['sessionDate'][:7] < manifest['sessionDate'][:7]:
            if previous.get('chartObjectPrefix'):
                archived = store.archive(previous, previous['sessionDate'][:7])
                write_json(output / 'revisions' / previous['revision'] / 'release.json', archived)
        # Stable across fresh runners retrying after upload but before the Git commit.
        manifest['publishedAt'] = manifest['sessionDate'] + 'T00:00:00Z'
        key = f'daily/{manifest["sessionDate"]}/{revision}/charts'
        manifest.update(chartObjectPrefix=key, chartUrlTemplate=f'{store.base_url}/{key}/{{symbol}}.json.gz')
        store.upload_charts(chart_root, key)
        # Release metadata is independent of chart revision: scanner corrections
        # can reuse identical chart bytes while receiving a new scanner revision.
        store.write_release(manifest, f'daily/{manifest["sessionDate"]}/{revision}/releases/{manifest["revision"]}.json')
    else:
        # Local development uses an ignored chart cache, outside Git revisions.
        destination = output / 'charts' / revision
        if not destination.exists():
            with tempfile.TemporaryDirectory(dir=output) as folder:
                incoming = Path(folder) / 'charts'
                shutil.copytree(chart_root, incoming)
                destination.parent.mkdir(parents=True, exist_ok=True)
                incoming.replace(destination)
        manifest['chartUrlTemplate'] = f'/data/charts/{revision}/{{symbol}}.json.gz'
    write_json(output / 'revisions' / manifest['revision'] / 'release.json', manifest)
    write_json(output / 'current.json', manifest)
    return manifest


def complete_object_release(chart_root, output, manifest, store=None, *, validated_revision=None, uploaded_objects_future=None):
    if validated_revision is None:
        started = time.perf_counter()
        revision = chart_revision(chart_root, manifest['sessionDate'])
        print(f'Chart validation elapsed: {time.perf_counter() - started:.2f}s', flush=True)
    else:
        revision = validated_revision
    index = json.loads((chart_root / 'index.json').read_text())
    previous_path = output / 'current.json'
    previous = json.loads(previous_path.read_text()) if previous_path.exists() else None
    if previous and previous['sessionDate'] > manifest['sessionDate']:
        raise RuntimeError('Refusing to publish an older session over the current release')
    manifest = dict(manifest, schemaVersion=7, chartRevision=revision)
    manifest.pop('verifiedObjectsSha256', None)
    existing_path = output / 'revisions' / manifest['revision'] / 'release.json'
    existing = None
    if existing_path.exists():
        existing = json.loads(existing_path.read_text())
        if existing.get('chartRevision') != revision:
            raise RuntimeError('Scanner revision already binds different chart data')
        if existing.get('publishedAt'):
            manifest['publishedAt'] = existing['publishedAt']
        if existing.get('verifiedObjectsSha256'):
            manifest['verifiedObjectsSha256'] = existing['verifiedObjectsSha256']
        # A retry cannot change the optional feature binding of an immutable release.
        for key in ('rotationHistoryObject', 'rotationUrlTemplate'):
            manifest.pop(key, None)
            if key in existing:
                manifest[key] = existing[key]
    if store is None and os.environ.get('EDL_CHART_STORAGE', 'local') == 'r2':
        store = R2Store()
    started = time.perf_counter()
    archives = prepare_archives(chart_root) if env_bool('EDL_FILING_BACKUPS', True) else {}
    print(f'Archive preparation elapsed: {time.perf_counter() - started:.2f}s', flush=True)
    index = dict(index, archives=archives)
    if archives:
        index['archivesAsOf'] = (filing_lookup(chart_root, index) or {}).get('publishedAt', manifest['sessionDate'])
    if store:
        base = store.base_url
        started = time.perf_counter()
        if uploaded_objects_future is not None:
            files = uploaded_objects_future.result()
            if archives:
                files = store.upload_objects(chart_root / 'objects', files)
        else:
            verified = store.load_inventory(previous)
            files = store.upload_objects(chart_root / 'objects', verified)
        rotation = chart_root / 'rotation'
        if existing is None and manifest.get('rotationHistoryObject'):
            try:
                if not rotation.is_dir():
                    raise OSError('Missing rotation objects')
                store.upload_rotation(rotation)
                manifest['rotationUrlTemplate'] = f'{base}/{ROTATION_PREFIX}/{{hash}}.json.gz'
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as error:
                print(f'WARNING: rotation upload unavailable; publishing scanner without rotation: {error}', flush=True)
                manifest.pop('rotationHistoryObject', None)
                manifest.pop('rotationUrlTemplate', None)
        label = 'Object upload and verification' if uploaded_objects_future is None else 'Remaining object upload'
        print(f'{label} elapsed: {time.perf_counter() - started:.2f}s', flush=True)
        manifest['publishedAt'] = manifest['sessionDate'] + 'T00:00:00Z'
        manifest['dataIndexUrl'] = f"{base}/releases/{manifest['revision']}/index.json"
        manifest['objectUrlTemplate'] = f'{base}/objects/{{hash}}.json.gz'
        # Write references only after every object was uploaded and verified.
        store.write_release(index, f"releases/{manifest['revision']}/index.json")
        store.write_release(manifest, f"releases/{manifest['revision']}/release.json")
        try:
            store.write_inventory(files)
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, RuntimeError) as error:
            print(f'WARNING: R2 verification cache not saved: {error}', flush=True)
    else:
        destination = output / 'objects'
        destination.mkdir(exist_ok=True, parents=True)
        for file in (chart_root / 'objects').glob('*.json.gz'):
            target = destination / file.name
            if target.exists():
                if file_digest(target) != file.stem.removesuffix('.json'):
                    raise RuntimeError('Local immutable object content mismatch')
            else:
                shutil.copyfile(file, target)
        manifest['dataIndexUrl'] = f"/data/revisions/{manifest['revision']}/data-index.json"
        manifest['objectUrlTemplate'] = '/data/objects/{hash}.json.gz'
        rotation = chart_root / 'rotation'
        if existing is None and manifest.get('rotationHistoryObject'):
            try:
                if not rotation.is_dir():
                    raise OSError('Missing rotation objects')
                (output / 'rotation').mkdir(exist_ok=True)
                for file in rotation.glob('*.json.gz'):
                    shutil.copyfile(file, output / 'rotation' / file.name)
                manifest['rotationUrlTemplate'] = '/data/rotation/{hash}.json.gz'
            except OSError as error:
                print(f'WARNING: local rotation unavailable; publishing scanner without rotation: {error}', flush=True)
                manifest.pop('rotationHistoryObject', None)
                manifest.pop('rotationUrlTemplate', None)
    write_json(output / 'revisions' / manifest['revision'] / 'data-index.json', index)
    write_json(existing_path, manifest)
    write_json(output / 'current.json', manifest)
    return manifest
