"""GTK session for temporary source access. Only the query goes to OpenCode."""
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import tempfile
import threading

from gi.repository import GLib, Gtk
import syco_backup as backup


class BackupDialog(Gtk.Dialog):
    def __init__(self, parent):
        super().__init__(title='Find & back up files', transient_for=parent, modal=True)
        self.set_default_size(760, 485)
        self.parent_window = parent
        self.proc = None
        self.stopped = False
        self.matches = []
        self.sources = []
        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        box.add(Gtk.Label(label='Temporary read-only search. Mount only the healthy destination in Files.', xalign=0))
        self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add(self.controls)
        row = Gtk.Box(spacing=6)
        self.source = Gtk.ComboBoxText()
        row.pack_start(self.source, True, True, 0)
        row.add(self.button('Refresh', self.refresh))
        row.add(self.button('Files', lambda: parent.launch('thunar')))
        self.controls.add(row)
        row = Gtk.Box(spacing=6)
        self.query = Gtk.Entry(max_length=1024)
        self.query.set_placeholder_text('Describe a file for OpenCode, or enter a name, *.pdf; *.docx …')
        row.pack_start(self.query, True, True, 0)
        row.add(self.button('Ask OpenCode', self.ask))
        row.add(self.button('Search', self.search))
        self.controls.add(row)
        box.add(Gtk.Label(label='OpenCode suggests filename patterns from your description. Search runs locally.', xalign=0))
        self.model = Gtk.ListStore(bool, str, str, int)
        view = Gtk.TreeView(model=self.model)
        toggle = Gtk.CellRendererToggle()
        toggle.connect('toggled', self.toggle)
        view.append_column(Gtk.TreeViewColumn('Copy', toggle, active=0))
        col = Gtk.TreeViewColumn('Source path', Gtk.CellRendererText(ellipsize=2), text=1)
        col.set_expand(True)
        view.append_column(col)
        view.set_tooltip_column(-1)
        view.append_column(Gtk.TreeViewColumn('Size', Gtk.CellRendererText(), text=2))
        self.scroll = Gtk.ScrolledWindow(min_content_height=160)
        self.scroll.add(view)
        box.pack_start(self.scroll, True, True, 0)
        self.message = Gtk.Label(xalign=0, wrap=True, selectable=True, max_width_chars=84)
        box.add(self.message)
        actions = Gtk.Box(spacing=6)
        self.all = self.button('Select all', self.select_all)
        self.copy = self.button('Back up selected…', self.save)
        self.stop = self.button('Stop / unmount', self.cancel)
        self.close_btn = self.button('Close', self.close)
        for button in (self.all, self.copy, self.stop, self.close_btn):
            actions.add(button)
        box.add(actions)
        self.connect('delete-event', self.closing)
        self.connect('response', self.closing)
        self.state('idle')
        self.refresh()
        self.show_all()

    def button(self, label, fn):
        b = Gtk.Button(label=label)
        b.connect('clicked', lambda *_: fn())
        return b

    def state(self, mode):
        self.mode = mode
        self.controls.set_sensitive(mode == 'idle')
        self.close_btn.set_sensitive(mode == 'idle')
        self.stop.set_sensitive(mode in ('ai', 'search', 'select', 'copy'))
        self.all.set_sensitive(mode == 'select')
        self.scroll.set_sensitive(mode == 'select')
        self.copy.set_sensitive(mode == 'select' and any(row[0] for row in self.model))

    def closing(self, *_):
        if self.mode == 'idle':
            self.destroy()
        else:
            self.cancel()
        return True

    def refresh(self):
        self.source.remove_all()
        self.model.clear()
        try:
            self.sources = backup.volumes()
            for vol in self.sources:
                self.source.append_text(f"{vol['path']} · {vol['model'] or 'Disk'} · {vol['fs']} · "
                                        f"{GLib.format_size(vol['size'])} · {vol['serial'] or ''}")
            self.message.set_text('Select an unmounted source volume.' if self.sources else
                                  'No eligible volumes. Unmount the source drive, then refresh.')
        except (OSError, ValueError, sp.SubprocessError) as err:
            self.message.set_text(str(err))

    def toggle(self, _, path):
        self.model[path][0] = not self.model[path][0]
        self.state('select')

    def select_all(self):
        value = not all(row[0] for row in self.model)
        for row in self.model:
            row[0] = value
        self.state('select')

    def ask(self):
        query = self.query.get_text().strip()
        if not query:
            self.message.set_text('Describe the file first, for example: Excel invoices from 2025.')
            return
        self.start('ai', backup.ai_command(query), 'Asking OpenCode for search patterns…')

    def search(self):
        index = self.source.get_active()
        if index < 0:
            self.message.set_text('Select a source volume first.')
            return
        try:
            query = self.query.get_text()
            backup.patterns(query)
        except ValueError as err:
            self.message.set_text(str(err))
            return
        self.volume = self.sources[index]
        self.request = dict(volume=self.volume, query=query)
        self.start('search', ['sudo', '-n', 'unshare', '--mount', '--propagation', 'private',
                              '/usr/bin/python3', '-I', str(Path(backup.__file__).resolve())],
                   'Mounting read-only and searching…')

    def start(self, mode, cmd, message):
        self.stopped = False
        self.model.clear()
        self.state(mode)
        self.message.set_text(message)
        self.errors = tempfile.TemporaryFile()
        try:
            self.proc = sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, stderr=self.errors,
                                 start_new_session=True, cwd=Path.home() if mode == 'ai' else '/')
        except OSError as err:
            self.errors.close()
            self.state('idle')
            self.message.set_text(str(err))
            return
        threading.Thread(target=self.read, args=(mode,), daemon=True).start()

    def read(self, mode):
        try:
            if mode == 'ai':
                data, _ = self.proc.communicate(timeout=240)
                if self.proc.returncode:
                    raise ValueError('OpenCode failed. Check the live session configuration or enter a pattern manually.')
                GLib.idle_add(self.query.set_text, backup.ai_patterns(data.decode(errors='replace')))
                self.finish('Review the suggested patterns, then click Search.')
                return
            self.send(self.request)
            data = json.loads(self.proc.stdout.readline())
            if not data['matches']:
                self.finish(f"No matches. Skipped {data['skipped']} unreadable entries.")
                return
            GLib.idle_add(self.results, data)
        except (ValueError, OSError, sp.SubprocessError) as err:
            if isinstance(err, sp.TimeoutExpired):
                self.terminate()
            self.finish(f'Search failed: {err}')

    def send(self, obj):
        self.proc.stdin.write((json.dumps(obj) + '\n').encode())
        self.proc.stdin.flush()

    def results(self, data):
        if self.stopped:
            threading.Thread(target=self.finish, args=('Stopped.',), daemon=True).start()
            return False
        self.matches = data['matches']
        for i, (name, size) in enumerate(self.matches):
            self.model.append([False, name.encode(errors='replace').decode(), GLib.format_size(size), i])
        count = len(self.matches)
        note = ' First 1,000 only; narrow the search if needed.' if count == backup.LIMIT else ''
        self.message.set_text(f"{count} matches · {data['skipped']} unreadable entries. Source mounted read-only.{note}")
        self.state('select')
        return False

    def save(self):
        dlg = Gtk.FileChooserDialog(title='Choose a folder on another drive', transient_for=self,
                                    action=Gtk.FileChooserAction.SELECT_FOLDER)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Back up here', Gtk.ResponseType.OK)
        dlg.set_local_only(True)
        dlg.set_current_folder('/media/lcos' if Path('/media/lcos').is_dir() else '/media')
        folder = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not folder:
            return
        selected = [row[3] for row in self.model if row[0]]
        try:
            output = backup.destination(self.volume, folder, sum(self.matches[i][1] for i in selected))
        except (ValueError, OSError, sp.SubprocessError) as err:
            self.message.set_text(str(err))
            return
        self.state('copy')
        threading.Thread(target=self.transfer, args=(selected, output), daemon=True).start()

    def transfer(self, selected, output):
        count = 0
        try:
            self.send(selected)
            for i in selected:
                if json.loads(self.proc.stdout.readline()) != {'index': i}:
                    raise ValueError('Unexpected file response.')
                name, size = self.matches[i]
                GLib.idle_add(self.message.set_text, f'Copying and verifying file {count+1} of {len(selected)}…')
                backup.receive(self.proc.stdout, output, name, size, lambda: self.stopped)
                count += 1
            self.finish(f'Verified {count} file(s) in {output}')
        except (ValueError, OSError) as err:
            self.finish(f'Backup incomplete: {count} verified in {output}. {err}')

    def terminate(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def cancel(self):
        waiting = self.mode == 'select'
        self.stopped = True
        self.state('stopping')
        self.message.set_text('Stopping…')
        if waiting:
            threading.Thread(target=self.finish, args=('Stopped.',), daemon=True).start()
        else:
            self.terminate()

    def finish(self, message):
        self.proc.stdin.close()
        self.proc.stdout.close()
        code = self.proc.wait()
        if self.stopped and not message.startswith('Backup incomplete'):
            message = 'Stopped.'
        if code and not self.stopped:
            self.errors.seek(0)
            message += ' ' + self.errors.read(500).decode(errors='replace')
        self.errors.close()
        GLib.idle_add(self.finished, message)

    def finished(self, message):
        self.proc = None
        if self.mode != 'ai' and self.mode != 'stopping':
            message += ' Temporary session closed.'
        self.state('idle')
        self.message.set_text(message)
        return False
