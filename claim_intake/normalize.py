"""Turn a raw claim into comparable values and the keys used to find look-alikes."""
import datetime
import re

import jellyfish

from claim_intake.synth import NICKNAMES, STREET_SHORT

REQUIRED = ('claim_id', 'first_name', 'last_name', 'date_of_birth')
_SHORT = {k.lower(): v.lower() for k, v in STREET_SHORT.items()}
# every nickname and formal name maps to one canonical form, so Bill, Will and William agree
_CANON = {}
for _formal, _nicks in NICKNAMES.items():
    for _name in [_formal, *_nicks]:
        _CANON.setdefault(_name.lower(), set()).add(_formal.lower())


class InvalidClaim(ValueError):
    """The message cannot be processed; it goes to the dead-letter topic with this reason."""


def parse_dob(text):
    text = str(text or '').strip()
    for pattern in ('%Y-%m-%d', '%m/%d/%Y'):
        try:
            value = datetime.datetime.strptime(text, pattern).date()
        except ValueError:
            continue
        if datetime.date(1900, 1, 1) <= value <= datetime.date.today():
            return value
    return None


def _letters(text):
    return re.sub(r'[^a-z]', '', str(text or '').lower())


def name_forms(first):
    """The formal names a first name could stand for (itself when it is not a known nickname)."""
    return _CANON.get(first, {first})


def normalize(claim):
    """Validated, comparable view of a claim. Raises InvalidClaim with a plain reason."""
    if not isinstance(claim, dict):
        raise InvalidClaim('message is not a JSON object')
    for field in REQUIRED:
        if not str(claim.get(field) or '').strip():
            raise InvalidClaim(f'missing {field}')
    dob = parse_dob(claim['date_of_birth'])
    if dob is None:
        raise InvalidClaim('date_of_birth is not a valid date')
    first, last = _letters(claim['first_name']), _letters(claim['last_name'])
    if not first or not last:
        raise InvalidClaim('name has no letters')
    street = re.sub(r'[^a-z0-9 ]', ' ', str(claim.get('address_line') or '').lower())
    tokens = [_SHORT.get(t, t) for t in street.split()]
    digits = re.sub(r'\D', '', str(claim.get('phone') or ''))
    email = str(claim.get('email') or '').strip().lower()
    tax = re.sub(r'\D', '', str(claim.get('tax_id_last4') or ''))
    return {
        'claim_id': str(claim['claim_id']).strip(), 'first': first, 'last': last, 'dob': dob,
        'street': ' '.join(tokens), 'house': next((t for t in tokens if t.isdigit()), ''),
        'zip5': re.sub(r'\D', '', str(claim.get('postal_code') or ''))[:5],
        'phone': digits[-10:] if len(digits) >= 10 else '', 'email': email if '@' in email else '',
        'tax': tax if len(tax) == 4 else '', 'account': str(claim.get('payment_account') or '').strip().lower(),
    }


def blocking_keys(n):
    """Cheap keys: two claims are compared only if they share at least one.

    Several independent keys, so one changed field (a married name, a new phone) cannot hide a match.
    """
    keys = {f"n:{jellyfish.soundex(n['last'])}:{n['dob'].year}", f"d:{n['dob'].isoformat()}:{n['first'][0]}"}
    if n['phone']:
        keys.add(f"p:{n['phone']}")
    if n['email']:
        keys.add(f"e:{n['email']}")
    if n['tax']:
        keys.add(f"t:{n['tax']}:{n['dob'].year}")
        keys.add(f"t:{n['tax']}:{n['first'][:3]}")
    if n['account']:
        keys.add(f"k:{n['account']}")
    if n['zip5'] and n['house']:
        keys.add(f"a:{n['zip5']}:{n['house']}:{n['first'][0]}")
    return keys


def shared_keys(n):
    """Attributes whose reuse across many different people is a fraud signal."""
    out = {}
    if n['account']:
        out['account'] = n['account']
    if n['phone']:
        out['phone'] = n['phone']
    if n['zip5'] and n['house']:
        out['address'] = f"{n['zip5']}:{n['house']}:{' '.join(t for t in n['street'].split() if t.isalpha())[:24]}"
    return out
