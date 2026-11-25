# Data Quality Report: transactions

- Checks run: 6
- Checks passed: 5
- Checks failed: 1

## completeness
- Status: **FAIL**
- Details: `{'transaction_id': 1.0, 'project_id': 1.0, 'vendor_id': 1.0, 'vendor_name': 1.0, 'category': 1.0, 'amount': 0.9852, 'currency': 1.0, 'transaction_date': 1.0, 'approved_by': 0.95112, 'payment_status': 1.0, 'invoice_ref': 1.0, 'notes': 0.78498, 'project_name': 1.0, 'department': 1.0, 'is_approved': 1.0, 'approver_full_name': 0.95112, 'amount_aed': 1.0, 'transaction_year_month': 1.0, 'data_quality_issue': 0.0148}`
- Failed columns: `notes`, `data_quality_issue`

## uniqueness
- Status: **PASS**
- Details: `transaction_id: 50000 unique / 50000 total; 0 duplicates`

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
