from pathlib import Path

path = Path("D:/project/Clip-Grid/app/server.py")
lines = path.read_text(encoding="utf-8").splitlines()

needles = ("api_v1", "bearer", "is_open")
for i, line in enumerate(lines, 1):
    low = line.lower()
    if any(k in low for k in needles) or "API_V1" in line:
        print(f"{i}: {line}")

for i, line in enumerate(lines, 1):
    if "def _from_here" in line or "def __call__" in line:
        print(f"{i}: {line}")
