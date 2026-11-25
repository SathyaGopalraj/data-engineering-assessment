# Presight Data Governance Document

## 1. Data Inventory

| Dataset | Source system | Format | Update frequency | Volume estimate | Daily growth |
|---|---|---|---|---:|---:|
| projects.csv | Project management system | CSV | Daily | 500 rows | Low, approximately 5-20 project changes |
| employees.csv | HR information system | CSV | Daily | 1,000 rows | Low, approximately 1-10 employee changes |
| transactions.json | Finance/procurement system | JSON | Daily | 50,000 rows | Medium, approximately 500-2,000 transactions |
| employees_salary_history.csv | HR/payroll system | CSV | On compensation or role change | Approximately 1,800 rows | Low, only on employee changes |

## 2. Data Classification

### Projects

| Column | Classification | Reason |
|---|---|---|
| project_id | Internal | Unique internal identifier |
| project_name | Confidential | May reveal business strategy or client work |
| department | Internal | Internal organisational information |
| status | Internal | Internal project state |
| start_date | Internal | Internal schedule |
| end_date | Internal | Internal schedule |
| budget | Confidential | Sensitive financial planning data |
| actual_cost | Confidential | Sensitive financial expenditure |
| project_manager_id | Personal (PII) | Employee identifier linking to a person; GDPR and UAE PDPL |
| priority | Internal | Internal prioritisation |
| region | Internal | Internal operational location |

### Employees

| Column | Classification | Reason |
|---|---|---|
| employee_id | Personal (PII) | Persistent employee identifier; GDPR and UAE PDPL |
| full_name | Personal (PII) | Direct identity information; GDPR and UAE PDPL |
| email | Personal (PII) | Direct contact identifier; GDPR and UAE PDPL |
| department | Internal | Organisational information |
| role | Confidential | Employment position and organisational responsibility |
| level | Confidential | Compensation and seniority-related information |
| hire_date | Personal (PII) | Employment history; GDPR and UAE PDPL |
| salary | Personal (PII) | Highly sensitive compensation data; GDPR and UAE PDPL |
| manager_id | Personal (PII) | Links to another employee and reporting structure; GDPR and UAE PDPL |
| region | Internal | Workplace location; may be PII in combination and is therefore restricted |
| status | Confidential | Employment status |
| years_experience | Confidential | Employment-related attribute |

### Transactions

| Column | Classification | Reason |
|---|---|---|
| transaction_id | Confidential | Unique financial record identifier |
| project_id | Internal | Internal project reference |
| vendor_id | Confidential | Business partner identifier |
| vendor_name | Confidential | Third-party supplier information |
| category | Confidential | Financial category |
| amount | Confidential | Transaction value |
| currency | Internal | Transaction metadata |
| transaction_date | Confidential | Financial activity date |
| approved_by | Personal (PII) | Employee identifier and approver identity; GDPR and UAE PDPL |
| payment_status | Confidential | Sensitive payment information |
| invoice_ref | Confidential | Invoice and payment traceability data |
| notes | Confidential | Free-text transaction context; may contain sensitive business details |

### Employee Salary History

| Column | Classification | Reason |
|---|---|---|
| employee_id | Personal (PII) | Persistent employee identifier; GDPR and UAE PDPL |
| previous_salary | Personal (PII) | Historical compensation; GDPR and UAE PDPL |
| new_salary | Personal (PII) | Current/historical compensation; GDPR and UAE PDPL |
| previous_role | Confidential | Historical employment information |
| new_role | Confidential | Historical employment information |
| previous_level | Confidential | Historical seniority information |
| new_level | Confidential | Historical seniority information |
| effective_date | Personal (PII) | Employment event date linked to a person; GDPR and UAE PDPL |
| change_type | Confidential | Employment event category |
| change_reason | Confidential | Sensitive HR reason |

## 3. Data Ownership

| Dataset | Data Owner (role) | Data Steward (role) | Access approver |
|---|---|---|---|
| projects.csv | Head of Project Management | Project Data Manager | Project Portfolio Director |
| employees.csv | Chief Human Resources Officer | HR Data Steward | HR Director |
| transactions.json | Chief Financial Officer | Finance Data Steward | Finance Director |
| employees_salary_history.csv | Chief Human Resources Officer | Compensation and Benefits Manager | HR Director and Finance Director |

The **data owner** is accountable for the data’s business purpose, classification, permitted use, and risk acceptance. The **data steward** maintains quality, documentation, metadata, access requests, and compliance with the owner’s policy.

## 4. Retention Policy

| Dataset | Retention period | Justification | Disposal method | Policy enforcer |
|---|---|---|---|---|
| projects | 7 years after project closure | Audit trail, contractual records, and historical portfolio reporting | Archive after 7 years, then permanently delete | Project Data Manager |
| employees | 7 years after employment ends | HR audit, employment evidence, UAE employment obligations, and GDPR minimisation | Anonymise or delete according to legal hold | HR Data Steward |
| transactions | 10 years | UAE financial/tax audit requirements and contractual evidence | Archive under finance retention controls, then delete | Finance Data Steward |
| salary history | Employment period plus 10 years | Historical compensation evidence, UAE labour/tax requirements, payroll audits, and dispute support | Archive encrypted and restricted, then delete/anonymise after legal hold expiry | HR Data Steward with Finance |

Salary history is retained longer because compensation changes may be needed for labour disputes, payroll audits, tax reporting, and historical employment records. Retention must be reviewed by HR and Legal under UAE law and GDPR/UAE PDPL requirements.

## 5. Access Control

| Persona | Projects | Employees | Transactions | Salary History |
|---|---|---|---|---|
| Data Engineer | Read + Write | Read + Write | Read + Write | None |
| BI Analyst | Read | Read | Read | None |
| Finance Team | Read | Read, excluding sensitive fields | Full | Read |
| HR Team | Read | Full | Read for approved reporting | Full |
| Executive | Read | Read | Read | Read |

- Data Engineers need technical access to process data but must use least-privilege service accounts and should not export PII unnecessarily.
- BI Analysts and executives receive read access through business-ready, aggregated views rather than raw employee or salary-history records. Their effective access is `Read`; direct raw salary-history access remains `None` for those roles.
- Finance receives transaction and compensation data only for approved financial and payroll purposes.
- HR is the primary administrator for employee and salary information.
- Executives receive high-level summaries without individual employee or salary records.
- Salary history defaults to `None` for every persona except explicitly authorised HR and Finance roles.

## 6. Data Lineage

```mermaid
flowchart LR
    PMS[Project Management System] --> RP[Raw projects.csv]
    HR[HR and Payroll Systems] --> RE[Raw employees.csv]
    HR --> RH[Raw employees_salary_history.csv]
    FIN[Finance and Procurement] --> RT[Raw transactions.json]

    RP --> QC[Data Quality and Validation Checks]
    RE --> QC
    RT --> QC
    RH --> QC

    QC -->|PASS| TP[Transform and Clean]
    QC -->|FAIL| RR[Reject or Quarantine]
    TP --> WH[(Analytics Warehouse / Outputs)]

    WH --> BI[BI and Executive Reporting]
    WH --> MP[Management and Project Reporting]
    WH --> FR[Finance Reporting]
    WH --> HRP[HR Reporting]
```

Quality checks are applied after source ingestion and before cleaned data reaches the warehouse or reporting layer. Failed records are quarantined or retained with flags rather than silently included.
