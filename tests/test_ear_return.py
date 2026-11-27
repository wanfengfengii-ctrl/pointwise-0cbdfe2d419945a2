from concurrent.futures import ThreadPoolExecutor
from http.client import RemoteDisconnected

from monitor.store import monitor_read_snapshot
from tests.support import RadioTests, samples


EAR_SHOW = 'earcheck'


class EarReturnTests(RadioTests):
    def bind_default_seats(self, show=EAR_SHOW):
        host = self.response(self.radio.bind_seat(show, 'host', 'A'))
        line = self.response(self.radio.bind_seat(show, 'line', 'B'))
        self.assertEqual(host, {'show': show, 'seat': 'host', 'person': 'A', 'seat_epoch': 1})
        self.assertEqual(line, {'show': show, 'seat': 'line', 'person': 'B', 'seat_epoch': 1})
        return host, line

    def broadcast_sample(self, beat, sample_name):
        inputs = samples()['inputs'][sample_name]
        frame = self.response(self.radio.broadcast(EAR_SHOW, beat, inputs))
        self.assertEqual(frame['sample'], 10)
        return frame

    def test_seat_bindings_are_per_show_epochs_and_persist(self):
        first = self.response(self.radio.bind_seat('one', 'host', 'A'))
        self.assertEqual(first['seat_epoch'], 1)
        repeat = self.response(self.radio.bind_seat('one', 'host', 'A'))
        self.assertEqual(repeat['seat_epoch'], 1)
        changed = self.response(self.radio.bind_seat('one', 'host', 'B'))
        self.assertEqual(changed, {'show': 'one', 'seat': 'host', 'person': 'B', 'seat_epoch': 2})
        # Bindings are independent per show.
        other = self.response(self.radio.bind_seat('two', 'host', 'B'))
        self.assertEqual(other['seat_epoch'], 1)
        line = self.response(self.radio.bind_seat('one', 'line', 'A'))
        self.assertEqual(line['seat_epoch'], 1)
        # The two seats may be handed to either listener independently.
        self.response(self.radio.bind_seat('one', 'line', 'B'))
        error = self.response(self.radio.bind_seat('one', 'absent', 'A'), 404)
        self.assertEqual(error['error'], 'unknown_seat')
        error = self.response(self.radio.bind_seat('one', 'host', 'C'), 404)
        self.assertEqual(error['error'], 'unknown_person')
        self.radio.restart_monitor()
        retained = self.response(self.radio.bind_seat('one', 'host', 'B'))
        self.assertEqual(retained['seat_epoch'], 2)

    def test_personal_transfer_waits_for_persistent_parcel(self):
        self.bind_default_seats()
        frame1 = self.broadcast_sample(1, 'three_routes')
        # An ordinary transfer alone never satisfies the personal pre-send.
        ordinary = self.response(self.radio.transfer(EAR_SHOW, 1))
        self.assertNotIn('personal', ordinary)
        # Explicit false is exactly the ordinary pre-send path.
        explicit_false = self.response(self.radio.director(
            'POST', '/transfers', {'show': EAR_SHOW, 'beat': 1, 'personal': False}))
        self.assertEqual(explicit_false, ordinary)
        bad = self.response(self.radio.director(
            'POST', '/transfers', {'show': EAR_SHOW, 'beat': 1, 'personal': 'yes'}), 400)
        self.assertEqual(bad['error'], 'invalid_boolean')
        self.assertEqual(self.response(
            self.radio.ear_claim('ear-host-1', 'host', EAR_SHOW, 1, 1), 202),
            {'status': 'pending', 'show': EAR_SHOW, 'beat': 1})
        self.response(self.radio.monitor('GET', '/claims/ear-host-1'), 404)

        personal = self.response(self.radio.personal_transfer(EAR_SHOW, 1))
        self.assertEqual(personal, {
            'status': 'accepted', 'personal': True, 'origin': 'stonebay',
            'show': EAR_SHOW, 'beat': 1, 'receipt_id': frame1['receipt']['receipt_id']})
        # Replaying the same original parcel re-delivers the same acceptance.
        self.assertEqual(self.response(self.radio.personal_transfer(EAR_SHOW, 1)), personal)
        # The ordinary intake and the personal parcel coexist on the same original.
        self.assertEqual(self.response(self.radio.transfer(EAR_SHOW, 1)), ordinary)

    def test_ear_claims_exclude_frozen_owner_routes_and_clip_once(self):
        self.bind_default_seats()
        frame1 = self.broadcast_sample(1, 'three_routes')
        frame2 = self.broadcast_sample(2, 'quieter_line')
        for beat in (1, 2):
            self.response(self.radio.transfer(EAR_SHOW, beat))
            self.response(self.radio.personal_transfer(EAR_SHOW, beat))

        a1 = self.response(self.radio.ear_claim('ear-a-1', 'host', EAR_SHOW, 1, 1))
        self.assertEqual(a1['sample'], 9)
        self.assertEqual(a1['kept_ports'], ['line_b'])
        self.assertEqual(a1['person'], 'A')
        self.assertEqual(a1['seat_epoch'], 1)
        self.assertEqual(a1['public_receipt'], frame1['receipt'])
        self.assertEqual(a1['receipt_id'], 'listen:1')

        a2 = self.response(self.radio.ear_claim('ear-a-2', 'host', EAR_SHOW, 2, 1))
        self.assertEqual((a2['sample'], a2['kept_ports']), (6, ['line_b']))
        self.assertEqual(a2['public_receipt'], frame2['receipt'])

        b1 = self.response(self.radio.ear_claim('ear-b-1', 'line', EAR_SHOW, 1, 1))
        self.assertEqual(b1['sample'], 10)
        self.assertEqual(b1['kept_ports'], ['backup_a', 'mic_a'])
        self.assertEqual(b1['person'], 'B')
        self.assertEqual(b1['public_receipt'], frame1['receipt'])
        self.assertEqual(b1['receipt_id'], 'listen:3')

        # Same public sample, different personal ear returns.
        self.assertEqual(frame1['sample'], frame2['sample'])
        self.assertNotEqual((a1['sample'], a1['kept_ports']), (b1['sample'], b1['kept_ports']))

        # Replaying the exact same parameters returns the stored receipt without a new delivery.
        self.assertEqual(self.response(
            self.radio.ear_claim('ear-a-1', 'host', EAR_SHOW, 1, 1)), a1)
        self.assertEqual(self.response(self.radio.monitor('GET', '/claims/ear-a-1')), a1)
        with monitor_read_snapshot(self.radio.monitor_db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM claim_receipts').fetchone()[0], 3)

    def test_rerouted_backup_line_after_broadcast_keeps_frozen_attribution(self):
        self.bind_default_seats()
        self.broadcast_sample(1, 'three_routes')
        self.response(self.radio.personal_transfer(EAR_SHOW, 1))
        # Reconnect the backup line only after the beat aired; the frozen original governs.
        self.response(self.radio.route('backup_a', 'B', 1))
        claim = self.response(self.radio.ear_claim('frozen-a', 'host', EAR_SHOW, 1, 1))
        self.assertEqual((claim['sample'], claim['kept_ports']), (9, ['line_b']))
        b_claim = self.response(self.radio.ear_claim('frozen-b', 'line', EAR_SHOW, 1, 1))
        self.assertEqual(b_claim['kept_ports'], ['backup_a', 'mic_a'])

    def test_ear_claim_without_binding_or_with_stale_epoch_is_rejected(self):
        self.broadcast_sample(1, 'three_routes')
        self.response(self.radio.personal_transfer(EAR_SHOW, 1))
        unbound = self.response(
            self.radio.ear_claim('no-seat', 'host', EAR_SHOW, 1, 1), 409)
        self.assertEqual(unbound['error'], 'seat_not_bound')
        # A boolean or zero is never a legal seat epoch.
        self.assertEqual(self.response(
            self.radio.ear_claim('bad-epoch', 'host', EAR_SHOW, 1, True), 400)['error'],
            'invalid_integer')
        self.assertEqual(self.response(
            self.radio.ear_claim('zero-epoch', 'host', EAR_SHOW, 1, 0), 400)['error'],
            'not_positive')
        self.response(self.radio.bind_seat(EAR_SHOW, 'host', 'A'))
        stale = self.response(
            self.radio.ear_claim('old-epoch', 'host', EAR_SHOW, 1, 7), 409)
        self.assertEqual(stale['error'], 'stale_seat_epoch')
        self.assertEqual(stale['current_epoch'], 1)
        # Rejected requests sign no receipt and can be retried with the current epoch.
        self.response(self.radio.monitor('GET', '/claims/old-epoch'), 404)
        ok = self.response(self.radio.ear_claim('old-epoch', 'host', EAR_SHOW, 1, 1))
        self.assertEqual(ok['sample'], 9)

    def test_lost_reply_then_seat_swap_replays_original_receipt(self):
        self.bind_default_seats()
        self.broadcast_sample(1, 'three_routes')
        self.broadcast_sample(2, 'quieter_line')
        for beat in (1, 2):
            self.response(self.radio.personal_transfer(EAR_SHOW, beat))
        self.radio.stop_director()

        hold = self.radio.hold
        hold.arm('POST', '/claims')
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(self.radio.ear_claim, 'ear-host-1', 'host', EAR_SHOW, 1, 1)
            try:
                self.assertTrue(hold.arrived.wait(5), 'claim never reached the committed response')
                committed = self.response(self.radio.monitor('GET', '/claims/ear-host-1'))
                self.assertEqual(committed['sample'], 9)
            finally:
                hold.release.set()
            with self.assertRaises(RemoteDisconnected):
                request.result(timeout=5)

        # While the director stays down, the monitor can still re-seat.
        swapped = self.response(self.radio.bind_seat(EAR_SHOW, 'host', 'B'))
        self.assertEqual(swapped['seat_epoch'], 2)
        self.radio.restart_monitor()

        # Original request id and parameters replay the already committed receipt unchanged.
        replay = self.response(self.radio.ear_claim('ear-host-1', 'host', EAR_SHOW, 1, 1))
        self.assertEqual(replay, committed)

        # The old epoch under a new request id is refused; the new epoch hears A's routes.
        old = self.response(self.radio.ear_claim('ear-host-2-old', 'host', EAR_SHOW, 2, 1), 409)
        self.assertEqual(old['error'], 'stale_seat_epoch')
        new = self.response(self.radio.ear_claim('ear-host-2', 'host', EAR_SHOW, 2, 2))
        self.assertEqual(new['sample'], 10)
        self.assertEqual(new['kept_ports'], ['backup_a', 'mic_a'])
        self.assertEqual(new['person'], 'B')
        self.assertEqual(new['seat_epoch'], 2)

    def test_same_request_id_changed_parameters_conflicts_across_kinds(self):
        self.bind_default_seats()
        self.broadcast_sample(1, 'three_routes')
        self.response(self.radio.transfer(EAR_SHOW, 1))
        self.response(self.radio.personal_transfer(EAR_SHOW, 1))

        public = self.response(self.radio.claim('shared-id', 'host', EAR_SHOW, 1))
        self.assertEqual(public['sample'], 10)
        conflict = self.response(
            self.radio.ear_claim('shared-id', 'host', EAR_SHOW, 1, 1), 409)
        self.assertEqual(conflict['error'], 'claim_request_conflict')
        # A personal id reused with different epoch is also a conflict.
        personal = self.response(self.radio.ear_claim('ear-id', 'host', EAR_SHOW, 1, 1))
        self.response(self.radio.bind_seat(EAR_SHOW, 'host', 'B'))
        changed = self.response(self.radio.ear_claim('ear-id', 'host', EAR_SHOW, 1, 2), 409)
        self.assertEqual(changed['error'], 'claim_request_conflict')
        # The stored receipts stay readable by the original ids.
        self.assertEqual(self.response(self.radio.monitor('GET', '/claims/shared-id')), public)
        self.assertEqual(self.response(self.radio.monitor('GET', '/claims/ear-id')), personal)

    def test_pending_and_queries_add_no_delivery(self):
        self.bind_default_seats()
        self.broadcast_sample(1, 'three_routes')
        for _ in range(2):
            pending = self.response(
                self.radio.ear_claim('waiting', 'host', EAR_SHOW, 1, 1), 202)
            self.assertEqual(pending, {'status': 'pending', 'show': EAR_SHOW, 'beat': 1})
        self.response(self.radio.monitor('GET', '/claims/waiting'), 404)
        with monitor_read_snapshot(self.radio.monitor_db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM claim_receipts').fetchone()[0], 0)
        self.response(self.radio.personal_transfer(EAR_SHOW, 1))
        delivered = self.response(self.radio.ear_claim('waiting', 'host', EAR_SHOW, 1, 1))
        self.assertEqual(delivered['sample'], 9)
        # Querying never creates another delivery.
        for _ in range(2):
            self.assertEqual(
                self.response(self.radio.monitor('GET', '/claims/waiting')), delivered)
        with monitor_read_snapshot(self.radio.monitor_db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM claim_receipts').fetchone()[0], 1)

    def test_conflicting_ear_parcel_is_rejected_and_original_kept(self):
        self.bind_default_seats()
        frame = self.broadcast_sample(1, 'three_routes')
        self.response(self.radio.personal_transfer(EAR_SHOW, 1))
        altered = {
            'origin': 'stonebay', 'sample': frame['sample'], 'limit': 10,
            'receipt': frame['receipt'],
            'routes': [dict(route, input_sample=route['input_sample'] + 1,
                            contribution=route['contribution'] + 1)
                       for route in frame['routes']],
        }
        conflict = self.response(
            self.radio.monitor('PUT', f'/monitor/ear-frames/{EAR_SHOW}/1', altered), 409)
        self.assertEqual(conflict['error'], 'ear_parcel_conflict')
        claim = self.response(self.radio.ear_claim('kept-original', 'host', EAR_SHOW, 1, 1))
        self.assertEqual((claim['sample'], claim['kept_ports']), (9, ['line_b']))

    def test_personal_receipts_never_cover_ordinary_seat_obligations(self):
        self.bind_default_seats()
        self.broadcast_sample(1, 'three_routes')
        self.response(self.radio.transfer(EAR_SHOW, 1))
        self.response(self.radio.personal_transfer(EAR_SHOW, 1))
        # Even when the personal sample equals the public sample, ordinary seats remain owed.
        personal = self.response(self.radio.ear_claim('ear-only-a', 'host', EAR_SHOW, 1, 1))
        self.assertEqual(personal['sample'], 9)
        unsettled = self.response(self.radio.report('ear-close', EAR_SHOW), 202)
        self.assertEqual(unsettled['unclaimed'], [
            {'beat': 1, 'seat': 'host'}, {'beat': 1, 'seat': 'line'}])

        ordinary_host = self.response(self.radio.claim('pub-host', 'host', EAR_SHOW, 1))
        unsettled = self.response(self.radio.report('ear-close', EAR_SHOW), 202)
        self.assertEqual(unsettled['unclaimed'], [{'beat': 1, 'seat': 'line'}])
        ordinary_line = self.radio.claim('pub-line', 'line', EAR_SHOW, 1)
        # Finish beat 2 through the ordinary flow so the show can seal.
        self.broadcast_sample(2, 'quieter_line')
        self.response(self.radio.transfer(EAR_SHOW, 2))
        host2 = self.response(self.radio.claim('pub-host-2', 'host', EAR_SHOW, 2))
        line2 = self.response(self.radio.claim('pub-line-2', 'line', EAR_SHOW, 2))
        ordinary_line = self.response(ordinary_line)
        sealed = self.response(self.radio.report('ear-close', EAR_SHOW))
        self.assertEqual(sealed['claims'], [ordinary_host, ordinary_line, host2, line2])
        # Stored closeout and old receipts still read by their original ids.
        self.assertEqual(
            self.response(self.radio.director('GET', '/reports/ear-close')), sealed)
        self.assertEqual(
            self.response(self.radio.monitor('GET', '/claims/ear-only-a')), personal)

    def test_opposing_routes_personal_sample_and_public_differ(self):
        self.bind_default_seats('oppose')
        frame = self.response(
            self.radio.broadcast('oppose', 1, samples()['inputs']['opposing_routes']))
        self.assertEqual(frame['sample'], 5)
        self.response(self.radio.personal_transfer('oppose', 1))
        claim = self.response(self.radio.ear_claim('oppose-b', 'line', 'oppose', 1, 1))
        self.assertEqual(claim['sample'], 7)
        self.assertEqual(claim['public_receipt'], frame['receipt'])
        self.assertEqual(claim['kept_ports'], ['backup_a', 'mic_a'])
        # B is bound to the line seat; the host seat belongs to A.
        host = self.response(self.radio.ear_claim('oppose-a', 'host', 'oppose', 1, 1))
        self.assertEqual((host['sample'], host['kept_ports']), (-2, ['line_b']))

    def test_all_owner_routes_excluded_leaves_zero_and_empty_ports(self):
        # Re-route every frozen line to A so the whole original belongs to one listener.
        self.response(self.radio.route('line_b', 'A', 1))
        self.response(self.radio.bind_seat('solo', 'host', 'A'))
        self.response(self.radio.bind_seat('solo', 'line', 'A'))
        frame = self.response(
            self.radio.broadcast('solo', 1, samples()['inputs']['three_routes']))
        self.response(self.radio.personal_transfer('solo', 1))
        claim = self.response(self.radio.ear_claim('solo-host', 'host', 'solo', 1, 1))
        self.assertEqual((claim['sample'], claim['kept_ports']), (0, []))
        self.assertEqual(claim['public_receipt'], frame['receipt'])
        # A zero-contribution retained route still gets listed by port name.
        self.response(self.radio.route('line_b', 'B', 0))
        zero_frame = self.response(
            self.radio.broadcast('solo', 2, {'mic_a': 4, 'line_b': 9}))
        self.assertEqual(zero_frame['sample'], 4)
        self.response(self.radio.personal_transfer('solo', 2))
        zero_claim = self.response(self.radio.ear_claim('solo-host-2', 'host', 'solo', 2, 1))
        self.assertEqual((zero_claim['sample'], zero_claim['kept_ports']), (0, ['line_b']))
