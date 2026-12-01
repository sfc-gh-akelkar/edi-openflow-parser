"""Pure-Python X12 parser shared by the Openflow processor (ParseX12ToJSON)
and the Snowflake stored procedure (PARSE_EDI). No NiFi or Snowpark imports."""
from x12_processors.field_maps import FIELD_MAPS, ST_CODE_TO_TRANSACTION


class X12Parser:

    def parse(self, raw, allowed_types=None, include_raw=False, include_envelope=True):
        return self._parse_x12(raw, allowed_types, include_raw, include_envelope)

    def _parse_x12(self, raw, allowed_types, include_raw, include_envelope):
        delimiters = self._detect_delimiters(raw)
        if not delimiters:
            raise ValueError(
                "Cannot detect X12 delimiters: content must start with a valid "
                "106-character ISA segment"
            )

        element_sep, sub_sep, segment_sep = delimiters
        segments = self._split_segments(raw, segment_sep)

        st_seen = 0
        st_control = None
        tx_seg_count = 0
        records = []
        envelope = {}
        current_gs = {}
        tx_base = None
        current_record = None
        current_raw = []
        tx_type = ""
        boundary_seg = None

        for seg_text in segments:
            seg_text = seg_text.strip()
            if not seg_text:
                continue

            elements = seg_text.split(element_sep)
            seg_id = elements[0].strip()
            if tx_base is not None:
                tx_seg_count += 1

            if seg_id == "ISA":
                envelope = self._parse_isa(elements)

            elif seg_id == "GS":
                current_gs = self._parse_gs(elements)

            elif seg_id == "ST":
                if tx_base is not None:
                    raise ValueError(
                        f"ST {self._el(elements, 2)} opened before SE closed "
                        f"transaction set {st_control}"
                    )
                st_seen += 1
                st_control = self._el(elements, 2)
                tx_seg_count = 1
                st_code = elements[1].strip() if len(elements) > 1 else ""
                tx_type = ST_CODE_TO_TRANSACTION.get(st_code, st_code)
                tx_base = {}
                if include_envelope:
                    tx_base.update(envelope)
                    tx_base.update(current_gs)
                tx_base["transaction_type"] = tx_type
                tx_base["transaction_set_control_number"] = self._el(elements, 2)
                if len(elements) > 3:
                    tx_base["implementation_guide_version"] = self._el(elements, 3)
                boundary_seg = FIELD_MAPS.get(tx_type, {}).get("record_boundary_segment")
                current_record = None
                current_raw = []

            elif seg_id == "SE":
                if tx_base is None:
                    raise ValueError(f"SE {self._el(elements, 2)} without a matching ST")
                se_control = self._el(elements, 2)
                if se_control != st_control:
                    raise ValueError(
                        f"SE02 control number {se_control} does not match ST02 {st_control}"
                    )
                se_count = self._el(elements, 1)
                if se_count != str(tx_seg_count):
                    raise ValueError(
                        f"SE01 segment count {se_count} != {tx_seg_count} segments "
                        f"in transaction set {st_control}"
                    )
                if current_record is not None:
                    self._finalize_record(records, current_record, tx_type, allowed_types, include_raw, current_raw)
                elif tx_base is not None and current_record is None:
                    self._finalize_record(records, dict(tx_base), tx_type, allowed_types, include_raw, current_raw)
                tx_base = None
                current_record = None
                current_raw = []
                tx_type = ""
                boundary_seg = None

            elif tx_base is not None:
                # Reset subscriber/patient scope on SBR to prevent
                # cross-contamination in multi-subscriber 837s.
                # SBR starts a new subscriber loop — finalize any open claim
                # and clear subscriber fields from tx_base.
                if seg_id == "SBR" and tx_type == "837":
                    if current_record is not None:
                        self._finalize_record(records, current_record, tx_type, allowed_types, include_raw, current_raw)
                        current_raw = []
                        current_record = None
                    subscriber_fields = [k for k in list(tx_base.keys()) if k.startswith(
                        ("subscriber_", "patient_", "payer_responsibility", "individual_relationship")
                    )]
                    for k in subscriber_fields:
                        del tx_base[k]

                if boundary_seg and seg_id == boundary_seg:
                    if current_record is not None:
                        self._finalize_record(records, current_record, tx_type, allowed_types, include_raw, current_raw)
                        current_raw = []
                    current_record = dict(tx_base)

                if current_record is not None:
                    if include_raw:
                        current_raw.append(seg_text)
                    self._map_segment(current_record, tx_type, seg_id, elements, sub_sep)
                else:
                    if include_raw:
                        current_raw.append(seg_text)
                    self._map_segment(tx_base, tx_type, seg_id, elements, sub_sep)

        if tx_base is not None:
            raise ValueError(f"Transaction set {st_control} not closed by SE (truncated file?)")
        if st_seen == 0:
            raise ValueError("No ST transaction sets found after ISA; delimiters likely wrong")
        return records

    def _finalize_record(self, records, record, tx_type, allowed_types, include_raw, raw_segs):
        if allowed_types is not None and tx_type not in allowed_types:
            return
        if include_raw:
            record["raw_segments"] = list(raw_segs)
        records.append(record)

    def _detect_delimiters(self, raw):
        # ISA must be the first segment. Never search for it: "ISA" also
        # appears inside data (e.g. NM1*IL*1*SMITH*LISA).
        raw = raw.lstrip("\ufeff \t\r\n")
        if not raw.startswith("ISA") or len(raw) < 106:
            return None
        element_sep = raw[3]
        sub_sep = raw[104]
        segment_end_char = raw[105]
        # A real ISA has exactly 16 element separators before the terminator.
        if element_sep.isalnum() or raw[:105].count(element_sep) != 16:
            return None
        if len({element_sep, sub_sep, segment_end_char}) != 3:
            return None
        return element_sep, sub_sep, segment_end_char

    def _split_segments(self, raw, segment_sep):
        if segment_sep == "~":
            return raw.split("~")
        parts = []
        current = []
        for ch in raw:
            if ch == segment_sep:
                parts.append("".join(current))
                current = []
            else:
                current.append(ch)
        if current:
            parts.append("".join(current))
        return parts

    def _parse_isa(self, elements):
        return {
            "interchange_sender_id": self._el(elements, 6),
            "interchange_receiver_id": self._el(elements, 8),
            "interchange_date": self._el(elements, 9),
            "interchange_time": self._el(elements, 10),
            "interchange_control_number": self._el(elements, 13),
            "interchange_usage_indicator": self._el(elements, 15),
        }

    def _parse_gs(self, elements):
        return {
            "functional_id_code": self._el(elements, 1),
            "application_sender_code": self._el(elements, 2),
            "application_receiver_code": self._el(elements, 3),
            "group_date": self._el(elements, 4),
            "group_time": self._el(elements, 5),
            "group_control_number": self._el(elements, 6),
            "responsible_agency_code": self._el(elements, 7),
            "version_release_industry_code": self._el(elements, 8),
        }

    def _map_segment(self, record, tx_type, seg_id, elements, sub_sep):
        field_map = FIELD_MAPS.get(tx_type, {}).get("fields", {})

        qualifier = ""
        if seg_id in ("NM1", "REF", "AMT", "DTM", "DTP", "N3", "N4") and len(elements) > 1:
            qualifier = elements[1].strip()

        lookup_keys = []
        if qualifier:
            lookup_keys.append(f"{seg_id}_{qualifier}")
        lookup_keys.append(seg_id)

        matched_map = None
        for key in lookup_keys:
            if key in field_map:
                matched_map = field_map[key]
                break

        if matched_map:
            for idx_str, field_name in matched_map.items():
                idx = int(idx_str)
                val = self._el(elements, idx)
                if val:
                    # Preserve composite sub-elements intact (e.g., "ABK:J0600").
                    # Downstream (Gold layer) extracts the value portion.
                    if field_name in record:
                        existing = record[field_name]
                        if isinstance(existing, list):
                            existing.append(val)
                        else:
                            record[field_name] = existing + ";" + val
                    else:
                        record[field_name] = val

        # Only emit positional fallback keys for unmapped segments if
        # the transaction type itself has no field map (fully unknown type).
        # For known types, unmapped segments are silently skipped.
        if not field_map:
            positional_key = f"{seg_id}_{self._el(elements, 1) or ''}"
            for i, el in enumerate(elements[1:], start=1):
                el_val = el.strip()
                if el_val:
                    generic_key = f"{seg_id}_{i:02d}"
                    if generic_key not in record:
                        record[generic_key] = el_val

    @staticmethod
    def _el(elements, idx):
        if idx < len(elements):
            return elements[idx].strip()
        return ""
