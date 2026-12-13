"""The original v6 console keeps its own database and syntax."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Uypo-cessor"))
try:
    from processor import UypoProcessor
finally:
    sys.path.pop(0)


class LegacyConsole(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runtime = UypoProcessor(str(Path(temp.name) / "legacy.db"), ollama_model=None)
        self.addCleanup(self.runtime.db.conn.close)

    def submit(self, source):
        self.assertTrue(self.runtime.ingest(source, from_file=True))
        return self.runtime.drain()[-1]

    def test_import_has_to_exist(self):
        result = self.submit('Import Missing@"9.0.0"')
        self.assertEqual(result["status"], "Stalled")
        self.assertEqual(result["result"]["reason"], "Missing_Module")

    def test_failed_transaction_does_not_strand_queue(self):
        self.submit("Structure Tank { Level: Number }\nT := Tank.New(Level = 2)")
        result = self.submit('Transaction { T.Level = 17\n Must False Else "abort" }')
        self.assertEqual(result["status"], "Stalled")
        self.assertEqual(self.submit("T.Level")["result"], 2)
        self.assertFalse(any(row["status"] == "Running" for row in self.runtime.db.list_queue()))
