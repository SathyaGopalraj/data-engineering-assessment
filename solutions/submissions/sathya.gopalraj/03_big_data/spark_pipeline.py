"""Batch-process the 2025 project event stream with PySpark."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql.types import (
    MapType,
    StringType,
    StructField,
    StructType,
)
from pyspark.storagelevel import StorageLevel


logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[4]
EVENTS_DIR = BASE_DIR / "datasets" / "events_stream"
OUTPUT_DIR = BASE_DIR / "outputs" / "spark"

EVENT_SCHEMA = StructType(
    [
        StructField("event_id", StringType(), True),
        StructField("event_type", StringType(), True),
        StructField("project_id", StringType(), True),
        StructField("user_id", StringType(), True),
        # Read as text first so non-standard source timestamps can be normalized.
        StructField("timestamp", StringType(), True),
        StructField("payload", MapType(StringType(), StringType()), True),
    ]
)


def get_spark_session() -> SparkSession:
    """Create the local Spark session used by this pipeline."""
    spark = (
        SparkSession.builder.appName("PresightEventsProcessing")
        .master("local[*]")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")
    return spark


def load_events(spark: SparkSession, events_dir: Path = EVENTS_DIR) -> DataFrame:
    """Load every monthly JSONL file with an explicit schema."""
    source = str(events_dir / "events_*.jsonl")
    raw = spark.read.schema(EVENT_SCHEMA).json(source)

    # Some source rows use yyyy:MM- DD instead of the ISO yyyy-MM-dd form.
    normalized_timestamp = F.regexp_replace(
        F.trim(F.col("timestamp")),
        r"^(\d{4}):(\d{2})-\s*(\d{2}T)",
        "$1-$2-$3",
    )
    events = raw.withColumn("timestamp", F.to_timestamp(normalized_timestamp))
    invalid_timestamps = events.filter(
        F.col("timestamp").isNull() & F.col("event_id").isNotNull()
    ).count()
    if invalid_timestamps:
        logger.warning("Rows with unparseable timestamps: %s", invalid_timestamps)
    return events


def validate_events(df: DataFrame) -> DataFrame:
    """Remove invalid identifiers and duplicate events, then derive time fields."""
    before = df.count()
    without_missing_ids = df.dropna(subset=["event_id", "user_id"])
    after_missing_ids = without_missing_ids.count()
    logger.info(
        "Null event_id/user_id rows dropped: %s (before=%s, after=%s)",
        before - after_missing_ids,
        before,
        after_missing_ids,
    )

    dedup_window = Window.partitionBy("event_id").orderBy(
        F.col("timestamp").asc_nulls_last(),
        F.col("event_type").asc_nulls_last(),
        F.col("user_id").asc_nulls_last(),
    )
    deduplicated = (
        without_missing_ids.withColumn("_duplicate_rank", F.row_number().over(dedup_window))
        .filter(F.col("_duplicate_rank") == 1)
        .drop("_duplicate_rank")
    )
    after_deduplication = deduplicated.count()
    logger.info(
        "Duplicate event_id rows dropped: %s (before=%s, after=%s)",
        after_missing_ids - after_deduplication,
        after_missing_ids,
        after_deduplication,
    )

    return (
        deduplicated.withColumn("event_date", F.to_date("timestamp"))
        .withColumn("event_hour", F.hour("timestamp"))
        .withColumn("event_month", F.date_format("timestamp", "yyyy-MM"))
    )


def project_activity_summary(df: DataFrame) -> DataFrame:
    """Aggregate event volume and activity metrics by project."""
    return (
        df.filter(F.col("project_id").isNotNull())
        .groupBy("project_id")
        .agg(
            F.count("*").alias("total_events"),
            F.sum(F.when(F.col("event_type") == "escalation_raised", 1).otherwise(0)).alias(
                "escalation_count"
            ),
            F.sum(F.when(F.col("event_type") == "task_completed", 1).otherwise(0)).alias(
                "task_completions"
            ),
            F.sum(F.when(F.col("event_type") == "document_uploaded", 1).otherwise(0)).alias(
                "document_uploads"
            ),
            F.max("timestamp").alias("last_event_timestamp"),
            F.countDistinct("user_id").alias("unique_users"),
            F.countDistinct("event_type").alias("unique_event_types"),
        )
        .orderBy(F.desc("total_events"), "project_id")
    )


def user_activity_summary(df: DataFrame) -> DataFrame:
    """Aggregate usage metrics by user."""
    return (
        df.groupBy("user_id")
        .agg(
            F.sum(F.when(F.col("event_type") == "login", 1).otherwise(0)).alias("login_count"),
            F.sum(
                F.when(~F.col("event_type").isin("login", "logout"), 1).otherwise(0)
            ).alias("actions_taken"),
            F.countDistinct("project_id").alias("projects_touched"),
            F.min("timestamp").alias("first_active"),
            F.max("timestamp").alias("last_active"),
            F.countDistinct("event_date").alias("active_days"),
            F.sum(F.when(F.col("event_type") == "logout", 1).otherwise(0)).alias(
                "logout_count"
            ),
        )
        .orderBy(F.desc("actions_taken"), "user_id")
    )


def escalation_log(df: DataFrame) -> DataFrame:
    """Pair each escalation with its next resolution before the next raise."""
    raised_window = Window.partitionBy("project_id").orderBy("raised_at", "event_id")
    raised = (
        df.filter(
            (F.col("event_type") == "escalation_raised")
            & F.col("project_id").isNotNull()
        )
        .select(
            "event_id",
            "project_id",
            F.col("user_id").alias("raised_by"),
            F.col("timestamp").alias("raised_at"),
            F.col("payload").getItem("severity").alias("severity"),
        )
        .withColumn("_next_raised_at", F.lead("raised_at").over(raised_window))
    )
    resolved = df.filter(
        (F.col("event_type") == "escalation_resolved")
        & F.col("project_id").isNotNull()
    ).select(
        "project_id",
        F.col("timestamp").alias("resolved_at"),
        F.col("payload").getItem("resolved_by").alias("resolved_by"),
        F.col("event_id").alias("_resolution_event_id"),
    )

    raised_alias = raised.alias("raised")
    resolved_alias = resolved.alias("resolved")
    matching = raised_alias.join(
        resolved_alias,
        on=(
            (F.col("raised.project_id") == F.col("resolved.project_id"))
            & (F.col("resolved.resolved_at") >= F.col("raised.raised_at"))
            & (
                F.col("raised._next_raised_at").isNull()
                | (F.col("resolved.resolved_at") < F.col("raised._next_raised_at"))
            )
        ),
        how="left",
    )
    match_window = Window.partitionBy(F.col("raised.event_id")).orderBy(
        F.col("resolved.resolved_at").asc_nulls_last(),
        F.col("resolved._resolution_event_id").asc_nulls_last(),
    )

    return (
        matching.withColumn("_resolution_rank", F.row_number().over(match_window))
        .filter(F.col("_resolution_rank") == 1)
        .select(
            F.col("raised.event_id").alias("event_id"),
            F.col("raised.project_id").alias("project_id"),
            F.col("raised.raised_by").alias("raised_by"),
            F.col("raised.raised_at").alias("raised_at"),
            F.col("raised.severity").alias("severity"),
            F.col("resolved.resolved_by").alias("resolved_by"),
            F.col("resolved.resolved_at").alias("resolved_at"),
        )
        .withColumn("resolved", F.col("resolved_at").isNotNull())
        .withColumn(
            "resolution_time_hours",
            (
                F.unix_timestamp("resolved_at") - F.unix_timestamp("raised_at")
            )
            / F.lit(3600.0),
        )
        .select(
            "event_id",
            "project_id",
            "raised_by",
            "raised_at",
            "severity",
            "resolved",
            "resolved_by",
            "resolved_at",
            "resolution_time_hours",
        )
        .orderBy(F.desc("raised_at"), "event_id")
    )


def daily_event_volume(df: DataFrame) -> DataFrame:
    """Count events by day and type and add a per-type running total."""
    daily = df.groupBy("event_date", "event_type").agg(
        F.count("*").alias("event_count")
    )
    cumulative_window = (
        Window.partitionBy("event_type")
        .orderBy("event_date")
        .rowsBetween(Window.unboundedPreceding, Window.currentRow)
    )
    return (
        daily.withColumn(
            "cumulative_count", F.sum("event_count").over(cumulative_window)
        )
        .orderBy("event_date", F.desc("event_count"), "event_type")
    )


def peak_usage_analysis(df: DataFrame) -> DataFrame:
    """Find the 20 busiest date/hour combinations."""
    return (
        df.groupBy("event_date", "event_hour")
        .agg(
            F.count("*").alias("total_events"),
            F.countDistinct("user_id").alias("unique_users"),
            F.countDistinct("event_type").alias("event_types_per_hour"),
        )
        .orderBy(F.desc("total_events"), "event_date", "event_hour")
        .limit(20)
    )


def write_parquet(
    df: DataFrame,
    name: str,
    output_dir: Path = OUTPUT_DIR,
    partition_by: str | None = None,
) -> int:
    """Write one aggregated table as Parquet and report its output row count."""
    path = output_dir / name
    cached = df.persist(StorageLevel.MEMORY_AND_DISK)
    try:
        row_count = cached.count()
        writer = cached.coalesce(1).write.mode("overwrite")
        if partition_by:
            writer = writer.partitionBy(partition_by)
        writer.parquet(str(path))
        logger.info("Wrote %s rows to %s", row_count, path)
        return row_count
    finally:
        cached.unpersist()


def run_pipeline() -> None:
    """Run the full Spark event-processing pipeline."""
    started_at = time.time()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    spark = get_spark_session()
    raw = None
    clean = None
    try:
        raw = load_events(spark).persist(StorageLevel.MEMORY_AND_DISK)
        raw_count = raw.count()
        logger.info("Loaded %s event rows from %s", raw_count, EVENTS_DIR)

        clean = validate_events(raw).persist(StorageLevel.MEMORY_AND_DISK)
        clean_count = clean.count()

        jobs = [
            ("project_activity_summary", project_activity_summary, None),
            ("user_activity_summary", user_activity_summary, None),
            ("escalation_log", escalation_log, "severity"),
            ("daily_event_volume", daily_event_volume, "event_date"),
            ("peak_usage_analysis", peak_usage_analysis, None),
        ]
        aggregation_times: dict[str, float] = {}
        for name, aggregate, partition_by in jobs:
            aggregation_started = time.time()
            result = aggregate(clean)
            write_parquet(result, name, OUTPUT_DIR, partition_by)
            aggregation_times[name] = time.time() - aggregation_started

        elapsed = time.time() - started_at
        logger.info("Per-aggregation elapsed seconds: %s", aggregation_times)
        logger.info("Raw rows processed: %s; clean rows: %s", raw_count, clean_count)
        logger.info("Total execution time: %.2f seconds", elapsed)
        logger.info(
            "Events processed per second: %.2f",
            raw_count / elapsed if elapsed else 0.0,
        )
    finally:
        if clean is not None:
            clean.unpersist()
        if raw is not None:
            raw.unpersist()
        spark.stop()


if __name__ == "__main__":
    run_pipeline()
