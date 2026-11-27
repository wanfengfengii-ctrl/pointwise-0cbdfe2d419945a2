from dataclasses import asdict, dataclass
import json

from monitor.intake import find_received_frame
from radio_http import BusinessError, identifier, integer, positive_integer


@dataclass(frozen=True)
class EarRoute:
    port: str
    person: str
    gain: int
    input_sample: int
    contribution: int


@dataclass(frozen=True)
class EarParcel:
    origin: str
    sample: int
    limit: int
    receipt: dict
    routes: tuple[EarRoute, ...]

    def acceptance(self):
        return {
            'status': 'accepted',
            'personal': True,
            'origin': self.origin,
            'show': self.receipt['show'],
            'beat': self.receipt['beat'],
            'receipt_id': self.receipt['receipt_id'],
        }


def create_personal_schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS ear_parcels (
        show_id TEXT NOT NULL,
        beat TEXT NOT NULL,
        origin TEXT NOT NULL REFERENCES origins(origin),
        sample TEXT NOT NULL,
        sample_limit TEXT NOT NULL,
        public_receipt TEXT NOT NULL,
        routes TEXT NOT NULL,
        PRIMARY KEY (show_id, beat)
    )''')


def _parse_route(data):
    if not isinstance(data, dict):
        raise BusinessError(400, 'invalid_ear_route')
    port = identifier(data.get('port'), 'port')
    person = identifier(data.get('person'), 'person')
    gain = integer(data.get('gain'), 'gain')
    input_sample = integer(data.get('input_sample'), 'input_sample')
    contribution = integer(data.get('contribution'), 'contribution')
    if gain * input_sample != contribution:
        raise BusinessError(400, 'ear_route_mismatch', port=port)
    return EarRoute(port, person, gain, input_sample, contribution)


def _parse_parcel(payload, show, beat):
    origin = identifier(payload.get('origin'), 'origin')
    receipt_data = payload.get('receipt')
    if not isinstance(receipt_data, dict):
        raise BusinessError(400, 'invalid_public_receipt')
    receipt = {field: identifier(receipt_data.get(field), field)
               for field in ('receipt_id', 'show', 'revision', 'source_id')}
    receipt['beat'] = positive_integer(receipt_data.get('beat'), 'beat')
    if receipt['show'] != show or receipt['beat'] != beat:
        raise BusinessError(400, 'receipt_path_mismatch', show=show, beat=beat)
    sample = integer(payload.get('sample'), 'sample')
    limit = positive_integer(payload.get('limit'), 'limit')
    routes_data = payload.get('routes')
    if not isinstance(routes_data, list) or not routes_data:
        raise BusinessError(400, 'no_effective_routes')
    routes = tuple(_parse_route(item) for item in routes_data)
    if max(-limit, min(limit, sum(route.contribution for route in routes))) != sample:
        raise BusinessError(400, 'ear_sample_mismatch', show=show, beat=beat)
    return EarParcel(origin, sample, limit, receipt, routes)


def _stored(parcel):
    return {
        'origin': parcel.origin,
        'sample': str(parcel.sample),
        'limit': str(parcel.limit),
        'receipt': json.dumps(parcel.receipt),
        'routes': json.dumps([asdict(route) for route in parcel.routes]),
    }


def accept_ear_parcel(db, show, beat, payload):
    origin = identifier(payload.get('origin'), 'origin')
    if db.execute('SELECT 1 FROM origins WHERE origin = ?', (origin,)).fetchone() is None:
        raise BusinessError(404, 'unknown_origin', origin=origin)
    parcel = _parse_parcel(payload, show, beat)

    # A public frame for the same show/beat must still be the very same original.
    public = find_received_frame(db, show, beat)
    if public is not None:
        if (public.origin != parcel.origin or public.sample != parcel.sample
                or public.receipt != parcel.receipt):
            raise BusinessError(409, 'ear_parcel_conflict', show=show, beat=beat)

    prior = find_ear_parcel(db, show, beat)
    if prior is not None:
        if prior != parcel:
            raise BusinessError(409, 'ear_parcel_conflict', show=show, beat=beat)
        return prior
    stored = _stored(parcel)
    db.execute('INSERT INTO ear_parcels VALUES (?, ?, ?, ?, ?, ?, ?)',
               (show, str(beat), stored['origin'], stored['sample'], stored['limit'],
                stored['receipt'], stored['routes']))
    return parcel


def find_ear_parcel(db, show, beat):
    row = db.execute('''SELECT origin, sample, sample_limit, public_receipt, routes
        FROM ear_parcels WHERE show_id = ? AND beat = ?''', (show, str(beat))).fetchone()
    if row is None:
        return None
    return EarParcel(
        row['origin'], int(row['sample']), int(row['sample_limit']),
        json.loads(row['public_receipt']),
        tuple(EarRoute(**route) for route in json.loads(row['routes'])),
    )
