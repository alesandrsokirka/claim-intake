"""A synthetic claims world with known answers.

Every person here is invented. Because the generator knows who is really who, the
pipeline's decisions can be scored exactly: each claim carries a `_truth` block
(true person, fraud ring) that the matcher never reads and only the evaluation uses.

What makes it hard on purpose:
* the same person files again with typos, a nickname, an initial, a new address or a married name;
* a few people file twice on purpose and alter their details to pass as someone else;
* half the claims leave the tax digits blank and many are paid by cheque, so no field settles it alone;
* different people look alike: family at one address, twins with near-identical names, a father
  and son with one name, strangers who share a common name;
* fraud rings invent identities that reuse one payout account, phone or address.
"""
import datetime
import random
from dataclasses import asdict, dataclass

from faker import Faker

NICKNAMES = {
    'William': ['Bill', 'Will', 'Billy'], 'Robert': ['Bob', 'Rob', 'Bobby'], 'Richard': ['Rick', 'Dick', 'Rich'],
    'James': ['Jim', 'Jimmy'], 'John': ['Jack', 'Johnny'], 'Michael': ['Mike', 'Mikey'], 'Joseph': ['Joe', 'Joey'],
    'Thomas': ['Tom', 'Tommy'], 'Charles': ['Charlie', 'Chuck'], 'Christopher': ['Chris'], 'Daniel': ['Dan', 'Danny'],
    'Matthew': ['Matt'], 'Anthony': ['Tony'], 'Steven': ['Steve'], 'Andrew': ['Andy', 'Drew'], 'Joshua': ['Josh'],
    'Kenneth': ['Ken', 'Kenny'], 'Edward': ['Ed', 'Eddie', 'Ted'], 'Ronald': ['Ron'], 'Timothy': ['Tim'],
    'Jeffrey': ['Jeff'], 'Nicholas': ['Nick'], 'Jonathan': ['Jon'], 'Stephen': ['Steve'], 'Benjamin': ['Ben'],
    'Samuel': ['Sam'], 'Gregory': ['Greg'], 'Alexander': ['Alex'], 'Patrick': ['Pat'], 'Raymond': ['Ray'],
    'Elizabeth': ['Liz', 'Beth', 'Betty', 'Eliza'], 'Jennifer': ['Jen', 'Jenny'], 'Patricia': ['Pat', 'Patty', 'Trish'],
    'Margaret': ['Maggie', 'Meg', 'Peggy'], 'Katherine': ['Kate', 'Katie', 'Kathy'], 'Kathleen': ['Kathy', 'Kate'],
    'Susan': ['Sue', 'Susie'], 'Jessica': ['Jess', 'Jessie'], 'Barbara': ['Barb'], 'Deborah': ['Deb', 'Debbie'],
    'Rebecca': ['Becky', 'Becca'], 'Stephanie': ['Steph'], 'Christine': ['Chris', 'Christy'], 'Samantha': ['Sam'],
    'Victoria': ['Vicky', 'Tori'], 'Kimberly': ['Kim'], 'Cynthia': ['Cindy'], 'Pamela': ['Pam'], 'Amanda': ['Mandy'],
    'Melissa': ['Mel', 'Missy'], 'Nicole': ['Nikki'], 'Catherine': ['Cathy', 'Kate'], 'Dorothy': ['Dot', 'Dottie'],
}
STREET_SHORT = {'Street': 'St', 'Avenue': 'Ave', 'Boulevard': 'Blvd', 'Drive': 'Dr', 'Road': 'Rd', 'Lane': 'Ln',
                'Court': 'Ct', 'Place': 'Pl', 'Parkway': 'Pkwy', 'Highway': 'Hwy', 'Apartment': 'Apt', 'Suite': 'Ste',
                'North': 'N', 'South': 'S', 'East': 'E', 'West': 'W'}
KEYBOARD = {'a': 'sq', 'b': 'vn', 'c': 'xv', 'd': 'sf', 'e': 'wr', 'f': 'dg', 'g': 'fh', 'h': 'gj', 'i': 'uo', 'j': 'hk',
            'k': 'jl', 'l': 'k', 'm': 'n', 'n': 'bm', 'o': 'ip', 'p': 'o', 'q': 'w', 'r': 'et', 's': 'ad', 't': 'ry',
            'u': 'yi', 'v': 'cb', 'w': 'qe', 'x': 'zc', 'y': 'tu', 'z': 'x'}
EMAIL_HOSTS = ['example.com', 'example.org', 'example.net', 'mail.example', 'inbox.example']


@dataclass
class Person:
    person_id: str
    first: str
    last: str
    dob: datetime.date
    street: str
    city: str
    state: str
    zip: str
    phone: str
    email: str
    tax_last4: str
    account: str
    ring_id: str = ''


def _typo(rng, text):
    """One realistic keying error: neighbouring key, dropped, doubled or swapped letter."""
    spots = [i for i, ch in enumerate(text) if ch.isalpha()]
    if len(spots) < 3:
        return text
    i = rng.choice(spots[1:])           # first letters are rarely mistyped
    ch, kind = text[i], rng.random()
    if kind < 0.35 and ch.lower() in KEYBOARD:
        new = rng.choice(KEYBOARD[ch.lower()])
        return text[:i] + (new.upper() if ch.isupper() else new) + text[i + 1:]
    if kind < 0.6:
        return text[:i] + text[i + 1:]
    if kind < 0.8:
        return text[:i] + ch + text[i:]
    if i + 1 < len(text) and text[i + 1].isalpha():
        return text[:i] + text[i + 1] + ch + text[i + 2:]
    return text[:i] + text[i + 1:]


class World:
    """Builds people, then the stream of claims they (and fraud rings) file."""

    def __init__(self, seed=7, people=2000, start=datetime.datetime(2026, 1, 5, 8, 0, 0)):
        self.rng = random.Random(seed)
        self.fake = Faker('en_US')
        self.fake.seed_instance(seed)
        self.start = start
        self.people = []
        self._n = 0
        self._claim_n = 0
        self._build_people(people)
        self._rings = max(2, people // 150)

    # ---- people ---------------------------------------------------------------
    def _phone(self):
        # 555-01xx is the range reserved for fiction, so no number here can be a real one
        return f'({self.rng.randint(201, 989)}) 555-01{self.rng.randint(0, 99):02d}'

    def _email(self, first, last):
        style = self.rng.random()
        local = (f'{first}.{last}' if style < 0.4 else f'{first[0]}{last}' if style < 0.7
                 else f'{first}{self.rng.randint(1, 99)}' if style < 0.9 else f'{last}.{first[0]}')
        return f'{local}@{self.rng.choice(EMAIL_HOSTS)}'.lower().replace("'", '').replace(' ', '')

    def _new_person(self, **fixed):
        self._n += 1
        first = fixed.get('first') or self.fake.first_name()
        last = fixed.get('last') or self.fake.last_name()
        person = Person(
            person_id=f'P{self._n:06d}', first=first, last=last,
            dob=fixed.get('dob') or self.fake.date_of_birth(minimum_age=21, maximum_age=88),
            street=fixed.get('street') or self.fake.street_address(),
            city=fixed.get('city') or self.fake.city(), state=fixed.get('state') or self.fake.state_abbr(include_territories=False),
            zip=fixed.get('zip') or self.fake.postcode(), phone=fixed.get('phone') or self._phone(),
            email=self._email(first, last), tax_last4=f'{self.rng.randint(0, 9999):04d}',
            account=fixed.get('account') or ('' if self.rng.random() < 0.4 else f'ACCT-{self.rng.getrandbits(40):010x}'),
            ring_id=fixed.get('ring_id', ''))      # '' = paid by cheque, so no account to compare
        return person

    def _build_people(self, count):
        rng = self.rng
        while len(self.people) < count:
            roll = rng.random()
            if self.people and roll < 0.12:            # family member: same surname and home, sometimes the same phone
                kin = rng.choice(self.people)
                kind = rng.random()
                twin, namesake = kind < 0.15, 0.15 <= kind < 0.3
                first = None
                if twin and rng.random() < 0.3:        # twins given near-identical names: Daniel and Daniela
                    first = kin.first[:-1] + rng.choice('aeiy') if kin.first[-1] in 'aeiouy' else kin.first + rng.choice('ae')
                elif namesake:                         # father and son with one name, a generation apart
                    first = kin.first
                dob = kin.dob if twin else None
                if namesake:
                    try:
                        dob = kin.dob.replace(year=kin.dob.year + rng.choice([-1, 1]) * rng.randint(20, 34))
                        dob = dob if 1930 < dob.year < 2005 else None
                    except ValueError:
                        dob = None
                self.people.append(self._new_person(
                    first=first, last=kin.last, street=kin.street, city=kin.city, state=kin.state, zip=kin.zip,
                    dob=dob, phone=kin.phone if rng.random() < 0.45 else None,
                    account=kin.account if kin.account and rng.random() < 0.3 else None))
            elif self.people and roll < 0.15:          # unrelated person with the same full name
                other = rng.choice(self.people)
                self.people.append(self._new_person(first=other.first, last=other.last))
            else:
                self.people.append(self._new_person())

    # ---- how a person's details drift between filings ---------------------------
    def _variant(self, person, hard):
        """The same person as they might type themselves on another day."""
        rng, p = self.rng, asdict(person)
        if hard == 'evasive':
            return self._evasive(p, person)
        if hard and rng.random() < 0.05:
            p['first'] = person.first[0]               # "J. Smith"
        elif rng.random() < (0.35 if hard else 0.1) and person.first in NICKNAMES:
            p['first'] = rng.choice(NICKNAMES[person.first])
        elif rng.random() < (0.25 if hard else 0.06):
            p['first'] = _typo(rng, p['first'])
        if rng.random() < 0.04 and hard:               # married or changed surname: the hardest honest case
            p['last'] = self.fake.last_name()
        elif rng.random() < (0.22 if hard else 0.05):
            p['last'] = _typo(rng, p['last'])
        if rng.random() < (0.12 if hard else 0.0):     # moved house
            p.update(street=self.fake.street_address(), city=self.fake.city(), zip=self.fake.postcode())
            if rng.random() < 0.5:
                p['phone'] = self._phone()
        if rng.random() < (0.3 if hard else 0.08):
            p['email'] = self._email(p['first'], person.last) if rng.random() < 0.7 else ''
        if rng.random() < (0.08 if hard else 0.02):    # day and month swapped, or one digit off
            d = person.dob
            if d.day <= 12 and rng.random() < 0.5:
                p['dob'] = d.replace(month=d.day, day=d.month)
            else:
                p['dob'] = d.replace(day=min(28, max(1, d.day + rng.choice([-1, 1, 10, -10]))))
        if rng.random() < 0.45:                        # the form does not insist on it, so half leave it blank
            p['tax_last4'] = ''
        if rng.random() < (0.2 if hard else 0.1):
            p['phone'] = ''
        if p['email'] and rng.random() < 0.12:
            p['email'] = ''
        if rng.random() < (0.06 if hard else 0.0):     # paid to a different account this time
            p['account'] = f'ACCT-{rng.getrandbits(40):010x}'
        return p

    def _evasive(self, p, person):
        """Someone filing twice on purpose and changing just enough to look like another person."""
        rng = self.rng
        p['last'] = _typo(rng, p['last'])
        if rng.random() < 0.5:
            p['first'] = _typo(rng, p['first'])
        if rng.random() < 0.6:
            d = person.dob
            p['dob'] = d.replace(day=min(28, max(1, d.day + rng.choice([-1, 1, 10, -10]))))
        p['email'] = self._email(p['first'], p['last']) if rng.random() < 0.7 else ''
        p['phone'] = self._phone() if rng.random() < 0.8 else ''
        p['account'] = f'ACCT-{rng.getrandbits(40):010x}' if rng.random() < 0.6 else ''
        if rng.random() < 0.8:
            p['tax_last4'] = ''
        if rng.random() < 0.3:
            p.update(street=self.fake.street_address(), zip=self.fake.postcode())
        return p

    def _format(self, p, when):
        """Turn a record into what actually arrives: inconsistent formats, casing and abbreviations."""
        rng = self.rng
        street = p['street']
        if rng.random() < 0.45:
            street = ' '.join(STREET_SHORT.get(w, w) for w in street.split())
        if rng.random() < 0.12:
            street = _typo(rng, street)
        case = rng.random()
        shape = (str.upper if case < 0.12 else str.lower if case < 0.2 else (lambda s: s))
        dob = p['dob']
        dob_text = dob.isoformat() if rng.random() < 0.7 else dob.strftime('%m/%d/%Y')
        phone = p['phone']
        if phone and rng.random() < 0.5:
            digits = ''.join(ch for ch in phone if ch.isdigit())
            phone = rng.choice([digits, f'{digits[:3]}-{digits[3:6]}-{digits[6:]}', f'+1{digits}', f'{digits[:3]}.{digits[3:6]}.{digits[6:]}'])
        self._claim_n += 1
        return {
            'claim_id': f'C{self._claim_n:07d}', 'submitted_at': when.isoformat(timespec='seconds'),
            'first_name': shape(p['first']) + (' ' if rng.random() < 0.03 else ''), 'last_name': shape(p['last']),
            'date_of_birth': dob_text, 'address_line': shape(street), 'city': shape(p['city']), 'state': p['state'],
            'postal_code': p['zip'] if rng.random() < 0.9 else p['zip'][:5], 'phone': phone,
            'email': p['email'].upper() if rng.random() < 0.05 else p['email'], 'tax_id_last4': p['tax_last4'],
            'payment_account': p['account'], 'amount': round(rng.choice([125, 250, 250, 500, 750, 1200]) * rng.uniform(0.9, 1.1), 2),
            'channel': rng.choices(['web', 'mail', 'phone'], [0.7, 0.2, 0.1])[0],
            '_truth': {'person_id': p['person_id'], 'ring_id': p.get('ring_id', '')},
        }

    # ---- the stream ----------------------------------------------------------------
    def claims(self):
        """All claims in arrival order. Deterministic for a given seed."""
        rng, planned = self.rng, []
        horizon = 60 * 24 * 3600
        for person in self.people:
            first_at = rng.uniform(0, horizon * 0.8)
            planned.append((first_at, person, False))
            extra = rng.random()
            for k in range(2 if extra < 0.05 else 1 if extra < 0.24 else 0):
                planned.append((first_at + rng.uniform(600, horizon * 0.2), person, True))
            if rng.random() < 0.025:                   # deliberate double-dippers
                for k in range(rng.randint(1, 2)):
                    planned.append((first_at + rng.uniform(3600, horizon * 0.2), person, 'evasive'))
        for r in range(self._rings):
            ring_id = f'R{r + 1:03d}'
            size = rng.randint(5, 12)
            account, phone = f'ACCT-{rng.getrandbits(40):010x}', self._phone()
            base = self._new_person()
            burst = rng.uniform(0, horizon * 0.9)
            for m in range(size):
                # each member is an invented identity; what gives the ring away is what they share
                share_address = rng.random() < 0.5
                member = self._new_person(
                    ring_id=ring_id, account=account if rng.random() < 0.8 else None,
                    phone=phone if rng.random() < 0.4 else None,
                    street=(base.street.split(' Apt')[0] + (f' Apt {rng.randint(1, 40)}' if rng.random() < 0.6 else ''))
                    if share_address else None,
                    city=base.city if share_address else None, state=base.state if share_address else None,
                    zip=base.zip if share_address else None)
                planned.append((burst + rng.uniform(0, 3 * 3600) * (m + 1) / size, member, False))
        planned.sort(key=lambda item: item[0])
        for offset, person, repeat in planned:
            when = self.start + datetime.timedelta(seconds=int(offset))
            record = self._variant(person, hard=repeat)
            yield self._format(record, when)


def malformed(rng, claim):
    """A broken message, the kind a real intake receives: a required field missing or unreadable."""
    bad = dict(claim)
    kind = rng.random()
    if kind < 0.4:
        bad.pop('last_name', None)
    elif kind < 0.7:
        bad['date_of_birth'] = 'unknown'
    else:
        bad['claim_id'] = ''
    return bad
