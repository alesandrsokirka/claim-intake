"""Publish the synthetic claim stream, with a few broken messages mixed in.

  python -m claim_intake.producer            (reads KAFKA_BOOTSTRAP, PEOPLE, SEED, RATE)
"""
import json
import logging
import os
import random
import time

from claim_intake.broker import TOPIC_IN, from_env
from claim_intake.synth import World, malformed

log = logging.getLogger('claim_intake.producer')


def publish(broker, people=2000, seed=101, rate=0, broken_share=0.005, redeliver_share=0.01):
    """Send every claim. `rate` = claims per second (0 = as fast as possible). Returns what was sent."""
    rng = random.Random(seed)
    sent = {'claims': 0, 'broken': 0, 'redelivered': 0}
    for claim in World(seed=seed, people=people).claims():
        body = json.dumps(claim).encode()
        broker.produce(TOPIC_IN, body, key=claim['claim_id'])
        sent['claims'] += 1
        if rng.random() < redeliver_share:       # the network retried: the same message arrives twice
            broker.produce(TOPIC_IN, body, key=claim['claim_id'])
            sent['redelivered'] += 1
        if rng.random() < broken_share:
            broker.produce(TOPIC_IN, b'{"claim_id": "C-truncated", "first_na' if rng.random() < 0.3
                           else json.dumps(malformed(rng, {**claim, 'claim_id': claim['claim_id'] + 'X'})).encode())
            sent['broken'] += 1
        if rate:
            time.sleep(1 / rate)
    broker.flush()
    return sent


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    broker = from_env(os.environ.get('KAFKA_BOOTSTRAP'))
    sent = publish(broker, people=int(os.environ.get('PEOPLE', 2000)), seed=int(os.environ.get('SEED', 101)),
                   rate=float(os.environ.get('RATE', 0)))
    log.info('published %s', sent)


if __name__ == '__main__':
    main()
