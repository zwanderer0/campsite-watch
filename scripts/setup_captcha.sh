#!/usr/bin/env bash
# Install a local browser for owner-operated human verification.
set -euo pipefail
cd "$(dirname "$0")/.."
source .venv/bin/activate
pip install -q playwright httpx
python -m playwright install chromium
echo ""
echo "Next:"
echo "  1. Run: PYTHONPATH=. python scripts/human_solve_captcha.py"
echo "  2. Complete the challenge yourself in the opened browser."
echo "  3. Run: PYTHONPATH=. python scripts/run_api.py"
echo ""
echo "This project does not use automated CAPTCHA-solving services."
