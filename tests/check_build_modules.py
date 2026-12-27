"""Every app module the GUI or bridge imports must be installed by build-gui.sh."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def local_imports(path, seen):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module.split(".")[0]]
        for name in names:
            module = APP / f"{name}.py"
            if module.exists() and name not in seen:
                seen.add(name)
                local_imports(module, seen)
    return seen


class BuildModulesTest(unittest.TestCase):
    def test_build_installs_every_imported_module(self):
        script = (ROOT / "build-gui.sh").read_text(encoding="utf-8")
        listed = set(re.findall(r"([A-Za-z0-9_]+)\.py", script))
        globbed = re.findall(r"([A-Za-z0-9_]+)\*\.py", script)
        needed = set()
        for entry in ("hidrelay_gui", "wheel_probe"):
            needed |= local_imports(APP / f"{entry}.py", {entry})
        missing = sorted(name for name in needed
                         if name not in listed and not any(name.startswith(g) for g in globbed))
        self.assertEqual(missing, [], "add these modules to build-gui.sh")


if __name__ == "__main__":
    unittest.main()
