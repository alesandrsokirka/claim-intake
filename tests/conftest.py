import os
import tempfile

import pytest

from claim_intake.store import Store


@pytest.fixture(scope='session')
def dsn():
    """A real PostgreSQL: the CI service when DATABASE_URL is set, otherwise an embedded one."""
    if os.environ.get('DATABASE_URL'):
        yield os.environ['DATABASE_URL']
        return
    import pgserver
    server = pgserver.get_server(tempfile.mkdtemp(prefix='claim-intake-test'), cleanup_mode='stop')
    yield server.get_uri()
    server.cleanup()


@pytest.fixture()
def store(dsn):
    s = Store(dsn)
    s.migrate()
    s.conn.execute('TRUNCATE review_items, shared_attrs, block_keys, dead_letters, claims, entities RESTART IDENTITY')
    s.conn.commit()
    yield s
    s.conn.rollback()
    s.close()


def make_claim(claim_id, **changes):
    claim = {'claim_id': claim_id, 'submitted_at': '2026-01-05T09:00:00', 'first_name': 'Margaret', 'last_name': 'Holloway',
             'date_of_birth': '1971-03-09', 'address_line': '418 Birch Street Apt 2', 'city': 'Tacoma', 'state': 'WA',
             'postal_code': '98402', 'phone': '(253) 555-0142', 'email': 'm.holloway@example.com', 'tax_id_last4': '4471',
             'payment_account': 'ACCT-00aa11bb22', 'amount': 250.0, 'channel': 'web',
             '_truth': {'person_id': changes.pop('person', 'P1'), 'ring_id': changes.pop('ring', '')}}
    claim.update(changes)
    return claim
