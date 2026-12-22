"""Exercise the notebook's executable discovery, sampling, and view apply paths."""

import contextlib
import io
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from dbx_metadata_generator.review_csv import (
    build_review_rows,
    parse_write_flag,
    read_review_csv,
    write_review_csv,
)
from dbx_metadata_generator.selectors import RelationFilter


NOTEBOOKS = Path(__file__).resolve().parents[1] / "notebooks"


def notebook_cells(name):
    return {
        cell["id"]: "".join(cell["source"])
        for cell in json.loads((NOTEBOOKS / f"{name}.ipynb").read_text())["cells"]
    }


class ViewWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.generator = notebook_cells("semantic_metadata_generator")
        cls.apply = notebook_cells("apply_metadata_csv")

    def configuration(self, overrides):
        settings = {"configuration_source": "widgets", **overrides}
        widgets = Mock()
        widgets.get.side_effect = lambda name: settings[name]
        widgets.text.side_effect = lambda name, default, label: settings.setdefault(name, default)
        spark = Mock()
        spark.sql.return_value.first.return_value = {"user": "tester@example.com"}
        namespace = {"spark": spark, "dbutils": Mock(widgets=widgets)}
        with contextlib.redirect_stdout(io.StringIO()):
            exec(self.generator["generator-settings"], namespace)
            exec(self.generator["cell-01"], namespace)
        return namespace

    def test_views_only_enables_views_without_changing_table_defaults(self):
        defaults = self.configuration({})
        self.assertFalse(defaults["VIEWS_ONLY"])
        self.assertFalse(defaults["INCLUDE_VIEWS"])
        views = self.configuration({"views_only": "true", "include_views": "false"})
        self.assertTrue(views["VIEWS_ONLY"])
        self.assertTrue(views["INCLUDE_VIEWS"])
        self.assertIn(
            "include_views",
            [call.args[0] for call in views["dbutils"].widgets.get.call_args_list],
        )

    def discover(self, *, include_views=False, views_only=False, limit=0, exclude=(), include=(), candidates=None):
        if candidates is None:
            candidates = [
                {"catalog": "main", "schema": "sales", "table": name, "table_type": kind}
                for name, kind in [
                    ("a_table", "MANAGED"), ("b_external", "EXTERNAL"), ("c_foreign", "FOREIGN"),
                    ("d_view", "VIEW"), ("e_view", "VIEW"), ("f_materialized", "MATERIALIZED_VIEW"),
                    ("g_streaming", "STREAMING_TABLE"), ("h_metric", "METRIC_VIEW"),
                ]
            ]
        spark = Mock()
        spark.sql.return_value.collect.return_value = [
            Mock(asDict=Mock(return_value=row)) for row in candidates
        ]
        namespace = {
            "spark": spark,
            "INCLUDE_VIEWS": include_views,
            "VIEWS_ONLY": views_only,
            "MAX_TABLES": limit,
            "RELATION_FILTER": RelationFilter.compile(include, exclude),
            "progress": Mock(),
            "logging": logging,
        }
        exec(self.generator["cell-04"], namespace)
        return namespace

    def test_default_discovery_still_selects_only_tables(self):
        result = self.discover()
        self.assertEqual(
            [row["table_type"] for row in result["selected_relations"]],
            ["MANAGED", "EXTERNAL", "FOREIGN"],
        )

    def test_views_only_filters_before_limit_and_exclusions_still_win(self):
        result = self.discover(
            views_only=True, limit=1, include=["main.sales"], exclude=["main.sales.d_view"],
        )
        self.assertEqual([row["table"] for row in result["selected_relations"]], ["e_view"])
        self.assertEqual(result["relation_types"], ["VIEW"])

    def test_views_only_takes_precedence_over_broad_mode(self):
        result = self.discover(include_views=True, views_only=True)
        self.assertEqual([row["table_type"] for row in result["selected_relations"]], ["VIEW", "VIEW"])

    def test_include_views_retains_existing_broad_mode(self):
        result = self.discover(include_views=True)
        self.assertEqual(len(result["selected_relations"]), 8)

    def test_discovery_combines_catalogs_before_applying_global_limit(self):
        candidates = [
            {"catalog": catalog, "schema": "sales", "table": name, "table_type": kind}
            for catalog, name, kind in [
                ("metroplex", "a_table", "MANAGED"),
                ("metroplex", "v_orders", "VIEW"),
                ("other_catalog", "private_view", "VIEW"),
                ("other_catalog", "v_orders", "VIEW"),
                ("unselected", "v_orders", "VIEW"),
            ]
        ]
        for limit, expected_catalogs in [(0, ["metroplex", "other_catalog"]),
                                         (2, ["metroplex", "other_catalog"]),
                                         (1, ["metroplex"])]:
            with self.subTest(limit=limit):
                result = self.discover(
                    views_only=True, limit=limit, candidates=candidates,
                    include=["metroplex.sales", "other_catalog.sales"],
                    exclude=["other_catalog.sales.private_view"],
                )
                self.assertEqual([row["catalog"] for row in result["selected_relations"]], expected_catalogs)
                self.assertIn("FROM system.information_schema.tables", result["spark"].sql.call_args.args[0])

    def test_empty_selection_explains_view_settings(self):
        result = self.discover(include=["main.sales.d_view"])
        self.assertEqual(result["selected_relations"], [])
        event = result["progress"].call_args
        self.assertIn("views_only=true", event.args[1])
        self.assertEqual(event.kwargs["level"], logging.WARNING)

    def sampling_namespace(self, spark, rows=2):
        namespace = {
            "spark": spark,
            "SAMPLE_ROWS": rows,
            "MAX_SAMPLE_COLUMNS": 1,
            "MAX_CELL_CHARS": 240,
        }
        exec(self.generator["cell-03"], namespace)
        return namespace

    def view_metadata(self):
        return {
            "catalog": "main", "schema": "sales", "table": "v`orders",
            "table_type": "VIEW", "columns": [{"name": "order.id"}, {"name": "other"}],
        }

    def test_sampling_collects_successfully_without_fallback(self):
        spark = Mock()
        spark.sql.return_value.limit.return_value.collect.return_value = [
            Mock(asDict=Mock(return_value={"order.id": 7}))
        ]
        namespace = self.sampling_namespace(spark)
        self.assertEqual(namespace["random_sample"](self.view_metadata()), [{"order.id": 7}])
        spark.sql.assert_called_once_with(
            "SELECT `order.id` FROM `main`.`sales`.`v``orders` TABLESAMPLE (2 ROWS)"
        )

    def test_sampling_falls_back_on_query_creation_or_lazy_execution_error(self):
        for lazy in (False, True):
            with self.subTest(lazy=lazy):
                spark = Mock()
                failed = Mock()
                failed.limit.return_value.collect.side_effect = RuntimeError("unsupported sampling")
                fallback = Mock()
                fallback.sample.return_value.limit.return_value.collect.return_value = [
                    Mock(asDict=Mock(return_value={"order.id": 7}))
                ]
                spark.sql.side_effect = [failed if lazy else RuntimeError("unsupported sampling"), fallback]
                namespace = self.sampling_namespace(spark)
                self.assertEqual(namespace["random_sample"](self.view_metadata()), [{"order.id": 7}])
                self.assertEqual(
                    spark.sql.call_args.args[0], "SELECT `order.id` FROM `main`.`sales`.`v``orders`"
                )
                fallback.sample.assert_called_once_with(withReplacement=False, fraction=0.01, seed=42)
                fallback.sample.return_value.limit.assert_called_once_with(2)

    def test_no_sampling_does_not_query_view(self):
        spark = Mock()
        namespace = self.sampling_namespace(spark, rows=0)
        self.assertEqual(namespace["random_sample"](self.view_metadata()), [])
        spark.sql.assert_not_called()

    def test_sampling_permission_failures_are_not_silently_successful(self):
        spark = Mock()
        spark.sql.side_effect = PermissionError("cannot select view")
        namespace = self.sampling_namespace(spark)
        with self.assertRaises(PermissionError):
            namespace["random_sample"](self.view_metadata())

    def reviewed_view_rows(self):
        metadata = self.view_metadata()
        metadata["columns"].append({"name": "skipped"})
        fqn = "main.sales.v`orders"
        change = {
            "existing_description": "Old",
            "proposed_description": "Reviewed description",
            "action": "evolve",
            "confidence": 0.95,
        }
        rows = build_review_rows(
            {fqn: metadata},
            {fqn: {"table": change, "columns": {"order.id": change, "skipped": change}}},
            minimum_confidence=0.85,
            evolve_existing_comments=True,
        )
        rows[-1]["proposed_write"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            return read_review_csv(write_review_csv(rows, directory))

    def apply_namespace(self, *, stale=False):
        rows = self.reviewed_view_rows()
        selected = [row for row in rows if parse_write_flag(row["proposed_write"])]
        comments = {"": "Changed" if stale else "Old", "order.id": "Old", "skipped": "Old"}
        commands = {
            "COMMENT ON TABLE `main`.`sales`.`v``orders` IS 'Reviewed description'": "",
            "COMMENT ON COLUMN `main`.`sales`.`v``orders`.`order.id` IS 'Reviewed description'": "order.id",
        }
        writes = []

        def sql(query, args=None):
            if query in commands:
                key = commands[query]
                comments[key] = "Reviewed description"
                writes.append(query)
                return Mock()
            if args is not None and "SELECT comment" in query:
                return Mock(first=Mock(return_value={"comment": comments[args.get("column", "")]}))
            raise AssertionError(f"Unexpected SQL: {query}")

        spark = Mock()
        spark.sql.side_effect = sql
        namespace = {
            "spark": spark, "REVIEW_ROWS": rows, "SELECTED_ROWS": selected,
            "ALLOW_STALE_METADATA": False, "CSV_PATH": "reviewed.csv",
            "progress": Mock(), "display": Mock(), "dbutils": Mock(),
            "json": json, "logging": logging,
        }
        # Import the same target constants as the real settings cell.
        exec("from dbx_metadata_generator.review_csv import COLUMN_DESCRIPTION, TABLE_DESCRIPTION, parse_write_flag", namespace)
        exec(self.apply["apply-cell-03"], namespace)
        return namespace, comments, writes

    def test_view_csv_round_trip_and_apply_use_existing_comment_ddl(self):
        namespace, comments, writes = self.apply_namespace()
        with contextlib.redirect_stdout(io.StringIO()):
            exec(self.apply["apply-cell-04"], namespace)
        self.assertEqual(len(writes), 2)
        self.assertEqual(comments, {
            "": "Reviewed description", "order.id": "Reviewed description", "skipped": "Old",
        })
        self.assertEqual(namespace["RUN_SUMMARY"]["applied_count"], 2)
        self.assertEqual(namespace["RUN_SUMMARY"]["error_count"], 0)
        namespace["dbutils"].notebook.exit.assert_called_once()

    def test_multi_catalog_csv_and_apply_keep_same_named_views_separate(self):
        contexts, changes = {}, {}
        for catalog in ("metroplex", "other_catalog"):
            fqn = f"{catalog}.sales.v_orders"
            contexts[fqn] = {
                "catalog": catalog, "schema": "sales", "table": "v_orders",
                "table_type": "VIEW", "columns": [],
            }
            changes[fqn] = {"table": {
                "existing_description": "Old", "proposed_description": f"Reviewed {catalog}",
                "action": "evolve", "confidence": 0.95,
            }, "columns": {}}
        rows = build_review_rows(
            contexts, changes, minimum_confidence=0.85, evolve_existing_comments=True,
        )
        with tempfile.TemporaryDirectory() as directory:
            rows = read_review_csv(write_review_csv(rows, directory))
        comments = {row["catalog_name"]: row["current_metadata"] for row in rows}
        commands = {
            f"COMMENT ON TABLE `{row['catalog_name']}`.`sales`.`v_orders` IS '{row['new_metadata']}'": row
            for row in rows
        }
        writes = []

        def sql(query, args=None):
            if query in commands:
                row = commands[query]
                comments[row["catalog_name"]] = row["new_metadata"]
                writes.append(query)
                return Mock()
            if args is not None and "SELECT comment" in query:
                return Mock(first=Mock(return_value={"comment": comments[args["catalog"]]}))
            raise AssertionError(f"Unexpected SQL: {query}")

        namespace = {
            "spark": Mock(sql=Mock(side_effect=sql)), "REVIEW_ROWS": rows, "SELECTED_ROWS": rows,
            "ALLOW_STALE_METADATA": False, "CSV_PATH": "reviewed.csv", "progress": Mock(),
            "display": Mock(), "dbutils": Mock(), "json": json, "logging": logging,
        }
        exec("from dbx_metadata_generator.review_csv import COLUMN_DESCRIPTION, TABLE_DESCRIPTION, parse_write_flag", namespace)
        exec(self.apply["apply-cell-03"], namespace)
        with contextlib.redirect_stdout(io.StringIO()):
            exec(self.apply["apply-cell-04"], namespace)
        self.assertCountEqual(writes, list(commands))
        self.assertEqual(comments, {"metroplex": "Reviewed metroplex", "other_catalog": "Reviewed other_catalog"})
        self.assertEqual(namespace["RUN_SUMMARY"]["applied_count"], 2)
        self.assertEqual(namespace["RUN_SUMMARY"]["error_count"], 0)

    def test_stale_view_comment_blocks_all_writes(self):
        namespace, _, writes = self.apply_namespace(stale=True)
        with self.assertRaisesRegex(RuntimeError, "changed since the CSV was exported"):
            exec(self.apply["apply-cell-04"], namespace)
        self.assertEqual(writes, [])

    def test_view_comment_readback_failure_is_reported(self):
        namespace, _, _ = self.apply_namespace()
        # Every readback still returns the old value, including after COMMENT ON.
        namespace["spark"].sql.side_effect = None
        namespace["spark"].sql.return_value.first.return_value = {"comment": "Old"}
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            exec(self.apply["apply-cell-04"], namespace)
        self.assertEqual(namespace["RUN_SUMMARY"]["error_count"], 2)
        namespace["dbutils"].notebook.exit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
