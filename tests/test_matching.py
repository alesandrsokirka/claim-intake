import datetime
import json

import pytest

from claim_intake.features import FEATURES, Scorer, pair_features
from claim_intake.normalize import InvalidClaim, blocking_keys, normalize, parse_dob
from claim_intake.store import MODEL_PATH, load_scorer
from claim_intake.synth import World
from tests.conftest import make_claim


def test_same_values_in_different_formats_normalize_equal():
    a = normalize(make_claim('A'))
    b = normalize(make_claim('B', first_name='MARGARET ', last_name='holloway', date_of_birth='03/09/1971',
                             address_line='418 birch st apt 2', phone='+12535550142', email='M.Holloway@Example.com',
                             postal_code='98402-1123'))
    for field in ('first', 'last', 'dob', 'street', 'zip5', 'phone', 'email'):
        assert a[field] == b[field], field


@pytest.mark.parametrize('change,reason', [
    ({'last_name': ''}, 'missing last_name'), ({'date_of_birth': 'unknown'}, 'not a valid date'),
    ({'date_of_birth': '2999-01-01'}, 'not a valid date'), ({'claim_id': ' '}, 'missing claim_id'),
    ({'first_name': '1234'}, 'no letters')])
def test_unusable_claims_are_rejected_with_a_reason(change, reason):
    with pytest.raises(InvalidClaim, match=reason):
        normalize({**make_claim('A'), **change})


def test_non_object_message_is_rejected():
    with pytest.raises(InvalidClaim):
        normalize(['not', 'a', 'claim'])


def test_dob_parsing():
    assert parse_dob('1971-03-09') == parse_dob('03/09/1971') == datetime.date(1971, 3, 9)
    assert parse_dob('09.03.1971') is None and parse_dob('') is None


@pytest.mark.parametrize('change', [
    {'last_name': 'Brennan'},                                        # married name
    {'phone': '', 'email': '', 'first_name': 'Maggie'},              # nickname, contacts gone
    {'address_line': '9 Harbor Road', 'postal_code': '98110', 'phone': '(206) 555-0177'},   # moved
    {'date_of_birth': '1971-09-03', 'tax_id_last4': ''}])            # day and month swapped
def test_one_changed_detail_cannot_hide_a_repeat_from_blocking(change):
    assert blocking_keys(normalize(make_claim('A'))) & blocking_keys(normalize(make_claim('B', **change)))


def test_strangers_share_no_blocking_key():
    other = make_claim('B', first_name='Devon', last_name='Okafor', date_of_birth='1988-11-23', address_line='77 Pine Ave',
                       postal_code='60614', phone='(312) 555-0109', email='devon@example.org', tax_id_last4='9020',
                       payment_account='ACCT-ffee998877')
    assert not blocking_keys(normalize(make_claim('A'))) & blocking_keys(normalize(other))


def score(a, b):
    return load_scorer().probability(pair_features(normalize(a), normalize(b)))


def test_clear_repeat_scores_above_the_auto_link_line():
    scorer = load_scorer()
    assert score(make_claim('A'), make_claim('B', first_name='Maggie', address_line='418 Birch St Apt 2')) >= scorer.auto_link


def test_family_member_at_the_same_address_scores_below_the_review_line():
    scorer = load_scorer()
    husband = make_claim('B', first_name='Gerald', date_of_birth='1968-07-21', email='g.holloway@example.com', tax_id_last4='8120')
    assert score(make_claim('A'), husband) < scorer.review


def test_altered_identity_lands_in_the_review_band():
    scorer = load_scorer()
    evasive = make_claim('B', last_name='Holoway', date_of_birth='1971-03-19', phone='(253) 555-0199', email='', tax_id_last4='',
                         payment_account='')
    assert scorer.review <= score(make_claim('A'), evasive) < scorer.auto_link


def test_model_file_matches_the_code_and_its_own_rules():
    model = json.loads(MODEL_PATH.read_text(encoding='utf-8'))
    assert model['features'] == FEATURES and set(model['weights']) == set(FEATURES)
    assert 0 < model['thresholds']['review'] < model['thresholds']['auto_link'] <= 1
    assert model['validation']['auto_link_precision'] >= model['targets']['auto_link_precision']
    assert not set(model['trained_on']['seeds'].values()) & {101}      # the evaluation stream is never a training seed


def test_scorer_explains_its_strongest_evidence():
    scorer = Scorer(json.loads(MODEL_PATH.read_text(encoding='utf-8')))
    reasons = scorer.explain(pair_features(normalize(make_claim('A')), normalize(make_claim('B'))))
    assert 1 <= len(reasons) <= 4 and all({'feature', 'value', 'push'} <= set(r) for r in reasons)


def test_world_is_reproducible_and_fully_synthetic():
    first, second = list(World(seed=5, people=200).claims()), list(World(seed=5, people=200).claims())
    assert first == second and first != list(World(seed=6, people=200).claims())
    for claim in first:
        assert claim['email'] == '' or claim['email'].lower().split('@')[1] in {
            'example.com', 'example.org', 'example.net', 'mail.example', 'inbox.example'}
        digits = ''.join(ch for ch in claim['phone'] if ch.isdigit())[-10:]
        assert digits == '' or digits[3:8] == '55501'         # the range reserved for fictional numbers
