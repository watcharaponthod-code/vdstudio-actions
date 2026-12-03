# VDstudio Actions

VDstudio Shorts renders and publishes reviewed videos using a standard GitHub-hosted runner. Cloudflare Cron dispatches production every 30 minutes. GitHub checks ten minutes later and processes the queue only when a recent Cloudflare dispatch is missing or failed. See [Shorts setup](space_shorts/README.md).
