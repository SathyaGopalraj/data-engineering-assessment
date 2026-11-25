-- Task 1.2: Analytics warehouse star schema
-- Dialect: DuckDB-compatible SQL

-- One row per calendar date. The surrogate date_key keeps fact-table joins
-- compact, while full_date and its attributes support calendar analysis.
-- day_of_week follows ISO numbering: Monday=1 through Sunday=7.
CREATE TABLE IF NOT EXISTS dim_date (
    date_key INTEGER PRIMARY KEY,
    full_date DATE NOT NULL UNIQUE,
    year SMALLINT NOT NULL,
    quarter SMALLINT NOT NULL,
    month SMALLINT NOT NULL,
    month_name VARCHAR NOT NULL,
    week SMALLINT NOT NULL,
    day SMALLINT NOT NULL,
    day_of_week SMALLINT NOT NULL,
    is_weekend BOOLEAN NOT NULL
);

-- One row per project. project_key is the warehouse join key; project_id
-- preserves the source identifier. Budget and actual cost are retained here
-- because the assessment asks for project-level budget reporting.
CREATE TABLE IF NOT EXISTS dim_project (
    project_key INTEGER PRIMARY KEY,
    project_id VARCHAR NOT NULL UNIQUE,
    project_name VARCHAR NOT NULL,
    department VARCHAR,
    status VARCHAR,
    status_category VARCHAR,
    start_date DATE,
    end_date DATE,
    budget DECIMAL(18, 2) NOT NULL,
    actual_cost DECIMAL(18, 2) NOT NULL,
    project_manager_id VARCHAR,
    priority VARCHAR,
    region VARCHAR,
    risk_level VARCHAR
);

-- One row per employee version. employee_key identifies a version, while
-- employee_id remains the source-system identifier shared by those versions.
-- Validity periods use [valid_from, valid_to); current rows use 9999-12-31.
CREATE TABLE IF NOT EXISTS dim_employee (
    employee_key INTEGER PRIMARY KEY,
    employee_id VARCHAR NOT NULL,
    full_name VARCHAR NOT NULL,
    email VARCHAR,
    department VARCHAR,
    role VARCHAR,
    level VARCHAR,
    hire_date DATE,
    salary DECIMAL(12, 2),
    manager_id VARCHAR,
    region VARCHAR,
    status VARCHAR,
    years_experience SMALLINT,
    valid_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    is_current BOOLEAN NOT NULL,
    change_reason VARCHAR,
    UNIQUE (employee_id, valid_from),
    CHECK (valid_from < valid_to)
);

-- One row per transaction vendor. vendor_key is the warehouse join key;
-- vendor_id and vendor_name retain vendor identity from the source records.
CREATE TABLE IF NOT EXISTS dim_vendor (
    vendor_key INTEGER PRIMARY KEY,
    vendor_id VARCHAR NOT NULL UNIQUE,
    vendor_name VARCHAR NOT NULL
);

-- One row per employee-project association and relationship type. Separate
-- rows allow a person to hold distinct roles on the same project.
CREATE TABLE IF NOT EXISTS bridge_employee_project (
    employee_project_key INTEGER PRIMARY KEY,
    employee_key INTEGER NOT NULL REFERENCES dim_employee(employee_key),
    project_key INTEGER NOT NULL REFERENCES dim_project(project_key),
    relationship_type VARCHAR NOT NULL,
    UNIQUE (employee_key, project_key, relationship_type)
);

-- One row per source transaction. Dimension keys support analytical joins;
-- transaction_id and currency preserve source traceability and amount units.
CREATE TABLE IF NOT EXISTS fact_transactions (
    transaction_key INTEGER PRIMARY KEY,
    transaction_id VARCHAR NOT NULL UNIQUE,
    project_key INTEGER NOT NULL REFERENCES dim_project(project_key),
    employee_key INTEGER REFERENCES dim_employee(employee_key),
    vendor_key INTEGER NOT NULL REFERENCES dim_vendor(vendor_key),
    date_key INTEGER NOT NULL REFERENCES dim_date(date_key),
    amount DECIMAL(18, 2) NOT NULL,
    currency VARCHAR NOT NULL,
    category VARCHAR,
    payment_status VARCHAR,
    invoice_ref VARCHAR,
    data_quality_issue VARCHAR
);

-- Add the DQ annotation column when upgrading an existing local database.
ALTER TABLE fact_transactions
    ADD COLUMN IF NOT EXISTS data_quality_issue VARCHAR;

-- Load one calendar row per transaction date, including dates with no
-- transactions between the earliest and latest source transaction.
INSERT INTO dim_date
SELECT
    CAST(strftime(full_date, '%Y%m%d') AS INTEGER) AS date_key,
    full_date,
    year(full_date),
    quarter(full_date),
    month(full_date),
    monthname(full_date),
    week(full_date),
    day(full_date),
    isodow(full_date),
    isodow(full_date) IN (6, 7)
FROM (
    SELECT unnest(generate_series(
        (SELECT min(CAST(transaction_date AS DATE))
         FROM read_json_auto('datasets/transactions.json')),
        (SELECT max(CAST(transaction_date AS DATE))
         FROM read_json_auto('datasets/transactions.json')),
        INTERVAL 1 DAY
    ))::DATE AS full_date
);

-- Load the already-cleaned project output; stable ordering gives repeatable
-- surrogate keys when this schema is rebuilt from the same input.
INSERT INTO dim_project
SELECT
    row_number() OVER (ORDER BY project_id)::INTEGER AS project_key,
    project_id,
    project_name,
    department,
    status,
    status_category,
    CAST(start_date AS DATE),
    CAST(end_date AS DATE),
    CAST(budget AS DECIMAL(18, 2)),
    CAST(actual_cost AS DECIMAL(18, 2)),
    project_manager_id,
    priority,
    region,
    risk_level
FROM read_csv_auto('outputs/projects_clean.csv', header = true);

-- Source inspection confirmed each vendor_id maps to exactly one vendor_name.
INSERT INTO dim_vendor
SELECT
    row_number() OVER (ORDER BY vendor_id)::INTEGER AS vendor_key,
    vendor_id,
    max(vendor_name) AS vendor_name
FROM read_json_auto('datasets/transactions.json')
GROUP BY vendor_id;

-- Collapse multiple changes for the same employee on the same date into one
-- version: retain the final state in source-file order and combine reasons.
-- Employees without salary history retain their cleaned hire_date when valid.
-- For an unknown/invalid hire date, keep hire_date NULL and use an explicitly
-- documented 1900-01-01 valid_from sentinel so the current employee is present
-- without asserting that the sentinel is the actual hire date.
INSERT INTO dim_employee (
    employee_key, employee_id, full_name, email, department, role, level,
    hire_date, salary, manager_id, region, status, years_experience,
    valid_from, valid_to, is_current, change_reason
)
WITH history_source AS (
    SELECT
        employee_id,
        CAST(effective_date AS DATE) AS effective_date,
        CAST(new_salary AS DECIMAL(12, 2)) AS new_salary,
        new_role,
        new_level,
        change_reason,
        ordinality AS source_order
    FROM read_csv_auto('datasets/employees_salary_history.csv')
         WITH ORDINALITY
),
daily_history AS (
    SELECT
        employee_id,
        effective_date,
        last(new_salary ORDER BY source_order) AS salary,
        last(new_role ORDER BY source_order) AS role,
        last(new_level ORDER BY source_order) AS level,
        string_agg(change_reason, '; ' ORDER BY source_order) AS change_reason
    FROM history_source
    GROUP BY employee_id, effective_date
),
history_versions AS (
    SELECT
        *,
        lead(effective_date) OVER (
            PARTITION BY employee_id ORDER BY effective_date
        ) AS next_valid_from
    FROM daily_history
),
employee_versions AS (
    SELECT
        e.employee_id,
        e.full_name,
        e.email,
        e.department,
        h.role,
        h.level,
        CAST(e.hire_date AS DATE) AS hire_date,
        h.salary,
        e.manager_id,
        e.region,
        e.status,
        CAST(e.years_experience AS SMALLINT) AS years_experience,
        h.effective_date AS valid_from,
        coalesce(h.next_valid_from, DATE '9999-12-31') AS valid_to,
        h.next_valid_from IS NULL AS is_current,
        h.change_reason
    FROM history_versions AS h
    JOIN read_csv_auto('datasets/employees.csv') AS e USING (employee_id)

    UNION ALL

    SELECT
        e.employee_id,
        e.full_name,
        e.email,
        e.department,
        e.role,
        e.level,
        CASE
            WHEN try_cast(e.hire_date AS DATE)
                 BETWEEN DATE '1950-01-01' AND current_date
            THEN try_cast(e.hire_date AS DATE)
            ELSE NULL
        END AS hire_date,
        CAST(e.salary AS DECIMAL(12, 2)) AS salary,
        e.manager_id,
        e.region,
        e.status,
        CAST(e.years_experience AS SMALLINT) AS years_experience,
        CASE
            WHEN try_cast(e.hire_date AS DATE)
                 BETWEEN DATE '1950-01-01' AND current_date
            THEN try_cast(e.hire_date AS DATE)
            ELSE DATE '1900-01-01'
        END AS valid_from,
        DATE '9999-12-31' AS valid_to,
        TRUE AS is_current,
        CASE
            WHEN try_cast(e.hire_date AS DATE)
                 BETWEEN DATE '1950-01-01' AND current_date
            THEN 'Current snapshot; no salary history provided'
            ELSE 'Current snapshot; hire date unknown; 1900-01-01 valid_from sentinel'
        END AS change_reason
    FROM read_csv_auto('datasets/employees.csv') AS e
    WHERE NOT EXISTS (
        SELECT 1
        FROM daily_history AS h
        WHERE h.employee_id = e.employee_id
    )
)
SELECT
    row_number() OVER (ORDER BY employee_id, valid_from)::INTEGER,
    employee_id,
    full_name,
    email,
    department,
    role,
    level,
    hire_date,
    salary,
    manager_id,
    region,
    status,
    years_experience,
    valid_from,
    valid_to,
    is_current,
    change_reason
FROM employee_versions;

-- Refresh the current employee profile from the cleaned snapshot without
-- changing historical versions or the SCD2-tracked salary, role, and level.
UPDATE dim_employee AS d
SET
    full_name = e.full_name,
    email = e.email,
    department = e.department,
    hire_date = try_cast(e.hire_date AS DATE),
    manager_id = e.manager_id,
    region = e.region,
    status = e.status,
    years_experience = try_cast(e.years_experience AS SMALLINT)
FROM read_csv_auto('outputs/employees_clean.csv') AS e
WHERE d.employee_id = e.employee_id
  AND d.is_current;

-- Project rows explicitly identify their manager, so load only those known
-- employee-project relationships. Managers without a loaded employee version
-- are skipped and can be added after their source hire dates are corrected.
INSERT INTO bridge_employee_project (
    employee_project_key, employee_key, project_key, relationship_type
)
SELECT
    coalesce((SELECT max(employee_project_key) FROM bridge_employee_project), 0)
        + row_number() OVER (ORDER BY p.project_key)::INTEGER,
    e.employee_key,
    p.project_key,
    'Project Manager'
FROM dim_project AS p
JOIN dim_employee AS e
    ON e.employee_id = p.project_manager_id
   AND e.is_current
WHERE NOT EXISTS (
    SELECT 1
    FROM bridge_employee_project AS b
    WHERE b.employee_key = e.employee_key
      AND b.project_key = p.project_key
      AND b.relationship_type = 'Project Manager'
);

-- Preserve every source transaction. Missing amounts become zero and are
-- explicitly flagged; approvers without a valid SCD2 version are also flagged.
INSERT INTO fact_transactions (
    transaction_key, transaction_id, project_key, employee_key, vendor_key,
    date_key, amount, currency, category, payment_status, invoice_ref,
    data_quality_issue
)
WITH transactions_to_load AS (
    SELECT t.*
    FROM read_json_auto('datasets/transactions.json') AS t
    WHERE NOT EXISTS (
        SELECT 1
        FROM fact_transactions AS f
        WHERE f.transaction_id = t.transaction_id
    )
)
SELECT
    (SELECT coalesce(max(transaction_key), 0) FROM fact_transactions)
        + row_number() OVER (ORDER BY t.transaction_id)::INTEGER,
    t.transaction_id,
    p.project_key,
    e.employee_key,
    v.vendor_key,
    d.date_key,
    coalesce(try_cast(t.amount AS DECIMAL(18, 2)), 0),
    t.currency,
    t.category,
    t.payment_status,
    t.invoice_ref,
    nullif(concat_ws(
        '; ',
        CASE
            WHEN try_cast(t.amount AS DECIMAL(18, 2)) IS NULL
            THEN 'Missing amount; defaulted to 0'
        END,
        CASE
            WHEN t.approved_by IS NOT NULL
             AND trim(t.approved_by) <> ''
             AND e.employee_key IS NULL
            THEN 'Approver has no matching SCD2 version on transaction date'
        END
    ), '')
FROM transactions_to_load AS t
JOIN dim_project AS p ON p.project_id = t.project_id
JOIN dim_vendor AS v ON v.vendor_id = t.vendor_id
JOIN dim_date AS d ON d.full_date = CAST(t.transaction_date AS DATE)
LEFT JOIN dim_employee AS e
    ON e.employee_id = t.approved_by
   AND CAST(t.transaction_date AS DATE) >= e.valid_from
   AND CAST(t.transaction_date AS DATE) < e.valid_to;

-- Q1: Every employee represented in the dimension must have exactly one
-- current version. This should return zero rows after loading employee data.
SELECT employee_id, COUNT(*) FILTER (WHERE is_current) AS current_count
FROM dim_employee
GROUP BY employee_id
HAVING COUNT(*) FILTER (WHERE is_current) <> 1;

-- Q2: Show employees with the most SCD Type 2 versions.
SELECT employee_id, COUNT(*) AS version_count
FROM dim_employee
GROUP BY employee_id
ORDER BY version_count DESC
LIMIT 10;

-- Q3: Find overlapping half-open validity periods [valid_from, valid_to).
-- This should return zero rows after loading employee data.
SELECT
    a.employee_id,
    a.employee_key AS first_version_key,
    b.employee_key AS second_version_key,
    a.valid_from AS first_valid_from,
    a.valid_to AS first_valid_to,
    b.valid_from AS second_valid_from,
    b.valid_to AS second_valid_to
FROM dim_employee AS a
JOIN dim_employee AS b
    ON a.employee_id = b.employee_id
   AND a.employee_key < b.employee_key
   AND a.valid_from < b.valid_to
   AND b.valid_from < a.valid_to;

-- Q4: Every source employee must have exactly one current dimension version,
-- including employees whose unknown hire dates use the documented sentinel.
SELECT
    e.employee_id,
    COUNT(d.employee_key) FILTER (WHERE d.is_current) AS current_count
FROM read_csv_auto('datasets/employees.csv') AS e
LEFT JOIN dim_employee AS d
    ON d.employee_id = e.employee_id
GROUP BY e.employee_id
HAVING COUNT(d.employee_key) FILTER (WHERE d.is_current) <> 1;
