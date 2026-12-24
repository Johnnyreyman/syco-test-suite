"""Temporary read-only search worker and unprivileged, verified backup writer."""
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess as sp
import sys
import tempfile
from pathlib import Path


MOUNTS = {'ntfs': ('ntfs-3g', 'norecover'), 'exfat': ('exfat', ''), 'vfat': ('vfat', ''),
          'ext2': ('ext2', ''), 'ext3': ('ext4', 'noload'), 'ext4': ('ext4', 'noload'),
          'xfs': ('xfs', 'norecovery')}
LIMIT = 1000


def volumes():
    fields = 'NAME,PATH,TYPE,MODEL,SERIAL,SIZE,FSTYPE,UUID,MOUNTPOINTS'
    data = json.loads(sp.check_output(['lsblk', '-Jb', '-o', fields], text=True))
    result = []
    for disk in data['blockdevices']:
        if disk['type'] != 'disk':
            continue
        children = disk.get('children', [])
        # Skip active disks, including Ventoy, swap, LVM and unlocked containers.
        if any(d.get('children') or any(d.get('mountpoints') or []) for d in children) or any(disk.get('mountpoints') or []):
            continue
        for part in children or [disk]:
            if part['type'] not in ('disk', 'part') or part['fstype'] not in MOUNTS:
                continue
            result.append(dict(path=part['path'], disk=disk['path'], serial=disk['serial'],
                               model=disk['model'], size=part['size'], uuid=part['uuid'], fs=part['fstype']))
    return result


def patterns(text):
    items = [s.strip().casefold() for s in text.split(';') if s.strip()]
    if not 1 <= len(items) <= 12 or any(len(s) > 200 or '/' in s or '\x00' in s or '\n' in s for s in items):
        raise ValueError('Use up to 12 filename patterns separated by semicolons, without folder paths.')
    return [s if '*' in s or '?' in s else '*' + s + '*' for s in items]


def ai_command(description):
    prompt = ('Convert this file search request into up to 12 case-insensitive filename globs. '
              'Only filenames, no paths, no tools or shell commands. Respond with exactly one line like '
              'SYCO_PATTERNS: *invoice*.pdf;*invoice*.docx\nRequest: ' + json.dumps(description))
    return ['/usr/local/bin/opencode', '--standalone', 'run', prompt]


def ai_patterns(text):
    clean = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text)
    match = re.search(r'(?m)^\s*SYCO_PATTERNS:[ \t]*([^\r\n]+)', clean)
    if not match:
        raise ValueError('No filename patterns returned. Check OpenCode sign-in or enter a pattern manually.')
    return '; '.join(patterns(match[1]))


def search(root, globs):
    matches = []
    errors = []
    def skipped(_):
        errors.append(1)
    for folder, dirs, files in os.walk(root, onerror=skipped, followlinks=False):
        for name in files:
            if not any(fnmatch.fnmatchcase(name.casefold(), g) for g in globs):
                continue
            p = Path(folder, name)
            try:
                info = p.lstat()
            except OSError as err:
                skipped(err)
                continue
            if stat.S_ISREG(info.st_mode):
                matches.append((str(p.relative_to(root)), info.st_size))
                if len(matches) == LIMIT:
                    return matches, len(errors)
    return matches, len(errors)


def send(obj):
    print(json.dumps(obj), flush=True)


def serve(root, globs):
    matches, skipped = search(root, globs)
    send({'matches': matches, 'skipped': skipped})
    line = sys.stdin.readline()
    if not line:
        return
    for index in json.loads(line):
        # The GUI requests indices, never arbitrary paths for the privileged reader.
        name, size = matches[index]
        path = root / name
        if path.resolve(strict=True) != path:
            raise ValueError('Source path changed during search.')
        with path.open('rb') as src:
            if os.fstat(src.fileno()).st_size != size:
                raise ValueError('Source size changed during search.')
            send({'index': index})
            remaining = size
            while remaining:
                chunk = src.read(min(remaining, 1024**2))
                if not chunk:
                    raise OSError('Short read on source disk.')
                sys.stdout.buffer.write(chunk)
                remaining -= len(chunk)
            sys.stdout.buffer.flush()


def worker():
    # unshare --mount makes the mount invisible to desktop automounters and
    # unrelated processes. Never run this entry point in the system namespace.
    if os.stat('/proc/self/ns/mnt').st_ino == os.stat('/proc/1/ns/mnt').st_ino:
        raise ValueError('A private mount namespace is required.')
    request = json.loads(sys.stdin.readline())
    volume = request['volume']
    if volume not in volumes():
        raise ValueError('Drive changed or is now mounted. Refresh and select it again.')
    driver, extra = MOUNTS[volume['fs']]
    opts = 'ro,nosuid,nodev,noexec' + (',' + extra if extra else '')
    root = Path(tempfile.mkdtemp(prefix='syco-read-', dir='/run'))
    try:
        sp.run(['mount', '-t', driver, '-o', opts, volume['path'], str(root)], check=True,
               stdin=sp.DEVNULL, stdout=sp.DEVNULL)
        if not os.path.ismount(root) or not os.statvfs(root).f_flag & os.ST_RDONLY:
            raise ValueError('Unable to confirm read-only mount.')
        serve(root, patterns(request['query']))
    finally:
        if os.path.ismount(root):
            sp.run(['umount', '--', str(root)], check=True, stdin=sp.DEVNULL, stdout=sp.DEVNULL)
        root.rmdir()


def destination(volume, folder, size):
    from syco_recovery import storage
    folder = Path(folder).resolve(strict=True)
    fs = storage(folder)
    source = fs['source'].split('[')[0]
    parents = sp.check_output(['lsblk', '-snrpo', 'PATH,TYPE', source], text=True)
    disks = {line.split()[0] for line in parents.splitlines() if line.endswith(' disk')}
    if not disks or volume['disk'] in disks:
        raise ValueError('Choose a backup folder on a different physical drive.')
    if shutil.disk_usage(folder).free < size:
        raise ValueError('Not enough free space for the selected files.')
    return Path(tempfile.mkdtemp(prefix='SyCo-backup-', dir=folder))


def receive(stream, folder, name, size, cancelled):
    rel = Path(name)
    if rel.is_absolute() or '..' in rel.parts or not rel.name:
        raise ValueError('Invalid source file path.')
    target = folder / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    # Never replace a previous file, including names colliding on FAT/NTFS.
    with target.open('xb') as output:
        try:
            remaining = size
            while remaining:
                if cancelled():
                    raise InterruptedError('Backup cancelled.')
                chunk = stream.read(min(1024**2, remaining))
                if not chunk:
                    raise OSError('Source read failed or drive disconnected.')
                output.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            output.flush()
            os.fsync(output.fileno())
            with target.open('rb') as saved:
                verified = hashlib.sha256()
                while block := saved.read(1024**2):
                    if cancelled():
                        raise InterruptedError('Backup cancelled.')
                    verified.update(block)
            if digest.digest() != verified.digest():
                raise OSError('Backup failed SHA-256 verification.')
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    return digest.hexdigest()


if __name__ == '__main__':
    def stop(*_):
        raise SystemExit(130)
    signal.signal(signal.SIGTERM, stop)
    try:
        worker()
    except (ValueError, OSError, sp.SubprocessError) as err:
        print(err, file=sys.stderr)
        sys.exit(1)
