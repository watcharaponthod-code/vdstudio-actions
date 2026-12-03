# VDstudio Actions

VDstudio Shorts renders and publishes reviewed videos using a standard GitHub-hosted runner. GitHub checks the reviewed queue every 30 minutes during the Cloudflare cutover. After verifying that Cloudflare Cron dispatches the workflow successfully, set the repository variable `SPACE_CF_CRON_ACTIVE=true` to skip the GitHub schedule. See [Shorts setup](space_shorts/README.md).
