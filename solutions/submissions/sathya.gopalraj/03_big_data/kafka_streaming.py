"""Produce and consume project events with Kafka."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time
from typing import Any

from kafka import KafkaAdminClient, KafkaConsumer, KafkaProducer
from kafka.admin import NewTopic


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[4]
EVENTS_FILE = BASE_DIR / "datasets" / "events_stream" / "events_2025_01.jsonl"
OUTPUT_DIR = BASE_DIR / "outputs" / "kafka"

KAFKA_BOOTSTRAP = "localhost:9092"
TOPIC_EVENTS = "presight.project.events"
TOPIC_ESCALATIONS = "presight.escalations.critical"
CONSUMER_GROUP = "presight-assessment-consumer"


def _serialize_value(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _deserialize_value(value: bytes) -> dict[str, Any]:
    return json.loads(value.decode("utf-8"))


def create_topics() -> None:
    """Create the assessment topics if they do not already exist."""
    admin = KafkaAdminClient(
        bootstrap_servers=KAFKA_BOOTSTRAP,
        client_id="presight-assessment-admin",
        request_timeout_ms=30_000,
    )
    try:
        existing_topics = set(admin.list_topics())
        topics = [
            NewTopic(
                name=TOPIC_EVENTS,
                num_partitions=3,
                replication_factor=1,
            ),
            NewTopic(
                name=TOPIC_ESCALATIONS,
                num_partitions=1,
                replication_factor=1,
            ),
        ]
        missing_topics = [topic for topic in topics if topic.name not in existing_topics]
        if missing_topics:
            admin.create_topics(new_topics=missing_topics, validate_only=False)
            logger.info("Created Kafka topics: %s", [topic.name for topic in missing_topics])
        else:
            logger.info("Required Kafka topics already exist")
    finally:
        admin.close()


def build_producer() -> KafkaProducer:
    """Create a Kafka producer that serializes event values as JSON."""
    return KafkaProducer(
        bootstrap_servers=KAFKA_BOOTSTRAP,
        key_serializer=lambda key: key.encode("utf-8") if key is not None else None,
        value_serializer=_serialize_value,
        acks="all",
        retries=3,
        request_timeout_ms=30_000,
        max_block_ms=30_000,
    )


def run_producer(
    producer: KafkaProducer,
    events_file: Path = EVENTS_FILE,
    delay_seconds: float = 0.05,
) -> int:
    """Stream JSONL events to Kafka and return the number sent."""
    if delay_seconds < 0:
        raise ValueError("delay_seconds must be non-negative")
    if not events_file.is_file():
        raise FileNotFoundError(f"Event source file not found: {events_file}")

    sent_count = 0
    try:
        with events_file.open("r", encoding="utf-8") as source:
            for line_number, line in enumerate(source, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(
                        f"Invalid JSON on line {line_number} of {events_file}"
                    ) from error
                if not isinstance(event, dict):
                    raise ValueError(f"Expected a JSON object on line {line_number}")

                event_type = event.get("event_type")
                if not event_type:
                    raise ValueError(f"Missing event_type on line {line_number}")
                event["produced_at"] = datetime.now(timezone.utc).isoformat()

                delivery = producer.send(
                    TOPIC_EVENTS,
                    key=str(event_type),
                    value=event,
                )
                sent_count += 1
                if sent_count % 100 == 0:
                    delivery.get(timeout=30)
                    logger.info(
                        "Produced %s events; latest event_id=%s event_type=%s",
                        sent_count,
                        event.get("event_id"),
                        event_type,
                    )
                time.sleep(delay_seconds)

        producer.flush(timeout=60)
        logger.info("Producer finished; total events sent: %s", sent_count)
        return sent_count
    finally:
        producer.close(timeout=60)


def build_consumer(topic: str = TOPIC_EVENTS) -> KafkaConsumer:
    """Create a consumer configured to replay from the beginning."""
    return KafkaConsumer(
        topic,
        bootstrap_servers=KAFKA_BOOTSTRAP,
        group_id=CONSUMER_GROUP,
        key_deserializer=lambda key: key.decode("utf-8") if key is not None else None,
        value_deserializer=_deserialize_value,
        auto_offset_reset="earliest",
        enable_auto_commit=False,
        consumer_timeout_ms=10_000,
        request_timeout_ms=30_000,
    )


def run_consumer(consumer: KafkaConsumer) -> dict[str, Any]:
    """Consume events, forward critical escalations, and write a run summary."""
    counts: Counter[str] = Counter()
    consumed = 0
    forwarded = 0
    forwarder: KafkaProducer | None = None
    started_at = time.perf_counter()
    run_at = datetime.now(timezone.utc).isoformat()

    try:
        for message in consumer:
            event = message.value
            event_type = str(event.get("event_type", "unknown"))
            counts[event_type] += 1
            consumed += 1

            if consumed % 100 == 0:
                logger.info(
                    "Consumed %s events; latest event_id=%s event_type=%s project_id=%s",
                    consumed,
                    event.get("event_id"),
                    event_type,
                    event.get("project_id"),
                )

            payload = event.get("payload") or {}
            if (
                event_type == "escalation_raised"
                and payload.get("severity") == "Critical"
            ):
                if forwarder is None:
                    forwarder = build_producer()
                forwarder.send(
                    TOPIC_ESCALATIONS,
                    key=event_type,
                    value=event,
                )
                forwarded += 1

        if forwarder is not None:
            forwarder.flush(timeout=60)
    finally:
        consumer.close()
        if forwarder is not None:
            forwarder.close(timeout=60)

    elapsed = time.perf_counter() - started_at
    summary: dict[str, Any] = {
        "run_at": run_at,
        "topic": TOPIC_EVENTS,
        "total_messages_consumed": consumed,
        "event_counts": dict(sorted(counts.items())),
        "critical_escalations_forwarded": forwarded,
        "throughput_messages_per_second": round(consumed / elapsed, 2)
        if elapsed
        else 0.0,
    }

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    summary_path = OUTPUT_DIR / "summary.json"
    with summary_path.open("w", encoding="utf-8") as output:
        json.dump(summary, output, indent=2)
        output.write("\n")

    logger.info("Consumed %s events; forwarded %s critical escalations", consumed, forwarded)
    logger.info("Summary written to %s", summary_path)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Kafka project events assessment pipeline")
    parser.add_argument(
        "--mode",
        choices=("producer", "consumer", "both"),
        default="both",
        help="Run the producer, consumer, or both sequentially",
    )
    args = parser.parse_args()

    create_topics()
    if args.mode in ("producer", "both"):
        run_producer(build_producer())
    if args.mode in ("consumer", "both"):
        summary = run_consumer(build_consumer())
        if args.mode == "both":
            print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
