from dataclasses import dataclass

from monitor.intake import find_received_frame
from monitor.personal import find_ear_parcel
from monitor.receipts import find_receipt, record_first_delivery, record_personal_delivery
from monitor.seats import require_current_epoch, require_ordinary_seat
from radio_http import BusinessError, identifier, positive_integer


@dataclass(frozen=True)
class ClaimRequest:
    request_id: str
    seat: str
    show: str
    beat: int
    seat_epoch: int | None = None

    @property
    def personal(self):
        return self.seat_epoch is not None

    @classmethod
    def from_payload(cls, body):
        seat_epoch = body.get('seat_epoch')
        if seat_epoch is not None:
            seat_epoch = positive_integer(seat_epoch, 'seat_epoch')
        return cls(identifier(body.get('request_id'), 'request_id'),
                   identifier(body.get('seat'), 'seat'), identifier(body.get('show'), 'show'),
                   positive_integer(body.get('beat'), 'beat'), seat_epoch)

    def matches(self, prior):
        if (self.seat, self.show, self.beat) != (prior.seat, prior.show, prior.beat):
            return False
        prior_epoch = getattr(prior, 'seat_epoch', None)
        if self.seat_epoch is None:
            return prior_epoch is None
        return prior_epoch == self.seat_epoch and getattr(prior, 'person', None) is not None


def _clip(sample, limit):
    return max(-limit, min(limit, sample))


def _personal_sample(parcel, person):
    kept = tuple(route for route in parcel.routes if route.person != person)
    kept_ports = tuple(sorted(route.port for route in kept))
    sample = _clip(sum(route.contribution for route in kept), parcel.limit)
    return sample, kept_ports


def claim_public_frame(db, request):
    prior = find_receipt(db, request.request_id)
    if prior is not None:
        if not request.matches(prior):
            raise BusinessError(409, 'claim_request_conflict', request_id=request.request_id)
        return prior
    require_ordinary_seat(db, request.seat)

    if request.personal:
        person = require_current_epoch(db, request.show, request.seat, request.seat_epoch)
        parcel = find_ear_parcel(db, request.show, request.beat)
        if parcel is None:
            return None
        sample, kept_ports = _personal_sample(parcel, person)
        return record_personal_delivery(db, request.request_id, request.seat, parcel,
                                        person, request.seat_epoch, kept_ports, sample)

    frame = find_received_frame(db, request.show, request.beat)
    if frame is None:
        return None
    return record_first_delivery(db, request.request_id, request.seat, frame)
