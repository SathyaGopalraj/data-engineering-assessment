# Data Quality Report: projects

- Checks run: 6
- Checks passed: 5
- Checks failed: 1

## completeness
- Status: **FAIL**
- Details: `{'project_id': 1.0, 'project_name': 1.0, 'department': 1.0, 'status': 1.0, 'start_date': 0.87, 'end_date': 0.428, 'budget': 1.0, 'actual_cost': 1.0, 'project_manager_id': 1.0, 'priority': 1.0, 'region': 1.0, 'budget_variance': 1.0, 'is_over_budget': 1.0, 'duration_days': 0.428, 'budget_utilisation_pct': 1.0, 'status_category': 1.0, 'risk_level': 1.0}`
- Failed columns: `start_date`, `end_date`, `duration_days`

## uniqueness
- Status: **PASS**
- Details: `project_id: 500 unique / 500 total; 0 duplicates`

## validity_numeric
- Status: **PASS**
- Details: `All numeric values are within configured ranges`

## validity_date
- Status: **PASS**
- Details: `All configured dates are valid and not future-dated`

## consistency
- Status: **PASS**
- Details: `Configured consistency rules passed`

## referential_integrity
- Status: **PASS**
- Details: `All foreign keys resolve`
