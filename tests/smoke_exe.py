"""CI smoke test: start the packaged exe with --selftest and expect exit code 0 within 120 s."""
import subprocess
import sys

exe = sys.argv[1]
r = subprocess.run([exe, "--selftest"], timeout=120, capture_output=True, text=True)
print(r.stdout, r.stderr)
sys.exit(r.returncode)
