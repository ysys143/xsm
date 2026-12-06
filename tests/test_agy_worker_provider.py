"""agy as an owned native worker, through the engine: the Devin test's contract with agy's own profile and ids."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tests import test_devin_worker_provider as shared


class WorkerProviderTest(shared.WorkerProviderTest):
    def profile(self):
        """agy's profile is `.gemini/config` under the HOME that selects it."""
        home = Path(self.tmp, "user").resolve()
        (home / ".gemini").mkdir(parents=True)
        return str(home / ".gemini" / "config"), {"HOME": str(home)}

    def profile_elsewhere(self):
        home = Path(self.tmp, "unmanaged").resolve()
        (home / ".gemini").mkdir(parents=True)
        return str(home / ".gemini" / "config"), {}

    BAD_LAYOUT = r"\.gemini/config"

    def badly_laid_out(self):
        return str(Path(self.tmp, "no-gemini").resolve() / "config")

    def argv_tail(self):
        return ["acp"]

    def check_profile(self, report):
        self.assertEqual(report["HOME"], self.selected["HOME"])


def setUpModule():
    shared.RUNTIME, shared.VERSION, shared.OLD_VERSION = "agy", "1.5.25", "1.4.0"
    shared.SESSIONS = ("e324a23d-c82c-4fb8-84fe-345f2667de87", "607397b7-046b-4d6c-bb98-37c9c7140580",
                       "aa4bd1ce-2f3a-4f4e-9c60-1c1d2f0b6a11")
    shared.VARIABLE, shared.PARENT_LEAK = "XSM_AGY", {"ANTIGRAVITY_CONVERSATION_ID": "parent-conversation"}


def tearDownModule():
    shared.RUNTIME, shared.VERSION, shared.OLD_VERSION = "devin", "devin 3000.15.14 (cfa79668e1a5)", "devin 3000.1.0 (0123456789ab)"
    shared.SESSIONS = ("melted-fahrenheit", "sideways-brake", "moored-limit")
    shared.VARIABLE, shared.PARENT_LEAK = "XSM_DEVIN", {"DEVIN_TRACEPARENT": "00-parent-trace", "DEVIN_PROJECT_DIR": "/parent"}


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromTestCase(WorkerProviderTest)


if __name__ == "__main__":
    unittest.main()
