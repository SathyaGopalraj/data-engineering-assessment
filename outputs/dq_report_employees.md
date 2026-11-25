# Data Quality Report: employees

- Checks run: 6
- Checks passed: 4
- Checks failed: 2

## completeness
- Status: **FAIL**
- Details: `{'employee_id': 1.0, 'full_name': 1.0, 'email': 1.0, 'department': 1.0, 'role': 1.0, 'level': 1.0, 'hire_date': 0.992, 'salary': 1.0, 'manager_id': 0.999, 'region': 1.0, 'status': 1.0, 'years_experience': 1.0, 'salary_level_outlier': 1.0, 'data_quality_issues': 0.026}`
- Failed columns: `data_quality_issues`

## uniqueness
- Status: **PASS**
- Details: `employee_id: 1000 unique / 1000 total; 0 duplicates`

## validity_numeric
- Status: **PASS**
- Details: `All numeric values are within configured ranges`

## validity_date
- Status: **PASS**
- Details: `All configured dates are valid and not future-dated`

## consistency
- Status: **FAIL**
- Details: `salary/level: 3 values outside level salary ranges`

## referential_integrity
- Status: **PASS**
- Details: `All foreign keys resolve`
