"""Lossless, bounded batches of already verified ZIPs in the archive directory."""
from contextlib import closing
import hashlib
import io
import json
import lzma
import re
import sqlite3

BATCH_FILES = 96
BATCH_BYTES = 8 * 1024 * 1024
PACK_NAME = 'packed-archives.sqlite'


def unpack(data, length):
    if not 0 < length <= BATCH_BYTES:
        raise ValueError('evidence_pack_invalid')
    decoder = lzma.LZMADecompressor(memlimit=64 * 1024 * 1024)
    try:
        raw = decoder.decompress(data, max_length=length + 1)
    except lzma.LZMAError:
        # A corrupt or truncated pack is a caller error, not an unhandled decoder crash:
        # every caller only ever catches ValueError('evidence_pack_invalid').
        raise ValueError('evidence_pack_invalid') from None
    if len(raw) != length or not decoder.eof or decoder.unused_data:
        raise ValueError('evidence_pack_invalid')
    return raw


def member(raw, offset, receipt):
    size = receipt['archive_bytes']
    value = raw[offset:offset + size]
    if offset < 0 or len(value) != size or hashlib.sha256(value).hexdigest() != receipt['archive_sha256']:
        raise ValueError('evidence_archive_invalid')
    return value


def read_packed(folder, receipt):
    path = folder / PACK_NAME
    if path.is_symlink() or not path.is_file():
        raise ValueError('evidence_archive_unavailable')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        row = db.execute('SELECT bytes, raw_length, offset FROM members JOIN packs ON packs.id=members.pack_id WHERE members.id=?',
                         (receipt['id'],)).fetchone()
    if row is None:
        raise ValueError('evidence_archive_unavailable')
    return member(unpack(row[0], row[1]), row[2], receipt)


def consolidate(capacity):
    """Caller holds the existing archive lock. Commit and reread before retiring duplicates."""
    folder = capacity.archives
    files = sorted((p for p in folder.glob('*.zip') if re.fullmatch(r'[a-f0-9]{32}', p.stem)),
                   key=lambda p: p.stat().st_mtime_ns)
    if len(files) < BATCH_FILES:
        return 0
    path = folder / PACK_NAME
    if path.is_symlink():
        raise ValueError('evidence_directory_rejected')
    with closing(sqlite3.connect(path)) as db:
        db.executescript('CREATE TABLE IF NOT EXISTS packs(id INTEGER PRIMARY KEY, bytes BLOB NOT NULL, raw_length INTEGER NOT NULL);'
                         'CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, pack_id INTEGER NOT NULL, offset INTEGER NOT NULL);')
        checked = []
        offsets = []
        new = bytearray()
        with capacity.core.db() as ledger:
            for file in files:
                if len(checked) >= BATCH_FILES:
                    break
                row = ledger.execute("SELECT document FROM collection_archives WHERE id=? AND status='ready'", (file.stem,)).fetchone()
                if not row or file.is_symlink():
                    continue
                receipt = json.loads(row[0])
                size = file.stat().st_size
                if size > BATCH_BYTES or size != receipt['archive_bytes']:
                    continue
                if len(new) + size > BATCH_BYTES:
                    continue
                data = member(file.read_bytes(), 0, receipt)
                if not db.execute('SELECT 1 FROM members WHERE id=?', (file.stem,)).fetchone():
                    capacity.verify_path(io.BytesIO(data), receipt['manifest_sha256'])
                    offsets.append((file.stem, len(new)))
                    new.extend(data)
                checked.append((file, receipt))
        if new:
            compressed = lzma.compress(new, preset=3)
            if len(compressed) >= len(new):
                return 0
            with db:
                pack = db.execute('INSERT INTO packs(bytes,raw_length) VALUES (?,?)', (compressed, len(new))).lastrowid
                db.executemany('INSERT INTO members(id,pack_id,offset) VALUES (?,?,?)',
                               [(name, pack, offset) for name, offset in offsets])
        # Reopen the committed payload. A crash between unlinks leaves readable duplicates.
        last_pack = raw = None
        for file, receipt in checked:
            pack, offset = db.execute('SELECT pack_id,offset FROM members WHERE id=?', (file.stem,)).fetchone()
            if pack != last_pack:
                data, length = db.execute('SELECT bytes,raw_length FROM packs WHERE id=?', (pack,)).fetchone()
                raw = unpack(data, length)
                last_pack = pack
            if member(raw, offset, receipt) != file.read_bytes():
                raise ValueError('evidence_changed_during_archive')
        for file, _ in checked:
            file.unlink()
        return len(checked)
