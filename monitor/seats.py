from radio_http import BusinessError


LISTENERS = ('A', 'B')
SEATS = ('host', 'line')


def create_seat_schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS ordinary_seats (seat TEXT PRIMARY KEY)')
    db.execute('''CREATE TABLE IF NOT EXISTS seat_bindings (
        show_id TEXT NOT NULL,
        seat TEXT NOT NULL,
        person TEXT NOT NULL,
        seat_epoch INTEGER NOT NULL,
        PRIMARY KEY (show_id, seat)
    )''')


def seed_ordinary_seats(db):
    db.executemany('INSERT INTO ordinary_seats VALUES (?) ON CONFLICT(seat) DO NOTHING',
                   [(seat,) for seat in SEATS])


def require_ordinary_seat(db, seat):
    if db.execute('SELECT 1 FROM ordinary_seats WHERE seat = ?', (seat,)).fetchone() is None:
        raise BusinessError(404, 'unknown_seat', seat=seat)


def list_ordinary_seats(db):
    return tuple(row['seat'] for row in db.execute('SELECT seat FROM ordinary_seats ORDER BY seat'))


def require_listener(person):
    if person not in LISTENERS:
        raise BusinessError(404, 'unknown_person', person=person)
    return person


def bind_seat(db, show, seat, person):
    """Bind a show-specific seat to a listener and return (person, seat_epoch).

    Repeating the current person reports the current epoch; an actual change of
    person produces the next, strictly larger epoch.
    """
    require_ordinary_seat(db, seat)
    require_listener(person)
    row = db.execute('SELECT person, seat_epoch FROM seat_bindings WHERE show_id = ? AND seat = ?',
                     (show, seat)).fetchone()
    if row is None:
        epoch = 1
        db.execute('INSERT INTO seat_bindings VALUES (?, ?, ?, ?)', (show, seat, person, epoch))
        return person, epoch
    if row['person'] == person:
        return person, row['seat_epoch']
    epoch = row['seat_epoch'] + 1
    db.execute('UPDATE seat_bindings SET person = ?, seat_epoch = ? WHERE show_id = ? AND seat = ?',
               (person, epoch, show, seat))
    return person, epoch


def get_seat_binding(db, show, seat):
    row = db.execute('SELECT person, seat_epoch FROM seat_bindings WHERE show_id = ? AND seat = ?',
                     (show, seat)).fetchone()
    return None if row is None else (row['person'], row['seat_epoch'])


def require_current_epoch(db, show, seat, seat_epoch):
    binding = get_seat_binding(db, show, seat)
    if binding is None:
        raise BusinessError(409, 'seat_not_bound', show=show, seat=seat)
    person, epoch = binding
    if epoch != seat_epoch:
        raise BusinessError(409, 'stale_seat_epoch', show=show, seat=seat,
                            seat_epoch=seat_epoch, current_epoch=epoch)
    return person
