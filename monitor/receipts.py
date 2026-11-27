from dataclasses import dataclass
import json


@dataclass(frozen=True)
class ClaimReceipt:
    receipt_id: str
    sequence: int
    request_id: str
    seat: str
    show: str
    beat: int
    origin: str
    sample: int
    public_receipt: dict


@dataclass(frozen=True)
class EarClaimReceipt:
    receipt_id: str
    sequence: int
    request_id: str
    seat: str
    show: str
    beat: int
    origin: str
    sample: int
    public_receipt: dict
    person: str
    seat_epoch: int
    kept_ports: tuple[str, ...]


def create_receipt_schema(db):
    columns_row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'claim_receipts'").fetchone()
    if columns_row is not None:
        columns = {row['name'] for row in db.execute('PRAGMA table_info(claim_receipts)')}
        if {'kind', 'person', 'seat_epoch', 'kept_ports'}.issubset(columns):
            db.execute('CREATE INDEX IF NOT EXISTS show_claim_order ON claim_receipts (show_id, sequence)')
            return
        db.execute('''CREATE TABLE claim_receipts_v2 (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL CHECK (kind IN ('public', 'personal')),
            seat TEXT NOT NULL REFERENCES ordinary_seats(seat),
            show_id TEXT NOT NULL,
            beat TEXT NOT NULL,
            origin TEXT NOT NULL REFERENCES origins(origin),
            sample TEXT NOT NULL,
            public_receipt TEXT NOT NULL,
            person TEXT,
            seat_epoch TEXT,
            kept_ports TEXT
        )''')
        db.execute('''INSERT OR IGNORE INTO claim_receipts_v2
            (sequence, request_id, kind, seat, show_id, beat, origin, sample, public_receipt,
             person, seat_epoch, kept_ports)
            SELECT sequence, request_id, 'public', seat, show_id, beat, origin, sample,
                   public_receipt, NULL, NULL, NULL FROM claim_receipts''')
        db.execute('DROP TABLE claim_receipts')
        db.execute('ALTER TABLE claim_receipts_v2 RENAME TO claim_receipts')
        db.execute('CREATE INDEX IF NOT EXISTS show_claim_order ON claim_receipts (show_id, sequence)')
        return
    db.execute('''CREATE TABLE claim_receipts (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK (kind IN ('public', 'personal')),
        seat TEXT NOT NULL REFERENCES ordinary_seats(seat),
        show_id TEXT NOT NULL,
        beat TEXT NOT NULL,
        origin TEXT NOT NULL REFERENCES origins(origin),
        sample TEXT NOT NULL,
        public_receipt TEXT NOT NULL,
        person TEXT,
        seat_epoch TEXT,
        kept_ports TEXT
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS show_claim_order ON claim_receipts (show_id, sequence)')


def _load_receipt(row):
    if row['kind'] == 'personal':
        return EarClaimReceipt(
            f'listen:{row["sequence"]}', row['sequence'], row['request_id'], row['seat'],
            row['show_id'], int(row['beat']), row['origin'], int(row['sample']),
            json.loads(row['public_receipt']), row['person'], int(row['seat_epoch']),
            tuple(json.loads(row['kept_ports'])),
        )
    return ClaimReceipt(f'listen:{row["sequence"]}', row['sequence'], row['request_id'],
                        row['seat'], row['show_id'], int(row['beat']), row['origin'],
                        int(row['sample']), json.loads(row['public_receipt']))


def find_receipt(db, request_id):
    row = db.execute('SELECT * FROM claim_receipts WHERE request_id = ?',
                     (request_id,)).fetchone()
    return None if row is None else _load_receipt(row)


def record_first_delivery(db, request_id, seat, frame):
    original = frame.receipt
    db.execute('''INSERT INTO claim_receipts
        (request_id, kind, seat, show_id, beat, origin, sample, public_receipt,
         person, seat_epoch, kept_ports)
        VALUES (?, 'public', ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)''',
        (request_id, seat, original['show'], str(original['beat']), frame.origin,
         str(frame.sample), json.dumps(original)))
    return find_receipt(db, request_id)


def record_personal_delivery(db, request_id, seat, parcel, person, seat_epoch, kept_ports, sample):
    original = parcel.receipt
    db.execute('''INSERT INTO claim_receipts
        (request_id, kind, seat, show_id, beat, origin, sample, public_receipt,
         person, seat_epoch, kept_ports)
        VALUES (?, 'personal', ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (request_id, seat, original['show'], str(original['beat']), parcel.origin,
         str(sample), json.dumps(original), person, str(seat_epoch), json.dumps(list(kept_ports))))
    return find_receipt(db, request_id)


def list_show_receipts(db, show):
    rows = db.execute('SELECT * FROM claim_receipts WHERE show_id = ? ORDER BY sequence', (show,))
    return tuple(_load_receipt(row) for row in rows)


def list_public_show_receipts(db, show):
    rows = db.execute(
        "SELECT * FROM claim_receipts WHERE show_id = ? AND kind = 'public' ORDER BY sequence",
        (show,))
    return tuple(_load_receipt(row) for row in rows)
