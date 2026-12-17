"""The message stream behind one small interface, so the same worker runs on Redpanda/Kafka
in Docker and on an in-memory queue in tests and the no-Docker demo."""
import collections
import threading
from dataclasses import dataclass

TOPIC_IN, TOPIC_DEAD, TOPIC_OUT = 'claims.submitted', 'claims.dead-letter', 'claims.decided'


@dataclass
class Message:
    topic: str
    value: bytes
    offset: int
    handle: object = None


class MemoryBroker:
    """A log per topic and a committed offset per consumer group: the Kafka contract in thirty lines."""

    def __init__(self):
        self.logs = collections.defaultdict(list)
        self.committed = collections.defaultdict(int)
        self.lock = threading.Condition()

    def produce(self, topic, value, key=None):
        with self.lock:
            self.logs[topic].append(value)
            self.lock.notify_all()

    def flush(self):
        pass

    def consumer(self, topic, group):
        return _MemoryConsumer(self, topic, group)

    def lag(self, topic, group):
        with self.lock:
            return len(self.logs[topic]) - self.committed[(topic, group)]


class _MemoryConsumer:
    def __init__(self, broker, topic, group):
        self.broker, self.topic, self.group = broker, topic, group
        self.position = broker.committed[(topic, group)]      # resume where the group last committed

    def poll(self, timeout=0.0):
        with self.broker.lock:
            log = self.broker.logs[self.topic]
            if self.position >= len(log) and timeout:
                self.broker.lock.wait(timeout)      # sleep until something is produced; never spin
            if self.position >= len(log):
                return None
            message = Message(self.topic, log[self.position], self.position)
        self.position += 1
        return message

    def commit(self, message):
        with self.broker.lock:
            key = (self.topic, self.group)
            self.broker.committed[key] = max(self.broker.committed[key], message.offset + 1)

    def close(self):
        pass


class KafkaBroker:
    """Redpanda or Kafka through confluent-kafka. Offsets are committed by the worker, never automatically."""

    def __init__(self, bootstrap):
        from confluent_kafka import Producer
        self.bootstrap = bootstrap
        self.producer = Producer({'bootstrap.servers': bootstrap, 'enable.idempotence': True, 'linger.ms': 20})

    def produce(self, topic, value, key=None):
        while True:
            try:
                self.producer.produce(topic, value=value, key=key)
                break
            except BufferError:            # local queue full: let deliveries drain, then retry
                self.producer.poll(0.5)
        self.producer.poll(0)

    def flush(self):
        self.producer.flush(30)

    def consumer(self, topic, group):
        return _KafkaConsumer(self.bootstrap, topic, group)


class _KafkaConsumer:
    def __init__(self, bootstrap, topic, group):
        from confluent_kafka import Consumer
        self.consumer = Consumer({'bootstrap.servers': bootstrap, 'group.id': group, 'enable.auto.commit': False,
                                  'auto.offset.reset': 'earliest', 'allow.auto.create.topics': True})
        self.consumer.subscribe([topic])

    def poll(self, timeout=1.0):
        raw = self.consumer.poll(timeout)
        if raw is None:
            return None
        if raw.error():
            from confluent_kafka import KafkaError
            if raw.error().code() in (KafkaError._PARTITION_EOF, KafkaError.UNKNOWN_TOPIC_OR_PART):
                return None
            raise RuntimeError(str(raw.error()))
        return Message(raw.topic(), raw.value(), raw.offset(), raw)

    def commit(self, message):
        self.consumer.commit(message=message.handle, asynchronous=False)

    def close(self):
        self.consumer.close()


def from_env(bootstrap):
    return KafkaBroker(bootstrap) if bootstrap else MemoryBroker()
