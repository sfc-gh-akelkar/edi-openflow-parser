-- ============================================================================
-- Lite path: batch X12 parsing without Openflow.
--
-- PARSE_EDI imports the SAME parser the Openflow processor uses
-- (src/x12_processors/core.py + field_maps.py), packaged as a zip on a stage.
-- Do not inline or re-implement parsing logic here.
--
-- Build + upload the package (from repo root):
--   cd src && zip -r ../x12_processors.zip x12_processors -x '*__pycache__*' 'x12_processors/ParseX12ToJSON.py' && cd ..
--   PUT file://x12_processors.zip @X12_EDI_AI.PUBLIC.EDI_CODE AUTO_COMPRESS=FALSE OVERWRITE=TRUE;
-- ============================================================================

CREATE STAGE IF NOT EXISTS X12_EDI_AI.PUBLIC.EDI_RAW
    DIRECTORY = (ENABLE = TRUE);

CREATE STAGE IF NOT EXISTS X12_EDI_AI.PUBLIC.EDI_CODE;

CREATE TABLE IF NOT EXISTS X12_EDI_AI.PUBLIC.RAW_EDI (
    FILE_NAME       VARCHAR,
    FILE_CONTENT    VARCHAR,
    CONTENT_LENGTH  NUMBER,
    LOADED_AT       TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(),
    PROCESSED       BOOLEAN DEFAULT FALSE,
    RECORD_COUNT    NUMBER,
    PARSE_ERROR     VARCHAR,
    PROCESSED_AT    TIMESTAMP_NTZ
);

-- Whole file lands in one row (no field or record splitting).
CREATE PIPE IF NOT EXISTS X12_EDI_AI.PUBLIC.EDI_PIPE
    AUTO_INGEST = FALSE  -- set TRUE if S3 event notifications are configured
AS
COPY INTO X12_EDI_AI.PUBLIC.RAW_EDI (FILE_NAME, FILE_CONTENT, CONTENT_LENGTH)
FROM (
    SELECT METADATA$FILENAME, $1, LENGTH($1)
    FROM @X12_EDI_AI.PUBLIC.EDI_RAW
)
FILE_FORMAT = (TYPE = 'CSV' FIELD_DELIMITER = NONE RECORD_DELIMITER = NONE);

CREATE OR REPLACE PROCEDURE X12_EDI_AI.PUBLIC.PARSE_EDI(
    P_FILE_NAME VARCHAR DEFAULT NULL
)
RETURNS VARCHAR
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
PACKAGES = ('snowflake-snowpark-python')
IMPORTS = ('@X12_EDI_AI.PUBLIC.EDI_CODE/x12_processors.zip')
HANDLER = 'main'
EXECUTE AS CALLER
AS
$$
from snowflake.snowpark.functions import col, lit, current_timestamp
from snowflake.snowpark.types import StructType, StructField, StringType
from x12_processors.core import X12Parser

DB = "X12_EDI_AI"
LANDING_TABLES = {
    "837": f"{DB}.CLAIMS.LANDING_837_CLAIMS",
    "834": f"{DB}.ENROLLMENTS.LANDING_834_ENROLLMENTS",
    "835": f"{DB}.REMITTANCES.LANDING_835_REMITTANCES",
}
RAW = f"{DB}.PUBLIC.RAW_EDI"


def _columns(session, table):
    return [f.name.lower() for f in session.table(table).schema.fields]


def main(session, p_file_name):
    raw = session.table(RAW).filter(~col("PROCESSED"))
    if p_file_name:
        raw = raw.filter(col("FILE_NAME") == lit(p_file_name))
    files = raw.select("FILE_NAME", "FILE_CONTENT").limit(100).collect()

    parser = X12Parser()
    table_cols = {}
    ok = failed = total = 0

    for f in files:
        name = f["FILE_NAME"]
        try:
            records = parser.parse(f["FILE_CONTENT"] or "")
            by_table = {}
            for r in records:
                table = LANDING_TABLES.get(r.get("transaction_type"))
                if table is None:
                    raise ValueError(f"No landing table for transaction type {r.get('transaction_type')!r}")
                by_table.setdefault(table, []).append(r)

            for table, rows in by_table.items():
                if table not in table_cols:
                    table_cols[table] = _columns(session, table)
                cols = table_cols[table]
                data = [[None if r.get(c) is None else str(r.get(c)) for c in cols] for r in rows]
                schema = StructType([StructField(c, StringType()) for c in cols])
                session.create_dataframe(data, schema).write.mode("append") \
                    .save_as_table(table, column_order="name")

            _mark(session, name, len(records), None)
            ok += 1
            total += len(records)
        except Exception as e:
            # Fail loud per file: leave PROCESSED = FALSE so it is visible and retryable.
            _mark(session, name, None, str(e)[:4000])
            failed += 1

    return f"Parsed {ok} files ({total} records); {failed} files failed, see RAW_EDI.PARSE_ERROR"


def _mark(session, name, count, error):
    t = session.table(RAW)
    t.update(
        {
            "PROCESSED": lit(error is None),
            "RECORD_COUNT": lit(count),
            "PARSE_ERROR": lit(error),
            "PROCESSED_AT": current_timestamp().cast("timestamp_ntz"),
        },
        t["FILE_NAME"] == lit(name),
    )
$$;

CREATE OR REPLACE TASK X12_EDI_AI.PUBLIC.PARSE_EDI_TASK
    WAREHOUSE = APP_WH
    SCHEDULE = '5 MINUTE'
AS
CALL X12_EDI_AI.PUBLIC.PARSE_EDI(NULL);

-- ALTER TASK X12_EDI_AI.PUBLIC.PARSE_EDI_TASK RESUME;
