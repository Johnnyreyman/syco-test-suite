#!/usr/bin/python3
import json
import os
import re
import signal
import socket
import subprocess as sp
import threading
from datetime import datetime
from pathlib import Path
from urllib import error, request

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import GLib, Gtk
import syco_recovery as recovery
from syco_backup_ui import BackupDialog

ROOT = ['sudo', '-n']


def row():
    return Gtk.Box(spacing=8)


def column():
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=12)


def button(text, action):
    b = Gtk.Button(label=text)
    b.connect('clicked', lambda _: action())
    return b


class SyCoTestSuite(Gtk.Window):
    def __init__(self):
        super().__init__(title='SyCo Test Suite  •  LCOS Live')
        self.set_default_size(790, 555)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name('utilities-system-monitor')
        self.connect('delete-event', self.close_request)
        self.connect('destroy', Gtk.main_quit)
        self.job = None
        frame = column()
        self.add(frame)
        bar = row()
        title = Gtk.Label()
        title.set_markup('<span size="x-large"><b>SyCo Test Suite</b></span>    /    Hardware &amp; security')
        bar.add(title)
        bar.pack_end(button('Save report…', self.save), False, False, 0)
        bar.pack_end(button('Send to computer…', self.send_report), False, False, 0)
        frame.add(bar)
        self.tabs = Gtk.Notebook()
        frame.add(self.tabs)
        hw = self.tab('Diagnostics')
        hw.add(Gtk.Label(label='Run one test at a time. Open Temperatures before applying load.', xalign=0))
        tests = [
            ('System report', ['inxi', '-c', '0', '-Fxxxz']),
            ('Drives & partitions', ['lsblk', '-o', 'NAME,SIZE,MODEL,FSTYPE,RO,MOUNTPOINTS']),
            ('SMART health', ROOT + ['/usr/local/bin/syco-test-suite-smart']),
            ('PCI devices', ['lspci', '-nnk']),
            ('USB devices', ['lsusb', '-t']),
            ('Network links', ['ip', '-br', 'addr']),
            ('CPU load · 60 s', ['stress-ng', '--cpu', '0', '--verify', '--timeout', '60s', '--metrics-brief']),
            ('RAM · 256 MiB', ROOT + ['memtester', '256M', '1']),
            ('GPU · glmark2', ['glmark2']),
            ('OpenGL info', ['glxinfo', '-B']),
            ('Vulkan info', ['vulkaninfo', '--summary']),
            ('Stereo test', ['speaker-test', '-c', '2', '-t', 'wav', '-l', '1']),
        ]
        grid = Gtk.Grid(column_homogeneous=True, row_spacing=6, column_spacing=6)
        for i, (name, cmd) in enumerate(tests):
            action = lambda n=name, c=cmd: self.run(n, c)
            grid.attach(button(name, action), i % 4, i // 4, 1, 1)
        hw.add(grid)
        av = self.tab('ClamAV scanner')
        av.add(Gtk.Label(label='Update signatures when online. Scans report detections without changing files.', xalign=0))
        self.version = Gtk.Label(xalign=0)
        av.add(self.version)
        self.refresh()
        actions = row()
        actions.add(button('Update signatures', lambda: self.run('Update signatures', ROOT + ['freshclam', '--stdout'])))
        actions.add(button('Mount read-only…', self.mount))
        actions.add(button('Scan folder…', lambda: self.scan(True)))
        actions.add(button('Scan file…', lambda: self.scan(False)))
        av.add(actions)
        av.add(Gtk.Label(label='Select the mounted volume under /media or /run/media. Nested filesystems are skipped.', xalign=0))

        rescue = self.tab('Recovery')
        files = row()
        files.add(button('Find & back up files…', lambda: BackupDialog(self)))
        files.add(Gtk.Label(label='Search a temporary read-only mount by name or with OpenCode.', xalign=0))
        rescue.add(files)
        rescue.add(Gtk.Label(label='1. Leave the failing disk unmounted. In Files, mount a healthy drive for the image.', xalign=0))
        imaging = row()
        imaging.add(button('Files', lambda: self.launch('thunar')))
        imaging.add(button('Create image…', lambda: self.image_disk(False)))
        imaging.add(button('Resume image…', lambda: self.image_disk(True)))
        imaging.add(button('Retry bad areas once…', lambda: self.image_disk(True, True)))
        imaging.add(button('Map status…', self.map_status))
        imaging.add(button('Map viewer…', self.map_viewer))
        rescue.add(imaging)
        rescue.add(Gtk.Label(label='2. Recover from the read-only image. Save files to the output folder shown as /mnt.', xalign=0))
        extract = row()
        extract.add(button('TestDisk · partitions & files…', lambda: self.extract_image('testdisk')))
        extract.add(button('PhotoRec · recover by file type…', lambda: self.extract_image('photorec')))
        rescue.add(extract)
        rescue.add(Gtk.Label(label='3. Optional read-only surface scan for bad sectors.', xalign=0))
        surface = row()
        surface.add(button('Surface scan (badblocks)…', self.surface_scan))
        surface.add(Gtk.Label(label='Stresses a failing disk. Image first if the data matters.', xalign=0))
        rescue.add(surface)
        rescue.add(Gtk.Label(label='4. Optional: list files damaged by unreadable sectors (ddrutility).', xalign=0))
        badfiles = row()
        badfiles.add(button('Files in bad sectors…', self.bad_files))
        badfiles.add(Gtk.Label(label='Use the recovered copy, not the failing disk.', xalign=0))
        rescue.add(badfiles)
        self.rescue_page = rescue
        self.rescue_map = None

        ai = self.tab('OpenCode')
        setup = row()
        self.cli_status = Gtk.Label(xalign=0)
        setup.pack_start(self.cli_status, True, True, 0)
        setup.add(button('Open CLI', lambda: self.cli_terminal()))
        setup.add(button('Connect provider…', lambda: self.cli_terminal('auth', 'login')))
        setup.add(button('Check CLI', lambda: self.ai_run_prompt('', label='CLI version', check=True)))
        ai.add(setup)
        ai.add(Gtk.Label(label='Connect a provider, then use /models in the CLI. Live-session settings reset at reboot.', xalign=0))
        flags = set(next((s for s in Path('/proc/cpuinfo').read_text().splitlines() if s.startswith('flags')), '').split())
        mode = 'native' if {'sse4_2', 'popcnt'} <= flags else 'compatibility mode · slower'
        self.cli_status.set_text(f'OpenCode · {mode}' if os.access('/usr/local/bin/opencode', os.X_OK)
                                 else 'OpenCode launcher missing')
        ai_row = row()
        self.ai_prompt = Gtk.Entry()
        self.ai_prompt.set_placeholder_text('Ask OpenCode… (runs: opencode run <prompt>)')
        self.ai_prompt.connect('activate', lambda *_: self.ai_send())
        ai_row.pack_start(self.ai_prompt, True, True, 0)
        self.ai_send_btn = button('Send', self.ai_send)
        ai_row.add(self.ai_send_btn)
        self.ai_summary_btn = button('Summarize report', self.ai_summarize)
        ai_row.add(self.ai_summary_btn)
        self.ai_clear_btn = button('Clear', lambda: self.ai_log.set_text(''))
        ai_row.add(self.ai_clear_btn)
        self.ai_stop_btn = button('Stop', self.ai_cancel)
        self.ai_stop_btn.set_sensitive(False)
        ai_row.add(self.ai_stop_btn)
        ai.add(ai_row)
        self.ai_auto_summary = Gtk.CheckButton(label='Auto-summarize when diagnostics finish')
        self.ai_auto_summary.set_active(False)
        ai.add(self.ai_auto_summary)
        ai_scroll = Gtk.ScrolledWindow(min_content_height=100)
        ai_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=8, right_margin=8)
        ai_view.override_background_color(Gtk.StateFlags.NORMAL, self.color('#142333'))
        ai_view.override_color(Gtk.StateFlags.NORMAL, self.color('#e4eff7'))
        self.ai_log = ai_view.get_buffer()
        self.ai_view = ai_view
        ai_scroll.add(ai_view)
        ai.pack_start(ai_scroll, True, True, 0)
        self.ai_job = None

        tools = row()
        for name, cmd in [
            ('Temperatures', 'psensor'),
            ('Disks', 'gnome-disks'),
            ('GSmartControl', 'gsmartcontrol-root'),
            ('Audio', 'pavucontrol'),
            ('Browser', 'netsurf-gtk'),
        ]:
            tools.add(button(name, lambda c=cmd: self.launch(c)))
        tools.add(button('Mount BitLocker…', self.mount_bitlocker))
        tools.add(button('Terminal', lambda: self.launch('xfce4-terminal')))
        frame.add(tools)
        status = row()
        self.spinner = Gtk.Spinner()
        status.add(self.spinner)
        self.status = Gtk.Label(label='Ready', xalign=0)
        status.pack_start(self.status, True, True, 0)
        self.stop = button('Stop', self.cancel)
        self.stop.set_sensitive(False)
        status.add(self.stop)
        status.add(button('Clear', lambda: self.log.set_text('') if not self.job else None))
        frame.add(status)
        scroll = Gtk.ScrolledWindow(min_content_height=100)
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.CHAR, left_margin=8, right_margin=8)
        view.override_background_color(Gtk.StateFlags.NORMAL, self.color('#142333'))
        view.override_color(Gtk.StateFlags.NORMAL, self.color('#e4eff7'))
        self.log = view.get_buffer()
        self.view = view
        scroll.add(view)
        frame.pack_start(scroll, True, True, 0)
        try:
            flag = Path('/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c').read_bytes()[4]
            secure = {0: 'off', 1: 'enabled'}.get(flag, 'unknown')
        except (OSError, IndexError):
            secure = 'unknown' if Path('/sys/firmware/efi').exists() else 'legacy BIOS'
        self.write(f'Linux {os.uname().release}  •  Secure Boot: {secure}\n'
                   'Save reports to a separate writable USB before shutdown.\n')

    @staticmethod
    def color(value):
        from gi.repository import Gdk
        color = Gdk.RGBA()
        color.parse(value)
        return color

    def tab(self, label):
        box = column()
        self.tabs.append_page(box, Gtk.Label(label=label))
        return box

    def refresh(self):
        result = sp.run(['clamscan', '--version'], capture_output=True, text=True)
        version = result.stdout.strip()
        self.version.set_text(version if '/' in version else 'No signatures loaded — update before scanning.')

    def launch(self, cmd):
        try:
            sp.Popen([cmd])
        except OSError as err:
            self.write(str(err) + '\n')

    def write(self, text):
        self.log.insert(self.log.get_end_iter(), text.replace('\x00', '?'))
        self.view.scroll_to_iter(self.log.get_end_iter(), 0, False, 0, 0)
        return False

    def choose(self, title, action):
        dlg = Gtk.FileChooserDialog(title=title, transient_for=self, action=action)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, title, Gtk.ResponseType.OK)
        dlg.set_local_only(True)
        if action == Gtk.FileChooserAction.SAVE:
            dlg.set_current_name(datetime.now().strftime('syco-test-suite-%Y%m%d-%H%M%S.txt'))
            dlg.set_do_overwrite_confirmation(True)
        if os.path.isdir('/media/lcos'):
            dlg.set_current_folder('/media/lcos')
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        return path

    def report_text(self):
        return self.log.get_text(*self.log.get_bounds(), True)

    def save(self):
        path = self.choose('Save report', Gtk.FileChooserAction.SAVE)
        if path:
            try:
                Path(path).write_text(self.report_text())
                self.write(f'Saved: {path}\n')
            except OSError as err:
                self.write(str(err) + '\n')

    def send_report(self):
        dlg = Gtk.Dialog(title='Send report to computer', transient_for=self, modal=True)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Send', Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.add(Gtk.Label(label='Receiver URL (run receive-report.py on the destination computer):', xalign=0))
        entry = Gtk.Entry()
        entry.set_text('http://192.168.1.100:8765/')
        entry.set_activates_default(True)
        box.add(entry)
        box.add(Gtk.Label(label='Example: http://192.168.1.50:8765/   (same network required)', xalign=0))
        dlg.set_default_response(Gtk.ResponseType.OK)
        dlg.show_all()
        if dlg.run() != Gtk.ResponseType.OK:
            dlg.destroy()
            return
        url = entry.get_text().strip()
        dlg.destroy()
        if not url:
            return
        if not re.match(r'^https?://', url):
            url = 'http://' + url
        payload = json.dumps({
            'hostname': socket.gethostname(),
            'created': datetime.now().isoformat(timespec='seconds'),
            'filename': datetime.now().strftime('syco-test-suite-%Y%m%d-%H%M%S.txt'),
            'report': self.report_text(),
        }).encode('utf-8')
        self.write(f'\n[{datetime.now():%F %T}] Sending report\n')
        self.status.set_text('Sending report…')
        self.spinner.start()

        def send():
            try:
                req = request.Request(url, data=payload, headers={'Content-Type': 'application/json'}, method='POST')
                with request.urlopen(req, timeout=15) as resp:
                    body = resp.read().decode('utf-8', errors='replace').strip()
                GLib.idle_add(self.write, (body or f'HTTP {resp.status}') + '\n')
                GLib.idle_add(self.status.set_text, 'Report sent')
            except (error.URLError, error.HTTPError, OSError, ValueError) as err:
                GLib.idle_add(self.write, f'Send failed: {err}\n')
                GLib.idle_add(self.status.set_text, 'Send failed')
            finally:
                GLib.idle_add(self.spinner.stop)

        threading.Thread(target=send, daemon=True).start()

    def mount(self):
        dlg = Gtk.Dialog(title='Mount a volume read-only', transient_for=self, modal=True)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Mount', Gtk.ResponseType.OK)
        combo = Gtk.ComboBoxText(margin=14)
        data = sp.check_output(['lsblk', '-lpnro', 'NAME,SIZE,FSTYPE,TYPE,MOUNTPOINT'], text=True)
        for line in data.splitlines():
            fields = line.split()
            if len(fields) == 4 and fields[3] in ('part', 'disk', 'crypt', 'lvm') and fields[2] not in ('swap', 'iso9660', 'crypto_LUKS', 'BitLocker'):
                combo.append(fields[0], '   '.join(fields[:3]))
        combo.set_active(0)
        if not combo.get_active_id():
            dlg.destroy()
            self.write('No unmounted filesystems found. Check Drives & partitions.\n')
            return
        dlg.get_content_area().add(combo)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            self.run('Mount', ['udisksctl', 'mount', '-b', combo.get_active_id(), '-o', 'ro,nosuid,nodev,noexec'])
        dlg.destroy()

    def bitlocker_partitions(self):
        data = sp.check_output(['lsblk', '-lpnro', 'NAME,SIZE,FSTYPE,TYPE,MOUNTPOINT'], text=True)
        found = []
        for line in data.splitlines():
            fields = line.split()
            if len(fields) == 4 and fields[3] in ('part', 'disk'):
                fstype = fields[2].lower()
                if 'bitlocker' in fstype:
                    found.append((fields[0], '   '.join(fields[:3])))
        return found

    def mount_bitlocker(self):
        try:
            parts = self.bitlocker_partitions()
        except OSError as err:
            self.write(str(err) + '\n')
            return
        if not parts:
            self.write('No BitLocker volume found. Check Drives & partitions.\n')
            return

        # One-click path: if exactly one BitLocker volume is present, try clear-key unlock first.
        if len(parts) == 1:
            dev, label = parts[0]
            self.write(f'Found BitLocker volume: {label}\n')
            self.start_bitlocker_mount(dev, secret='', auto_prompt=True)
            return

        # Multiple volumes: ask user which one (and optional secret).
        self.prompt_bitlocker(parts, auto_prompt=False)

    def prompt_bitlocker(self, parts, auto_prompt=False, selected=None):
        dlg = Gtk.Dialog(title='Mount BitLocker volume (read-only)', transient_for=self, modal=True)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Unlock & Mount', Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        box.add(Gtk.Label(label='BitLocker volume:', xalign=0))
        combo = Gtk.ComboBoxText()
        active = 0
        for i, (dev, label) in enumerate(parts):
            combo.append(dev, label)
            if selected == dev:
                active = i
        combo.set_active(active)
        box.add(combo)

        box.add(Gtk.Label(label='Password or recovery key (leave blank to try clear key):', xalign=0))
        entry = Gtk.Entry()
        entry.set_visibility(False)
        entry.set_placeholder_text('Password / recovery key')
        entry.set_activates_default(True)
        box.add(entry)

        show = Gtk.CheckButton(label='Show secret')
        show.connect('toggled', lambda w: entry.set_visibility(w.get_active()))
        box.add(show)
        box.add(Gtk.Label(label='Mounts read-only under /media/bitlocker-<device>.', xalign=0))
        dlg.set_default_response(Gtk.ResponseType.OK)
        dlg.show_all()
        if dlg.run() != Gtk.ResponseType.OK:
            dlg.destroy()
            return
        dev = combo.get_active_id()
        secret = entry.get_text()
        dlg.destroy()
        if not dev:
            return
        self.start_bitlocker_mount(dev, secret=secret, auto_prompt=False)

    def start_bitlocker_mount(self, dev, secret='', auto_prompt=False):
        if self.job:
            return
        name = f'Mount BitLocker ({os.path.basename(dev)})'
        self.write(f'\n[{datetime.now():%F %T}] {name}\n')
        self.stopped = False
        self.tabs.set_sensitive(False)
        self.stop.set_sensitive(True)
        self.spinner.start()
        self.status.set_text(name + ' running…')

        def work():
            dev_name = os.path.basename(dev)
            unlock_dir = Path('/tmp/opencode/bitlocker') / dev_name
            mount_dir = Path('/media') / f'bitlocker-{dev_name}'
            dislocker_file = unlock_dir / 'dislocker-file'
            try:
                for cmd in (
                    ROOT + ['mkdir', '-p', str(unlock_dir), str(mount_dir)],
                    ROOT + ['umount', str(mount_dir)],
                    ROOT + ['umount', str(unlock_dir)],
                ):
                    sp.run(cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True)

                unlock_cmd = ROOT + ['dislocker-fuse', '-r', '-V', dev]
                if secret:
                    # Heuristic: recovery key contains dashes/groups; otherwise treat as user password.
                    if '-' in secret:
                        unlock_cmd += [f'--recovery-password={secret}']
                    else:
                        unlock_cmd += [f'--user-password={secret}']
                else:
                    unlock_cmd += ['--clearkey']
                unlock_cmd += [str(unlock_dir)]

                proc = sp.run(unlock_cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True)
                out = (proc.stdout or '').strip()
                if out:
                    GLib.idle_add(self.write, out + '\n')
                if proc.returncode != 0:
                    if auto_prompt and not secret:
                        GLib.idle_add(self.write, 'Clear-key unlock failed; password/recovery key required.\n')
                        GLib.idle_add(self.done_simple, name, proc.returncode)
                        def ask():
                            self.prompt_bitlocker(self.bitlocker_partitions(), auto_prompt=False, selected=dev)
                        GLib.idle_add(ask)
                        return
                    GLib.idle_add(self.write, f'BitLocker unlock failed (exit {proc.returncode}).\n')
                    GLib.idle_add(self.done_simple, name, proc.returncode)
                    return

                if not dislocker_file.exists():
                    GLib.idle_add(self.write, 'Unlock succeeded but dislocker-file was not found.\n')
                    GLib.idle_add(self.done_simple, name, 2)
                    return

                mount_cmd = ROOT + ['mount', '-o', 'loop,ro,nosuid,nodev,noexec', str(dislocker_file), str(mount_dir)]
                proc = sp.run(mount_cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True)
                out = (proc.stdout or '').strip()
                if out:
                    GLib.idle_add(self.write, out + '\n')
                if proc.returncode == 0:
                    GLib.idle_add(self.write, f'Mounted read-only at: {mount_dir}\n')
                else:
                    GLib.idle_add(self.write, f'Mount failed (exit {proc.returncode}).\n')
                GLib.idle_add(self.done_simple, name, proc.returncode)
            except Exception as err:
                GLib.idle_add(self.write, f'BitLocker mount error: {err}\n')
                GLib.idle_add(self.done_simple, name, 1)

        threading.Thread(target=work, daemon=True).start()

    def done_simple(self, name, code):
        result = 'Finished' if code == 0 else f'Check output (exit {code})'
        if self.stopped:
            result = 'Stopped — results incomplete'
        self.status.set_text(result)
        self.write(result + '\n')
        self.job = None
        self.tabs.set_sensitive(True)
        self.stop.set_sensitive(False)
        self.spinner.stop()

    def ai_write(self, text):
        self.ai_log.insert(self.ai_log.get_end_iter(), text.replace('\x00', '?'))
        self.ai_view.scroll_to_iter(self.ai_log.get_end_iter(), 0, False, 0, 0)
        return False

    def ai_send(self):
        prompt = self.ai_prompt.get_text().strip()
        if not prompt or self.ai_job:
            return
        self.ai_prompt.set_text('')
        self.ai_run_prompt(prompt, label=prompt)

    def cli_terminal(self, *args):
        try:
            sp.Popen(['xfce4-terminal', '--disable-server', '--hold', '--title=OpenCode',
                      '--execute', '/usr/local/bin/opencode', '--standalone', *args],
                     cwd=Path.home())
        except OSError as err:
            self.ai_write(f'Unable to open CLI: {err}\n')

    def ai_run_prompt(self, prompt, label='summary', check=False):
        if self.ai_job:
            return
        cmd = ['/usr/local/bin/opencode', '--version'] if check else ['/usr/local/bin/opencode', '--standalone', 'run', prompt]
        shown = label if len(label) <= 200 else label[:200] + '…'
        self.ai_write(f'\n[{datetime.now():%F %T}] you> {shown}\n')
        try:
            self.ai_job = sp.Popen(cmd, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT,
                                   cwd=Path.home(), text=True, errors='replace', start_new_session=True)
        except OSError as err:
            self.ai_write(str(err) + '\n')
            self.ai_job = None
            return
        self.ai_stopped = False
        self.ai_send_btn.set_sensitive(False)
        self.ai_summary_btn.set_sensitive(False)
        self.ai_stop_btn.set_sensitive(True)
        self.spinner.start()
        self.status.set_text('OpenCode running…')
        threading.Thread(target=self.ai_read_output, args=(self.ai_job,), daemon=True).start()

    def ai_summarize(self, reason='manual'):
        if self.ai_job:
            return
        report = self.report_text().strip()
        if not report:
            self.ai_write('\nNo report output to summarize yet.\n')
            return
        # Keep prompt size bounded for CLI args; include the latest output.
        max_chars = 12000
        if len(report) > max_chars:
            report = report[-max_chars:]
            report = '[report truncated to last 12000 chars]\n' + report
        prompt = (
            "You are reviewing hardware/diagnostic test output from SyCo Test Suite. "
            "Summarize the current results clearly for a technician. "
            "Call out PASS/OK items, warnings/failures, and the most important next actions. "
            "If SMART or memory errors indicate risk, be explicit.\n\n"
            f"Trigger: {reason}\n\n"
            "Report:\n"
            f"{report}"
        )
        self.ai_run_prompt(prompt, label=f"Summarize report ({reason})")

    def ai_read_output(self, proc):
        for line in proc.stdout:
            line = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', line)
            line = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', line)
            GLib.idle_add(self.ai_write, line)
        GLib.idle_add(self.ai_done, proc.wait())

    def ai_done(self, code):
        result = 'Finished' if code == 0 else f'Check output (exit {code})'
        if getattr(self, 'ai_stopped', False):
            result = 'Stopped'
        self.ai_write(result + '\n')
        self.status.set_text('OpenCode ' + result.lower())
        self.ai_job = None
        self.ai_send_btn.set_sensitive(True)
        self.ai_summary_btn.set_sensitive(True)
        self.ai_stop_btn.set_sensitive(False)
        self.spinner.stop()

    def ai_cancel(self):
        job = getattr(self, 'ai_job', None)
        if job and job.poll() is None:
            self.ai_stopped = True
            job.terminate()
            try:
                os.killpg(job.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def image_disk(self, resume, retry=False):
        if self.job:
            return
        try:
            disks = [d for d in recovery.devices() if not recovery.mounted(d)]
            if not disks:
                raise ValueError('No unmounted disks. Check Drives & partitions and unmount the source.')
            dlg = Gtk.Dialog(title='GNU ddrescue · select the failing source disk', transient_for=self, modal=True)
            dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Next', Gtk.ResponseType.OK)
            combo = Gtk.ComboBoxText(margin=14)
            for disk in disks:
                combo.append_text(f"{disk['path']}  ·  {disk['model'] or 'Disk'}  ·  "
                                  f"{disk['size'] / 1024**3:.2f} GiB  ·  {disk['serial'] or 'no serial'}")
            combo.connect('changed', lambda c: dlg.set_response_sensitive(Gtk.ResponseType.OK, c.get_active() >= 0))
            dlg.set_response_sensitive(Gtk.ResponseType.OK, False)
            dlg.get_content_area().add(combo)
            dlg.show_all()
            ok = dlg.run() == Gtk.ResponseType.OK
            index = combo.get_active()
            dlg.destroy()
            if not ok or index < 0:
                return
            disk = disks[index]
            title = 'Select existing SyCo-rescue folder' if resume else 'Choose destination on a separate drive'
            folder = self.choose(title, Gtk.FileChooserAction.SELECT_FOLDER)
            if not folder:
                return
            mode = 'Retry unreadable areas once' if retry else ('Resume first pass' if resume else 'Create image')
            confirm = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                        text=mode + ' with GNU ddrescue?')
            tip = ('Retries can stress a failing disk. Finish the first pass before retrying.' if retry else
                   'First pass skips scraping. Keep the image, map and source record together.')
            confirm.format_secondary_text(f"Read: {disk['path']}  {disk['model'] or ''}\nWrite to: {folder}\n\n{tip}")
            confirm.add_buttons('Cancel', Gtk.ResponseType.CANCEL, mode, Gtk.ResponseType.OK)
            ok = confirm.run() == Gtk.ResponseType.OK
            confirm.destroy()
            if not ok:
                return
            cmd, self.rescue_map = recovery.prepare(disk, folder, resume, retry)
            self.rescue_size = disk['size']
            self.write(f"\nSource: {disk['path']}\nRecovery folder: {self.rescue_map.parent}\n")
            self.run('GNU ddrescue', cmd)
        except (OSError, ValueError, sp.SubprocessError) as err:
            self.write(f'Cannot start imaging: {err}\n')

    def surface_scan(self):
        if self.job:
            return
        try:
            disks = [d for d in recovery.devices() if not recovery.mounted(d)]
            if not disks:
                raise ValueError('No unmounted disks. Check Drives & partitions and unmount the source.')
            dlg = Gtk.Dialog(title='Read-only surface scan · select disk', transient_for=self, modal=True)
            dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Next', Gtk.ResponseType.OK)
            combo = Gtk.ComboBoxText(margin=14)
            for disk in disks:
                combo.append_text(f"{disk['path']}  ·  {disk['model'] or 'Disk'}  ·  "
                                  f"{disk['size'] / 1024**3:.2f} GiB  ·  {disk['serial'] or 'no serial'}")
            combo.connect('changed', lambda c: dlg.set_response_sensitive(Gtk.ResponseType.OK, c.get_active() >= 0))
            dlg.set_response_sensitive(Gtk.ResponseType.OK, False)
            dlg.get_content_area().add(combo)
            dlg.show_all()
            ok = dlg.run() == Gtk.ResponseType.OK
            index = combo.get_active()
            dlg.destroy()
            if not ok or index < 0:
                return
            disk = disks[index]
            confirm = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                        text='Scan this disk surface with badblocks?')
            confirm.format_secondary_text(
                f"Read: {disk['path']}  {disk['model'] or ''}\n\n"
                'Read-only: no data is written. A full scan can take hours and may stress a failing disk. '
                'Create an image first if the data is important.')
            confirm.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Scan', Gtk.ResponseType.OK)
            ok = confirm.run() == Gtk.ResponseType.OK
            confirm.destroy()
            if not ok:
                return
            cmd = recovery.surface_scan(disk)
            self.run('Surface scan', cmd)
        except (OSError, ValueError, sp.SubprocessError) as err:
            self.write(f'Cannot start surface scan: {err}\n')

    def map_status(self):
        if not self.job:
            path = self.choose('Select disk.map', Gtk.FileChooserAction.OPEN)
            if path:
                self.run('Recovery map', ['ddrescuelog', '--show-status', '--', path])

    def map_viewer(self):
        if self.job:
            return
        path = self.choose('Select disk.map for ddrescueview', Gtk.FileChooserAction.OPEN)
        if path:
            try:
                sp.Popen(['ddrescueview', path])
            except OSError as err:
                self.write(f'Cannot start ddrescueview: {err}\n')

    def bad_files(self):
        if self.job:
            return
        log = self.choose('Select disk.map from the recovery folder', Gtk.FileChooserAction.OPEN)
        if not log:
            return
        image = self.choose('Select the recovered raw image (not the failing disk)', Gtk.FileChooserAction.OPEN)
        if not image:
            return
        dest = self.choose('Choose folder for the bad-sector file report', Gtk.FileChooserAction.SELECT_FOLDER)
        if not dest:
            return
        dlg = Gtk.Dialog(title='Filesystem of the recovered copy', transient_for=self, modal=True)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Continue', Gtk.ResponseType.OK)
        combo = Gtk.ComboBoxText(margin=14)
        combo.append_text('NTFS · fast (ddru_ntfsfindbad)')
        combo.append_text('ext / FAT / HFS+ · slower (ddru_findbad)')
        combo.set_active(0)
        dlg.get_content_area().add(combo)
        dlg.show_all()
        ok = dlg.run() == Gtk.ResponseType.OK
        fs = 'ntfs' if combo.get_active() == 0 else 'other'
        dlg.destroy()
        if not ok:
            return
        try:
            cmd, output = recovery.bad_file_report(image, log, dest, fs)
            sp.Popen(cmd)
            self.write(f'\nBad-sector file report: {image}\nMap: {log}\nResults written to {output} (/mnt in the terminal)\n')
        except (OSError, ValueError, sp.SubprocessError) as err:
            self.write(f'Cannot start bad-sector file report: {err}\n')

    def extract_image(self, tool):
        if self.job:
            return
        image = self.choose('Select raw disk image', Gtk.FileChooserAction.OPEN)
        if not image:
            return
        dest = self.choose('Choose recovered files destination', Gtk.FileChooserAction.SELECT_FOLDER)
        if not dest:
            return
        try:
            cmd, output = recovery.recovery_terminal(tool, image, dest)
            sp.Popen(cmd)
            self.write(f'\n{tool}: {image} (read-only)\nSave under /mnt in the terminal → {output}\n')
        except (OSError, ValueError, sp.SubprocessError) as err:
            self.write(f'Cannot start {tool}: {err}\n')

    def scan(self, folder):
        path = self.choose('Scan folder' if folder else 'Scan file', Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN)
        if path:
            self.write(f'\nTarget: {path}\n')
            self.run('ClamAV', ROOT + ['clamscan', '--stdout', '--infected', '--recursive', '--cross-fs=no', '--follow-dir-symlinks=0', '--follow-file-symlinks=0', '--alert-exceeds-max=yes', '--', path])

    def run(self, name, cmd):
        if self.job:
            return
        self.write(f'\n[{datetime.now():%F %T}] {name}\n')
        try:
            self.job = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True, errors='replace', start_new_session=True)
        except OSError as err:
            self.write(str(err) + '\n')
            return
        self.stopped = False
        self.job_name = name
        self.rescue_page.set_sensitive(False)
        self.last_summary_snapshot = ''
        self.stop.set_sensitive(True)
        self.spinner.start()
        self.status.set_text(name + ' running…')
        if getattr(self, 'summary_timer', None):
            GLib.source_remove(self.summary_timer)
            self.summary_timer = None
        if getattr(self, 'ai_auto_summary', None) and self.ai_auto_summary.get_active() and name not in ('Update signatures', 'GNU ddrescue', 'Recovery map'):
            self.summary_timer = GLib.timeout_add_seconds(20, self.maybe_ai_summarize_running)
        threading.Thread(target=self.read_output, args=(name, self.job), daemon=True).start()

    def maybe_ai_summarize_running(self):
        if not self.job:
            self.summary_timer = None
            return False
        if not getattr(self, 'ai_auto_summary', None) or not self.ai_auto_summary.get_active():
            return True
        if getattr(self, 'ai_job', None):
            return True
        report = self.report_text()
        if len(report) < 200 or report == getattr(self, 'last_summary_snapshot', ''):
            return True
        self.last_summary_snapshot = report
        name = getattr(self, 'job_name', 'Diagnostics')
        self.ai_summarize(reason=f'{name} still running (interim results)')
        return True

    def read_output(self, name, proc):
        for line in proc.stdout:
            if name == 'GNU ddrescue':
                line = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', line)
                if 'pct rescued:' in line:
                    GLib.idle_add(self.status.set_text, line.strip().split(',')[0])
                    continue
                if not line.strip() or line.lstrip().startswith(('ipos:', 'opos:', 'non-tried:', 'rescued:', 'time since last')):
                    continue
            line = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', line)
            GLib.idle_add(self.write, line)
        code = proc.wait()
        if name == 'GNU ddrescue' and self.rescue_map.is_file():
            try:
                summary = sp.run(['ddrescuelog', '-t', str(self.rescue_map)], capture_output=True, text=True)
                GLib.idle_add(self.write, summary.stdout + summary.stderr)
                if not code and not recovery.complete(self.rescue_map, self.rescue_size):
                    GLib.idle_add(self.write, 'The image does not cover the entire source or has unreadable areas.\n')
                    code = 1
            except OSError as err:
                GLib.idle_add(self.write, f'Map check failed: {err}\n')
                code = 1
        GLib.idle_add(self.done, name, code)

    def done(self, name, code):
        result = 'Finished' if code == 0 else f'Check output (exit {code})'
        if name == 'ClamAV':
            result = {0: 'No detections in scanned files', 1: 'Alerts found — review report', 2: 'Scan error — check report'}.get(code, result)
        if name == 'GNU ddrescue':
            result = 'All blocks copied' if code == 0 and self.rescue_map.is_file() else 'Image incomplete — check output and map'
        if self.stopped:
            result = 'Stopped — results incomplete'
        self.status.set_text(result)
        self.write(result + '\n')
        self.job = None
        self.rescue_page.set_sensitive(True)
        self.tabs.set_sensitive(True)
        self.stop.set_sensitive(False)
        self.spinner.stop()
        if getattr(self, 'summary_timer', None):
            GLib.source_remove(self.summary_timer)
            self.summary_timer = None
        if name == 'Update signatures':
            self.refresh()
        # Auto-review diagnostics output in the OpenCode chat tab when a test completes.
        if getattr(self, 'ai_auto_summary', None) and self.ai_auto_summary.get_active() and not getattr(self, 'ai_job', None):
            if name not in ('Update signatures', 'GNU ddrescue', 'Recovery map'):
                GLib.idle_add(lambda n=name, r=result: (self.ai_summarize(reason=f'{n} completed: {r}'), False)[1])

    def cancel(self):
        if self.job and self.job.poll() is None:
            self.stopped = True
            self.job.terminate()
            if self.job.args[0] != 'sudo':
                try:
                    os.killpg(self.job.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def close_request(self, *_):
        if self.job:
            self.cancel()
            return True
        return False


if __name__ == '__main__':
    window = SyCoTestSuite()
    window.show_all()
    Gtk.main()
