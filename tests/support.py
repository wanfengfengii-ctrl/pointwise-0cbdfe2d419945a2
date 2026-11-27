import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest
from http.client import RemoteDisconnected

from desk.service import build_director_server
from monitor.service import MonitorHandler, build_monitor_server
from radio_http import request_json


REVISION = 'evening'
SAMPLE_PATH = Path(__file__).resolve().parent.parent / 'samples' / 'weeknight.json'


def samples():
    with SAMPLE_PATH.open(encoding='utf-8') as sample_file:
        return json.load(sample_file)


class HeldResponse:
    def __init__(self):
        self._target = None
        self._lock = Lock()
        self.arrived = Event()
        self.release = Event()

    def arm(self, method, path):
        with self._lock:
            self.arrived.clear()
            self.release.clear()
            self._target = (method, path)

    def discard_if_held(self, method, path, status):
        with self._lock:
            if status != 200 or self._target != (method, path):
                return False
            self._target = None
            self.arrived.set()
        self.release.wait(10)
        return True


class _RunningServer:
    def __init__(self, server):
        self.server = server
        self.url = f'http://127.0.0.1:{server.server_port}'
        self.thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class RadioSession:
    def __init__(self):
        self.directory = TemporaryDirectory(prefix='stonebay-')
        self.director_db = Path(self.directory.name) / 'director.sqlite3'
        self.monitor_db = Path(self.directory.name) / 'monitor.sqlite3'
        self.director_server = None
        self.monitor_server = None
        self.monitor_port = 0
        self.hold = HeldResponse()

    def __enter__(self):
        try:
            self.start_monitor()
            self.start_director()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.hold.release.set()
        self.stop_director()
        self.stop_monitor()
        self.directory.cleanup()

    def start_director(self):
        server = build_director_server(self.director_db, self.monitor_db, self.monitor_server.url, port=0)
        self.director_server = _RunningServer(server)

    def stop_director(self):
        if self.director_server is not None:
            self.director_server.stop()
            self.director_server = None

    def restart_director(self):
        self.stop_director()
        self.start_director()

    def start_monitor(self):
        hold = self.hold

        class ControlledMonitor(MonitorHandler):
            def respond(self, status, body):
                if hold.discard_if_held(self.command, self.path, status):
                    self.close_connection = True
                    return
                super().respond(status, body)

        server = build_monitor_server(self.monitor_db, port=self.monitor_port)
        server.RequestHandlerClass = ControlledMonitor
        self.monitor_port = server.server_port
        self.monitor_server = _RunningServer(server)

    def stop_monitor(self):
        if self.monitor_server is not None:
            self.monitor_server.stop()
            self.monitor_server = None

    def restart_monitor(self):
        self.stop_monitor()
        self.start_monitor()

    def director(self, method, path, data=None):
        return request_json(self.director_server.url, method, path, data)

    def monitor(self, method, path, data=None):
        return request_json(self.monitor_server.url, method, path, data)

    def route(self, port, person, gain):
        return self.director('PUT', '/routes', {'port': port, 'person': person, 'gain': gain})

    def broadcast(self, show, beat, inputs, revision=REVISION):
        return self.director('POST', '/frames',
                             {'show': show, 'revision': revision, 'beat': beat, 'inputs': inputs})

    def transfer(self, show, beat):
        return self.director('POST', '/transfers', {'show': show, 'beat': beat})

    def personal_transfer(self, show, beat):
        return self.director('POST', '/transfers',
                             {'show': show, 'beat': beat, 'personal': True})

    def bind_seat(self, show, seat, person):
        return self.monitor('PUT', f'/monitor/seats/{show}/{seat}', {'person': person})

    def claim(self, request_id, seat, show, beat):
        return self.monitor('POST', '/claims',
                            {'request_id': request_id, 'seat': seat, 'show': show, 'beat': beat})

    def ear_claim(self, request_id, seat, show, beat, seat_epoch):
        return self.monitor('POST', '/claims',
                            {'request_id': request_id, 'seat': seat, 'show': show, 'beat': beat,
                             'seat_epoch': seat_epoch})

    def report(self, report_id, show):
        return self.director('POST', '/reports', {'report_id': report_id, 'show': show})


class RadioTests(unittest.TestCase):
    def setUp(self):
        self.radio = self.enterContext(RadioSession())

    def response(self, pair, status=200):
        actual_status, body = pair
        self.assertEqual(actual_status, status, body)
        return body


def print_scenario(case_id, inputs, expected, actual, downstream_expected, downstream_actual, code_paths, oracle):
    record = {
        'case_id': case_id, 'input': inputs, 'expected': expected, 'actual': actual,
        'downstream_expected': downstream_expected, 'downstream_actual': downstream_actual,
        'code_paths': code_paths, 'oracle': oracle,
    }
    print('POINTWISE_SCENARIO ' + json.dumps(record, ensure_ascii=False, sort_keys=True), flush=True)


def _expect(pair, status=200):
    actual_status, data = pair
    if actual_status != status:
        raise RuntimeError(f'expected HTTP {status}, received {actual_status}: {data}')
    return data


def _run_ear_return_demo(radio):
    """Real HTTP walkthrough: same public mix with different ear returns, the
    disconnect seat swap, and replaying an original receipt after a lost reply."""
    examples = samples()
    show = 'earcheck'
    print('--- 个人耳返演示 (ear return) ---', flush=True)

    # Seats can be bound before any pre-send; bindings are per show.
    host_binding = _expect(radio.bind_seat(show, 'host', 'A'))
    line_binding = _expect(radio.bind_seat(show, 'line', 'B'))
    print('绑定席代:', host_binding, line_binding, flush=True)

    frame1 = _expect(radio.broadcast(show, 1, examples['inputs']['three_routes']))
    frame2 = _expect(radio.broadcast(show, 2, examples['inputs']['quieter_line']))
    print('两拍公播样值:', frame1['sample'], frame2['sample'], flush=True)

    # An ordinary transfer alone leaves the personal ear return pending.
    ordinary_ack = _expect(radio.transfer(show, 1))
    pending = _expect(radio.ear_claim('ear-host-1', 'host', show, 1, 1), 202)
    print('仅普通预送时耳返请求:', pending, flush=True)
    _expect(radio.monitor('GET', '/claims/ear-host-1'), 404)

    # Personal pre-sends persist parcels both listeners can claim offline.
    for frame in (frame1, frame2):
        ack = _expect(radio.personal_transfer(show, frame['receipt']['beat']))
        assert ack['personal'] is True and ack['receipt_id'] == frame['receipt']['receipt_id']
    print('个人预送实收确认:', ack, flush=True)
    # The ordinary intake for the same original still works alongside the parcel.
    assert _expect(radio.transfer(show, 1)) == ordinary_ack

    # Re-route the backup line only after the beats aired: frozen attribution wins.
    _expect(radio.route('backup_a', 'B', 1))

    a1 = _expect(radio.ear_claim('ear-a-1', 'host', show, 1, 1))
    a2 = _expect(radio.ear_claim('ear-a-2', 'host', show, 2, 1))
    b1 = _expect(radio.ear_claim('ear-b-1', 'line', show, 1, 1))
    if (a1['sample'], a1['kept_ports']) != (9, ['line_b']):
        raise RuntimeError(f'A 第1拍耳返错误: {a1}')
    if (a2['sample'], a2['kept_ports']) != (6, ['line_b']):
        raise RuntimeError(f'A 第2拍耳返错误: {a2}')
    if (b1['sample'], b1['kept_ports']) != (10, ['backup_a', 'mic_a']):
        raise RuntimeError(f'B 第1拍耳返错误: {b1}')
    print('同公播异耳返: 公播=10; A 余声=', a1['sample'], a1['kept_ports'],
          '; B 余声=', b1['sample'], b1['kept_ports'], flush=True)
    print('重接备用线后 A 仍只听 line_b:', a1['kept_ports'], flush=True)

    # A's first claim commits, then its HTTP reply is dropped.
    radio.stop_director()
    hold = radio.hold
    hold.arm('POST', '/claims')
    with ThreadPoolExecutor(max_workers=1) as pool:
        lost = pool.submit(radio.ear_claim, 'ear-host-1', 'host', show, 1, 1)
        try:
            if not hold.arrived.wait(5):
                raise RuntimeError('断联演示：领取请求未到达返听台')
            committed = _expect(radio.monitor('GET', '/claims/ear-host-1'))
        finally:
            hold.release.set()
        try:
            lost.result(timeout=5)
            raise RuntimeError('断联演示：预期连接被切断')
        except RemoteDisconnected:
            pass

    # The director stays down; the monitor still swaps the host seat to B.
    swapped = _expect(radio.bind_seat(show, 'host', 'B'))
    print('导播停机后换席:', swapped, flush=True)
    radio.restart_monitor()

    # Original id and parameters replay the already committed receipt.
    replayed = _expect(radio.ear_claim('ear-host-1', 'host', show, 1, 1))
    if replayed != committed:
        raise RuntimeError(f'失答复领与原首执不一致: {replayed} != {committed}')
    print('失答复领同一首执:', replayed['receipt_id'], 'sample=', replayed['sample'], flush=True)

    # The old seat epoch is rejected; the new epoch now hears A's former routes.
    stale = _expect(radio.ear_claim('ear-host-2-old', 'host', show, 2, 1), 409)
    print('旧席代请求退回:', stale, flush=True)
    renewed = _expect(radio.ear_claim('ear-host-2', 'host', show, 2, swapped['seat_epoch']))
    if (renewed['sample'], renewed['kept_ports']) != (10, ['backup_a', 'mic_a']):
        raise RuntimeError(f'新席代耳返错误: {renewed}')
    print('新席代 B 听原属 A 的两路:', renewed['kept_ports'], 'sample=', renewed['sample'], flush=True)
    radio.start_director()

    # Another show: opposing routes, public 5 but B's personal residue is 7.
    # Restore the original wiring so the sample matches the frozen example material.
    _expect(radio.route('backup_a', 'A', 1))
    oppose = 'oppose-demo'
    _expect(radio.bind_seat(oppose, 'host', 'A'))
    _expect(radio.bind_seat(oppose, 'line', 'B'))
    opposing = _expect(radio.broadcast(oppose, 1, examples['inputs']['opposing_routes']))
    _expect(radio.personal_transfer(oppose, 1))
    b_oppose = _expect(radio.ear_claim('oppose-b', 'line', oppose, 1, 1))
    if opposing['sample'] != 5 or b_oppose['sample'] != 7:
        raise RuntimeError(f'对消线路耳返错误: public={opposing["sample"]}, ear={b_oppose["sample"]}')
    print('对消场: 原公播=', opposing['sample'], 'B 余声=', b_oppose['sample'],
          '保留源路=', b_oppose['kept_ports'], flush=True)

    # Pending never delivers; same id with changed parameters conflicts; queries add nothing.
    pending_again = _expect(radio.ear_claim('still-waiting', 'host', oppose, 2, 1), 202)
    _expect(radio.monitor('GET', '/claims/still-waiting'), 404)
    conflict = _expect(radio.ear_claim('oppose-b', 'host', oppose, 1, 1), 409)
    print('待收不签首执:', pending_again, '; 同号异参冲突:', conflict['error'], flush=True)
    queried = _expect(radio.monitor('GET', '/claims/oppose-b'))
    assert queried == b_oppose
    count = monitor_count_snapshot(radio)
    before_queries = count()
    _expect(radio.monitor('GET', '/claims/oppose-b'))
    _expect(radio.monitor('GET', '/claims/still-waiting'), 404)
    if count() != before_queries:
        raise RuntimeError('查询或待收新增了交付首执')
    print('查询只读取、不新增交付, 首执总数=', count(), flush=True)
    print('--- 个人耳返演示结束 ---', flush=True)


def monitor_count_snapshot(radio):
    from monitor.store import monitor_read_snapshot

    class _Count:
        def __call__(self):
            with monitor_read_snapshot(radio.monitor_db) as db:
                return db.execute('SELECT count(*) FROM claim_receipts').fetchone()[0]

    return _Count()


def main():
    examples = samples()
    show = 'demo-show'
    revision = 'demo-edition'
    with RadioSession() as radio:
        _run_ear_return_demo(radio)
        source_ids = []
        for source in examples['sources']:
            source = {**source, 'source_id': 'demo-' + source['source_id']}
            registered = _expect(radio.director('POST', '/sources', source))
            source_ids.append(registered['source_id'])
        program = _expect(radio.director('POST', '/programs',
                                        {'program_id': revision, 'source_ids': source_ids, 'limit': 10}))
        _expect(radio.route('mic_a', 'A', 2))
        opening = examples['inputs']['opening']
        signed = examples['inputs']['signed']
        preview = _expect(radio.director('POST', '/preview',
                                        {'revision': revision, 'beat': 1, 'inputs': opening}))
        _expect(radio.director('GET', f'/shows/{show}'), 404)
        first = _expect(radio.broadcast(show, 1, opening, revision))
        _expect(radio.transfer(show, 1))
        pending_report = _expect(radio.report('demo-close', show), 202)
        if pending_report['unbroadcast'] != [2] or pending_report['unclaimed'] != [
                {'beat': 1, 'seat': 'host'}, {'beat': 1, 'seat': 'line'}]:
            raise RuntimeError(f'incorrect closeout obligations: {pending_report}')
        second = _expect(radio.broadcast(show, 2, signed, revision))
        accepted = _expect(radio.transfer(show, 2))
        radio.stop_director()
        claims = [_expect(radio.claim(f'{seat}-{beat}', seat, show, beat))
                  for beat in (1, 2) for seat in ('host', 'line')]
        radio.restart_monitor()
        retry = _expect(radio.claim('host-2', 'host', show, 2))
        radio.start_director()
        sealed = _expect(radio.report('demo-close', show))
        history = _expect(radio.director('GET', '/reports/demo-close'))

        expected_samples = [10, 7, 7]
        actual_samples = [preview['sample'], second['sample'], retry['sample']]
        expected_report = {'frame_samples': [10, 7], 'claim_samples': [10, 10, 7, 7],
                           'second_receipt_id': 'air:demo-show:2'}
        actual_report = {'frame_samples': [frame['sample'] for frame in history['frames']],
                         'claim_samples': [claim['sample'] for claim in history['claims']],
                         'second_receipt_id': history['frames'][1]['receipt']['receipt_id']}
        if (actual_samples != expected_samples or actual_report != expected_report
                or first['sample'] != 10 or retry != claims[2] or history != sealed
                or history['program'] != program or history['claims'] != claims
                or retry['public_receipt'] != second['receipt']
                or accepted['receipt_id'] != second['receipt']['receipt_id']):
            raise RuntimeError(f'incorrect broadcast, claim or report: {actual_samples}, {actual_report}')
        print_scenario('offline', {'opening': opening, 'next': signed, 'mic_gain': 2, 'limit': 10},
                       expected_samples, actual_samples, expected_report, actual_report,
                       ['desk/preview.py', 'air/mix.py', 'air/frames.py', 'air/transfer.py',
                        'monitor/intake.py', 'monitor/claims.py', 'closeout/seal.py'],
                       '4×2+5=13, clipped to 10. 8×2−9=7. Both seats receive the frozen public sample.')
        print(json.dumps(history, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
