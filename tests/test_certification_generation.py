import json
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from dbx_metadata_generator.review_csv import (
    CERTIFICATION_TAG,
    UNKNOWN_CERTIFICATION,
    build_review_rows,
)


class CertificationGenerationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parents[1] / "notebooks" / "semantic_metadata_generator.ipynb"
        cls.cells = {
            cell["id"]: "".join(cell["source"]) for cell in json.loads(path.read_text())["cells"]
        }

    def namespace(self):
        namespace = {
            "spark": Mock(), "CERTIFICATION_TAG": CERTIFICATION_TAG,
            "UNKNOWN_CERTIFICATION": UNKNOWN_CERTIFICATION, "SUGGEST_CERTIFICATION": True,
            "time": time, "json": json, "progress": Mock(), "COLUMN_BATCH_SIZE": 40,
        }
        exec(self.cells["cell-03"], namespace)
        return namespace

    def test_tag_read_failure_is_exported_as_unknown_not_untagged(self):
        namespace = self.namespace()
        namespace["spark"].sql.side_effect = [
            Mock(collect=Mock(return_value=[])),
            PermissionError("tag visibility denied"),
            Mock(collect=Mock(return_value=[])),
        ]
        metadata = namespace["inspect_relation"]({
            "catalog": "other_catalog", "schema": "sales", "table": "v_orders", "table_type": "VIEW",
        })
        self.assertEqual(metadata["current_certification_status"], UNKNOWN_CERTIFICATION)

    def test_readable_empty_tags_are_distinguished_from_failed_reads(self):
        namespace = self.namespace()
        namespace["spark"].sql.return_value.collect.return_value = []
        metadata = namespace["inspect_relation"]({
            "catalog": "other_catalog", "schema": "sales", "table": "v_orders", "table_type": "VIEW",
        })
        self.assertEqual(metadata["current_certification_status"], "")

    def test_model_recommendation_reaches_csv_without_becoming_approval(self):
        namespace = self.namespace()
        metadata = {
            "catalog": "other_catalog", "schema": "sales", "table": "v_orders",
            "fqn": "other_catalog.sales.v_orders", "table_type": "VIEW", "columns": [],
            "current_certification_status": "", "sample_summary": {},
        }
        recommendation = {"recommended": True, "confidence": 0.9, "rationale": "Steward review needed."}
        namespace["query_model"] = Mock(return_value={
            "description": "Reviewed business view.", "confidence": 0.9,
            "action": "add", "certification": recommendation,
        })
        namespace["TABLE_CONTEXTS"] = {metadata["fqn"]: metadata}
        exec(self.cells["cell-06"], namespace)
        rows = build_review_rows(
            namespace["TABLE_CONTEXTS"], namespace["PROPOSED_CHANGES"],
            minimum_confidence=0.85, evolve_existing_comments=True,
        )
        self.assertEqual(rows[0]["suggested_certified"], "true")
        self.assertEqual(rows[0]["certified"], "")
        prompt = namespace["query_model"].call_args.args[0]
        self.assertIn("not proof of data quality or approval", prompt)

    def test_disabled_recommendation_cannot_leak_model_suggestion_into_csv(self):
        namespace = self.namespace()
        namespace["SUGGEST_CERTIFICATION"] = False
        metadata = {
            "catalog": "other_catalog", "schema": "sales", "table": "v_orders",
            "fqn": "other_catalog.sales.v_orders", "columns": [], "sample_summary": {},
        }
        namespace["query_model"] = Mock(return_value={
            "description": "Business view.", "action": "add", "confidence": 0.9,
            "certification": {"recommended": True, "confidence": 0.99},
        })
        namespace["TABLE_CONTEXTS"] = {metadata["fqn"]: metadata}
        exec(self.cells["cell-06"], namespace)
        self.assertEqual(namespace["PROPOSED_CHANGES"][metadata["fqn"]]["certification"], {})
