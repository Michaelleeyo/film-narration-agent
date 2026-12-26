"""Reuse SHA-256 for unchanged, read-only network media, not for ordinary files.

The cache is an efficiency aid, not protection against an adversary who can
alter content while preserving all filesystem metadata. ``force=True`` always
reads the entire file. The caller remains responsible for using the NAS read-only.
"""
import hashlib
import json
import os
from pathlib import Path
import uuid

ROOT = Path(__file__).resolve().parent.parent
MIN_BYTES = 512 * 1024 * 1024


def identity(path):
    path = Path(path).resolve()
    stat = path.stat()
    if not path.is_file():
        raise ValueError('媒体身份缓存仅支持普通文件')
    return {'path': os.path.normcase(str(path)), 'size': stat.st_size,
            'mtime_ns': stat.st_mtime_ns, 'ctime_ns': stat.st_ctime_ns,
            'device': stat.st_dev, 'inode': stat.st_ino}


def sha256(path, *, force=False, cache_root=None, minimum=MIN_BYTES, allow_local=False):
    path = Path(path).resolve()
    network = str(path).startswith('\\\\')
    if not (network or allow_local):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    before = identity(path)
    if before['size'] < minimum:
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    cache = Path(cache_root) if cache_root is not None else ROOT / 'work' / '.source-digest-cache'
    key = hashlib.sha256(json.dumps(before, ensure_ascii=False, sort_keys=True).encode('utf8')).hexdigest()
    record = cache / (key + '.json')
    if not force:
        try:
            data = json.loads(record.read_text(encoding='utf8'))
            value = data.get('sha256', '')
            if data.get('identity') == before and len(value) == 64 and all(c in '0123456789abcdef' for c in value):
                if identity(path) != before:
                    raise ValueError('媒体身份在读取缓存期间发生变化')
                return value
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    with path.open('rb') as stream:
        value = hashlib.file_digest(stream, 'sha256').hexdigest()
    if identity(path) != before:
        raise ValueError('媒体在哈希计算期间发生变化')
    try:
        cache.mkdir(parents=True, exist_ok=True)
        tmp = record.with_name(record.name + '.' + uuid.uuid4().hex + '.tmp')
        tmp.write_text(json.dumps({'identity': before, 'sha256': value}, ensure_ascii=False), encoding='utf8')
        os.replace(tmp, record)
    except OSError:
        pass  # A full digest remains valid even if the optional cache cannot be written.
    return value
