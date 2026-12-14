#!/usr/bin/env bash
# Run OpenApply once: find new jobs, score them, check your inbox, rebuild the dashboard.
# Schedule it with cron (crontab -e):   0 8,18 * * * /path/to/openapply/examples/run-daily.sh
# or with launchd on a Mac (see com.openapply.daily.plist next to this file).
set -euo pipefail
cd "$(dirname "$0")/.."
# Keep secrets in a file that git ignores, e.g. ~/.openapply.env:
#   export OPENAPPLY_IMAP_PASSWORD="your app password"
#   export GROQ_API_KEY="..."
[ -f "$HOME/.openapply.env" ] && source "$HOME/.openapply.env"
[ -f .venv/bin/activate ] && source .venv/bin/activate
mkdir -p data
openapply run >> data/run.log 2>&1
