# VDstudio Actions

VDstudio Shorts renders and publishes reviewed videos using a standard GitHub-hosted runner. Cloudflare Cron dispatches production every 30 minutes. GitHub checks ten minutes later and processes the queue only when a recent Cloudflare dispatch is missing or failed. See [Shorts setup](space_shorts/README.md).

VDstudio long-form uploads have a separate workflow with a daily cap of three in Bangkok time. Add the NB_STATE repository secret, run the NotebookLM diagnosis, then set VD_LONGFORM_READY=true after the diagnosis passes. It uses the existing VDstudio music Worker and Maton connection.
