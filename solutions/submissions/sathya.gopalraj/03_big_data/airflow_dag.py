"""Airflow orchestration DAG for the Presight ETL pipeline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import re
from pathlib import Path
import sys
from typing import Any

import pandas as pd
import pendulum
from airflow import DAG
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import PythonOperator


logger = logging.getLogger(__name__)

REPO_DIR = Path("/opt/airflow/repo")
OUTPUT_DIR = REPO_DIR / "outputs"
STAGING_DIR = OUTPUT_DIR / "airflow_staging"
ETL_MODULE_DIR = (
    REPO_DIR / "solutions" / "submissions" / "sathya.gopalraj" / "01_foundations"
)
sys.path.insert(0, str(ETL_MODULE_DIR))

import etl_pipeline as etl  # noqa: E402


def _read_raw_datasets() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    projects = etl.load_projects(etl.DATA_DIR / "projects.csv")
    employees = etl.load_employees(etl.DATA_DIR / "employees.csv")
    transactions = etl.load_transactions(etl.DATA_DIR / "transactions.json")
    return projects, employees, transactions


def run_data_quality_checks(
    df: pd.DataFrame,
    dataset_name: str,
    primary_key: str,
    completeness_threshold: float = 0.80,
) -> dict[str, Any]:
    """Return completeness and primary-key uniqueness results for a dataset."""
    if primary_key not in df.columns:
        raise ValueError(f"{dataset_name} is missing primary key column {primary_key!r}")

    if len(df):
        nonblank = df.notna()
        for column in df.select_dtypes(include=["object", "string"]).columns:
            nonblank[column] &= df[column].astype("string").str.strip().ne("").fillna(False)
        completeness = {
            column: float(nonblank[column].mean())
            for column in df.columns
        }
    else:
        completeness = {column: 0.0 for column in df.columns}

    failed_columns = [
        primary_key
    ] if completeness[primary_key] < completeness_threshold else []
    duplicate_count = int(df[primary_key].dropna().duplicated().sum())
    completeness_passed = not failed_columns
    uniqueness_passed = duplicate_count == 0

    checks_passed = int(completeness_passed) + int(uniqueness_passed)
    return {
        "dataset_name": dataset_name,
        "checks_run": 2,
        "checks_passed": checks_passed,
        "checks_failed": 2 - checks_passed,
        "results": {
            "completeness": {
                "status": "PASS" if completeness_passed else "FAIL",
                "details": completeness,
                "failed_columns": failed_columns,
            },
            "uniqueness": {
                "status": "PASS" if uniqueness_passed else "FAIL",
                "details": (
                    f"{primary_key}: {df[primary_key].nunique(dropna=True)} unique / "
                    f"{len(df)} total; {duplicate_count} duplicates"
                ),
            },
        },
    }


def _extract(dataset: str, **context: Any) -> str:
    loaders = {
        "projects": lambda: etl.load_projects(etl.DATA_DIR / "projects.csv"),
        "employees": lambda: etl.load_employees(etl.DATA_DIR / "employees.csv"),
        "transactions": lambda: etl.load_transactions(
            etl.DATA_DIR / "transactions.json"
        ),
    }
    frame = loaders[dataset]()
    row_count = len(frame)
    task_instance = context["ti"]
    task_instance.xcom_push(key=f"{dataset}_raw_count", value=row_count)
    logger.info("Extracted %s raw %s rows", row_count, dataset)
    return f"Loaded {row_count} raw {dataset} rows"


def task_extract_projects(**context: Any) -> str:
    return _extract("projects", **context)


def task_extract_employees(**context: Any) -> str:
    return _extract("employees", **context)


def task_extract_transactions(**context: Any) -> str:
    return _extract("transactions", **context)


def task_validate_data_quality(**context: Any) -> dict[str, Any]:
    projects, employees, transactions = _read_raw_datasets()
    results = {
        "projects": run_data_quality_checks(projects, "projects", "project_id"),
        "employees": run_data_quality_checks(employees, "employees", "employee_id"),
        "transactions": run_data_quality_checks(
            transactions, "transactions", "transaction_id"
        ),
    }

    project_ids = set(projects["project_id"].dropna().astype(str).str.strip())
    employee_ids = set(employees["employee_id"].dropna().astype(str).str.strip())
    transaction_project_ids = transactions["project_id"].dropna().astype(str).str.strip()
    approver_ids = transactions["approved_by"].dropna().astype(str).str.strip()
    missing_projects = int((~transaction_project_ids.isin(project_ids)).sum())
    missing_approvers = int((~approver_ids.isin(employee_ids)).sum())
    results["transactions"]["results"]["referential_integrity"] = {
        "status": "PASS" if missing_projects == 0 and missing_approvers == 0 else "FAIL",
        "details": {
            "unmatched_project_ids": missing_projects,
            "unmatched_approver_ids": missing_approvers,
        },
    }
    results["transactions"]["checks_run"] += 1
    if missing_projects or missing_approvers:
        results["transactions"]["checks_failed"] += 1
    else:
        results["transactions"]["checks_passed"] += 1

    task_instance = context["ti"]
    task_instance.xcom_push(key="dq_results", value=results)

    failures = []
    for dataset_name, result in results.items():
        dataset_failures = [
            check_name
            for check_name, check in result["results"].items()
            if check["status"] == "FAIL"
        ]
        if dataset_failures:
            failures.append(f"{dataset_name}: {', '.join(dataset_failures)}")

    if failures:
        message = "Data quality gate failed: " + "; ".join(failures)
        logger.error(message)
        raise ValueError(message)

    logger.info("Data quality gate passed: %s", json.dumps(results, sort_keys=True))
    return results


def _staging_path(run_id: str) -> Path:
    safe_run_id = re.sub(r"[^A-Za-z0-9._-]+", "_", run_id)
    return STAGING_DIR / safe_run_id


def task_transform_and_enrich(**context: Any) -> dict[str, int]:
    projects = etl.transform_projects(
        etl.load_projects(etl.DATA_DIR / "projects.csv")
    )
    active_manager_ids = set(
        projects.loc[
            projects["status_category"].eq("Active"),
            "project_manager_id",
        ].dropna()
    )
    raw_employees = etl.load_employees(etl.DATA_DIR / "employees.csv")
    employees, employee_quality_summary = etl.clean_employees(
        raw_employees,
        active_project_manager_ids=active_manager_ids,
    )
    raw_transactions = etl.load_transactions(etl.DATA_DIR / "transactions.json")
    transactions = etl.enrich_transactions(raw_transactions, projects, employees)

    staging_path = _staging_path(context["run_id"])
    staging_path.mkdir(parents=True, exist_ok=True)
    projects.to_csv(staging_path / "projects.csv", index=False)
    employees.to_csv(staging_path / "employees.csv", index=False)
    transactions.to_csv(staging_path / "transactions.csv", index=False)
    employee_quality_summary.to_csv(
        staging_path / "employee_quality_summary.csv",
        index=False,
    )

    counts = {
        "projects_clean_count": len(projects),
        "employees_clean_count": len(employees),
        "transactions_clean_count": len(transactions),
    }
    for key, value in counts.items():
        context["ti"].xcom_push(key=key, value=value)
    context["ti"].xcom_push(key="staging_path", value=str(staging_path))
    logger.info("Transform and enrichment complete: %s", counts)
    return counts


def task_load_to_output(**context: Any) -> list[str]:
    staging_path = Path(context["ti"].xcom_pull(
        task_ids="transform_and_enrich",
        key="staging_path",
    ))
    projects = pd.read_csv(staging_path / "projects.csv")
    employees = pd.read_csv(staging_path / "employees.csv")
    transactions = pd.read_csv(staging_path / "transactions.csv")
    employee_quality_summary = pd.read_csv(
        staging_path / "employee_quality_summary.csv"
    )

    etl.write_outputs(
        projects,
        employees,
        transactions,
        employee_quality_summary,
    )
    written_files = [
        str(OUTPUT_DIR / filename)
        for filename in (
            "projects_clean.csv",
            "employees_clean.csv",
            "transactions_clean.csv",
            "employees_quality_summary.csv",
        )
    ]
    logger.info("Clean outputs written: %s", written_files)
    return written_files


def task_generate_pipeline_report(**context: Any) -> str:
    task_instance = context["ti"]
    raw_counts = {
        dataset: task_instance.xcom_pull(
            task_ids=f"extract_{dataset}",
            key=f"{dataset}_raw_count",
        )
        for dataset in ("projects", "employees", "transactions")
    }
    clean_counts = {
        dataset: task_instance.xcom_pull(
            task_ids="transform_and_enrich",
            key=f"{dataset}_clean_count",
        )
        for dataset in ("projects", "employees", "transactions")
    }
    dq_results = task_instance.xcom_pull(
        task_ids="validate_data_quality",
        key="dq_results",
    )
    written_files = task_instance.xcom_pull(task_ids="load_to_output")
    logical_date = context["logical_date"]
    dag_run = context["dag_run"]
    started_at = dag_run.start_date or logical_date
    elapsed_seconds = (
        (datetime.now(timezone.utc) - started_at).total_seconds()
        if started_at.tzinfo
        else (datetime.now() - started_at).total_seconds()
    )

    lines = [
        f"DAG: {context['dag'].dag_id}",
        f"Run date: {logical_date.isoformat()}",
        f"Report generated at: {datetime.now(timezone.utc).isoformat()}",
        f"Execution time (seconds): {elapsed_seconds:.2f}",
        "",
        "Raw vs. clean row counts:",
    ]
    for dataset in ("projects", "employees", "transactions"):
        lines.append(
            f"{dataset}: {raw_counts[dataset]} -> {clean_counts[dataset]}"
        )
    lines.extend(
        [
            "",
            "Data quality results:",
            json.dumps(dq_results, indent=2, sort_keys=True),
            "",
            "Files written:",
            *[f"- {path}" for path in (written_files or [])],
        ]
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUTPUT_DIR / f"pipeline_report_{logical_date.date()}.txt"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    logger.info("Pipeline report written to %s", report_path)
    return str(report_path)


def log_task_failure(context: dict[str, Any]) -> None:
    logger.error(
        "Airflow task failed: dag=%s task=%s run_id=%s",
        context["dag"].dag_id,
        context["task"].task_id,
        context["run_id"],
    )


default_args = {
    "owner": "sathya.gopalraj",
    "start_date": pendulum.datetime(2025, 1, 1, tz="Asia/Dubai"),
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
    "email_on_failure": False,
    "depends_on_past": False,
    "on_failure_callback": log_task_failure,
}

with DAG(
    dag_id="presight_etl_pipeline",
    default_args=default_args,
    description="Daily 06:00 UAE ETL pipeline with a data-quality gate",
    schedule_interval="0 6 * * *",
    catchup=False,
    tags=["presight", "etl", "assessment"],
    max_active_runs=1,
) as dag:
    start = EmptyOperator(task_id="start")
    end = EmptyOperator(task_id="end")

    extract_projects = PythonOperator(
        task_id="extract_projects",
        python_callable=task_extract_projects,
    )
    extract_employees = PythonOperator(
        task_id="extract_employees",
        python_callable=task_extract_employees,
    )
    extract_transactions = PythonOperator(
        task_id="extract_transactions",
        python_callable=task_extract_transactions,
    )
    validate_dq = PythonOperator(
        task_id="validate_data_quality",
        python_callable=task_validate_data_quality,
    )
    transform_enrich = PythonOperator(
        task_id="transform_and_enrich",
        python_callable=task_transform_and_enrich,
    )
    load_output = PythonOperator(
        task_id="load_to_output",
        python_callable=task_load_to_output,
    )
    pipeline_report = PythonOperator(
        task_id="generate_pipeline_report",
        python_callable=task_generate_pipeline_report,
    )

    start >> [extract_projects, extract_employees, extract_transactions]
    [extract_projects, extract_employees, extract_transactions] >> validate_dq
    validate_dq >> transform_enrich >> load_output >> pipeline_report >> end
