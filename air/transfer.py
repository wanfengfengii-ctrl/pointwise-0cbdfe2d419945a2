import argparse
from dataclasses import asdict
from http.client import HTTPException
import json
from urllib.parse import quote

from air.frames import find_frame
from air.store import director_read
from radio_http import BusinessError, STATION_ORIGIN, identifier, positive_integer, request_json


def public_transfer_payload(frame):
    return {'origin': STATION_ORIGIN, 'sample': frame.sample, 'receipt': asdict(frame.receipt)}


def personal_transfer_payload(frame, limit):
    return {
        'origin': STATION_ORIGIN,
        'sample': frame.sample,
        'limit': limit,
        'receipt': asdict(frame.receipt),
        'routes': [asdict(route) for route in frame.routes],
    }


def _post_to_monitor(monitor_url, path, payload):
    try:
        status, result = request_json(monitor_url, 'PUT', path, payload)
    except (OSError, HTTPException) as error:
        raise BusinessError(503, 'monitor_unavailable') from error
    except ValueError as error:
        raise BusinessError(502, 'invalid_acceptance') from error
    return status, result


def send_public_frame(database, monitor_url, show, beat):
    with director_read(database) as db:
        frame = find_frame(db, show, beat)
        if frame is None:
            raise BusinessError(404, 'unknown_frame', show=show, beat=beat)
    payload = public_transfer_payload(frame)
    path = f'/monitor/frames/{quote(show, safe="")}/{beat}'
    status, result = _post_to_monitor(monitor_url, path, payload)
    if status == 200:
        expected = {
            'status': 'accepted', 'origin': payload['origin'], 'show': show, 'beat': beat,
            'receipt_id': frame.receipt.receipt_id,
        }
        if result != expected:
            raise BusinessError(502, 'invalid_acceptance')
    return status, result


def send_personal_frame(database, monitor_url, show, beat):
    from program.lookup import get_revision

    with director_read(database) as db:
        frame = find_frame(db, show, beat)
        if frame is None:
            raise BusinessError(404, 'unknown_frame', show=show, beat=beat)
        limit = get_revision(db, frame.receipt.revision).limit
    payload = personal_transfer_payload(frame, limit)
    path = f'/monitor/ear-frames/{quote(show, safe="")}/{beat}'
    status, result = _post_to_monitor(monitor_url, path, payload)
    if status == 200:
        expected = {
            'status': 'accepted', 'personal': True, 'origin': payload['origin'],
            'show': show, 'beat': beat, 'receipt_id': frame.receipt.receipt_id,
        }
        if result != expected:
            raise BusinessError(502, 'invalid_acceptance')
    return status, result


def main():
    parser = argparse.ArgumentParser(description='预送一份已冻结的公播拍')
    parser.add_argument('--db', required=True)
    parser.add_argument('--monitor-url', required=True)
    parser.add_argument('--show', required=True)
    parser.add_argument('--beat', required=True, type=int)
    parser.add_argument('--personal', action='store_true', help='按个人耳返预送')
    args = parser.parse_args()
    try:
        show = identifier(args.show, 'show')
        beat = positive_integer(args.beat, 'beat')
        if args.personal:
            status, result = send_personal_frame(args.db, args.monitor_url, show, beat)
        else:
            status, result = send_public_frame(args.db, args.monitor_url, show, beat)
    except BusinessError as error:
        status, result = error.status, error.payload
    print(json.dumps(result, ensure_ascii=False))
    return 0 if status == 200 else 1


if __name__ == '__main__':
    raise SystemExit(main())
