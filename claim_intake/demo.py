"""The whole system on one machine without Docker: embedded PostgreSQL, an in-memory stream,
the real worker and the real API.

  python -m claim_intake.demo        then open http://127.0.0.1:8088
"""
import logging
import os
import tempfile
import threading

import uvicorn

from claim_intake import producer, worker
from claim_intake.api import create_app
from claim_intake.broker import MemoryBroker
from claim_intake.store import Store


def main(people=None, rate=None, port=None):
    import pgserver
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    logging.getLogger('pgserver').setLevel(logging.WARNING)
    people = people or int(os.environ.get('PEOPLE', 3000))
    rate = rate if rate is not None else float(os.environ.get('RATE', 60))
    port = port or int(os.environ.get('PORT', 8088))
    server = pgserver.get_server(tempfile.mkdtemp(prefix='claim-intake-demo'), cleanup_mode='stop')
    dsn = server.get_uri()
    store = Store(dsn)
    store.migrate()
    broker = MemoryBroker()
    stop = threading.Event()
    threading.Thread(target=worker.run, args=(store, broker), kwargs={'stop': stop.is_set, 'poll': 0.2}, daemon=True).start()
    threading.Thread(target=producer.publish, args=(broker,), kwargs={'people': people, 'rate': rate}, daemon=True).start()
    try:
        uvicorn.run(create_app(dsn), host='127.0.0.1', port=port, log_level='warning')
    finally:
        stop.set()
        server.cleanup()


if __name__ == '__main__':
    main()
