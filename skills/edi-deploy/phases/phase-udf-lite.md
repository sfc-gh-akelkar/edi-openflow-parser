---
name: phase-udf-lite
description: Deploy the Python UDF lite path — stored procedure + task + Snowpipe
parent_skill: edi-deploy
phase_id: DEPLOY_P_LITE
---

# Phase: Python UDF Lite Deployment

## Purpose
Deploy the EDI parser as a Snowflake Python stored procedure with a scheduled task. No Openflow dependency.

## Architecture

```
Internal Stage (@edi_raw) → Snowpipe → RAW_EDI table → Task (every 5 min) → parse_edi() proc → Typed Landing Tables
```

## Steps

### 1. Package the shared parser
PARSE_EDI imports the same parser as the Openflow processor. NEVER inline,
copy, or regenerate parsing logic in the procedure body.

```bash
cd src && zip -r ../x12_processors.zip x12_processors -x '*__pycache__*' -x 'x12_processors/ParseX12ToJSON.py' && cd ..
```

### 2. Deploy infrastructure + procedure
Run `sql/01_landing_tables.sql`, then `sql/03_parse_edi_proc.sql` (stages, RAW_EDI,
pipe, PARSE_EDI, task). Upload the zip between the stage creation and the procedure:

```sql
PUT file://x12_processors.zip @X12_EDI_AI.PUBLIC.EDI_CODE AUTO_COMPRESS=FALSE OVERWRITE=TRUE;
```

Behavior:
- Parse failures are per file: `PROCESSED` stays FALSE and `PARSE_ERROR` holds the reason. Nothing is silently dropped.
- Only parser keys that match landing-table columns are inserted; writes go through Snowpark (no string-built SQL).

### 3. Create Scheduled Task

```sql
CREATE OR REPLACE TASK X12_EDI_AI.PUBLIC.PARSE_EDI_TASK
    WAREHOUSE = APP_WH
    SCHEDULE = '5 MINUTE'
AS
CALL X12_EDI_AI.PUBLIC.PARSE_EDI(NULL);

-- Resume task
ALTER TASK X12_EDI_AI.PUBLIC.PARSE_EDI_TASK RESUME;
```

### 4. Usage

```sql
-- Manual: upload file and parse
PUT file:///path/to/file.edi @X12_EDI_AI.PUBLIC.EDI_RAW;
COPY INTO X12_EDI_AI.PUBLIC.RAW_EDI ...;
CALL X12_EDI_AI.PUBLIC.PARSE_EDI('file.edi');

-- Automatic: task picks up new files every 5 minutes
```

## Output
- SQL script with all infrastructure DDL
- Stored procedure code
- Task definition
- Usage examples
