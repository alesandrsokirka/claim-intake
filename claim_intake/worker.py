"""The stream processor: read a claim, validate it, resolve it, record the outcome, then commit.

The offset is committed only after the database transaction succeeds. A crash in between means the
claim is delivered again, and Store.process recognises it and does nothing: no claim is lost and
none is counted twice.
"""
import json
import logging
import os
import signal
import time

from claim_intake.broker import TOPIC_DEAD, TOPIC_IN, TOPIC_OUT, from_env
from claim_intake.normalize import InvalidClaim, normalize
from claim_intake.store import Store

log = logging.getLogger('claim_intake.worker')
GROUP = 'claim-resolver'


def handle(store, broker, value):
    """Process one message body. Returns the outcome dict."""
    text = value.decode('utf-8', errors='replace') if isinstance(value, (bytes, bytearray)) else str(value)
    try:
        claim = json.loads(text)
        norm = normalize(claim)
    except (json.JSONDecodeError, InvalidClaim) as problem:
        reason = f'not valid JSON: {problem.msg}' if isinstance(problem, json.JSONDecodeError) else str(problem)
        store.dead_letter(reason, text)
        broker.produce(TOPIC_DEAD, json.dumps({'reason': reason, 'raw': text[:2000]}).encode())
        return {'dead_letter': reason}
    outcome = store.process(claim, norm)
    if not outcome.get('duplicate'):
        broker.produce(TOPIC_OUT, json.dumps(outcome).encode(), key=outcome['claim_id'])
    return outcome


def run(store, broker, stop=lambda: False, idle_exit=None, poll=1.0):
    """Consume until `stop()` is true, or until the topic has been quiet for `idle_exit` seconds."""
    consumer = broker.consumer(TOPIC_IN, GROUP)
    counts = {'processed': 0, 'duplicates': 0, 'dead_letters': 0}
    quiet_since = time.monotonic()
    try:
        while not stop():
            message = consumer.poll(poll)
            if message is None:
                if idle_exit is not None and time.monotonic() - quiet_since >= idle_exit:
                    break
                continue
            quiet_since = time.monotonic()
            outcome = handle(store, broker, message.value)
            consumer.commit(message)           # only now: the database already holds the result
            counts['dead_letters' if 'dead_letter' in outcome else 'duplicates' if outcome.get('duplicate') else 'processed'] += 1
            if sum(counts.values()) % 500 == 0:
                log.info('progress %s', counts)
    finally:
        broker.flush()
        consumer.close()
    return counts


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    store = Store(os.environ['DATABASE_URL'])
    store.migrate()
    broker = from_env(os.environ.get('KAFKA_BOOTSTRAP'))
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(1))
    signal.signal(signal.SIGINT, lambda *_: stopping.append(1))
    idle = os.environ.get('IDLE_EXIT_SECONDS')
    log.info('resolver started')
    counts = run(store, broker, stop=lambda: bool(stopping), idle_exit=float(idle) if idle else None)
    log.info('resolver stopped %s', counts)
    store.close()


if __name__ == '__main__':
    main()
