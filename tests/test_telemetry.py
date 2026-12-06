import copy
import json
import re
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]
# The published contract this producer answers to, vendored so the suite runs where mech-d is not installed.
CONTRACT = Path(__file__).resolve().parent / 'fixtures' / 'telemetry-1.json'
MECH_D_CONTRACT = Path.home() / 'tools' / 'mech-d' / 'contracts' / 'telemetry-1.json'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'shared'))
from tg_tools_cli.telemetry import collect, write_atomic, configuration, summary_cause, SUMMARY_CONTRACT
from tg_tools_cli.contract_validate import problems

NOW = 1800000000
WORKERS = [('tts-worker', 'tts-worker')]
BOUNDS = {'tts_synthesize': 7200}


def summary():
    return {'schema': 'runtime.health-summary/2', 'at': NOW, 'windowSec': 21600,
            'workloads': [{'workloadType': 'tts_synthesize', 'newestJobAt': '2027-01-15T08:00:00Z',
                           'jobsByStatus': {'dead': 0, 'succeeded': 2}, 'countsComplete': True,
                           'activeComplete': True, 'oldestActiveAgeSec': None,
                           'pastDeadline': False, 'expiredLease': False}],
            'failuresComplete': True, 'failures': [], 'supersededDeliveries': 0}


def client(value=None, health=None):
    value = summary() if value is None else value
    # Consumer fixtures must validate against the producer's shipped schema.
    assert not problems(SUMMARY_CONTRACT, value)
    return SimpleNamespace(health=lambda: health or {'ok': True, 'runtime': {'workerHeartbeats': [
        {'workerId': 'tts-worker', 'heartbeatFresh': True}]}},
        health_summary=lambda **kwargs: copy.deepcopy(value))


def run(c=None, handoffs=lambda: (False, 42), workers=WORKERS):
    return collect(c or client(), workers, BOUNDS, list(BOUNDS), ['tts'], handoffs, now=NOW)


def check(value, name):
    return next(c for c in value['checks'] if c['name'] == name)


def test_real_output_contract_and_semantic_limits():
    value = run()
    schema = json.loads(CONTRACT.read_text())
    assert problems(schema, value) == []
    assert value['state'] == 'green'
    assert value['state'] == ('red' if any(not c['ok'] for c in value['checks']) else 'green')
    assert len(value['checks']) <= 256
    assert len({c['name'] for c in value['checks']}) == len(value['checks'])
    for c in value['checks']:
        assert re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', c['name'])
        assert len(c['reason']) <= 160
    assert {m['name'] for m in value['metrics']} == {'jobs', 'newest_job_age', 'newest_handoff_age'}


def test_vendored_contract_is_the_published_one():
    if not MECH_D_CONTRACT.exists():  # mech-d is installed on the hosts that publish, not everywhere
        pytest.skip('mech-d contract not installed')
    assert CONTRACT.read_bytes() == MECH_D_CONTRACT.read_bytes(), 'refresh tests/fixtures/telemetry-1.json'


def test_green_checks_carry_reasons():
    value = run()
    assert value['state'] == 'green'
    for c in value['checks']:
        assert c['ok'] is True, c['name']
        assert c['reason'].strip(), c['name']
        assert len(c['reason']) <= 160
    assert check(value, 'controller')['reason'] == 'health ok'
    assert check(value, 'workers')['reason'] == '1 workers, heartbeats fresh'
    assert check(value, 'stuck_jobs')['reason'] == '1 workloads within their bounds'
    assert check(value, 'recent_failures')['reason'] == 'no dead jobs or deliveries in 6h'
    assert check(value, 'handoffs')['reason'] == 'no pending/staged handoff older than 900s'


def test_job_counts_are_labelled_all_time():
    value = run()
    jobs = [m for m in value['metrics'] if m['name'] == 'jobs']
    assert jobs
    for m in jobs:
        assert m['labels']['window'] == 'all'
        assert set(m['labels']) == {'workload', 'status', 'window'}
        assert m['unit'] == 'count'
    # The window label is a word like every other label key and value.
    assert all(re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', key) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', v)
               for m in jobs for key, v in m['labels'].items())
    # A capped count reading is still unknown, never labelled as a window.
    data = summary()
    data['workloads'][0]['countsComplete'] = False
    capped = run(client(data))
    assert not [m for m in capped['metrics'] if m['name'] == 'jobs']
    assert check(capped, 'stuck_jobs')['reason'].startswith('unknown:')


def test_controller_unreachable_red_unknown_no_exception_details():
    def unavailable(**kwargs):
        raise ConnectionError('PRIVATE_SECRET')
    value = run(SimpleNamespace(health=unavailable, health_summary=unavailable))
    assert value['state'] == 'red'
    for name in ('controller', 'workers', 'stuck_jobs', 'recent_failures'):
        assert not check(value, name)['ok']
        assert check(value, name)['reason'].startswith('unknown:')
    assert 'PRIVATE_SECRET' not in json.dumps(value)


@pytest.mark.parametrize('field,value', [('oldestActiveAgeSec', 7201), ('pastDeadline', True), ('expiredLease', True)])
def test_stuck_job_each_bound(field, value):
    data = summary()
    data['workloads'][0][field] = value
    assert not check(run(client(data)), 'stuck_jobs')['ok']


@pytest.mark.parametrize('kind', ['job', 'delivery'])
def test_recent_dead(kind):
    data = summary()
    data['failures'] = [{'kind': kind, 'workloadType': 'tts_synthesize', 'errorClass': 'speech_timeout', 'count': 1}]
    value = run(client(data))
    assert value['state'] == 'red'
    assert 'tts_synthesize speech_timeout' in check(value, 'recent_failures')['reason']


def test_superseded_deliveries_are_non_failures_from_producer():
    data = summary()
    data['supersededDeliveries'] = 3
    assert check(run(client(data)), 'recent_failures')['ok']


def test_controller_superseded_delivery_to_telemetry_real_path():
    from chain_harness import skip_without_controller, start_stack
    skip_without_controller()
    sys.path.insert(0, str(ROOT / 'tg-gateway'))
    from tg_gateway.runtime_client import RuntimeClient
    stack = start_stack()
    try:
        runtime = RuntimeClient(base_url=stack.controller_url, bearer_token="chain-token")
        for error in ("product_delivery_superseded", "telegram_forbidden"):
            appended = runtime.append_delivery({
                "resultOwner": "tts", "resultRoute": "tts.reply", "deliveryProvider": "telegram",
                "deliveryKind": "text_message", "deliveryKey": error, "payloadJson": {}})
            claimed = runtime.claim_delivery(claim_owner="telemetry-test",
                                             delivery_id=appended["delivery"]["deliveryId"])["delivery"]
            runtime.finalize_delivery({"deliveryId": claimed["deliveryId"], "claimToken": claimed["claimToken"],
                                       "outcome": "terminal_error", "errorClass": error})
            data = runtime.health_summary(workloads=list(BOUNDS), owners=["tts"])
            assert not problems(SUMMARY_CONTRACT, data)
            assert data["supersededDeliveries"] == 1
            value = collect(runtime, [], BOUNDS, list(BOUNDS), ["tts"], lambda: (False, None))
            if error == "product_delivery_superseded":
                assert data["failures"] == []
                assert value["state"] == "green"
            else:
                assert data["failures"] == [{"kind": "delivery", "workloadType": "tts",
                                             "errorClass": error, "count": 1}]
                assert not check(value, "recent_failures")["ok"]
    finally:
        stack.stop()


def test_worker_stale_missing_and_unreadable_configuration():
    stale = {'ok': True, 'runtime': {'workerHeartbeats': [{'workerId': 'tts-worker', 'heartbeatFresh': False}]}}
    assert not check(run(client(health=stale)), 'workers')['ok']
    assert check(run(workers=[('tts-worker', None)]), 'workers')['reason'].startswith('unknown:')
    assert check(run(workers=[('tts-worker', 'missing')]), 'workers')['reason'].startswith('unknown:')


def test_handoff_stuck_and_read_failure():
    assert not check(run(handoffs=lambda: (True, 1000)), 'handoffs')['ok']
    def failed():
        raise RuntimeError('PRIVATE_TEXT')
    value = run(handoffs=failed)
    assert check(value, 'handoffs')['reason'].startswith('unknown:')
    assert 'PRIVATE_TEXT' not in json.dumps(value)


def test_capped_and_invalid_summary_are_unknown_never_healthy():
    for field in ('countsComplete', 'activeComplete'):
        data = summary()
        data['workloads'][0][field] = False
        value = run(client(data))
        assert check(value, 'stuck_jobs')['reason'].startswith('unknown:')
        if field == 'countsComplete':
            assert not any(m['name'] == 'jobs' for m in value['metrics'])
    data = summary()
    data['failuresComplete'] = False
    assert check(run(client(data)), 'recent_failures')['reason'].startswith('unknown:')
    # The live summary is read after collect() takes `now`, so it is a little newer.
    assert check(run(client({**summary(), 'at': NOW + 0.05})), 'stuck_jobs')['ok']
    for bad in ({}, {**summary(), 'schema': 'wrong'}, {**summary(), 'schema': 'runtime.health-summary/1'}, {**summary(), 'at': NOW - 301}, {**summary(), 'at': NOW + 301},
                {**summary(), 'workloads': []}):
        c = client()
        c.health_summary = lambda **kwargs: bad
        value = run(c)
        assert check(value, 'stuck_jobs')['reason'].startswith('unknown:')
        assert not value['metrics'] or all(m['name'] == 'newest_handoff_age' for m in value['metrics'])


def test_quiet_has_no_artificial_age_alarm():
    data = summary()
    data['workloads'][0]['newestJobAt'] = None
    value = run(client(data), handoffs=lambda: (False, None))
    assert value['state'] == 'green'
    assert all(m['name'] == 'jobs' for m in value['metrics'])


def test_atomic_replacement(tmp_path):
    path = tmp_path / 'telemetry/tg-tools.json'
    write_atomic(run(), path)
    write_atomic(run(handoffs=lambda: (True, 1000)), path)
    assert json.loads(path.read_text())['state'] == 'red'
    assert list(path.parent.iterdir()) == [path]


def test_effective_config_uses_actual_worker_ids_and_pid_defaults():
    # Product config loaders are the authority, not duplicated telemetry defaults.
    tts = {'TTS_AZURE_TTS_BASE_URL': 'https://example.com', 'TTS_AZURE_TTS_KEY_CMD': 'false',
           'TTS_B2_BUCKET': 'test', 'TTS_RCLONE_REMOTE': 'test', 'TTS_FEED_URL': 'https://example.com', 'TTS_FEED_TITLE': 'test',
           'TTS_WORKER_ID': 'custom-tts', 'TTS_WORKER_LEASE_SECONDS': '8000'}
    rss = {'RSS_AUDIO_BASE_URL': 'https://example.com', 'RSS_AUDIO_B2_BUCKET': 'test', 'RSS_AUDIO_B2_REMOTE': 'test'}
    def env(unit):
        return (tts if unit == 'tts-worker' else rss if unit.startswith('rss-') else {}, 123)
    workers, bounds, workloads, owners = configuration(env)
    assert workers == [('tts-worker', 'custom-tts'), ('rss-audio-runtime-worker', 'rss-audio-123'),
                       ('rss-audio-transcribe-runtime-worker', 'rss-audio-123-transcribe'),
                       ('meeting-summary-runtime-worker', 'meeting-summary-worker-123')]
    assert bounds['tts_synthesize'] == 8000
    assert bounds['meeting_summary'] == 7380
    assert 'meeting_note' in workloads
    assert 'transcribe-audio' in owners


def test_dry_run_never_writes(monkeypatch, capsys):
    import tg_tools_cli.telemetry as module
    sys.path.insert(0, str(ROOT / 'tg-gateway'))
    monkeypatch.setattr(module, 'configuration', lambda: (WORKERS, BOUNDS, list(BOUNDS), ['tts']))
    monkeypatch.setattr(module, 'collect', lambda *args: run())
    monkeypatch.setattr(module, 'write_atomic', lambda *args: pytest.fail('dry run wrote file'))
    module.run(SimpleNamespace(dry_run=True))
    assert json.loads(capsys.readouterr().out)['schema'] == 'telemetry/1'


def test_handoffs_use_gateway_database_readonly_and_never_fetch_payloads(monkeypatch):
    import psycopg
    from tg_tools_cli.telemetry import handoff_health
    sys.path.insert(0, str(ROOT / 'tg-gateway'))
    calls = []
    class Cursor:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def execute(self, sql):
            assert 'intent_json' not in sql and 'last_error' not in sql
            assert 'EXISTS' in sql and 'LIMIT 1' in sql
        def fetchone(self):
            return True, 901.0
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def cursor(self):
            return Cursor()
    def connect(dsn, **kwargs):
        assert 'default_transaction_read_only=on' in kwargs['options']
        assert 'statement_timeout=1000' in kwargs['options']
        calls.append(dsn)
        return Connection()
    monkeypatch.setattr(psycopg, 'connect', connect)
    assert handoff_health(lambda unit: ({'TG_GATEWAY_DATABASE_URL': 'test-gateway-db'}, 123)) == (True, 901.0)
    assert calls == ['test-gateway-db']


def test_existing_gateway_client_reads_health_and_summary_without_private_list_apis():
    sys.path.insert(0, str(ROOT / 'tg-gateway'))
    from tg_gateway.runtime_client import RuntimeClient
    calls = []
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self):
            return json.dumps(summary()).encode()
    def urlopen(request, timeout):
        calls.append(request.full_url)
        assert request.method == 'GET' and timeout == 3
        return Response()
    c = RuntimeClient(base_url='http://localhost:8787', timeout=3, urlopen=urlopen)
    c.health()
    value = c.health_summary(workloads=['tts_synthesize'], owners=['tts'])
    assert not problems(SUMMARY_CONTRACT, value)
    assert calls[0].endswith('/healthz')
    assert '/v2/health-summary?' in calls[1] and 'windowSec=21600' in calls[1]


def test_invalid_heartbeat_is_unknown():
    invalid = {'ok': True, 'runtime': {'workerHeartbeats': [{'workerId': 'tts-worker', 'heartbeatFresh': 'yes'}]}}
    assert check(run(client(health=invalid)), 'workers')['reason'].startswith('unknown:')


def runtime_client_error(message, **kwargs):
    sys.path.insert(0, str(ROOT / 'tg-gateway'))
    from tg_gateway.runtime_client import RuntimeClientError
    return RuntimeClientError(message, **kwargs)


def raising(error):
    def call(**kwargs):
        raise error
    return call


def test_cause_http_status_is_named():
    # An HTTP failure keeps its status code: 401, 5xx and a timeout are now distinct.
    error = runtime_client_error('controller rejected the request', status_code=401)
    value = run(SimpleNamespace(health=raising(error), health_summary=raising(error)))
    assert value['state'] == 'red'
    assert check(value, 'controller')['reason'] == 'unknown: controller health unavailable or invalid (http 401)'
    assert check(value, 'stuck_jobs')['reason'] == 'unknown: controller summary unavailable or invalid (http 401)'
    assert check(value, 'recent_failures')['reason'] == 'unknown: controller summary unavailable or invalid (http 401)'
    # A read that failed is no health at all, so the heartbeat reader names its own TypeError.
    assert check(value, 'workers')['reason'] == (
        'unknown: controller worker heartbeats unavailable or invalid (TypeError)')
    assert all(len(c['reason']) <= 160 for c in value['checks'])
    assert 'rejected' not in json.dumps(value)


@pytest.mark.parametrize('error', [
    lambda: runtime_client_error('runtime request failed: connection refused'),
    lambda: runtime_client_error('runtime request failed: [Errno -2] Name or service not known'),
    lambda: TimeoutError('timed out'),
    lambda: URLError('tunnel connection failed'),
    lambda: ConnectionResetError('connection reset by peer')])
def test_cause_unreachable(error):
    # No status code, a timeout or a transport error is the one coarse class.
    exc = error()
    assert summary_cause(exc) == 'unreachable'
    value = run(SimpleNamespace(health=raising(exc), health_summary=raising(exc)))
    assert check(value, 'controller')['reason'] == 'unknown: controller health unavailable or invalid (unreachable)'
    assert check(value, 'stuck_jobs')['reason'] == 'unknown: controller summary unavailable or invalid (unreachable)'
    assert check(value, 'recent_failures')['reason'] == 'unknown: controller summary unavailable or invalid (unreachable)'


@pytest.mark.parametrize('data,message', [
    ({**summary(), 'schema': 'runtime.health-summary/1'}, 'invalid summary'),
    ({**summary(), 'windowSec': 3600}, 'incomplete summary'),
    ({**summary(), 'failures': [{'kind': 'job', 'workloadType': 'tts_synthesize',
                                 'errorClass': 'bad class', 'count': 1}]}, 'invalid failure')])
def test_cause_is_the_fixed_rejection_message(data, message):
    # collect()'s own rejections are fixed text, so they are published verbatim.
    c = client()
    c.health_summary = lambda **kwargs: data
    value = run(c)
    assert check(value, 'stuck_jobs')['reason'] == f'unknown: controller summary unavailable or invalid ({message})'
    assert check(value, 'recent_failures')['reason'] == f'unknown: controller summary unavailable or invalid ({message})'


def test_cause_type_error_from_a_bad_summary_field():
    # A summary field of a shape the reader cannot compare raises TypeError from
    # the read; only the type name is named, never the message.
    error = TypeError("'<' not supported between instances of 'dict' and 'int'")
    value = run(SimpleNamespace(health=lambda: {'ok': True, 'runtime': {'workerHeartbeats': [
        {'workerId': 'tts-worker', 'heartbeatFresh': True}]}}, health_summary=raising(error)))
    assert summary_cause(error) == 'TypeError'
    assert check(value, 'stuck_jobs')['reason'] == 'unknown: controller summary unavailable or invalid (TypeError)'
    assert check(value, 'recent_failures')['reason'] == 'unknown: controller summary unavailable or invalid (TypeError)'
    assert 'not supported between' not in json.dumps(value)


def test_no_reason_ever_carries_a_bearer_token():
    token = 'Bearer secret'
    with_status = runtime_client_error(f'runtime rejected Authorization: {token}', status_code=500,
                                       payload={'Authorization': token})
    without_status = runtime_client_error(f'connection refused for Authorization: {token}')
    values = [run(SimpleNamespace(health=lambda: {'ok': True, 'runtime': {'workerHeartbeats': [
                  {'workerId': 'tts-worker', 'heartbeatFresh': True}]}}, health_summary=raising(e)))
              for e in (with_status, without_status)]
    assert check(values[0], 'stuck_jobs')['reason'].endswith('(http 500)')
    assert check(values[1], 'stuck_jobs')['reason'].endswith('(unreachable)')
    # A payload field still reaches the reader's own parser, whose ValueError text
    # would quote it: the cause names the type and nothing else.
    data = summary()
    data['workloads'][0]['newestJobAt'] = token
    value = run(client(data))
    assert check(value, 'stuck_jobs')['reason'] == 'unknown: controller summary unavailable or invalid (ValueError)'
    for payload in values + [value]:
        assert token not in json.dumps(payload)
        assert all('secret' not in c['reason'] for c in payload['checks'])
