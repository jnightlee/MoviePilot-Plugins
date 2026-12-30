"""Run offline with python test_offline.py."""
import sys,subprocess
from pathlib import Path
for folder in sorted((Path(__file__).resolve().parent/'tests/v3').glob('siqi*')):
    subprocess.run([sys.executable,'-B','-m','unittest','discover','-s',str(folder),'-v'],check=True)
