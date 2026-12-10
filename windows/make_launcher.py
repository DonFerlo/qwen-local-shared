"""Create qwen-local.exe (a pip-style launcher) in the folder given as argv[1]."""
import sys
import tempfile
from pathlib import Path
from pip._vendor.distlib.scripts import ScriptMaker

here = Path(__file__).resolve().parent
target = Path(sys.argv[1])
target.mkdir(parents=True, exist_ok=True)
source = Path(tempfile.mkdtemp()) / "qwen-local"
source.write_text(f"#!python\nimport sys\nsys.path.insert(0, {str(here)!r})\nfrom cli import main\nsys.exit(main())\n",
                  encoding="utf-8")
maker = ScriptMaker(str(source.parent), str(target), add_launchers=True)
maker.clobber = True
maker.executable = str(Path(sys.executable).resolve().with_name("python.exe"))
maker.variants = {""}
made = maker.make("qwen-local", options={"gui": False})
source.unlink(missing_ok=True)
print("\n".join(made))
