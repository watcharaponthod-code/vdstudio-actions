# VDstudio space Shorts

## Automatic queue

`refill.py` (workflow `vdstudio-refill`, 07:30, 11:30, 15:30, 19:30 and 01:30 Bangkok) tops the queue up toward seven days of stories with no manual step:

1. Draws footage from the NASA Images API, NASA's Scientific Visualization Studio and the CC BY 4.0 video archives of ESO, ESA/Hubble and ESA/Webb (`sources.py`), weighting categories by the median views each earned at 48 hours (`performance.json`).
2. Rejects third-party rights, old news, files over 40 MiB and repeated subjects. Free local checks (`screen.py`: OCR, face detection, darkness) run over the whole stretch of every shot on the runner; the vision model then describes at most eight surviving frames. Each run records its free-allocation use per step in `ai_usage.json`. Failed footage is remembered in `rejected.json`.
3. Writes six scenes from the source description only, then gates the draft: no numbers absent from the source, a second fact check, and the publisher's own narration timing.
4. Appends to `catalog.json` and `reviewed_queue.json` and commits.

Once a day the writer model reads the view counts and proposes follow-ups to the most watched Shorts (`followups.json`). Three stories in every ten come from those ideas: a new story and new footage, never a re-upload, through the same gates.

The writer is `writer/` (`vdstudio-writer`, Workers AI on the Workers **Free** plan, which fails rather than bills once the daily allocation is used). It accepts only GitHub Actions OIDC tokens from this repository. Deploy with `npx wrangler deploy` inside `writer/`.

Publishing has fifteen slots a day (Bangkok): 00:30, 02:00, 03:30, 05:00, 06:00, 07:00, 08:00, 09:00, 10:00, 11:00, 13:00, 15:30, 18:00, 20:30 and 23:00. A missed or empty slot is skipped, not made up. Until the channel has YouTube's advanced features, YouTube refuses the eleventh upload in 24 hours; the story then stays queued and uploads beyond ten rest for a day (`extras.txt` in the pause cache), then are tried again by themselves. When publishing or refill fails, or less than a day (ten stories) is queued, `alert.sh` opens a `pipeline-alert` issue that mentions the owner; it closes at three days.

Tests: `python -m unittest discover -s space_shorts/tests` and `node --test space_shorts/tests/*.mjs`.

## Publisher details

GitHub Actions runs the editor and a stdio MCP server that provides reviewed source footage from its original publisher. Cloudflare Workers AI writes a six-scene English script and selects the shots. Aura-1 English narrates each scene. FFmpeg renders a 54–59 second vertical edit with captions and mixes the existing longform `bg.mp3` under narration. It uses different source clips when available and plays different portions when a source appears again. Set `"framing": "fit"` on diagrams or wide compositions that need to stay intact on the vertical canvas. Set `"illustration": true` to add a visualization label to a NASA asset. Maton confirms the VDstudio channel ID before an upload. Source footage audio is discarded.

`preview` tests editing and the existing longform score. Edit `reviewed_story.json` to supply an opening hook, five subsequent narration beats, and the available source ID for each shot. Catalog entries may set an `in_point` in seconds, horizontal `focus_x` from 0 to 1, and an on-screen `source_label`. `reviewed-preview` records the English script with Kokoro and stores the complete MP4 for two days. To publish that exact render, set `SPACE_REVIEWED_SHA256` to its verified SHA-256 and dispatch `reviewed-publish` with the preview run ID. The workflow checks the source commit, the file hash, and the channel's upload history. Clear the variable after publication.

`dry-run` tests the Cloudflare script and voice. `publish` publishes a Cloudflare-narrated clip and enforces ten new Shorts per Thai day. The ten primary runs start at 08:19 through 17:19 ICT, with evening catch-up runs every 15 minutes from 18:07 through 21:52 ICT. Automatic publishing requires `SPACE_AUTO_PUBLISH=true`.

Set `SPACE_GITHUB_AUTO=true` to use the reviewed GitHub queue for Cloudflare and manual queue dispatches. Add the footage to `catalog.json` and the dated narrative to `reviewed_queue.json`. Set the earliest release date for each story in Bangkok time using `available_from`. The scheduler skips published topic IDs and exits when no story is due. It renders and uploads due stories with Kokoro and the existing background music. The reviewed workflow keeps narration close to native speed and gives each scene a short breathing pause. A reviewed scene can provide `speech` for pronunciation and an `in_point` for its exact cut. `queue-preview` renders the first pending story without publishing.

The Worker uses the hosted Gemma 4 and Aura-1 English models. Inference input is capped at 610 narration characters per clip. Ten full scripts use at most about 8,318 neurons for narration, before planning and other Workers using the same account. Keep `SPACE_CF_FREE_CONFIRMED` unset until the Workers plan and its free-tier hard stop are verified, then deploy the dedicated Worker, configure a unique `SPACE_AI_KEY` secret on both GitHub and Cloudflare, and set the `SPACE_AI_URL` repo variable. Run `dry-run` before enabling the schedule. A 429 stops the run.

The YouTube Data API can be used to look up references and publish finished Shorts. The MCP downloads source masters via permitted direct URLs. For any YouTube reference use a separately authorized source file supplied by the copyright holder. Keep the source and credit in the catalog. Check [YouTube's audiovisual policy](https://developers.google.com/youtube/terms/developer-policies) and [NASA's media guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/) when adding an entry.

The existing score is collected from the same access-controlled Cloudflare Worker route the `longform` workflow uses. The raw score is transient on the runner. The finished video adds the credit for AmbiNet's Pixabay tracks.

The reviewed source catalog includes cosmic mysteries, the search for extraterrestrial life, deep-universe phenomena, missions and instruments, and the Solar System. The scheduler checks past topic IDs and chooses from the category with the oldest publication, preferring categories that have never been used. Add new reviewed topics before the queue is used up.

The preflight defers rendering while the Maton allowance is low. The queue-audit workflow mode checks Kokoro timing for every queued story.

Deploy the scheduler from `scheduler/`. Store a fine-grained GitHub token for only this repository with Actions write access as the Cloudflare secret `GITHUB_DISPATCH_TOKEN`. The Worker has no public endpoint.
