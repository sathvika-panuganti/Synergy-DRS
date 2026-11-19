"""Verify this release on Linux inside a real 512 MiB container.

SYNERGY_TEST_POSTGRES_URL must identify a disposable database, never production.
The caller must explicitly acknowledge this with SYNERGY_DISPOSABLE_DATABASE=1.
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend.verify_memory import memory


def main():
    url = os.environ.get('SYNERGY_TEST_POSTGRES_URL')
    if sys.platform != 'linux' or not url or os.environ.get('SYNERGY_DISPOSABLE_DATABASE') != '1':
        raise SystemExit('Linux and an explicitly disposable PostgreSQL database are required.')
    if memory().get('memory.max') != 512:
        raise SystemExit('Run with --memory=512m --memory-swap=512m.')
    for command in (
        [sys.executable, '-m', 'backend.verify_release'],
        [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
        [sys.executable, '-m', 'backend.verify_memory'],
    ):
        subprocess.run(command, check=True)

    environment = dict(os.environ, DATABASE_URL=url, SYNERGY_ENV='production',
                       SYNERGY_SECRET_KEY=secrets.token_urlsafe(48), SYNERGY_PROXY_HOPS='1',
                       SYNERGY_PG_PRIVATE_NETWORK=os.environ.get('SYNERGY_PG_PRIVATE_NETWORK', ''),
                       RENDER='false')
    environment.pop('SYNERGY_DATABASE_PATH', None)
    command = [sys.executable, '-m', 'gunicorn', '--bind', '127.0.0.1:18080',
               '--workers', '1', '--threads', '2', '--timeout', '120', 'backend.wsgi:app']
    peak_rss = [0]
    stop = Event()

    def monitor(process):
        while not stop.wait(.02):
            try:
                pids = [str(process.pid)]
                pids += Path(f'/proc/{process.pid}/task/{process.pid}/children').read_text().split()
                rss = 0
                for pid in pids:
                    for line in Path(f'/proc/{pid}/status').read_text().splitlines():
                        if line.startswith('VmRSS:'):
                            rss += int(line.split()[1]) * 1024
                peak_rss[0] = max(peak_rss[0], rss)
            except (OSError, ValueError):
                pass

    def call(path, body=None, cookie=None, expected=200):
        headers = {'X-Forwarded-Proto': 'https'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        if cookie:
            headers['Cookie'] = cookie
        req = Request('http://127.0.0.1:18080' + path,
                      data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            response = urlopen(req, timeout=90)
        except HTTPError as error:
            response = error
        with response:
            assert response.status == expected, (path, response.status)
            data = json.load(response)
            return data, response.headers

    def start(log):
        process = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
        thread = Thread(target=monitor, args=(process,), daemon=True)
        thread.start()
        deadline = monotonic() + 100
        while monotonic() < deadline and process.poll() is None:
            try:
                data, _ = call('/health')
                assert data['status'] == 'ready'
                return process, thread
            except (URLError, OSError):
                sleep(.2)
        process.terminate()
        raise RuntimeError('Production Gunicorn did not become healthy.')

    def finish(process, thread):
        process.terminate()
        process.wait(timeout=20)
        stop.set()
        thread.join(timeout=3)

    with tempfile.TemporaryFile(mode='w+') as log:
        process = thread = None
        try:
            process, thread = start(log)
            options, _ = call('/api/options')
            call('/api/dashboard')
            sample = options['recommendations']['synergistic'][0]
            payload = {key: sample[key] for key in ('drug1', 'drug2', 'cell_line')}
            username = 'linux_' + secrets.token_hex(6)
            account = {'username': username, 'password': secrets.token_urlsafe(24)}
            user, headers = call('/api/signup', account, expected=201)
            cookie = headers['Set-Cookie'].split(';')[0]
            for flag in ('Secure', 'HttpOnly', 'SameSite=Lax', '__Host-'):
                assert flag in headers['Set-Cookie']
            prediction, _ = call('/api/predict', payload, cookie)
            assert len(prediction['family_scores']) == 3
            ranking, _ = call('/api/rank-combinations', {'cell_line': payload['cell_line'], 'limit': 25})
            assert len(ranking['results']) == 25
            history, _ = call('/api/history', cookie=cookie)
            assert len(history['history']) == 1
            bob = {'username': 'other_' + secrets.token_hex(6), 'password': secrets.token_urlsafe(24)}
            _, bob_headers = call('/api/signup', bob, expected=201)
            isolated, _ = call('/api/history?user_id=' + user['user']['id'],
                               cookie=bob_headers['Set-Cookie'].split(';')[0])
            assert isolated['history'] == []
            call('/api/predict', {'drug1': '', 'drug2': ''}, expected=400)
            call('/api/logout', {}, cookie)
            call('/api/history', cookie=cookie, expected=401)
            finish(process, thread)
            process = thread = None
            stop.clear()
            process, thread = start(log)
            _, headers = call('/api/login', account)
            persisted, _ = call('/api/history', cookie=headers['Set-Cookie'].split(';')[0])
            assert persisted == history, 'History changed after a Gunicorn restart'
            print(json.dumps({'gunicorn': 'passed', 'restart_history': 'passed',
                              'process_tree_peak_mib': round(peak_rss[0] / 1048576, 2),
                              'cgroup': memory()}, indent=2), flush=True)
        except BaseException:
            log.seek(0)
            # Gunicorn is configured not to log request bodies or database URLs.
            print(log.read()[-12000:], file=sys.stderr)
            raise
        finally:
            if process is not None:
                finish(process, thread)


if __name__ == '__main__':
    main()
