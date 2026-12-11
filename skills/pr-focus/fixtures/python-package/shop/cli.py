"""Cancels one order from the command line and refreshes what the shop shows."""
import importlib.util
import os
import subprocess
import sys

import orders

HERE = os.path.dirname(os.path.abspath(__file__))


def load_refresh():
    spec = importlib.util.spec_from_file_location("refresh_status", os.path.join(HERE, "..", "tools", "refresh-status.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(order_id):
    cancelled = orders.cancel_order(order_id)
    load_refresh().refresh(cancelled)
    subprocess.run([sys.executable, os.path.join(HERE, "..", "tools", "publish-report.py")], check=True)
