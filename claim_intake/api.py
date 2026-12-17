"""HTTP API and the reviewer's screen."""
import json
import os
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from claim_intake.store import FRAUD_LIMITS, MODEL_PATH, Store

WEB = Path(__file__).resolve().parents[1] / 'web'
COMPARE = ['first_name', 'last_name', 'date_of_birth', 'address_line', 'city', 'state', 'postal_code', 'phone',
           'email', 'tax_id_last4', 'payment_account', 'amount', 'channel', 'submitted_at']


class Decision(BaseModel):
    decision: str


def create_app(dsn=None):
    app = FastAPI(title='Claim Intake', docs_url='/api/docs', openapi_url='/api/openapi.json')
    state = {'store': None}
    lock = threading.Lock()          # one database connection, used by one request at a time
    model = json.loads(MODEL_PATH.read_text(encoding='utf-8'))

    def store():
        if state['store'] is None:
            state['store'] = Store(dsn or os.environ['DATABASE_URL'])
            state['store'].migrate()
        return state['store']

    def call(fn):
        with lock:
            try:
                return fn(store())
            except Exception:
                if state['store'] is not None:
                    try:
                        state['store'].conn.rollback()
                    except Exception:       # connection is gone: reconnect on the next request
                        state['store'] = None
                raise

    @app.get('/api/health')
    def health():
        return {'ok': True}

    @app.get('/api/stats')
    def stats():
        return call(lambda s: {'stats': s.stats(), 'quality': s.quality(), 'thresholds': model['thresholds'],
                               'targets': model['targets'], 'fraud_limits': FRAUD_LIMITS})

    @app.get('/api/review')
    def review(limit: int = 10):
        return call(lambda s: {'fields': COMPARE, 'items': s.review_queue(max(1, min(limit, 50)))})

    @app.post('/api/review/{review_id}')
    def decide(review_id: int, body: Decision):
        try:
            return call(lambda s: s.decide(review_id, body.decision))
        except KeyError:
            raise HTTPException(404, 'No such review item')
        except ValueError as problem:
            raise HTTPException(422, str(problem))

    @app.get('/api/fraud')
    def fraud():
        def flags(s):
            out = []
            for flag in s.fraud_flags()[:25]:
                value = flag['value']
                # show enough to recognise the cluster, not the full account or phone number
                shown = value if flag['kind'] == 'address' else '…' + value[-4:]
                out.append({**{k: flag[k] for k in ('kind', 'surnames', 'people', 'claims', 'amount')}, 'value': shown,
                            'claim_ids': flag['claim_ids'][:12]})
            return {'flags': out}
        return call(flags)

    @app.get('/api/dead-letters')
    def dead_letters():
        def rows(s):
            found = s.conn.execute('SELECT received_at, reason, left(raw, 160) FROM dead_letters ORDER BY id DESC LIMIT 15').fetchall()
            s.conn.commit()
            return {'items': [{'received_at': r[0].isoformat(timespec='seconds'), 'reason': r[1], 'raw': r[2]} for r in found]}
        return call(rows)

    @app.get('/')
    def index():
        return FileResponse(WEB / 'index.html')

    return app


app = create_app() if os.environ.get('DATABASE_URL') else None
