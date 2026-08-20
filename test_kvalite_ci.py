"""The unit tests of the program of the KVALITE action.

These tests use the standard library only, as the program does. Run them
with:

    python3 -m unittest discover -s action -v
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kvalite_ci as ci


class SuiteNames(unittest.TestCase):
    def test_the_name_is_a_file_name_of_the_engine(self):
        # The engine accepts letters, digits, ".", "-" and "_", and the
        # extension .yaml. A name with a directory part reads and writes
        # outside the suite directory, and the engine refuses it.
        name = ci.suite_name("tests/omarchy/windows.yaml", "ci-demo-3-")
        self.assertRegex(name, r"^[a-z0-9][a-z0-9._-]{0,99}\.yaml$")
        self.assertIn("windows", name)

    def test_two_files_of_one_base_name_get_two_names(self):
        first = ci.suite_name("tests/a/smoke.yaml", "ci-")
        second = ci.suite_name("tests/b/smoke.yaml", "ci-")
        self.assertNotEqual(first, second)

    def test_a_long_path_gives_a_name_of_the_permitted_length(self):
        path = "tests/" + ("a" * 200) + ".yaml"
        name = ci.suite_name(path, "ci-a-very-long-prefix-of-a-branch-")
        self.assertLessEqual(len(name), 100)
        self.assertRegex(name, r"^[a-z0-9][a-z0-9._-]{0,99}\.yaml$")


class TraceFolders(unittest.TestCase):
    def test_the_folder_is_the_test_and_not_the_file(self):
        self.assertEqual(ci.trace_folder("tests/smoke.yaml::boots_fast"), "boots_fast")

    def test_a_name_with_no_test_gives_a_folder(self):
        self.assertEqual(ci.trace_folder(""), "run")


def verdict(name, status, **extra):
    out = {"name": name, "status": status, "suite_file": name.split("::")[0]}
    out.update(extra)
    return out


class Report(unittest.TestCase):
    def results(self):
        return {
            "engine": "http://kvalite.example",
            "trace_base": "",
            "status": "failed",
            "suites": [],
            "verdicts": [
                verdict("tests/smoke.yaml::boots", "passed",
                        run_id="20260820-101010-aaaa1111",
                        url="http://kvalite.example/#/run/20260820-101010-aaaa1111",
                        usage={"runtime_seconds": 3.2}),
                verdict("tests/smoke.yaml::opens_the_menu", "failed",
                        detail='the console text "PANNKAKA" did not show in 20s',
                        run_id="20260820-101011-bbbb2222",
                        url="http://kvalite.example/#/run/20260820-101011-bbbb2222"),
                verdict("tests/desktop.yaml::needs_a_checkpoint", "skipped",
                        detail="the engine has no checkpoint omarchy4-desktop"),
            ],
        }

    def test_the_ikea_language_keeps_the_swedish_verdicts(self):
        text = ci.body(self.results(), "ikea", "")
        self.assertIn("GODKÄND", text)
        self.assertIn("UNDERKÄND", text)
        self.assertIn("ÖVERHOPPAD", text)

    def test_the_en_language_gives_the_english_verdicts(self):
        text = ci.body(self.results(), "en", "")
        self.assertIn("PASSED", text)
        self.assertIn("FAILED", text)
        self.assertNotIn("GODKÄND", text)

    def test_the_report_shows_each_test_and_the_message_of_a_failure(self):
        text = ci.body(self.results(), "en", "https://github.com/artifact/1")
        self.assertIn("tests/smoke.yaml::boots", text)
        self.assertIn("PANNKAKA", text)
        self.assertIn("https://github.com/artifact/1", text)

    def test_the_input_replaces_the_host_of_a_trace_link(self):
        results = self.results()
        results["trace_base"] = "https://kvalite.public"
        text = ci.table(results, "en")
        self.assertIn("https://kvalite.public/#/run/20260820-101010-aaaa1111", text)
        self.assertNotIn("http://kvalite.example/#/run", text)

    def test_the_report_gives_the_cause_of_a_skipped_test(self):
        text = ci.body(self.results(), "en", "")
        self.assertIn("the engine has no checkpoint omarchy4-desktop", text)

    def test_the_tally_counts_each_verdict(self):
        counts = ci.tally(self.results()["verdicts"])
        self.assertEqual(counts["passed"], 1)
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(counts["skipped"], 1)


class Annotations(unittest.TestCase):
    def test_the_annotation_goes_to_the_line_of_the_test(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "smoke.yaml")
            with open(path, "w", encoding="utf-8") as f:
                f.write("name: The smoke tests\ntests:\n  - name: boots\n"
                        "    steps: []\n  - name: opens_the_menu\n    steps: []\n")
            results = {"verdicts": [
                verdict(path + "::opens_the_menu", "failed", detail="it did not open"),
                verdict(path + "::boots", "passed"),
            ]}
            out = ci.annotations(results)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["start_line"], 5)
        self.assertEqual(out[0]["annotation_level"], "failure")
        self.assertIn("it did not open", out[0]["message"])


class Inputs(unittest.TestCase):
    def setUp(self):
        for key in list(os.environ):
            if key.startswith("INPUT_"):
                del os.environ[key]

    def test_an_empty_input_gives_the_default(self):
        os.environ["INPUT_LANG"] = "  "
        self.assertEqual(ci.inp("lang", "ikea"), "ikea")

    def test_a_flag_reads_the_usual_words(self):
        os.environ["INPUT_COMMENT"] = "false"
        self.assertFalse(ci.flag("comment", True))
        os.environ["INPUT_COMMENT"] = "TRUE"
        self.assertTrue(ci.flag("comment", False))
        os.environ["INPUT_COMMENT"] = "perhaps"
        self.assertTrue(ci.flag("comment", True))


class SuiteFiles(unittest.TestCase):
    def test_a_glob_gives_each_file_one_time(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("b.yaml", "a.yaml"):
                open(os.path.join(folder, name), "w").close()
            found = ci.suite_files("%s/*.yaml\n%s/a.yaml" % (folder, folder))
        self.assertEqual([os.path.basename(p) for p in found], ["a.yaml", "b.yaml"])


class PytestTests(unittest.TestCase):
    def test_the_annotation_of_a_pytest_test_goes_to_its_def_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "test_desktop.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write('"""The desktop tests."""\n\n\ndef test_boots(lab):\n    pass\n'
                        '\n\ndef test_opens_the_menu(lab):\n    pass\n')
            results = {"verdicts": [
                verdict(path + "::test_opens_the_menu", "failed", detail="no menu"),
            ]}
            out = ci.annotations(results)
        self.assertEqual(out[0]["start_line"], 8)
        self.assertIn("no menu", out[0]["message"])

    def test_the_suites_input_can_be_empty_when_there_are_pytest_tests(self):
        self.assertEqual(ci.suite_files("", required=False), [])

    def test_a_pytest_report_of_the_client_gives_the_verdicts(self):
        # The plugin of the client writes this shape, and the YAML runner
        # writes the same one. Thus the report reads the two together.
        report = {"verdicts": [{"name": "tests/test_desktop.py::test_boots",
                                "status": "passed", "run_id": "20260820-101010-aaaa1111",
                                "url": "http://kvalite.example/#/run/20260820-101010-aaaa1111",
                                "detail": "", "usage": {"runtime_seconds": 4.0}}]}
        results = {"engine": "http://kvalite.example", "trace_base": "", "status": "passed",
                   "suites": [], "verdicts": report["verdicts"]}
        text = ci.body(results, "en", "")
        self.assertIn("tests/test_desktop.py::test_boots", text)
        self.assertIn("PASSED", text)


class Pulls(unittest.TestCase):
    def test_the_number_comes_from_the_event_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "event.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"pull_request": {"number": 42}}, f)
            os.environ["GITHUB_EVENT_PATH"] = path
            self.assertEqual(ci.pull_number(), 42)
        os.environ["GITHUB_EVENT_PATH"] = ""
        self.assertEqual(ci.pull_number(), 0)


if __name__ == "__main__":
    unittest.main()
