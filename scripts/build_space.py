"""Build the static demo for the Hugging Face Space: one pipeline run frozen into data.json,
plus the review desk page switched to snapshot mode.

  python scripts/build_space.py [output_dir]
"""
import json
import os
import shutil
import sys
from pathlib import Path

from claim_intake import producer, worker
from claim_intake.api import COMPARE
from claim_intake.broker import MemoryBroker
from claim_intake.evaluate import SEED, database
from claim_intake.store import FRAUD_LIMITS, MODEL_PATH, Store

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'build' / 'space'
QUESTIONS = 60


def snapshot(people=5000):
    dsn, cleanup = database()
    store = Store(dsn)
    try:
        store.migrate()
        store.conn.execute('TRUNCATE review_items, shared_attrs, block_keys, dead_letters, claims, entities RESTART IDENTITY')
        store.conn.commit()
        broker = MemoryBroker()
        producer.publish(broker, people=people, seed=SEED)
        worker.run(store, broker, idle_exit=0, poll=0)
        model = json.loads(MODEL_PATH.read_text(encoding='utf-8'))
        items = store.review_queue(QUESTIONS)
        for item in items:      # the generator's answer, so the page can tell the visitor whether they were right
            a, b = (store.conn.execute('SELECT truth_person FROM claims WHERE claim_id = %s', (cid,)).fetchone()[0]
                    for cid in (item['claim']['claim_id'], item['other']['claim_id']))
            item['truth'] = 'same' if a == b else 'different'
        dead = store.conn.execute('SELECT reason, left(raw, 160) FROM dead_letters ORDER BY id DESC LIMIT 15').fetchall()
        store.conn.commit()
        flags = [{**{k: f[k] for k in ('kind', 'surnames', 'people', 'claims', 'amount')},
                  'value': f['value'] if f['kind'] == 'address' else '…' + f['value'][-4:], 'claim_ids': f['claim_ids'][:12]}
                 for f in store.fraud_flags()[:25]]
        return {'stats': {'stats': store.stats(), 'quality': store.quality(), 'thresholds': model['thresholds'],
                          'targets': model['targets'], 'fraud_limits': FRAUD_LIMITS},
                'review': {'fields': COMPARE, 'items': items},
                'fraud': {'flags': flags},
                'dead': {'items': [{'reason': r[0], 'raw': r[1]} for r in dead]}}
    finally:
        store.close()
        cleanup()


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    data = snapshot()
    (OUT / 'data.json').write_text(json.dumps(data, separators=(',', ':')), encoding='utf-8')
    page = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
    assert 'const SNAPSHOT=false;' in page
    (OUT / 'index.html').write_text(page.replace('const SNAPSHOT=false;', 'const SNAPSHOT=true;'), encoding='utf-8')
    shutil.copy(ROOT / 'space' / 'README.md', OUT / 'README.md')
    print(f"wrote {OUT}: {len(data['review']['items'])} questions, {os.path.getsize(OUT / 'data.json') // 1024} KB")
