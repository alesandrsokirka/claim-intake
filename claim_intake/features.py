"""Pairwise evidence that two claims are the same person, as numbers a simple model can weigh."""
import math

import jellyfish
from rapidfuzz import fuzz

from claim_intake.normalize import name_forms

FEATURES = ['first_sim', 'first_alias', 'first_conflict', 'last_sim', 'last_exact', 'dob_exact', 'dob_close',
            'dob_conflict', 'phone_match', 'phone_conflict', 'email_match', 'email_conflict', 'tax_match',
            'tax_conflict', 'address_sim', 'zip_match', 'account_match',
            # combinations a linear model cannot build for itself
            'name_and_dob', 'ids_agree', 'ids_disagree', 'name_dob_address', 'no_ids_shared']


def _dob_close(a, b):
    """One keying slip apart: day and month swapped, or a single differing digit."""
    if a == b:
        return False
    if a.year == b.year and a.month == b.day and a.day == b.month:
        return True
    x, y = a.strftime('%Y%m%d'), b.strftime('%Y%m%d')
    return sum(1 for p, q in zip(x, y) if p != q) == 1


def _both(a, b, key):
    return bool(a[key]) and bool(b[key])


def pair_features(a, b):
    first_sim = jellyfish.jaro_winkler_similarity(a['first'], b['first'])
    alias = bool(name_forms(a['first']) & name_forms(b['first'])) or (
        min(len(a['first']), len(b['first'])) >= 3 and (a['first'].startswith(b['first']) or b['first'].startswith(a['first'])))
    last_sim = jellyfish.jaro_winkler_similarity(a['last'], b['last'])
    dob_exact, dob_close = a['dob'] == b['dob'], _dob_close(a['dob'], b['dob'])
    values = {
        'first_sim': first_sim, 'first_alias': float(alias),
        'first_conflict': float(first_sim < 0.7 and not alias),      # what separates family members and twins
        'last_sim': last_sim, 'last_exact': float(a['last'] == b['last']),
        'dob_exact': float(dob_exact), 'dob_close': float(dob_close), 'dob_conflict': float(not dob_exact and not dob_close),
        'phone_match': float(_both(a, b, 'phone') and a['phone'] == b['phone']),
        'phone_conflict': float(_both(a, b, 'phone') and a['phone'] != b['phone']),
        'email_match': float(_both(a, b, 'email') and a['email'] == b['email']),
        'email_conflict': float(_both(a, b, 'email') and a['email'] != b['email']),
        'tax_match': float(_both(a, b, 'tax') and a['tax'] == b['tax']),
        'tax_conflict': float(_both(a, b, 'tax') and a['tax'] != b['tax']),
        'address_sim': fuzz.token_set_ratio(a['street'], b['street']) / 100 if _both(a, b, 'street') else 0.0,
        'zip_match': float(_both(a, b, 'zip5') and a['zip5'] == b['zip5']),
        'account_match': float(_both(a, b, 'account') and a['account'] == b['account']),
    }
    name_ok = (alias or first_sim >= 0.88) and last_sim >= 0.9
    agree = values['phone_match'] + values['email_match'] + values['tax_match'] + values['account_match']
    values.update({
        'name_and_dob': float(name_ok and (dob_exact or dob_close)),
        'ids_agree': min(agree, 3.0) / 3,
        'ids_disagree': (values['phone_conflict'] + values['email_conflict'] + values['tax_conflict']) / 3,
        'name_dob_address': float(name_ok and dob_exact and values['address_sim'] >= 0.9),
        'no_ids_shared': float(agree == 0),
    })
    return [values[name] for name in FEATURES]


class Scorer:
    """Logistic model stored as plain numbers (model.json): readable, diffable, no pickle to trust."""

    def __init__(self, model):
        self.intercept = model['intercept']
        self.weights = [model['weights'][name] for name in FEATURES]
        self.auto_link = model['thresholds']['auto_link']
        self.review = model['thresholds']['review']

    def probability(self, features):
        z = self.intercept + sum(w * x for w, x in zip(self.weights, features))
        return 1 / (1 + math.exp(-max(-35, min(35, z))))

    def decide(self, probability):
        return 'auto_link' if probability >= self.auto_link else 'review' if probability >= self.review else 'distinct'

    def explain(self, features, top=4):
        """The evidence that moved this score most, for the reviewer's screen."""
        parts = sorted(((w * x, name, x) for w, x, name in zip(self.weights, features, FEATURES) if abs(w * x) > 0.05),
                       key=lambda item: -abs(item[0]))
        return [{'feature': name, 'value': round(x, 3), 'push': round(push, 2)} for push, name, x in parts[:top]]
