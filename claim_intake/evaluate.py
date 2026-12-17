"""Run a fresh synthetic stream through the real worker and database, then score the result.

  python -m claim_intake.evaluate            (uses DATABASE_URL, or starts an embedded PostgreSQL)

Reports three stages: what the pipeline did alone, what a perfect reviewer adds by answering the
queue, and how the fraud rules did. The stream uses a seed the model has never seen.
"""
import json
import os
import tempfile
import time
from pathlib import Path

from claim_intake import producer, worker
from claim_intake.broker import TOPIC_DEAD, TOPIC_IN, TOPIC_OUT, MemoryBroker
from claim_intake.store import Store

REPORT = Path(__file__).resolve().parents[1] / 'docs' / 'results.json'
SEED = 101           # not one of the training, validation or test seeds


def database():
    """(dsn, cleanup). An embedded PostgreSQL when no DATABASE_URL is given."""
    if os.environ.get('DATABASE_URL'):
        return os.environ['DATABASE_URL'], lambda: None
    import pgserver
    server = pgserver.get_server(tempfile.mkdtemp(prefix='claim-intake-pg'), cleanup_mode='stop')
    return server.get_uri(), server.cleanup


def oracle_review(store):
    """Answer every open question with the generator's truth: the ceiling a careful reviewer could reach."""
    answered = {'same': 0, 'different': 0}
    while True:
        queue = store.review_queue(200)
        if not queue:
            return answered
        for item in queue:
            a, b = (store.conn.execute('SELECT truth_person FROM claims WHERE claim_id = %s', (cid,)).fetchone()[0]
                    for cid in (item['claim']['claim_id'], item['other']['claim_id']))
            store.conn.commit()
            verdict = 'same' if a == b else 'different'
            if 'decision' in store.decide(item['review_id'], verdict):
                answered[verdict] += 1


def run(people=5000, seed=SEED):
    dsn, cleanup = database()
    store = Store(dsn)
    try:
        store.migrate()
        store.conn.execute('TRUNCATE review_items, shared_attrs, block_keys, dead_letters, claims, entities RESTART IDENTITY')
        store.conn.commit()
        broker = MemoryBroker()
        sent = producer.publish(broker, people=people, seed=seed)
        started = time.perf_counter()
        counts = worker.run(store, broker, idle_exit=0, poll=0)
        seconds = time.perf_counter() - started
        report = {
            'seed': seed, 'people': people, 'sent': sent, 'worker': counts,
            'messages_per_second': round(sum(counts.values()) / seconds),
            'topics': {'decided': len(broker.logs[TOPIC_OUT]), 'dead_letter': len(broker.logs[TOPIC_DEAD]),
                       'lag': broker.lag(TOPIC_IN, worker.GROUP)},
            'stats': store.stats(), 'automatic': store.quality(),
        }
        report['review_queue'] = report['stats']['review'].get('open', 0)
        report['reviewer_answers'] = oracle_review(store)
        report['after_review'] = store.quality()
        report['fraud_flags'] = [{k: f[k] for k in ('kind', 'surnames', 'people', 'claims', 'amount')}
                                 for f in store.fraud_flags()][:10]
        return report
    finally:
        store.close()
        cleanup()


if __name__ == '__main__':
    result = run()
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'fraud_flags'}, indent=1))
