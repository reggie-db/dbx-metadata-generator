import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from dbx_metadata_generator.review_csv import (
    CERTIFICATION_TAG,
    TABLE_DESCRIPTION,
    CSV_FIELDS,
    metadata_path,
    write_review_csv,
)


class CertificationWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parents[1] / "notebooks" / "apply_metadata_csv.ipynb"
        cls.cells = {
            cell["id"]: "".join(cell["source"]) for cell in json.loads(path.read_text())["cells"]
        }

    def row(self, **changes):
        row = {field: "" for field in CSV_FIELDS}
        row.update({
            "metadata_path": metadata_path("other-catalog", "sales", "v`orders"),
            "target_type": TABLE_DESCRIPTION,
            "catalog_name": "other-catalog", "schema_name": "sales", "table_name": "v`orders",
            "proposed_write": "false", "current_metadata": "Old", "new_metadata": "Reviewed",
            "current_certification_status": "", "suggested_certified": "true",
        })
        row.update(changes)
        return row

    @contextlib.contextmanager
    def application(self, rows, *, status="", deny_write=False, deny_read=False, persist_tag=True):
        state = {"comment": "Old", "certification": status}
        writes = []

        def sql(query, args=None):
            if "FROM system.information_schema.table_tags" in query:
                if deny_read:
                    raise PermissionError("cannot read certification")
                self.assertEqual(args["tag_name"], CERTIFICATION_TAG)
                value = state["certification"]
                return Mock(first=Mock(return_value={"tag_value": value} if value else None))
            if "SELECT comment" in query:
                self.assertEqual(args["catalog"], "other-catalog")
                return Mock(first=Mock(return_value={"comment": state["comment"]}))
            if query.startswith("COMMENT ON "):
                state["comment"] = "Reviewed"
                writes.append(query)
                return Mock()
            if query.startswith("SET TAG ON "):
                if deny_write:
                    raise PermissionError("ASSIGN on certification tag required")
                if persist_tag:
                    state["certification"] = "certified"
                writes.append(query)
                return Mock()
            raise AssertionError(f"Unexpected SQL: {query}")

        widgets = Mock()
        widget_values = {"configuration_source": "cell"}
        widgets.get.side_effect = lambda key: widget_values[key]
        namespace = {"spark": Mock(), "dbutils": Mock(widgets=widgets), "display": Mock()}
        namespace["spark"].sql.side_effect = sql
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path = write_review_csv(rows, directory)
            exec(self.cells["apply-settings"], namespace)
            namespace["CONFIG"]["csv_path"] = str(path)
            exec(self.cells["apply-cell-01"], namespace)
            exec(self.cells["apply-cell-03"], namespace)
            yield namespace, state, writes

    def apply_rows(self, namespace):
        exec(self.cells["apply-cell-04"], namespace)

    def test_model_suggestion_without_human_approval_does_nothing(self):
        with self.application([self.row()]) as (namespace, _, writes):
            self.apply_rows(namespace)
            self.assertEqual(namespace["SELECTED_ROWS"], [])
            self.assertEqual(writes, [])

    def test_certification_only_approval_uses_native_tag_and_preserves_comment(self):
        with self.application([self.row(certified="yes")]) as (namespace, state, writes):
            self.apply_rows(namespace)
            self.assertEqual(writes, [
                "SET TAG ON TABLE `other-catalog`.`sales`.`v``orders` "
                "`system.certification_status` = `certified`"
            ])
            self.assertEqual(state["comment"], "Old")
            self.assertEqual(state["certification"], "certified")
            self.assertEqual(namespace["RUN_SUMMARY"]["certifications_written_count"], 1)

    def test_already_certified_is_verified_without_duplicate_assignment(self):
        row = self.row(certified="true", current_certification_status="certified")
        with self.application([row], status="certified") as (namespace, _, writes):
            self.apply_rows(namespace)
            self.assertEqual(writes, [])
            self.assertEqual(namespace["APPLY_RESULTS"][0]["certification_status"], "already_certified")

    def test_deprecated_status_cannot_be_overridden_even_with_stale_override(self):
        row = self.row(certified="yes", current_certification_status="deprecated", proposed_write="true")
        with self.application([row], status="deprecated") as (namespace, _, writes):
            namespace["ALLOW_STALE_METADATA"] = True
            with self.assertRaisesRegex(RuntimeError, "does not override deprecation"):
                self.apply_rows(namespace)
            self.assertEqual(writes, [])

    def test_unknown_exported_status_blocks_all_changes(self):
        row = self.row(certified="yes", current_certification_status="unknown", proposed_write="true")
        with self.application([row]) as (namespace, _, writes):
            with self.assertRaisesRegex(RuntimeError, "exported certification status is unknown"):
                self.apply_rows(namespace)
            self.assertEqual(writes, [])

    def test_stale_certification_blocks_all_changes(self):
        with self.application([self.row(certified="yes", proposed_write="true")], status="certified") as (namespace, _, writes):
            with self.assertRaisesRegex(RuntimeError, "changed since the CSV"):
                self.apply_rows(namespace)
            self.assertEqual(writes, [])

    def test_tag_read_denial_blocks_all_changes_during_preflight(self):
        with self.application([self.row(certified="yes", proposed_write="true")], deny_read=True) as (namespace, _, writes):
            with self.assertRaises(PermissionError):
                self.apply_rows(namespace)
            self.assertEqual(writes, [])

    def test_certification_permission_error_reports_partial_comment_write(self):
        with self.application([self.row(certified="yes", proposed_write="true")], deny_write=True) as (namespace, state, writes):
            with self.assertRaises(RuntimeError):
                self.apply_rows(namespace)
            self.assertEqual(len(writes), 1)
            self.assertEqual(state["comment"], "Reviewed")
            self.assertEqual(namespace["RUN_SUMMARY"]["comments_written_count"], 1)
            self.assertEqual(namespace["RUN_SUMMARY"]["error_count"], 1)
            self.assertIn("ASSIGN", namespace["APPLY_RESULTS"][0]["error"])

    def test_readback_mismatch_is_not_reported_as_certified(self):
        with self.application([self.row(certified="yes")], persist_tag=False) as (namespace, _, _):
            with self.assertRaises(RuntimeError):
                self.apply_rows(namespace)
            self.assertEqual(namespace["RUN_SUMMARY"]["error_count"], 1)

    def test_false_approval_never_removes_deprecation(self):
        row = self.row(certified="false", current_certification_status="deprecated", proposed_write="true")
        with self.application([row], status="deprecated") as (namespace, state, writes):
            self.apply_rows(namespace)
            self.assertEqual(state["certification"], "deprecated")
            self.assertEqual(len(writes), 1)
            self.assertTrue(writes[0].startswith("COMMENT ON "))
