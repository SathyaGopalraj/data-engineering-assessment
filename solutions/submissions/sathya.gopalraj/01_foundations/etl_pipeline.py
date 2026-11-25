from pathlib import Path
from datetime import datetime
import logging
import os
from time import perf_counter
from typing import Any, Dict, Optional, Set, Tuple

import numpy as np
import pandas as pd


logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

try:
    BASE_DIR = Path(__file__).resolve().parents[4]
except IndexError:
    BASE_DIR = Path("/app")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "datasets")))
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", str(BASE_DIR / "outputs")))


DQ_CONFIG = {
    "projects": {
        "completeness_threshold": 0.90,
        "pk_columns": ["project_id"],
        "numeric_ranges": {
            "budget": {"min": 0, "max": 10_000_000},
            "actual_cost": {"min": 0, "max": 10_000_000},
        },
        "date_columns": ["start_date", "end_date"],
        "consistency_rules": [
            {"type": "before", "columns": ["start_date", "end_date"]},
            {"type": "non_negative", "column": "actual_cost"},
        ],
        "foreign_keys": {
            "project_manager_id": ("employees", "employee_id"),
        },
    },
    "employees": {
        "completeness_threshold": 0.85,
        "pk_columns": ["employee_id"],
        "numeric_ranges": {
            "salary": {"min": 10_000, "max": 100_000},
            "years_experience": {"min": 0, "max": 50},
        },
        "date_columns": ["hire_date"],
        "consistency_rules": [
            {"type": "non_negative", "column": "salary"},
            {"type": "non_negative", "column": "years_experience"},
            {
                "type": "salary_level_match",
                "salary_column": "salary",
                "level_column": "level",
                "ranges": {
                    "Junior": {"min": 10000, "max": 40000},
                    "Mid": {"min": 15000, "max": 30000},
                    "Senior": {"min": 22000, "max": 45000},
                    "Lead": {"min": 35000, "max": 60000},
                    "Director": {"min": 45000, "max": 80000},
                },
            },
        ],
    },
    "transactions": {
        "completeness_threshold": 0.90,
        "pk_columns": ["transaction_id"],
        "numeric_ranges": {
            "amount": {"min": 0, "max": 10_000_000},
        },
        "date_columns": ["transaction_date"],
        "consistency_rules": [
            {"type": "non_negative", "column": "amount"},
        ],
        "foreign_keys": {
            "project_id": ("projects", "project_id"),
            "approved_by": ("employees", "employee_id"),
        },
    },
}


def _write_dq_report(result: Dict[str, Any]) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUTPUT_DIR / f"dq_report_{result['dataset_name']}.md"
    lines = [
        f"# Data Quality Report: {result['dataset_name']}",
        "",
        f"- Checks run: {result['checks_run']}",
        f"- Checks passed: {result['checks_passed']}",
        f"- Checks failed: {result['checks_failed']}",
        "",
    ]
    for check_name, check in result["results"].items():
        lines.append(f"## {check_name}")
        lines.append(f"- Status: **{check['status']}**")
        lines.append(f"- Details: `{check['details']}`")
        if "failed_columns" in check and check["failed_columns"]:
            lines.append(
                "- Failed columns: "
                + ", ".join(f"`{column}`" for column in check["failed_columns"])
            )
        lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def run_data_quality_checks(
    df: pd.DataFrame,
    dataset_name: str,
    reference_frames: Optional[Dict[str, pd.DataFrame]] = None,
) -> Dict[str, Any]:
    """Run configurable completeness, uniqueness, validity, consistency, and FK checks."""
    config = DQ_CONFIG.get(dataset_name)
    if config is None:
        raise ValueError(f"No data-quality configuration found for {dataset_name!r}")

    reference_frames = reference_frames or {}
    results: Dict[str, Dict[str, Any]] = {}

    threshold = float(config["completeness_threshold"])
    nonblank = df.notna()
    for column in df.select_dtypes(include=["object", "string"]).columns:
        nonblank[column] &= df[column].astype("string").str.strip().ne("").fillna(False)
    completeness = {
        column: float(nonblank[column].mean()) if len(df) else 0.0
        for column in df.columns
    }
    failed_columns = [
        column for column, ratio in completeness.items() if ratio < threshold
    ]
    results["completeness"] = {
        "status": "PASS" if not failed_columns else "FAIL",
        "details": completeness,
        "failed_columns": failed_columns,
    }

    pk_details = []
    uniqueness_passed = True
    for pk_column in config["pk_columns"]:
        if pk_column not in df.columns:
            uniqueness_passed = False
            pk_details.append(f"{pk_column}: missing column")
            continue
        duplicates = int(df[pk_column].dropna().duplicated().sum())
        pk_unique = int(df[pk_column].nunique(dropna=True))
        pk_details.append(
            f"{pk_column}: {pk_unique} unique / {len(df)} total; {duplicates} duplicates"
        )
        uniqueness_passed = uniqueness_passed and duplicates == 0
    results["uniqueness"] = {
        "status": "PASS" if uniqueness_passed else "FAIL",
        "details": "; ".join(pk_details),
    }

    numeric_failures = []
    for column, bounds in config.get("numeric_ranges", {}).items():
        if column not in df.columns:
            numeric_failures.append(f"{column}: missing column")
            continue
        numeric = pd.to_numeric(df[column], errors="coerce")
        below = int((numeric.dropna() < float(bounds["min"])).sum())
        above = int((numeric.dropna() > float(bounds["max"])).sum())
        if below:
            numeric_failures.append(f"{column}: {below} values below minimum")
        if above:
            numeric_failures.append(f"{column}: {above} values above maximum")
    results["validity_numeric"] = {
        "status": "PASS" if not numeric_failures else "FAIL",
        "details": "; ".join(numeric_failures) if numeric_failures else "All numeric values are within configured ranges",
    }

    date_failures = []
    now = pd.Timestamp.now(tz="UTC").normalize()
    for column in config.get("date_columns", []):
        if column not in df.columns:
            date_failures.append(f"{column}: missing column")
            continue
        nonblank_dates = df[column].notna()
        if df[column].dtype == "object":
            nonblank_dates &= df[column].astype("string").str.strip().ne("").fillna(False)
        parsed = pd.to_datetime(df[column], errors="coerce", utc=True)
        invalid_count = int((parsed.isna() & nonblank_dates).sum())
        future_count = int((parsed.dropna() > now).sum())
        if invalid_count:
            date_failures.append(f"{column}: {invalid_count} invalid dates")
        if future_count:
            date_failures.append(f"{column}: {future_count} future dates")
    results["validity_date"] = {
        "status": "PASS" if not date_failures else "FAIL",
        "details": "; ".join(date_failures) if date_failures else "All configured dates are valid and not future-dated",
    }

    consistency_failures = []
    for rule in config.get("consistency_rules", []):
        if rule["type"] == "before":
            left_column, right_column = rule["columns"]
            if left_column in df.columns and right_column in df.columns:
                left = pd.to_datetime(df[left_column], errors="coerce")
                right = pd.to_datetime(df[right_column], errors="coerce")
                violations = int(((left.notna() & right.notna()) & (left >= right)).sum())
                if violations:
                    consistency_failures.append(
                        f"{left_column} must be before {right_column}: {violations} violations"
                    )
        elif rule["type"] == "non_negative":
            column = rule["column"]
            if column in df.columns:
                numeric = pd.to_numeric(df[column], errors="coerce")
                violations = int((numeric.dropna() < 0).sum())
                if violations:
                    consistency_failures.append(
                        f"{column}: {violations} negative values"
                    )
        elif rule["type"] == "salary_level_match":
            salary_column = rule["salary_column"]
            level_column = rule["level_column"]
            if salary_column in df.columns and level_column in df.columns:
                salary = pd.to_numeric(df[salary_column], errors="coerce")
                level = df[level_column].astype("string").str.strip().str.title()
                violations = 0
                for level_name, bounds in rule["ranges"].items():
                    level_mask = level.eq(level_name)
                    outside = level_mask & (
                        salary.lt(float(bounds["min"]))
                        | salary.gt(float(bounds["max"]))
                    )
                    violations += int(outside.sum())
                if violations:
                    consistency_failures.append(
                        f"{salary_column}/{level_column}: "
                        f"{violations} values outside level salary ranges"
                    )
    results["consistency"] = {
        "status": "PASS" if not consistency_failures else "FAIL",
        "details": "; ".join(consistency_failures) if consistency_failures else "Configured consistency rules passed",
    }

    referential_failures = []
    for foreign_key, (reference_name, reference_key) in config.get("foreign_keys", {}).items():
        if foreign_key not in df.columns:
            referential_failures.append(f"{foreign_key}: missing column")
            continue
        reference_frame = reference_frames.get(reference_name)
        if reference_frame is None or reference_key not in reference_frame.columns:
            referential_failures.append(
                f"{foreign_key}: reference data {reference_name}.{reference_key} unavailable"
            )
            continue
        foreign_values = df[foreign_key].dropna().astype("string").str.strip()
        reference_values = (
            reference_frame[reference_key].dropna().astype("string").str.strip()
        )
        unmatched = int((~foreign_values.isin(set(reference_values))).sum())
        if unmatched:
            referential_failures.append(
                f"{foreign_key}: {unmatched} unmatched {reference_name}.{reference_key} values"
            )
    results["referential_integrity"] = {
        "status": "PASS" if not referential_failures else "FAIL",
        "details": "; ".join(referential_failures) if referential_failures else "All foreign keys resolve",
    }

    checks_run = len(results)
    checks_passed = sum(
        1 for check in results.values() if check["status"] == "PASS"
    )
    output = {
        "dataset_name": dataset_name,
        "checks_run": checks_run,
        "checks_passed": checks_passed,
        "checks_failed": checks_run - checks_passed,
        "results": results,
    }

    for check_name, check in results.items():
        if check["status"] == "FAIL":
            logger.warning(
                "DQ FAIL | %s | %s | %s",
                dataset_name,
                check_name,
                check["details"],
            )

    report_path = _write_dq_report(output)
    logger.info("DQ report written to %s", report_path)
    return output


def load_projects(filepath: Path) -> pd.DataFrame:
    """Load project records and normalize date and numeric columns."""
    df = pd.read_csv(filepath)

    for column in ("start_date", "end_date"):
        df[column] = pd.to_datetime(df[column], errors="coerce")

    for column in ("budget", "actual_cost"):
        df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0)

    logger.info("Loaded %s project records from %s", len(df), filepath)
    return df


def transform_projects(df: pd.DataFrame) -> pd.DataFrame:
    """Add derived project metrics and standardize status and risk fields."""
    df = df.copy()
    df["status"] = df["status"].str.strip().str.title()
    df["priority"] = df["priority"].str.strip().str.title()

    df["budget_variance"] = df["actual_cost"] - df["budget"]
    df["is_over_budget"] = df["actual_cost"] > df["budget"]
    df["duration_days"] = (df["end_date"] - df["start_date"]).dt.days

    nonzero_budget = df["budget"].where(df["budget"].ne(0))
    df["budget_utilisation_pct"] = (
        df["actual_cost"].div(nonzero_budget).mul(100).fillna(0)
    )

    status_map = {
        "In Progress": "Active",
        "Completed": "Closed",
        "Not Started": "Pending",
        "On Hold": "Pending",
    }
    df["status_category"] = df["status"].map(status_map).fillna("Unknown")

    high_risk = df["priority"].eq("Critical") | df["is_over_budget"]
    medium_risk = (
        df["priority"].eq("High") | df["budget_utilisation_pct"].gt(90)
    )
    df["risk_level"] = np.select(
        [high_risk, medium_risk],
        ["High", "Medium"],
        default="Low",
    )

    logger.info(
        "Transformed projects: %s over budget, %s high risk",
        int(df["is_over_budget"].sum()),
        int(df["risk_level"].eq("High").sum()),
    )
    return df


def load_employees(filepath: Path) -> pd.DataFrame:
    """Load employee records and log missing values without modifying them."""
    df = pd.read_csv(filepath, dtype={"hire_date": "string"})
    logger.info("Loaded %s employee records from %s", len(df), filepath)

    for column in df.columns:
        missing = df[column].isna() | df[column].astype("string").str.strip().eq("").fillna(False)
        if missing.any():
            logger.info("Missing or blank %s values: %s", column, int(missing.sum()))

    return df


def clean_employees(
    df: pd.DataFrame,
    active_project_manager_ids: Optional[Set[str]] = None,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Clean supported employee data issues and return a per-issue summary."""
    df = df.copy()
    active_project_manager_ids = active_project_manager_ids or set()

    email = df["email"].astype("string").str.strip()
    missing_email = email.isna() | email.eq("").fillna(False)
    invalid_email = ~missing_email & ~email.str.match(
        r"^[^@\s]+@[^@\s]+\.[^@\s]+$", na=False
    )
    df["email"] = email
    invalid_email_value = missing_email | invalid_email
    df.loc[invalid_email_value, "email"] = (
        "unknown+"
        + df.loc[invalid_email_value, "employee_id"].str.lower()
        + "@presight.invalid"
    )

    raw_hire_date = df["hire_date"].astype("string").str.strip()
    parsed_hire_date = pd.to_datetime(raw_hire_date, errors="coerce")
    missing_hire_date = raw_hire_date.isna() | raw_hire_date.eq("")
    unparseable_hire_date = ~missing_hire_date & parsed_hire_date.isna()
    today = pd.Timestamp.now().normalize()
    implausible_hire_date = parsed_hire_date.notna() & (
        parsed_hire_date.lt(pd.Timestamp("1950-01-01")) | parsed_hire_date.gt(today)
    )
    invalid_hire_date = (
        missing_hire_date | unparseable_hire_date | implausible_hire_date
    )
    df["hire_date"] = parsed_hire_date.mask(invalid_hire_date)

    raw_experience = df["years_experience"].astype("string").str.strip()
    missing_experience = raw_experience.isna() | raw_experience.eq("")
    experience = pd.to_numeric(df["years_experience"], errors="coerce")
    unparseable_experience = ~missing_experience & experience.isna()
    negative_experience = experience.lt(0)
    excessive_experience = experience.gt(50)
    df.loc[negative_experience, "years_experience"] = 0
    df.loc[unparseable_experience | excessive_experience, "years_experience"] = pd.NA
    df["years_experience"] = pd.to_numeric(
        df["years_experience"], errors="coerce"
    ).astype("Int64")

    raw_salary = df["salary"].astype("string").str.strip()
    missing_salary = raw_salary.isna() | raw_salary.eq("")
    salary = pd.to_numeric(df["salary"], errors="coerce")
    unparseable_salary = ~missing_salary & salary.isna()
    nonpositive_salary = salary.le(0)
    df["salary"] = salary.mask(unparseable_salary | nonpositive_salary)
    salary_q1 = df.groupby("level")["salary"].transform(lambda values: values.quantile(0.25))
    salary_q3 = df.groupby("level")["salary"].transform(lambda values: values.quantile(0.75))
    salary_iqr = salary_q3 - salary_q1
    salary_level_outlier = (
        df["salary"].lt(salary_q1 - 1.5 * salary_iqr)
        | df["salary"].gt(salary_q3 + 1.5 * salary_iqr)
    )
    df["salary_level_outlier"] = salary_level_outlier

    self_referencing_manager = df["employee_id"].eq(df["manager_id"])
    df.loc[self_referencing_manager, "manager_id"] = pd.NA

    inactive_active_project_manager = (
        df["status"].astype("string").str.strip().str.casefold().eq("inactive")
        & df["employee_id"].isin(active_project_manager_ids)
    )
    active_future_hire = (
        df["status"].astype("string").str.strip().str.casefold().eq("active")
        & parsed_hire_date.gt(today)
    )
    status_conflict = inactive_active_project_manager | active_future_hire

    issue_masks = [
        (missing_email, "Missing email; placeholder assigned"),
        (invalid_email, "Invalid email; placeholder assigned"),
        (invalid_hire_date, "Invalid hire date; source correction required"),
        (missing_experience, "Missing experience value"),
        (negative_experience, "Negative experience; set to 0"),
        (unparseable_experience | excessive_experience, "Experience outside valid range"),
        (missing_salary, "Missing salary value"),
        (unparseable_salary | nonpositive_salary, "Invalid salary value; cleared for review"),
        (salary_level_outlier, "Salary outside level IQR; review"),
        (self_referencing_manager, "Self-referencing manager; cleared"),
    ]
    issue_notes = pd.Series("", index=df.index, dtype="string")
    for mask, label in issue_masks:
        current_notes = issue_notes.loc[mask]
        issue_notes.loc[mask] = current_notes.where(
            current_notes.eq(""), current_notes + "; "
        ) + label
    df["data_quality_issues"] = issue_notes.replace("", pd.NA)

    summary_rows = [
        {
            "issue_type": "missing_email",
            "rows_detected": int(missing_email.sum()),
            "rows_changed": int(missing_email.sum()),
            "action": "Assigned unique reserved .invalid placeholder",
        },
        {
            "issue_type": "invalid_email",
            "rows_detected": int(invalid_email.sum()),
            "rows_changed": int(invalid_email.sum()),
            "action": "Assigned unique reserved .invalid placeholder",
        },
        {
            "issue_type": "missing_hire_date",
            "rows_detected": int(missing_hire_date.sum()),
            "rows_changed": int(missing_hire_date.sum()),
            "action": "Set to null; request source correction",
        },
        {
            "issue_type": "unparseable_hire_date",
            "rows_detected": int(unparseable_hire_date.sum()),
            "rows_changed": int(unparseable_hire_date.sum()),
            "action": "Set to null; request source correction",
        },
        {
            "issue_type": "implausible_hire_date",
            "rows_detected": int(implausible_hire_date.sum()),
            "rows_changed": int(implausible_hire_date.sum()),
            "action": "Set to null; request source correction",
        },
        {
            "issue_type": "negative_years_experience",
            "rows_detected": int(negative_experience.sum()),
            "rows_changed": int(negative_experience.sum()),
            "action": "Set negative value to 0",
        },
        {
            "issue_type": "missing_years_experience",
            "rows_detected": int(missing_experience.sum()),
            "rows_changed": 0,
            "action": "Left null for source correction",
        },
        {
            "issue_type": "unparseable_years_experience",
            "rows_detected": int(unparseable_experience.sum()),
            "rows_changed": int(unparseable_experience.sum()),
            "action": "Set to null for review",
        },
        {
            "issue_type": "years_experience_over_50",
            "rows_detected": int(excessive_experience.sum()),
            "rows_changed": int(excessive_experience.sum()),
            "action": "Set to null for review",
        },
        {
            "issue_type": "missing_salary",
            "rows_detected": int(missing_salary.sum()),
            "rows_changed": 0,
            "action": "Left null for source correction",
        },
        {
            "issue_type": "unparseable_salary",
            "rows_detected": int(unparseable_salary.sum()),
            "rows_changed": int(unparseable_salary.sum()),
            "action": "Set to null for review",
        },
        {
            "issue_type": "nonpositive_salary",
            "rows_detected": int(nonpositive_salary.sum()),
            "rows_changed": int(nonpositive_salary.sum()),
            "action": "Set to null for review",
        },
        {
            "issue_type": "salary_level_iqr_outlier",
            "rows_detected": int(salary_level_outlier.sum()),
            "rows_changed": 0,
            "action": "Preserved source salary and flagged for HR review",
        },
        {
            "issue_type": "self_referencing_manager",
            "rows_detected": int(self_referencing_manager.sum()),
            "rows_changed": int(self_referencing_manager.sum()),
            "action": "Cleared invalid self-reference",
        },
        {
            "issue_type": "status_conflict",
            "rows_detected": int(status_conflict.sum()),
            "rows_changed": 0,
            "action": "No status changes made; none supported by available fields",
        },
    ]
    quality_summary = pd.DataFrame(summary_rows)

    for row in summary_rows:
        logger.info(
            "Employee DQ %-32s detected=%s changed=%s",
            row["issue_type"],
            row["rows_detected"],
            row["rows_changed"],
        )

    return df, quality_summary


def load_transactions(filepath: Path) -> pd.DataFrame:
    """Load and flatten transaction JSON, parsing transaction dates."""
    df = pd.read_json(filepath, dtype=False)

    required_columns = {
        "transaction_id",
        "transaction_date",
        "project_id",
        "amount",
        "approved_by",
    }
    missing_columns = required_columns.difference(df.columns)
    if missing_columns:
        raise ValueError(
            f"Transaction data is missing required columns: {sorted(missing_columns)}"
        )

    df["transaction_date"] = pd.to_datetime(
        df["transaction_date"], errors="coerce"
    )
    invalid_dates = int(df["transaction_date"].isna().sum())
    logger.info(
        "Loaded %s transaction records; missing or invalid dates: %s",
        len(df),
        invalid_dates,
    )
    return df


def enrich_transactions(
    transactions: pd.DataFrame,
    projects: pd.DataFrame,
    employees: pd.DataFrame,
) -> pd.DataFrame:
    """Enrich transactions with project and current employee snapshot details."""
    df = transactions.copy()
    initial_rows = len(df)

    project_lookup = projects[["project_id", "project_name", "department"]].copy()
    project_lookup["project_id"] = (
        project_lookup["project_id"].astype("string").str.strip()
    )
    if project_lookup["project_id"].duplicated().any():
        raise ValueError("Project lookup contains duplicate project_id values.")

    df["project_id"] = df["project_id"].astype("string").str.strip()
    df = df.merge(
        project_lookup,
        on="project_id",
        how="left",
        validate="many_to_one",
        sort=False,
    )

    employee_lookup = employees[["employee_id", "full_name"]].copy()
    employee_lookup["employee_id"] = (
        employee_lookup["employee_id"].astype("string").str.strip()
    )
    if employee_lookup["employee_id"].duplicated().any():
        raise ValueError("Employee lookup contains duplicate employee_id values.")

    approver_id = df["approved_by"].astype("string").str.strip()
    missing_approver = approver_id.isna() | approver_id.eq("").fillna(False)
    df["approved_by"] = approver_id.mask(missing_approver)
    df["is_approved"] = df["approved_by"].notna()

    employee_lookup = employee_lookup.rename(
        columns={
            "employee_id": "approved_by",
            "full_name": "approver_full_name",
        }
    )
    df = df.merge(
        employee_lookup,
        on="approved_by",
        how="left",
        validate="many_to_one",
        sort=False,
    )

    raw_amount = df["amount"].astype("string").str.strip()
    missing_amount = raw_amount.isna() | raw_amount.eq("").fillna(False)
    amount = pd.to_numeric(df["amount"], errors="coerce")
    invalid_amount = ~missing_amount & amount.isna()
    df["amount_aed"] = amount.fillna(0).astype(float)
    df["transaction_year_month"] = df["transaction_date"].dt.strftime("%Y-%m")

    unmatched_project = df["project_name"].isna()
    unmatched_approver = (
        df["approved_by"].notna() & df["approver_full_name"].isna()
    )
    invalid_transaction_date = df["transaction_date"].isna()
    issue_masks = [
        (missing_amount, "Missing amount; amount_aed defaulted to 0"),
        (invalid_amount, "Invalid amount; amount_aed defaulted to 0"),
        (unmatched_project, "Project ID not found in project lookup"),
        (unmatched_approver, "Approver ID not found in current employee snapshot"),
        (invalid_transaction_date, "Missing or invalid transaction date"),
    ]
    issue_notes = pd.Series("", index=df.index, dtype="string")
    for mask, label in issue_masks:
        current_notes = issue_notes.loc[mask]
        issue_notes.loc[mask] = current_notes.where(
            current_notes.eq(""), current_notes + "; "
        ) + label
    df["data_quality_issue"] = issue_notes.replace("", pd.NA)

    if len(df) != initial_rows:
        raise RuntimeError(
            f"Transaction enrichment changed row count: {initial_rows} to {len(df)}."
        )

    logger.info(
        "Enriched transactions: missing amount=%s, invalid amount=%s, "
        "missing approver=%s, unmatched approver=%s, unmatched project=%s, "
        "invalid date=%s",
        int(missing_amount.sum()),
        int(invalid_amount.sum()),
        int(df["approved_by"].isna().sum()),
        int(unmatched_approver.sum()),
        int(unmatched_project.sum()),
        int(invalid_transaction_date.sum()),
    )
    return df


def write_outputs(
    projects: pd.DataFrame,
    employees: pd.DataFrame,
    transactions: pd.DataFrame,
    employee_quality_summary: pd.DataFrame,
) -> None:
    """Write all cleaned datasets and the employee quality summary."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_frames = {
        "projects_clean.csv": projects,
        "employees_clean.csv": employees,
        "transactions_clean.csv": transactions,
        "employees_quality_summary.csv": employee_quality_summary,
    }
    for filename, frame in output_frames.items():
        output_path = OUTPUT_DIR / filename
        frame.to_csv(output_path, index=False)
        logger.info("Wrote %s rows to %s", len(frame), output_path)


def main() -> None:
    run_started_at = datetime.now().astimezone()
    pipeline_started = perf_counter()

    projects = load_projects(DATA_DIR / "projects.csv")
    projects_before = len(projects)
    projects = transform_projects(projects)

    active_project_manager_ids = set(
        projects.loc[
            projects["status_category"].eq("Active"),
            "project_manager_id",
        ].dropna()
    )
    raw_employees = load_employees(DATA_DIR / "employees.csv")
    employees_before = len(raw_employees)
    employees, quality_summary = clean_employees(
        raw_employees,
        active_project_manager_ids=active_project_manager_ids,
    )

    raw_transactions = load_transactions(DATA_DIR / "transactions.json")
    transactions_before = len(raw_transactions)
    transactions = enrich_transactions(raw_transactions, projects, employees)

    reference_frames = {
        "projects": projects,
        "employees": employees,
    }
    dq_results = {
        dataset_name: run_data_quality_checks(
            frame,
            dataset_name,
            reference_frames,
        )
        for dataset_name, frame in (
            ("projects", projects),
            ("employees", employees),
            ("transactions", transactions),
        )
    }
    failed_datasets = [
        dataset_name
        for dataset_name, result in dq_results.items()
        if result["checks_failed"] > 0
    ]
    if failed_datasets:
        logger.warning(
            "Data quality checks found failures in: %s",
            ", ".join(failed_datasets),
        )

    write_outputs(projects, employees, transactions, quality_summary)
    elapsed_seconds = perf_counter() - pipeline_started

    transaction_issues = transactions["data_quality_issue"].fillna("")
    missing_amount_count = int(
        transaction_issues.str.contains("Missing amount", regex=False).sum()
    )
    invalid_amount_count = int(
        transaction_issues.str.contains("Invalid amount", regex=False).sum()
    )
    unmatched_project_count = int(
        transaction_issues.str.contains("Project ID not found", regex=False).sum()
    )
    unmatched_approver_count = int(
        transaction_issues.str.contains("Approver ID not found", regex=False).sum()
    )
    invalid_date_count = int(
        transaction_issues.str.contains("transaction date", regex=False).sum()
    )
    missing_approver_count = int(transactions["approved_by"].isna().sum())
    pipeline_summary = [
        f"Run timestamp: {run_started_at.isoformat(timespec='seconds')}",
        "",
        "Row counts (before -> after):",
        f"Projects: {projects_before} -> {len(projects)}",
        f"Employees: {employees_before} -> {len(employees)}",
        f"Transactions: {transactions_before} -> {len(transactions)}",
        "",
        "Data quality decisions:",
        (
            f"Missing transaction amounts: {missing_amount_count}; "
            "amount_aed set to 0.0 and flagged."
        ),
        (
            f"Invalid transaction amounts: {invalid_amount_count}; "
            "amount_aed set to 0.0 and flagged."
        ),
        (
            f"Missing approver IDs: {missing_approver_count}; retained as null "
            "with is_approved=False."
        ),
        (
            f"Unmatched nonblank approver IDs: {unmatched_approver_count}; "
            "approver_full_name left null and flagged."
        ),
        (
            f"Unmatched project IDs: {unmatched_project_count}; "
            "project enrichment fields left null and flagged."
        ),
        (
            f"Missing or invalid transaction dates: {invalid_date_count}; "
            "date retained as null and flagged."
        ),
        "",
        f"Pipeline execution time: {elapsed_seconds:.2f} seconds",
    ]
    summary_path = OUTPUT_DIR / "pipeline_summary.txt"
    summary_path.write_text("\n".join(pipeline_summary) + "\n", encoding="utf-8")
    logger.info("Wrote pipeline summary to %s", summary_path)


if __name__ == "__main__":
    main()
