"""Measure real serving operations under a Linux container's memory limit.

Run in a 512 MiB cgroup, with the same Python/dependencies as production:
    python -m backend.verify_memory
Uses a disposable database and never reads or writes production accounts.
"""

import json
import os
import secrets
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic


def memory():
    import resource

    values = {}
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith(('VmRSS:', 'VmHWM:')):
            key, value, _ = line.split()
            values[key.rstrip(':')] = round(int(value) / 1024, 2)
    values['process_peak_mib'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)
    unified_group = next((line.removeprefix('0::') for line in Path('/proc/self/cgroup').read_text().splitlines()
                          if line.startswith('0::')), None)
    if unified_group is not None:
        cgroup_path = Path('/sys/fs/cgroup') / unified_group.lstrip('/')
        for name in ('memory.current', 'memory.peak', 'memory.max', 'memory.swap.max', 'memory.events'):
            path = cgroup_path / name
            if path.exists():
                raw = path.read_text().strip()
                values[name] = round(int(raw) / 1048576, 2) if raw.isdecimal() else raw
    return values


def main():
    if sys.platform != 'linux':
        raise SystemExit('This check requires Linux; Windows RSS is not evidence of Linux feasibility.')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    start = monotonic()
    from .app import create_app
    from .services.database import Database

    report = {'platform': sys.platform, 'phases': []}
    with tempfile.TemporaryDirectory() as directory:
        app = create_app(production=False, database=Database(path=Path(directory) / 'memory.sqlite3'))
        report['phases'].append({'operation': 'startup', 'seconds': round(monotonic() - start, 3), **memory()})
        with app.test_client() as client:
            def perform(name, method, path, body=None, expected=200, headers=None):
                start = monotonic()
                response = client.open(path, method=method, json=body, headers=headers)
                if response.status_code != expected:
                    raise RuntimeError(f'{name} returned HTTP {response.status_code}')
                report['phases'].append({'operation': name, 'seconds': round(monotonic() - start, 3), **memory()})
                return response.json

            perform('health/model load', 'GET', '/health')
            options = perform('options', 'GET', '/api/options')
            perform('dashboard', 'GET', '/api/dashboard')
            sample = options['recommendations']['synergistic'][0]
            payload = {key: sample[key] for key in ('drug1', 'drug2', 'cell_line')}
            first = perform('prediction', 'POST', '/api/predict', payload)
            account = perform('signup for comparison', 'POST', '/api/signup',
                              {'username': 'memory_probe', 'password': secrets.token_urlsafe(24)}, expected=201)
            account_header = {'X-Synergy-Account': account['user']['id']}
            cookie_name = app.config['ACCOUNT_COOKIE']
            session = client.get_cookie(cookie_name).value
            inputs = [
                {key: example[key] for key in ('drug1', 'drug2', 'cell_line')}
                for example in (*options['recommendations']['synergistic'][:2],
                                options['recommendations']['not_synergistic'][0])
            ]

            def compare(card):
                worker_client = app.test_client()
                worker_client.set_cookie(cookie_name, session)
                response = worker_client.post('/api/predict', json={**card, 'save_history': False},
                                              headers=account_header)
                if response.status_code != 200:
                    raise RuntimeError(f'Comparison prediction returned HTTP {response.status_code}')
                return response.json

            start = monotonic()
            with ThreadPoolExecutor(max_workers=2) as workers:
                cards = [
                    {'id': f'card-{index}', **card, 'result': result}
                    for index, (card, result) in enumerate(zip(inputs, workers.map(compare, inputs)), 1)
                ]
            report['phases'].append({'operation': 'comparison (3 cards, 2 workers)',
                                     'seconds': round(monotonic() - start, 3), **memory()})
            saved = perform('save comparison (3 verified results)', 'POST', '/api/comparisons',
                            {'release_id': first['release_id'], 'cards': cards}, expected=201,
                            headers={**account_header, 'Idempotency-Key': secrets.token_hex(16)})
            reopened = perform('reopen saved comparison', 'GET',
                               f"/api/comparisons/{saved['comparison']['id']}", headers=account_header)
            if saved != reopened or perform('prediction history', 'GET', '/api/history')['history']:
                raise RuntimeError('Comparison persistence or prediction history changed')
            for limit in (25, 25):
                ranking = perform('ranking (25)', 'POST', '/api/rank-combinations',
                                  {'cell_line': payload['cell_line'], 'limit': limit})
                if len(ranking['results']) != limit:
                    raise RuntimeError('Ranking result count changed')
            repeat = perform('prediction after rankings', 'POST', '/api/predict', payload)
            if first['family_scores'] != repeat['family_scores']:
                raise RuntimeError('Prediction results changed')
    print(json.dumps(report, indent=2), flush=True)
    if os.environ.get('SYNERGY_REQUIRE_512M') == '1' and memory().get('memory.max') != 512:
        raise SystemExit('This verification must run inside an actual 512 MiB cgroup.')
    # Keep headroom for Gunicorn, sockets, password hashing and concurrent requests.
    if memory()['process_peak_mib'] > 420:
        raise SystemExit('Peak process memory exceeds 420 MiB; investigate before a 512 MiB deployment.')


if __name__ == '__main__':
    main()
