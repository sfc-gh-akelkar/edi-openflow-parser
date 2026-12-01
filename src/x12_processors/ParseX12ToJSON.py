import json
import io
from nifiapi.flowfiletransform import FlowFileTransform, FlowFileTransformResult
from nifiapi.properties import PropertyDescriptor, StandardValidators, ExpressionLanguageScope

from x12_processors.core import X12Parser


class ParseX12ToJSON(FlowFileTransform):

    class ProcessorDetails:
        version = "0.7.0"
        description = (
            "Parses HIPAA X12 EDI files (834, 835, 837, 270/271, 276/277) "
            "into flat JSON records. Each transaction set produces one JSON "
            "object with human-readable field names."
        )
        tags = ["x12", "edi", "hipaa", "healthcare", "parse", "json", "834", "835", "837"]

    class Java:
        implements = ["org.apache.nifi.python.processor.FlowFileTransform"]

    TRANSACTION_TYPE_FILTER = PropertyDescriptor(
        name="Transaction Type Filter",
        description=(
            "Comma-separated list of transaction types to process "
            "(e.g. 834,835,837). Leave empty to process all."
        ),
        required=False,
        validators=[StandardValidators.NON_EMPTY_VALIDATOR],
        expression_language_scope=ExpressionLanguageScope.FLOWFILE_ATTRIBUTES,
    )

    OUTPUT_MODE = PropertyDescriptor(
        name="Output Mode",
        description=(
            "Controls output format. 'ndjson' writes one JSON object per line. "
            "'array' writes a single JSON array containing all records."
        ),
        required=True,
        default_value="ndjson",
        allowable_values=["ndjson", "array"],
    )

    INCLUDE_RAW_SEGMENTS = PropertyDescriptor(
        name="Include Raw Segments",
        description="When true, each record includes a 'raw_segments' array with the original segment text.",
        required=True,
        default_value="false",
        allowable_values=["true", "false"],
    )

    INCLUDE_ENVELOPE = PropertyDescriptor(
        name="Include Envelope",
        description="When true, ISA/GS envelope metadata is included in each record.",
        required=True,
        default_value="true",
        allowable_values=["true", "false"],
    )

    property_descriptors = [
        TRANSACTION_TYPE_FILTER,
        OUTPUT_MODE,
        INCLUDE_RAW_SEGMENTS,
        INCLUDE_ENVELOPE,
    ]

    def __init__(self, **kwargs):
        super().__init__()

    def getPropertyDescriptors(self):
        return self.property_descriptors

    def transform(self, context, flowfile):
        raw = flowfile.getContentsAsBytes().decode("utf-8", errors="replace")

        tx_filter_val = context.getProperty(self.TRANSACTION_TYPE_FILTER).evaluateAttributeExpressions(flowfile).getValue()
        allowed_types = None
        if tx_filter_val:
            allowed_types = {t.strip() for t in tx_filter_val.split(",")}

        output_mode = context.getProperty(self.OUTPUT_MODE).getValue()
        include_raw = context.getProperty(self.INCLUDE_RAW_SEGMENTS).getValue() == "true"
        include_envelope = context.getProperty(self.INCLUDE_ENVELOPE).getValue() == "true"

        try:
            records = self._parse_x12(raw, allowed_types, include_raw, include_envelope)
        except Exception as e:
            self.logger.error(f"X12 parse error: {e}")
            return FlowFileTransformResult("failure")

        if output_mode == "ndjson":
            output = "\n".join(json.dumps(r, default=str) for r in records)
        else:
            output = json.dumps(records, default=str, indent=2)

        attributes = {
            "x12.record.count": str(len(records)),
            "mime.type": "application/json",
        }
        if records:
            tx_types_found = {r.get("transaction_type", "") for r in records}
            attributes["x12.transaction.types"] = ",".join(sorted(tx_types_found))

        return FlowFileTransformResult("success", contents=output, attributes=attributes)

    def _parse_x12(self, raw, allowed_types, include_raw, include_envelope):
        return X12Parser().parse(raw, allowed_types, include_raw, include_envelope)
