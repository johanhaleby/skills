"""Run render.py or validate.py with rule R15 switched off, for the layout tests in test_render.py.

R15 asks for a stateView slice before every screen that shows data and a to-do list on every automation
that reacts to events. A layout test draws one box or one arrow, and the extra slices and read models
R15 asks for would move what it measures. The tests that check the real command line run the scripts
themselves, among them the one that refuses an R15 model.

Usage: without-r15.py render.py|validate.py ARGS...
"""
import runpy
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import model  # noqa: E402

model._Validator.read_before = lambda self: None
script = str(SCRIPTS / sys.argv[1])
sys.argv = [script, *sys.argv[2:]]
runpy.run_path(script, run_name="__main__")
