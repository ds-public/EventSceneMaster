"""版などの情報が、ファイルの間で揃っていることを確かめる。"""

import json
from pathlib import Path
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[2]


class SoftwareInfo(unittest.TestCase):
    def test_versions_match(self):
        info = json.loads((ROOT / "SoftwareInfo.json").read_text(encoding="utf-8"))
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(info["version"], project["version"])
        self.assertEqual(info["author"], project["authors"][0]["name"])


if __name__ == "__main__":
    unittest.main()
