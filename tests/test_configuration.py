import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from dbx_metadata_generator.configuration import CONFIGURATION_SOURCE, notebook_settings


class ConfigurationTest(unittest.TestCase):
    def widgets(self, values):
        values = dict(values)
        widgets = Mock()
        widgets.get.side_effect = lambda name: values[name]
        widgets.text.side_effect = lambda name, value, label: values.setdefault(name, value)
        widgets.dropdown.side_effect = lambda name, value, choices, label: values.setdefault(name, value)
        return widgets

    def test_settings_cell_ignores_stale_widget_values(self):
        widgets = self.widgets({"include": '["old.catalog"]', "views_only": "false"})
        settings = notebook_settings({"include": ["new.catalog"], "views_only": True}, widgets)
        self.assertEqual(json.loads(settings["include"]), ["new.catalog"])
        self.assertEqual(settings["views_only"], "true")
        widgets.text.assert_not_called()

    def test_cell_configuration_preserves_multiple_catalog_selectors(self):
        selectors = ["metroplex.sales", "other_catalog.sales"]
        settings = notebook_settings({"include": selectors}, self.widgets({}))
        self.assertEqual(json.loads(settings["include"]), selectors)

    def test_explicit_widget_mode_preserves_job_parameters_and_creates_missing_defaults(self):
        widgets = self.widgets({CONFIGURATION_SOURCE: "widgets", "include": '["job.schema"]'})
        settings = notebook_settings({"include": [], "max_tables": 25}, widgets)
        self.assertEqual(json.loads(settings["include"]), ["job.schema"])
        self.assertEqual(settings["max_tables"], "25")

    def test_invalid_source_fails_instead_of_using_a_different_scope(self):
        with self.assertRaisesRegex(ValueError, "configuration_source"):
            notebook_settings({}, self.widgets({CONFIGURATION_SOURCE: "typo"}))

    def test_included_job_explicitly_selects_widget_parameters(self):
        job = Path(__file__).parents[1] / "resources" / "metadata_generator.job.yml"
        self.assertIn(f"{CONFIGURATION_SOURCE}: widgets", job.read_text())

    def test_both_first_cells_are_standalone_native_configuration(self):
        notebooks = Path(__file__).parents[1] / "notebooks"
        for path in notebooks.glob("*.ipynb"):
            with self.subTest(notebook=path.name):
                first = json.loads(path.read_text())["cells"][0]
                namespace = {}
                exec("".join(first["source"]), namespace)
                self.assertIsInstance(namespace["CONFIG"], dict)
                self.assertNotIn("spark", namespace)
                self.assertNotIn("dbutils", namespace)
                self.assertNotIn("notebook_settings", namespace)
