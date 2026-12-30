import tempfile
import unittest
from pathlib import Path

from tools import check_secrets as S

# Fake secrets are assembled at run time so that this file itself is clean.
FAKE_GH = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
FAKE_ANTHROPIC = "sk" + "-ant-" + "api03-abcdefghijklmnopqrstuvwxyz0123"
FAKE_AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"


class Scan(unittest.TestCase):
    def _scan(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                p = Path(tmp) / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
            return S.scan(list(files), root=tmp)

    def test_finds_tokens_keys_and_private_keys(self):
        found = self._scan({"a.py": f'TOKEN = "{FAKE_GH}"\n', "b.py": f"k = '{FAKE_ANTHROPIC}'\n", "c.txt": f"id {FAKE_AWS}\n",
                            "d.pem.txt": "-----BEGIN " + "RSA PRIVATE KEY-----\n", "e.py": 'password = "hunter2hunter2hunter2"\n'})  # secret-scan: ignore (a fake, on purpose)
        self.assertEqual(sorted({f for f, _, _ in found}), ["a.py", "b.py", "c.txt", "d.pem.txt", "e.py"])

    def test_clean_code_passes(self):
        self.assertEqual(self._scan({"ok.py": 'name = "JobRadar"\nTIMEOUT = 300\nkey = cache.get(query)\n',
                                     ".env.example": "# CLAUDE_MODEL=sonnet\n"}), [])

    def test_a_marked_example_is_allowed(self):
        self.assertEqual(self._scan({"doc.md": f"token: {FAKE_GH}  secret-scan: ignore\n"}), [])

    def test_private_data_and_env_files_must_not_be_tracked(self):
        names = [".env", "data/jobradar.db", "data/jobradar.db-wal", "keys/server.pem", "credentials.json", "id_rsa"]
        found = S.scan(names, root="/nonexistent")
        self.assertEqual([f for f, _, _ in found], names)
        self.assertEqual(S.scan([".env.example"], root="/nonexistent"), [])

    def test_this_repository_is_clean(self):
        self.assertEqual(S.scan(S.tracked_files()), [])


if __name__ == "__main__":
    unittest.main()
