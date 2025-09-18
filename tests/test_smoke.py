# -*- coding: utf-8 -*-
import subprocess
import sys
from pathlib import Path

EXE = [sys.executable, "-m", "imagemeta.cli"]

def run_cli(*args):
    p = subprocess.run(EXE + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.returncode, p.stdout.decode("utf-8"), p.stderr.decode("utf-8")

def test_smoke(tmp_path: Path):
    from PIL import Image
    img = Image.new("RGB", (4, 3), (255, 0, 0))
    fp = tmp_path / "a.png"
    img.save(fp)
    rc, out, err = run_cli(str(tmp_path))
    assert rc == 0, err
    assert '"path"' in out
    assert '"width": 4' in out
    assert '"height": 3' in out
