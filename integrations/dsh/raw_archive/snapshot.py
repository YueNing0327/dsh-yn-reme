"""Explicit single-snapshot operations for the desktop. No watches, imports of ReMe, or online I/O."""

from pathlib import Path
import json
import os
import stat
import subprocess

from . import vault

OWNER = ('local', 'snapshot', 1)
LOG = 'session.v4.jsonl.zstd'
MAX_FILE = 64 * 1024 * 1024


class NotProjectable(ValueError):
    """The original is independent of the optional, current-view-only reader."""


def local(path, *, existing=True, output=False):
    """Require ordinary, local, unlinked paths under a trusted stable parent."""
    path = Path(path).absolute()
    if '..' in path.parts or str(path).startswith(('//', '\\\\')):
        raise ValueError('local path required')
    for p in [path, *path.parents]:
        if output and p.name.casefold() == '.dsh':
            raise ValueError('never write to the live desktop tree')
        if p == path and not existing:
            if os.path.lexists(p):
                raise FileExistsError('destination already exists')
            continue
        info = p.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('links are not supported')
        expected = stat.S_ISREG if p == path else stat.S_ISDIR
        if not expected(info.st_mode):
            raise ValueError('unexpected file type')
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError('aliased directory')
    return path


def _stable(path):
    before = path.stat()
    if not 0 < before.st_size <= MAX_FILE:
        raise ValueError('snapshot must be between 1 byte and 64 MiB')
    with path.open('rb') as src:
        data = src.read(MAX_FILE + 1)
    after = path.stat()
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or len(data) != before.st_size):
        raise ValueError('input is changing')
    return data


def save(source, destination):
    """Commit bytes before parsing any messages. Selection is explicit, never recursive."""
    path = local(source)
    if path.name not in (LOG, 'conversation.json'):
        raise ValueError('select a V4 log or a conversation.json fixture')
    target = local(destination, existing=False, output=True)
    if not target.name.lower().endswith('.w11.db'):
        raise ValueError('use a new .w11.db archive')
    for suffix in ('-wal', '-shm', '-journal'):
        if os.path.lexists(str(target) + suffix):
            raise FileExistsError('unexpected SQLite companion file')
    data = _stable(path)
    if _stable(path) != data:
        raise ValueError('wait for the source to stop changing')
    # Reserve the name exclusively. A failed operation never replaces an older backup.
    fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    os.close(fd)
    local(target, output=True)
    vault.archive(target, *OWNER, {path.name: data})
    if vault.restore(target, *OWNER) != {path.name: data}:
        raise vault.CorruptPackage('archive readback mismatch')
    return verify(target)


def _db(path):
    p = local(path, output=True)
    if not p.name.lower().endswith('.w11.db') or p.stat().st_size > MAX_FILE * 2:
        raise ValueError('expected a local W11 snapshot')
    return p


def verify(archive):
    info = vault.manifest(_db(archive), *OWNER)
    if len(info['files']) != 1 or info['files'][0]['path'] not in (LOG, 'conversation.json'):
        raise ValueError('not a single-file desktop snapshot')
    return info['files'][0]


def restore(archive, target):
    folder = local(target, existing=False, output=True)
    expected = verify(archive)
    vault.export(_db(archive), *OWNER, folder)
    import hashlib

    if hashlib.sha256((folder / expected['path']).read_bytes()).hexdigest() != expected['sha256']:
        raise vault.CorruptPackage('export mismatch')
    return expected


def _v4(data, runtime):
    # The installation paths are supplied by our trusted local launcher, never by the snapshot.
    if not runtime:
        raise NotProjectable('no compatible local V4 reader configured')
    node, asar = (local(k) for k in runtime)
    script = Path(__file__).with_name('project_v4.mjs').resolve(strict=True)
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR') if k in os.environ}
    args = [str(node), '--permission', '--no-addons', '--max-old-space-size=384',
            '--allow-fs-read=' + str(script), '--allow-fs-read=' + str(asar), str(script), str(asar)]
    try:
        child = subprocess.run(args, input=data, capture_output=True, timeout=30, env=env,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if child.returncode:
            raise NotProjectable('version drift or incomplete log; bytes still recoverable')
        return json.loads(child.stdout)['turns']
    except (OSError, KeyError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise NotProjectable('cannot verify current surface') from exc


def _document(files, runtime):
    if list(files) == [LOG]:
        turns = _v4(files[LOG], runtime)
    else:
        turns = json.loads(files['conversation.json'])['turns']
    if not isinstance(turns, list) or not all(
        isinstance(m, dict) and all(type(m.get(k)) is str for k in ('id', 'role', 'text')) and m['id'] for m in turns
    ) or len({m['id'] for m in turns}) != len(turns):
        raise NotProjectable('invalid message projection')
    return dict(id=OWNER[1], turns=turns)


def lookup(archive, query, *, runtime=None, features=False):
    """A one-shot, local file-owner search, never a broker for another principal."""
    if not query.strip():
        return []
    from .host import identity
    from .reader import SearchHost

    db = _db(archive)
    verify(db)
    host = SearchHost(db, *OWNER[:2], enabled=True, project=lambda files: _document(files, runtime))
    host.select(1, identity(vault.restore(db, *OWNER)))
    key = host.issue(*OWNER, 'search', approved=True)
    try:
        return host.lookup(key, query, mode='features' if features else 'base', limit=3, chars=360)
    finally:
        host.end_access()
