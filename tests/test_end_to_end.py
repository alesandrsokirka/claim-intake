"""The whole pipeline on an unseen stream, and the API on top of it."""
import pytest
from fastapi.testclient import TestClient

from claim_intake import evaluate
from claim_intake.api import create_app


@pytest.fixture(scope='module')
def report(dsn, monkeypatch_module):
    monkeypatch_module.setenv('DATABASE_URL', dsn)
    return evaluate.run(people=1500)


@pytest.fixture(scope='module')
def monkeypatch_module():
    patch = pytest.MonkeyPatch()
    yield patch
    patch.undo()


def test_every_message_is_accounted_for(report):
    sent, done = report['sent'], report['worker']
    assert done == {'processed': sent['claims'], 'duplicates': sent['redelivered'], 'dead_letters': sent['broken']}
    assert report['topics'] == {'decided': sent['claims'], 'dead_letter': sent['broken'], 'lag': 0}
    assert report['stats']['claims'] == sent['claims'] and report['stats']['dead_letters'] == sent['broken']


def test_automatic_links_are_precise_and_the_queue_recovers_the_rest(report):
    auto, reviewed = report['automatic'], report['after_review']
    assert auto['link_precision'] >= 0.98
    assert 0.35 <= auto['link_recall'] <= 0.8           # it must leave real work for the queue, and not all of it
    assert reviewed['link_recall'] >= 0.95 and reviewed['link_precision'] >= 0.98
    assert reviewed['true_pairs'] == auto['true_pairs']
    assert 0 < report['review_queue'] < report['stats']['claims'] * 0.25


def test_fraud_rules_find_most_rings(report):
    assert report['automatic']['fraud_recall'] >= 0.7 and report['automatic']['fraud_precision'] >= 0.6


def test_api_serves_the_desk_and_takes_decisions(dsn, report):
    client = TestClient(create_app(dsn))
    assert client.get('/api/health').json() == {'ok': True}
    assert 'review desk' in client.get('/').text
    body = client.get('/api/stats').json()
    assert body['stats']['claims'] == report['sent']['claims'] and body['thresholds']['auto_link'] > body['thresholds']['review']
    flags = client.get('/api/fraud').json()['flags']
    assert flags and all(f['kind'] == 'address' or f['value'].startswith('…') for f in flags)   # accounts and phones are masked
    assert client.get('/api/dead-letters').json()['items']
    assert client.get('/api/review').json()['items'] == []          # the oracle reviewer answered everything
    assert client.post('/api/review/999999', json={'decision': 'same'}).status_code == 404
    assert client.post('/api/review/1', json={'decision': 'perhaps'}).status_code == 422
    assert client.post('/api/review/1', json={'decision': 'same'}).json()['already'] in ('decided', 'superseded')
