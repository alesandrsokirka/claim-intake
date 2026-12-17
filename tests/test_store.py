import json

import pytest

from claim_intake import producer, worker
from claim_intake.broker import TOPIC_DEAD, TOPIC_IN, TOPIC_OUT, MemoryBroker
from claim_intake.normalize import normalize
from tests.conftest import make_claim


def put(store, claim):
    return store.process(claim, normalize(claim))


def test_clear_repeat_joins_the_existing_person(store):
    first = put(store, make_claim('A'))
    again = put(store, make_claim('B', first_name='Maggie', phone='253-555-0142'))
    assert first['decision'] == 'new' and again['decision'] == 'auto_link'
    assert again['entity_id'] == first['entity_id'] and store.stats()['entities'] == 1


def test_stranger_becomes_a_new_person_with_no_question(store):
    put(store, make_claim('A'))
    other = put(store, make_claim('B', person='P2', first_name='Devon', last_name='Okafor', date_of_birth='1988-11-23',
                                  phone='(312) 555-0109', email='devon@example.org', tax_id_last4='9020',
                                  payment_account='ACCT-ffee998877', address_line='77 Pine Ave', postal_code='60614'))
    assert other['decision'] == 'new' and other['review_items'] == 0 and store.stats()['entities'] == 2


def evasive(claim_id='B'):
    return make_claim(claim_id, last_name='Holoway', date_of_birth='1971-03-19', phone='(253) 555-0199', email='',
                      tax_id_last4='', payment_account='')


def test_uncertain_match_is_kept_apart_and_queued_for_a_person(store):
    put(store, make_claim('A'))
    result = put(store, evasive())
    assert result['decision'] == 'review' and result['review_items'] == 1 and store.stats()['entities'] == 2
    item = store.review_queue()[0]
    assert (item['claim']['claim_id'], item['other']['claim_id']) == ('B', 'A')
    assert '_truth' not in item['claim'] and item['evidence']


def test_the_same_claim_delivered_twice_changes_nothing(store):
    put(store, make_claim('A'))
    before = store.stats()
    assert put(store, make_claim('A')) == {'claim_id': 'A', 'duplicate': True}
    assert store.stats() == before


def test_same_person_decision_merges_and_closes_answered_questions(store):
    put(store, make_claim('A'))
    put(store, evasive('B'))
    put(store, evasive('C'))                # C is uncertain against A and links or queues against B
    open_before = store.stats()['review'].get('open', 0)
    assert open_before >= 1
    first = store.review_queue()[0]
    outcome = store.decide(first['review_id'], 'same')
    assert outcome['decision'] == 'same' and outcome['claims_moved'] >= 1
    assert store.decide(first['review_id'], 'different') == {'review_id': first['review_id'], 'already': 'decided'}
    for item in store.review_queue():       # nothing left asks about two claims already under one person
        ids = store.conn.execute('SELECT entity_id FROM claims WHERE claim_id = ANY(%s)',
                                 ([item['claim']['claim_id'], item['other']['claim_id']],)).fetchall()
        assert len({r[0] for r in ids}) == 2
    store.conn.commit()


def test_different_people_decision_keeps_them_apart(store):
    put(store, make_claim('A'))
    put(store, evasive())
    item = store.review_queue()[0]
    assert store.decide(item['review_id'], 'different')['claims_moved'] == 0
    assert store.stats()['entities'] == 2 and store.review_queue() == []


def test_bad_decisions_are_refused(store):
    with pytest.raises(ValueError):
        store.decide(1, 'maybe')
    with pytest.raises(KeyError):
        store.decide(999999, 'same')


def ring_member(i, surname):
    return make_claim(f'R{i}', person=f'RP{i}', ring='R001', first_name=['Ana', 'Boris', 'Chen', 'Dalia'][i], last_name=surname,
                      date_of_birth=f'19{60 + i * 7}-0{i + 1}-1{i}', address_line=f'{100 + i} Elm Road', postal_code=f'3310{i}',
                      phone=f'(305) 555-01{i}{i}', email=f'{surname.lower()}@example.net', tax_id_last4=f'{1000 + i}',
                      payment_account='ACCT-ring000001')


def test_one_account_under_unrelated_surnames_is_flagged_but_a_family_is_not(store):
    for i, first in enumerate(['Margaret', 'Gerald', 'Tobias', 'Ellen']):          # one household, one joint account
        put(store, make_claim(f'F{i}', person=f'FP{i}', first_name=first, date_of_birth=f'19{70 + i}-0{i + 1}-15',
                              email=f'{first.lower()}@example.com', tax_id_last4=f'{2000 + i}'))
    assert store.fraud_flags() == []
    for i, surname in enumerate(['Varga', 'Lindqvist', 'Mbeki']):
        put(store, ring_member(i, surname))
    flags = store.fraud_flags()
    assert [(f['kind'], f['surnames'], f['claims']) for f in flags] == [('account', 3, 3)]
    quality = store.quality()
    assert quality['fraud_precision'] == 1.0 and quality['fraud_recall'] == 1.0


def test_quality_counts_pairs_against_the_generators_answers(store):
    put(store, make_claim('A'))
    put(store, make_claim('B', first_name='Maggie'))                     # correctly linked
    put(store, evasive('C'))                                             # same person, left for review: a miss until answered
    quality = store.quality()
    assert (quality['true_pairs'], quality['linked_pairs'], quality['correct_pairs']) == (3, 1, 1)
    assert quality['link_precision'] == 1.0 and quality['link_recall'] == pytest.approx(1 / 3, abs=1e-4)


# ---- the stream ------------------------------------------------------------------------

def test_worker_processes_valid_dead_letters_broken_and_ignores_redelivery(store):
    broker = MemoryBroker()
    body = json.dumps(make_claim('A')).encode()
    for message in (body, body, b'{"claim_id": "X", "first_na', json.dumps(make_claim('B', last_name='')).encode(), b'[1, 2]'):
        broker.produce(TOPIC_IN, message)
    counts = worker.run(store, broker, idle_exit=0, poll=0)
    assert counts == {'processed': 1, 'duplicates': 1, 'dead_letters': 3}
    assert len(broker.logs[TOPIC_OUT]) == 1 and len(broker.logs[TOPIC_DEAD]) == 3
    assert broker.lag(TOPIC_IN, worker.GROUP) == 0
    reasons = [r[0] for r in store.conn.execute('SELECT reason FROM dead_letters ORDER BY id').fetchall()]
    store.conn.commit()
    assert reasons[0].startswith('not valid JSON') and reasons[1:] == ['missing last_name', 'message is not a JSON object']


def test_crash_after_the_write_but_before_the_commit_does_not_double_count(store):
    broker = MemoryBroker()
    broker.produce(TOPIC_IN, json.dumps(make_claim('A')).encode())
    crashed = broker.consumer(TOPIC_IN, worker.GROUP)
    worker.handle(store, broker, crashed.poll().value)       # database written, offset never committed: the crash
    assert broker.lag(TOPIC_IN, worker.GROUP) == 1
    counts = worker.run(store, broker, idle_exit=0, poll=0)  # restart: the message is delivered again
    assert counts == {'processed': 0, 'duplicates': 1, 'dead_letters': 0}
    assert store.stats()['claims'] == 1 and len(broker.logs[TOPIC_OUT]) == 1 and broker.lag(TOPIC_IN, worker.GROUP) == 0


def test_a_second_worker_resumes_where_the_group_left_off(store):
    broker = MemoryBroker()
    broker.produce(TOPIC_IN, json.dumps(make_claim('A')).encode())
    worker.run(store, broker, idle_exit=0, poll=0)
    broker.produce(TOPIC_IN, json.dumps(make_claim('B', first_name='Maggie')).encode())
    assert worker.run(store, broker, idle_exit=0, poll=0) == {'processed': 1, 'duplicates': 0, 'dead_letters': 0}


def test_producer_mixes_in_broken_and_repeated_messages():
    broker = MemoryBroker()
    sent = producer.publish(broker, people=400, seed=3, broken_share=0.05, redeliver_share=0.05)
    assert sent['broken'] > 0 and sent['redelivered'] > 0
    assert len(broker.logs[TOPIC_IN]) == sent['claims'] + sent['broken'] + sent['redelivered']
