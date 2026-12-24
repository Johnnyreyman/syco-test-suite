#!/usr/bin/python3
import argparse
import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    out_dir = Path.home() / 'syco-reports'

    def log_message(self, fmt, *args):
        print(f"[{datetime.now():%F %T}] {self.address_string()} - {fmt % args}")

    def _send(self, code, body=b'OK\n'):
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        raw = self.rfile.read(length)
        content_type = (self.headers.get('Content-Type') or '').lower()
        name = datetime.now().strftime('syco-test-suite-%Y%m%d-%H%M%S')
        hostname = 'unknown'
        text = ''
        try:
            if 'application/json' in content_type:
                payload = json.loads(raw.decode('utf-8', errors='replace'))
                hostname = str(payload.get('hostname') or hostname)
                text = str(payload.get('report') or '')
                if payload.get('filename'):
                    name = Path(str(payload['filename'])).stem
            else:
                text = raw.decode('utf-8', errors='replace')
        except Exception as err:
            self._send(400, f'Bad request: {err}\n'.encode())
            return

        safe_host = ''.join(c if c.isalnum() or c in '.-_' else '_' for c in hostname)[:64] or 'unknown'
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f'{name}-{safe_host}.txt'
        i = 1
        while path.exists():
            path = self.out_dir / f'{name}-{safe_host}-{i}.txt'
            i += 1
        path.write_text(text, encoding='utf-8')
        print(f"Saved report: {path}")
        self._send(200, f'Saved as {path.name}\n'.encode())

    def do_GET(self):
        self._send(200, b'SyCo Test Suite report receiver is running. POST a report to this URL.\n')


def main():
    parser = argparse.ArgumentParser(description='Receive SyCo Test Suite reports over HTTP.')
    parser.add_argument('--host', default='0.0.0.0', help='Listen address (default: 0.0.0.0)')
    parser.add_argument('--port', type=int, default=8765, help='Listen port (default: 8765)')
    parser.add_argument('--out', default=str(Handler.out_dir), help='Directory to save reports')
    args = parser.parse_args()
    Handler.out_dir = Path(args.out).expanduser()
    Handler.out_dir.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f'SyCo report receiver listening on http://{args.host}:{args.port}/')
    print(f'Saving reports to: {Handler.out_dir}')
    print('Press Ctrl+C to stop.')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
