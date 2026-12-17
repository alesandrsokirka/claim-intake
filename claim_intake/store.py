"""PostgreSQL storage and the decision made for each arriving claim.

One claim = one transaction: the claim, its entity, its review items and its lookup keys are
written together or not at all. Processing the same claim twice changes nothing, so the stream
can safely redeliver (at-least-once delivery, exactly-once effect).
"""
import datetime
import json
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from claim_intake.features import Scorer, pair_features
from claim_intake.normalize import blocking_keys, shared_keys

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    entity_id   BIGSERIAL PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS claims (
    claim_id      TEXT PRIMARY KEY,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    submitted_at  TEXT,
    raw           JSONB NOT NULL,
    norm          JSONB NOT NULL,
    entity_id     BIGINT NOT NULL REFERENCES entities,
    decision      TEXT NOT NULL,          -- new | auto_link | review
    best_score    REAL,
    truth_person  TEXT,                   -- synthetic data only: the generator's answer, used for scoring
    truth_ring    TEXT);
CREATE INDEX IF NOT EXISTS claims_entity ON claims (entity_id);
CREATE TABLE IF NOT EXISTS block_keys (
    key       TEXT NOT NULL,
    claim_id  TEXT NOT NULL REFERENCES claims,
    PRIMARY KEY (key, claim_id));
CREATE TABLE IF NOT EXISTS shared_attrs (
    kind      TEXT NOT NULL,
    value     TEXT NOT NULL,
    claim_id  TEXT NOT NULL REFERENCES claims,
    PRIMARY KEY (kind, value, claim_id));
CREATE TABLE IF NOT EXISTS review_items (
    review_id        BIGSERIAL PRIMARY KEY,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    claim_id         TEXT NOT NULL REFERENCES claims,
    other_claim_id   TEXT NOT NULL REFERENCES claims,
    score            REAL NOT NULL,
    evidence         JSONB NOT NULL,
    status           TEXT NOT NULL DEFAULT 'open',   -- open | decided | superseded
    decision         TEXT,                           -- same | different
    decided_at       TIMESTAMPTZ,
    UNIQUE (claim_id, other_claim_id));
CREATE INDEX IF NOT EXISTS review_open ON review_items (status, score DESC);
CREATE TABLE IF NOT EXISTS dead_letters (
    id           BIGSERIAL PRIMARY KEY,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    reason       TEXT NOT NULL,
    raw          TEXT NOT NULL);
"""
# A family shares an account, a phone and an address, and shares a surname too. A ring shares them
# across unrelated surnames. So the rule counts distinct surnames, not people.
FRAUD_LIMITS = {'account': 3, 'phone': 3, 'address': 4}
MAX_CANDIDATES = 300
MODEL_PATH = Path(__file__).with_name('model.json')


def load_scorer(path=MODEL_PATH):
    return Scorer(json.loads(Path(path).read_text(encoding='utf-8')))


def _revive(norm):
    return {**norm, 'dob': datetime.date.fromisoformat(norm['dob'])}


class Store:
    def __init__(self, dsn, scorer=None):
        self.conn = psycopg.connect(dsn, autocommit=False)
        self.scorer = scorer or load_scorer()

    def close(self):
        self.conn.close()

    def migrate(self):
        with self.conn.transaction():
            # one migrator at a time: two services starting together must not race on CREATE TABLE
            self.conn.execute('SELECT pg_advisory_xact_lock(7001)')
            self.conn.execute(SCHEMA)

    # ---- intake -------------------------------------------------------------------
    def dead_letter(self, reason, raw):
        with self.conn.transaction():
            self.conn.execute('INSERT INTO dead_letters (reason, raw) VALUES (%s, %s)', (reason, raw[:20000]))

    def process(self, claim, norm):
        """Resolve one validated claim. Returns the outcome; a repeat delivery returns {'duplicate': True}."""
        cur = self.conn.cursor()
        with self.conn.transaction():
            # resolution reads earlier claims and then writes, so claims are resolved one at a time
            cur.execute('SELECT pg_advisory_xact_lock(7002)')
            if cur.execute('SELECT 1 FROM claims WHERE claim_id = %s', (norm['claim_id'],)).fetchone():
                return {'claim_id': norm['claim_id'], 'duplicate': True}
            keys = sorted(blocking_keys(norm))
            rows = cur.execute(
                '''SELECT c.claim_id, c.norm, c.entity_id FROM claims c
                   WHERE c.claim_id IN (SELECT claim_id FROM block_keys WHERE key = ANY(%s)) LIMIT %s''',
                (keys, MAX_CANDIDATES)).fetchall()
            best = {}                                        # entity -> (score, claim, features)
            for other_id, other_norm, entity in rows:
                features = pair_features(norm, _revive(other_norm))
                score = self.scorer.probability(features)
                if score > best.get(entity, (0,))[0]:
                    best[entity] = (score, other_id, features)
            ranked = sorted(best.items(), key=lambda item: -item[1][0])
            top_score = ranked[0][1][0] if ranked else None
            linked = [e for e, (s, _, _) in ranked if self.scorer.decide(s) == 'auto_link']
            if linked:
                entity, decision = linked[0], 'auto_link'
            else:
                entity = cur.execute('INSERT INTO entities DEFAULT VALUES RETURNING entity_id').fetchone()[0]
                decision = 'new'
            # anything in the grey zone, and any second confident match, is a question for a person
            questions = [(e, v) for e, v in ranked if e != entity and self.scorer.decide(v[0]) != 'distinct'][:3]
            if questions and decision == 'new':
                decision = 'review'
            truth = claim.get('_truth') or {}
            raw = {k: v for k, v in claim.items() if k != '_truth'}
            cur.execute(
                '''INSERT INTO claims (claim_id, submitted_at, raw, norm, entity_id, decision, best_score, truth_person, truth_ring)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)''',
                (norm['claim_id'], claim.get('submitted_at'), Jsonb(raw), Jsonb({**norm, 'dob': norm['dob'].isoformat()}),
                 entity, decision, top_score, truth.get('person_id'), truth.get('ring_id') or None))
            cur.executemany('INSERT INTO block_keys VALUES (%s, %s) ON CONFLICT DO NOTHING', [(k, norm['claim_id']) for k in keys])
            cur.executemany('INSERT INTO shared_attrs VALUES (%s, %s, %s) ON CONFLICT DO NOTHING',
                            [(kind, value, norm['claim_id']) for kind, value in shared_keys(norm).items()])
            for _, (score, other_id, features) in questions:
                cur.execute('''INSERT INTO review_items (claim_id, other_claim_id, score, evidence) VALUES (%s, %s, %s, %s)
                               ON CONFLICT DO NOTHING''',
                            (norm['claim_id'], other_id, score, Jsonb(self.scorer.explain(features))))
        return {'claim_id': norm['claim_id'], 'entity_id': entity, 'decision': decision,
                'score': round(top_score, 4) if top_score is not None else None, 'review_items': len(questions)}

    # ---- human review ---------------------------------------------------------------
    def review_queue(self, limit=25):
        rows = self.conn.execute(
            '''SELECT r.review_id, r.score, r.evidence, r.claim_id, a.raw, r.other_claim_id, b.raw,
                      (SELECT count(*) FROM claims WHERE entity_id = b.entity_id)
               FROM review_items r JOIN claims a ON a.claim_id = r.claim_id JOIN claims b ON b.claim_id = r.other_claim_id
               WHERE r.status = 'open' AND a.entity_id <> b.entity_id
               ORDER BY abs(r.score - 0.5), r.review_id LIMIT %s''', (limit,)).fetchall()
        self.conn.commit()
        return [{'review_id': r[0], 'score': round(r[1], 4), 'evidence': r[2], 'claim': {'claim_id': r[3], **r[4]},
                 'other': {'claim_id': r[5], **r[6]}, 'other_entity_claims': r[7]} for r in rows]

    def decide(self, review_id, decision):
        """Record a reviewer's answer. 'same' merges the two entities; 'different' keeps them apart."""
        if decision not in ('same', 'different'):
            raise ValueError('decision must be "same" or "different"')
        cur = self.conn.cursor()
        with self.conn.transaction():
            cur.execute('SELECT pg_advisory_xact_lock(7002)')
            row = cur.execute('''SELECT a.entity_id, b.entity_id, r.status FROM review_items r
                                 JOIN claims a ON a.claim_id = r.claim_id JOIN claims b ON b.claim_id = r.other_claim_id
                                 WHERE r.review_id = %s FOR UPDATE OF r''', (review_id,)).fetchone()
            if not row:
                raise KeyError(review_id)
            mine, theirs, status = row
            if status != 'open':
                return {'review_id': review_id, 'already': status}
            cur.execute("UPDATE review_items SET status='decided', decision=%s, decided_at=now() WHERE review_id=%s",
                        (decision, review_id))
            merged = 0
            if decision == 'same' and mine != theirs:
                keep, drop = min(mine, theirs), max(mine, theirs)
                merged = cur.execute('UPDATE claims SET entity_id=%s WHERE entity_id=%s', (keep, drop)).rowcount
                # questions that this merge has already answered need no reviewer
                cur.execute('''UPDATE review_items r SET status='superseded' FROM claims a, claims b
                               WHERE r.status='open' AND a.claim_id=r.claim_id AND b.claim_id=r.other_claim_id
                                 AND a.entity_id=b.entity_id''')
        return {'review_id': review_id, 'decision': decision, 'claims_moved': merged}

    # ---- reporting ------------------------------------------------------------------
    def fraud_flags(self):
        rows = self.conn.execute(
            '''SELECT s.kind, s.value, count(DISTINCT c.entity_id) AS people, count(*) AS claims,
                      round(sum((c.raw->>'amount')::numeric), 2), array_agg(c.claim_id ORDER BY c.claim_id),
                      count(DISTINCT soundex_key) AS surnames
               FROM shared_attrs s JOIN claims c USING (claim_id),
                    LATERAL (SELECT left(c.norm->>'last', 4) AS soundex_key) k
               GROUP BY s.kind, s.value
               HAVING count(DISTINCT soundex_key) >= CASE s.kind WHEN 'account' THEN %s WHEN 'phone' THEN %s ELSE %s END
               ORDER BY surnames DESC, claims DESC''',
            (FRAUD_LIMITS['account'], FRAUD_LIMITS['phone'], FRAUD_LIMITS['address'])).fetchall()
        self.conn.commit()
        return [{'kind': r[0], 'value': r[1], 'people': r[2], 'claims': r[3], 'amount': float(r[4] or 0), 'claim_ids': r[5], 'surnames': r[6]}
                for r in rows]

    def stats(self):
        one = lambda sql: self.conn.execute(sql).fetchone()
        claims, entities = one('SELECT count(*), count(DISTINCT entity_id) FROM claims')
        by = dict(self.conn.execute('SELECT decision, count(*) FROM claims GROUP BY 1').fetchall())
        review = dict(self.conn.execute('SELECT status, count(*) FROM review_items GROUP BY 1').fetchall())
        dead = one('SELECT count(*) FROM dead_letters')[0]
        span = one('SELECT extract(epoch FROM max(received_at) - min(received_at)) FROM claims')[0]
        self.conn.commit()
        return {'claims': claims, 'entities': entities, 'decisions': by, 'review': review, 'dead_letters': dead,
                'claims_per_second': round(claims / float(span), 1) if span and float(span) > 0 else None}

    def quality(self):
        """Score the pipeline against the generator's answers (possible only because the data is synthetic)."""
        pairs = lambda sql: int(self.conn.execute(sql).fetchone()[0] or 0)
        true = pairs('SELECT sum(n*(n-1)/2) FROM (SELECT count(*) n FROM claims GROUP BY truth_person) t')
        predicted = pairs('SELECT sum(n*(n-1)/2) FROM (SELECT count(*) n FROM claims GROUP BY entity_id) t')
        correct = pairs('SELECT sum(n*(n-1)/2) FROM (SELECT count(*) n FROM claims GROUP BY entity_id, truth_person) t')
        flagged = {cid for flag in self.fraud_flags() for cid in flag['claim_ids']}
        ring = {r[0] for r in self.conn.execute('SELECT claim_id FROM claims WHERE truth_ring IS NOT NULL').fetchall()}
        self.conn.commit()
        ratio = lambda a, b: round(a / b, 4) if b else None
        return {'true_pairs': true, 'linked_pairs': predicted, 'correct_pairs': correct,
                'link_precision': ratio(correct, predicted), 'link_recall': ratio(correct, true),
                'ring_claims': len(ring), 'flagged_claims': len(flagged),
                'fraud_precision': ratio(len(flagged & ring), len(flagged)), 'fraud_recall': ratio(len(flagged & ring), len(ring))}
