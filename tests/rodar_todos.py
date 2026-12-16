# -*- coding: utf-8 -*-
import pathlib
import subprocess
import sys

pasta = pathlib.Path(__file__).parent
falhas = 0
for teste in sorted(pasta.glob('test_*.py')):
    r = subprocess.run([sys.executable, str(teste)], capture_output=True, text=True)
    print(('OK     ' if r.returncode == 0 else 'FALHOU ') + teste.name)
    if r.returncode != 0:
        falhas += 1
        print((r.stdout + r.stderr)[-1200:])
sys.exit(1 if falhas else 0)
