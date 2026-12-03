import sys
from pathlib import Path

# make the scripts in .github/scripts importable
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
