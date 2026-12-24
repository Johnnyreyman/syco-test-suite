"""Image-first recovery for the SyCo live desktop."""
import hashlib
import json
import os
import shutil
import stat
import subprocess as sp
import tempfile
from pathlib import Path


def devices():
    fields = 'NAME,PATH,TYPE,SIZE,MODEL,SERIAL,WWN,MOUNTPOINTS,MAJ:MIN'
    data = sp.check_output(['lsblk', '-Jb', '-o', fields], text=True)
    return [d for d in json.loads(data)['blockdevices'] if d['type'] == 'disk' and d['size']]


def tree(disk):
    yield disk
    for child in disk.get('children', []):
        yield from tree(child)


def mounted(disk):
    return any(any(node.get('mountpoints') or []) for node in tree(disk))


def identity(disk):
    # Do not depend on a /dev/sdX letter surviving a reboot.
    fields = [disk.get(k) for k in ('wwn', 'serial', 'model', 'size')]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def storage(folder):
    raw = sp.check_output(['findmnt', '-J', '-o', 'SOURCE,FSTYPE,OPTIONS', '-T', str(folder)], text=True)
    fs = json.loads(raw)['filesystems'][0]
    if not fs['source'].startswith('/dev/') or fs['source'].startswith('/dev/loop'):
        raise ValueError('Choose a mounted storage drive, not the live desktop or a RAM folder.')
    if 'ro' in fs['options'].split(',') or not os.access(folder, os.W_OK):
        raise ValueError('The destination is not writable. Mount a healthy drive in Files.')
    return fs


def regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f'Expected a regular file without links: {path.name}')
    return info


def prepare(disk, folder, resume=False, retry=False):
    folder = Path(folder).resolve(strict=True)
    current = next((d for d in devices() if d['path'] == disk['path']), None)
    if not current or identity(current) != identity(disk) or mounted(current):
        raise ValueError('Source changed or is mounted. Unmount its volumes and select it again.')
    fs = storage(folder)
    source = fs['source'].split('[')[0]
    if os.path.realpath(source) in {n['path'] for n in tree(current)}:
        raise ValueError('Use a different physical drive for the image.')
    if fs['fstype'] in ('vfat', 'msdos') and disk['size'] >= 2**32:
        raise ValueError('FAT32 cannot store this image. Use exFAT, NTFS or ext4.')
    size = disk['size']
    if resume:
        marker = folder / 'source.json'
        regular(marker)
        if not (disk.get('wwn') or disk.get('serial')):
            raise ValueError('No hardware identifier available to verify the source for resume.')
        if json.loads(marker.read_text()) != identity(disk):
            raise ValueError('The selected disk does not match this recovery folder.')
        info = regular(folder / 'disk.img')
        regular(folder / 'disk.map')
        if info.st_size > size:
            raise ValueError('The existing image is larger than the source.')
        size -= min(size, info.st_blocks * 512)
    elif retry:
        raise ValueError('Retry requires an existing recovery folder.')
    if shutil.disk_usage(folder).free < size + 16 * 1024**2:
        raise ValueError(f'Insufficient free space. Allow {size / 1024**3:.2f} GiB plus room for the map.')
    if not resume:
        folder = Path(tempfile.mkdtemp(prefix='SyCo-rescue-', dir=folder))
        (folder / 'source.json').write_text(json.dumps(identity(disk)))
    image, log = folder / 'disk.img', folder / 'disk.map'
    # Only the case directory is writable. Hide other devices from the copier.
    cmd = ['sudo', '-n', 'bwrap', '--ro-bind', '/', '/', '--dev', '/dev',
           '--dev-bind', disk['path'], '/dev/source', '--bind', str(folder), '/mnt',
           '--chdir', '/mnt', '--', 'ddrescue', '--mapfile-interval=5']
    if resume:
        cmd.append('--check-input-size')
    cmd += ['--retry-passes=1' if retry else '--no-scrape', '--', '/dev/source', image.name, log.name]
    return cmd, log


def complete(log, expected_size):
    # A finished map may describe only a partial input, e.g. after a short read.
    return (regular(log.with_suffix('.img')).st_size == expected_size
            and sp.call(['ddrescuelog', '--done-status', '--', str(log)]) == 0)


def surface_scan(disk):
    # Read-only bad-sector scan; sandboxed so only the selected disk is visible.
    current = next((d for d in devices() if d['path'] == disk['path']), None)
    if not current or identity(current) != identity(disk) or mounted(current):
        raise ValueError('Source changed or is mounted. Unmount its volumes and select it again.')
    return ['sudo', '-n', 'bwrap', '--ro-bind', '/', '/',
            '--dev-bind', disk['path'], '/dev/source', '--',
            'badblocks', '-sv', '-c', '64', '/dev/source']


def ntfs_offset(image):
    # Byte offset of the first NTFS partition in a whole-disk image (0 for a partition image).
    res = sp.run(['sfdisk', '-J', '--', str(image)], capture_output=True, text=True)
    if res.returncode:
        return 0
    table = json.loads(res.stdout)['partitiontable']
    sector = int(table.get('sectorsize', 512))
    for part in table.get('partitions', []):
        if str(part.get('type', '')).lower() == '7':
            return int(part['start']) * sector
    return 0


def bad_file_report(image, logfile, destination, filesystem='ntfs'):
    # ddrutility maps ddrescue's bad sectors to affected files on a RECOVERED copy.
    if filesystem not in ('ntfs', 'other'):
        raise ValueError('Unknown filesystem mode.')
    image = Path(image).resolve(strict=True)
    if not image.is_file() or not image.stat().st_size:
        raise ValueError('Select the recovered raw image file, not the failing disk.')
    logfile = Path(logfile).resolve(strict=True)
    if not logfile.is_file() or not logfile.stat().st_size:
        raise ValueError('Select the disk.map file from the same recovery folder.')
    destination = Path(destination).resolve(strict=True)
    storage(destination)
    output = Path(tempfile.mkdtemp(prefix='SyCo-badfiles-', dir=destination))
    if filesystem == 'ntfs':
        offset = ntfs_offset(image)
        cmd = ['ddru_ntfsfindbad', '-V', '-i', str(offset), str(image), str(logfile)]
    else:
        cmd = ['ddru_findbad', str(image), str(logfile), '-q', '-o', 'results']
    wrapped = ['xfce4-terminal', '--disable-server', '--hold', '--title', 'SyCo · files in bad sectors',
               '--execute', 'sudo', '-n', 'bwrap', '--ro-bind', '/', '/', '--dev', '/dev',
               '--bind', str(output), '/mnt', '--chdir', '/mnt', '--'] + cmd
    return wrapped, output


def recovery_terminal(tool, image, destination):
    if tool not in ('testdisk', 'photorec'):
        raise ValueError('Unknown recovery tool.')
    image = Path(image).resolve(strict=True)
    if not image.is_file() or not image.stat().st_size:
        raise ValueError('Select a non-empty raw disk image.')
    destination = Path(destination).resolve(strict=True)
    storage(destination)
    output = Path(tempfile.mkdtemp(prefix=f'SyCo-{tool}-', dir=destination))
    # Expose only the image and a fresh output directory, never a real disk.
    cmd = ['xfce4-terminal', '--disable-server', '--hold', '--title', f'SyCo · {tool}',
           '--execute', 'sudo', '-n', 'bwrap', '--ro-bind', '/', '/', '--dev', '/dev',
           '--unshare-pid', '--proc', '/proc', '--tmpfs', '/tmp', '--ro-bind', str(image), '/tmp/disk.img',
           '--bind', str(output), '/mnt', '--chdir', '/mnt',
           '--', tool]
    if tool == 'photorec':
        cmd += ['/d', '/mnt/recovered']
    return cmd + ['/tmp/disk.img'], output
