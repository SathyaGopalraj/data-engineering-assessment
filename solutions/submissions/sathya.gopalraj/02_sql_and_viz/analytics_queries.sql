-- Task 2.1: Business questions

-- Q1: Aggregate project budget and actual cost by department. Keep departments
-- whose total actual cost exceeds 90% of their total budget, and separately
-- flag whether their total spend is over budget.
WITH department_spend AS (
    SELECT
        department,
        SUM(budget) AS total_budget,
        SUM(actual_cost) AS total_actual_cost
    FROM dim_project
    GROUP BY department
)
SELECT
    department,
    total_budget,
    total_actual_cost,
    ROUND(100.0 * total_actual_cost / NULLIF(total_budget, 0), 2) AS spend_percentage,
    total_actual_cost > total_budget AS over_budget
FROM department_spend
WHERE total_budget > 0
  AND 100.0 * total_actual_cost / NULLIF(total_budget, 0) > 90
ORDER BY spend_percentage DESC;

-- Q2: Count active projects and total their budget and actual spend per
-- manager. Restrict employee details to the current SCD2 version to avoid
-- duplicating project totals across historical employee rows.
WITH current_employees AS (
    SELECT employee_id, full_name, email
    FROM dim_employee
    WHERE is_current = TRUE
),
manager_workload AS (
    SELECT
        e.employee_id,
        e.full_name,
        e.email,
        COUNT(*) AS active_project_count,
        SUM(p.budget) AS combined_budget_responsibility,
        SUM(p.actual_cost) AS combined_actual_spend
    FROM dim_project AS p
    JOIN current_employees AS e
        ON e.employee_id = p.project_manager_id
    WHERE p.status_category = 'Active'
    GROUP BY e.employee_id, e.full_name, e.email
)
SELECT
    full_name,
    email,
    active_project_count,
    combined_budget_responsibility,
    combined_actual_spend
FROM manager_workload
WHERE active_project_count > 3
ORDER BY active_project_count DESC;

-- Q3: Sum transaction spend per vendor, then calculate each vendor's share of
-- total spend across all vendors. Keep vendors above 5% and label their risk.
WITH vendor_totals AS (
    SELECT
        v.vendor_key,
        v.vendor_name,
        SUM(f.amount) AS total_spend,
        COUNT(*) AS transaction_count
    FROM fact_transactions AS f
    JOIN dim_vendor AS v
        ON v.vendor_key = f.vendor_key
    GROUP BY v.vendor_key, v.vendor_name
),
vendor_shares AS (
    SELECT
        vendor_name,
        total_spend,
        transaction_count,
        100.0 * total_spend / NULLIF(SUM(total_spend) OVER (), 0) AS percentage_of_total_spend
    FROM vendor_totals
)
SELECT
    vendor_name,
    total_spend,
    transaction_count,
    ROUND(percentage_of_total_spend, 2) AS percentage_of_total_spend,
    CASE
        WHEN percentage_of_total_spend > 10 THEN 'HIGH'
        WHEN percentage_of_total_spend >= 5 THEN 'MEDIUM'
        ELSE 'NORMAL'
    END AS risk_flag
FROM vendor_shares
WHERE percentage_of_total_spend > 5
ORDER BY percentage_of_total_spend DESC;

-- Q4: Sum pending and disputed transactions by project. Return only projects
-- whose open financial value exceeds AED 50,000.
SELECT
    p.project_id,
    p.project_name,
    p.department,
    p.status AS project_status,
    COUNT(*) AS open_transaction_count,
    SUM(f.amount) AS open_transaction_value
FROM fact_transactions AS f
JOIN dim_project AS p
    ON p.project_key = f.project_key
WHERE f.payment_status IN ('Pending', 'Disputed')
GROUP BY p.project_id, p.project_name, p.department, p.status
HAVING SUM(f.amount) > 50000
ORDER BY open_transaction_value DESC;

-- Q5: Aggregate AED spend by transaction month and category. Complete each
-- category's month series with zero-spend months so LAG compares adjacent
-- calendar months for the running total and month-over-month change.
WITH months AS (
    SELECT DISTINCT
        strftime(full_date, '%Y-%m') AS year_month
    FROM dim_date
),
categories AS (
    SELECT DISTINCT category
    FROM fact_transactions
),
monthly_spend AS (
    SELECT
        strftime(d.full_date, '%Y-%m') AS year_month,
        f.category,
        SUM(f.amount) AS monthly_spend
    FROM fact_transactions AS f
    JOIN dim_date AS d
        ON d.date_key = f.date_key
    GROUP BY year_month, f.category
),
monthly_series AS (
    SELECT
        m.year_month,
        c.category,
        COALESCE(s.monthly_spend, 0) AS monthly_spend
    FROM months AS m
    CROSS JOIN categories AS c
    LEFT JOIN monthly_spend AS s
        ON s.year_month = m.year_month
       AND s.category IS NOT DISTINCT FROM c.category
),
monthly_metrics AS (
    SELECT
        year_month,
        category,
        monthly_spend,
        SUM(monthly_spend) OVER (
            PARTITION BY category
            ORDER BY year_month
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) AS running_total,
        LAG(monthly_spend) OVER (
            PARTITION BY category
            ORDER BY year_month
        ) AS previous_month_spend
    FROM monthly_series
)
SELECT
    year_month,
    category,
    monthly_spend,
    running_total,
    ROUND(
        100.0 * (monthly_spend - previous_month_spend)
        / NULLIF(previous_month_spend, 0),
        2
    ) AS month_over_month_pct_change
FROM monthly_metrics
ORDER BY category, year_month;

-- Q6: Match consecutive SCD2 versions using the half-open period boundary.
-- Keep salary increases and rank the largest single AED increases first.
WITH salary_changes AS (
    SELECT
        newer.employee_id,
        newer.full_name,
        newer.valid_from AS change_date,
        older.salary AS previous_salary,
        newer.salary AS new_salary,
        newer.salary - older.salary AS increase_amount,
        100.0 * (newer.salary - older.salary)
            / NULLIF(older.salary, 0) AS increase_pct
    FROM dim_employee AS older
    JOIN dim_employee AS newer
        ON newer.employee_id = older.employee_id
       AND older.valid_to = newer.valid_from
    WHERE newer.salary > older.salary
)
SELECT
    employee_id,
    full_name,
    change_date,
    previous_salary,
    new_salary,
    increase_amount,
    ROUND(increase_pct, 2) AS increase_pct
FROM salary_changes
ORDER BY increase_amount DESC, employee_id, change_date
LIMIT 20;

-- Task 2.3: Query optimization
--
-- Baseline: adapted the starter query to the warehouse tables and selected
-- only the current employee SCD2 version to prevent duplicate manager rows.
-- EXPLAIN ANALYZE operator summary (median of 7 runs):
--   Total Time: 45.7 ms; 916 output rows.
--   Sequential scans: fact_transactions twice (8,927 Pending rows each);
--   dim_project (500 rows, 239 pass the status filter);
--   dim_employee (current rows); dim_date.
--   The pending-average scalar subquery was uncorrelated and evaluated once,
--   not once per output row. The largest avoidable work was reading the
--   Pending transaction subset again for the average calculation.
--
-- Optimized EXPLAIN ANALYZE operator summary (median of 7 runs):
--   Total Time: 38.6 ms; 916 output rows, identical to the baseline.
--   fact_transactions is scanned once for Pending rows, then a Window
--   operator computes AVG(amount) over those rows before filtering above
--   average. Joins are explicit; only required columns are carried forward.
--   The plan still uses sequential scans, appropriate for this small local
--   columnar DuckDB warehouse. Timings vary with local system load.
--
-- The source query uses implicit joins and rescans Pending transactions for
-- the average. This rewrite uses explicit joins, pushes status filters into
-- narrow CTEs, projects only needed columns, and computes the average in the
-- same filtered transaction pass. It improved median analyzed runtime by
-- 1.18x (45.7 ms to 38.6 ms) on this dataset; no 10x claim is warranted here.
--
-- Production row-store index candidates (not created in DuckDB; validate with
-- the target engine's plan and workload):
-- CREATE INDEX idx_fact_transactions_status_amount_project_date
--     ON fact_transactions (payment_status, amount, project_key, date_key);
--     -- Equality on status then amount range; join keys may be covered.
-- CREATE INDEX idx_dim_project_status_key
--     ON dim_project (status, project_key);
--     -- Supports project status filtering and joins; NOT IN may limit selectivity.
-- CREATE INDEX idx_dim_employee_id_current
--     ON dim_employee (employee_id, is_current);
--     -- Supports current-manager lookups; adds storage and write/update cost.
--
-- Optimized query:
WITH pending_transactions AS (
    SELECT
        project_key,
        date_key,
        amount,
        category,
        payment_status,
        AVG(amount) OVER () AS avg_pending_amount
    FROM fact_transactions
    WHERE payment_status = 'Pending'
),
large_pending_transactions AS (
    SELECT project_key, date_key, amount, category, payment_status
    FROM pending_transactions
    WHERE amount > avg_pending_amount
),
eligible_projects AS (
    SELECT project_key, project_name, project_manager_id, status, budget, actual_cost
    FROM dim_project
    WHERE status NOT IN ('Completed', 'On Hold')
)
SELECT
    e.full_name,
    e.department,
    e.role,
    p.project_name,
    p.status,
    p.budget,
    p.actual_cost,
    t.amount,
    t.category,
    t.payment_status,
    d.full_date AS transaction_date
FROM large_pending_transactions AS t
JOIN eligible_projects AS p
    ON p.project_key = t.project_key
JOIN dim_employee AS e
    ON e.employee_id = p.project_manager_id
   AND e.is_current = TRUE
JOIN dim_date AS d
    ON d.date_key = t.date_key
ORDER BY e.department, t.amount DESC;
