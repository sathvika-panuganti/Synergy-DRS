"""Measure real serving operations under a Linux container's memory limit.

Run in a 512 MiB cgroup, with the same Python/dependencies as production:
    python -m backend.verify_memory
Uses a disposable database and never reads or writes production accounts.
"""

import json
import os
import sys
import tempfile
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
    for name in ('memory.current', 'memory.peak', 'memory.max', 'memory.events'):
        path = Path('/sys/fs/cgroup') / name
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
            def perform(name, method, path, body=None):
                start = monotonic()
                response = client.open(path, method=method, json=body)
                if response.status_code != 200:
                    raise RuntimeError(f'{name} returned HTTP {response.status_code}')
                report['phases'].append({'operation': name, 'seconds': round(monotonic() - start, 3), **memory()})
                return response.json

            perform('health/model load', 'GET', '/health')
            options = perform('options', 'GET', '/api/options')
            perform('dashboard', 'GET', '/api/dashboard')
            sample = options['recommendations']['synergistic'][0]
            payload = {key: sample[key] for key in ('drug1', 'drug2', 'cell_line')}
            first = perform('prediction', 'POST', '/api/predict', payload)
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
