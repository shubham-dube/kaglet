import json
import subprocess
import sys

import pytest


@pytest.mark.parametrize("args", [["--help"], ["init"], ["status"]])
def test_a_reader_that_leaves_early_is_not_a_bug(tmp_path, args):
    """kaglet ... | head -1"""
    command = [sys.executable, "-m", "kaglet", "-C", str(tmp_path), *args]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process.stdout.close()
    said = process.stderr.read().decode()
    process.wait(20)
    assert "bug" not in said and "Traceback" not in said and "ignored" not in said, said


def test_doctor_is_content_on_a_first_run(tmp_path):
    command = [sys.executable, "-m", "kaglet", "-C", str(tmp_path), "--json", "doctor"]
    done = subprocess.run(command, capture_output=True, timeout=25)
    checks = {c["name"]: c["ok"] for c in json.loads(done.stdout)["checks"]}
    assert checks["Kaggle API"] is None and checks["session"] is None
    assert done.returncode == 0 or checks["browser"] is False
