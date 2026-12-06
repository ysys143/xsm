"""The agy owned worker turn: the same contract as Devin's, with agy's own ids and options."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_devin_worker_cli as shared


class WorkerCliTest(shared.WorkerCliTest):
    def model_options(self):
        for worker in ({"model": "gemini"}, {"effort": "high"}):
            with self.assertRaises(self.cli.NativeCliError):
                self.command(**worker)


def setUpModule():
    shared.RUNTIME, shared.SOURCE, shared.TITLE = "agy", "agy-acp", "agy"
    shared.SESSION, shared.OTHER = "e324a23d-c82c-4fb8-84fe-345f2667de87", "607397b7-046b-4d6c-bb98-37c9c7140580"
    shared.BAD_IDS = ("", "melted-fahrenheit", "E324A23D-C82C-4FB8-84FE-345F2667DE87", "../x", 7, None)
    shared.NATIVE_OPTIONS = []


def tearDownModule():
    shared.RUNTIME, shared.SOURCE, shared.TITLE = "devin", "devin-acp", "Devin"
    shared.SESSION, shared.OTHER = "melted-fahrenheit", "sideways-brake"
    shared.BAD_IDS = ("", "Has Space", "-leading", "../x", 7, None)
    shared.NATIVE_OPTIONS = ["--process-model=in-process"]


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromTestCase(WorkerCliTest)


if __name__ == "__main__":
    unittest.main()
