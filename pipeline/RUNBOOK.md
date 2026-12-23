# Network Domain Readiness: scheduled run runbook

Artifact: https://claude.ai/artifact/QhBfE8NmP6zmNxPMtd8bTE
Scripts: this folder (`build_snapshot.py`, `weekly_digest.py`). Run them with `python3 -I`.
Connectors: EXCO TOOLS (reports-builder get_report, crawlex kits, crawlex line_statuses), Google Sheets (get_values), Google Drive (download_file_content, for approval files kept as .xlsx), and the page's storage tool: ArtifactData when the session has it, otherwise the claude-artifacts `db_*` tools (see "Storage without ArtifactData").

Large tool results are saved by Claude Code to a `tool-results/*.txt` file; copy that file into RAW under the name below. If a result comes back inline instead, write it to the file with the Write tool. Never paste report contents into the conversation.

## Storage without ArtifactData

Many scheduled sessions don't have ArtifactData. Don't stop: load the claude-artifacts tools with ToolSearch and use slug `bfde8245-2ab2-4536-9899-cc50846285f1`.
- `get` → `db_get` `{slug, path:"config/partners", as_file:true}`; `query` → `db_query` `{slug, collection, orderBy:"-createdAt", limit}`; `list` with `out_dir` → `db_list` `{slug, collection, limit:100, as_file:true}`. The saved file holds one JSON object per line (`id`, `data`, `version`): write each `data` to `<dir>/<id>.json`. Put PREV files directly in PREV, not in a subfolder.
- Batch write → `db_write_files` `{slug, files:[{op:"set", path:"runs/<runId>/parts/<name>", file_path}]}`: at most 50 files and 960 KiB a call, one call at a time, `runs/<runId>` (meta) last. It refuses files under /tmp, so copy OUT into `pipeline/.run-out/` first and delete that folder afterwards.
- A document that already exists (`config/allowlists`) needs `ifVersion` from the read just before it.

## Daily refresh (06:47 Asia/Jerusalem)

1. `RAW=$(mktemp -d)` and `OUT=$(mktemp -d)`; also make `PREV=$(mktemp -d)` and `AP=$(mktemp -d)`.
2. Config: ArtifactData `get` collection `config`, doc `partners`, `out_dir` = RAW, then move the file to `RAW/config.json`. Same for doc `settings` to `RAW/settings.json` (skip if missing). Window = the last `windowDays` (default 7) full UTC days ending yesterday.
3. Domains: get_report product `ovp`, reportType `demand`, body `{dimensions:["domainDetected","accountName"], metrics:["revenue"], filters:{startDate:"<start> 00:00:00", endDate:"<end> 23:59:59", timezone:"UTC", adSourceOwner:["Network"]}, includeTotal:true}` → `RAW/domains.json`. Do not pass sortBy (HTTP 400).
4. Connection, one call per partner in config: dimensions `["domainDetected"]`, metrics `["adRequest","adResponse","impressions","revenue"]`, same filters plus `demandPartner: <partner.demandPartner>` and `demandType: <partner.demandType>` only when that list is non-empty → `RAW/conn_<partner.id>.json`.
4b. Player loads: get_report product `ovp`, reportType `supply`, body `{dimensions:["domainDetected"], metrics:["playerLoad"], filters:{startDate, endDate, timezone:"UTC"}}` (no adSourceOwner) → `RAW/supply.json`.
4c. New domains: with N30 = the 30 days ending on <end> and P30 = the 30 days before it, get_report (ovp, demand, adSourceOwner ["Network"]):
   - dimensions ["domainDetected","accountName"], metrics ["adRequest","revenue"], window N30 → `RAW/new_last30.json`
   - dimensions ["domainDetected"], metrics ["adRequest"], window P30 → `RAW/new_prev30.json`
   - new = domains with requests in N30 and none in P30. For their raw domainDetected names (100 per call): dimensions ["domainDetected","date"], metrics ["adRequest"], window N30, filter domainDetected → `RAW/new_dates_0.json`, `_1`, …
   - add `"_newWindow": {"window": {"start","end"} of N30, "prevWindow": {...} of P30}` to `RAW/settings.json`.
4d. Allow lists: get_values on spreadsheet 19z1vpX9y-FL_hWxub-8YuWBw1Aj8J7YYM4-uLuWzdxI, ranges `'OVP - WEB (Seat - 368531133)'!A3:A300` and `!E3:E300` ONLY (never other columns: that sheet holds logins). Parse column E into IDs and write the artifact doc `config/allowlists` as {rows:[{name, lists:[{id,label}]}], readAt}.
4e. Line types (which ads.txt lines are core): get_values on spreadsheet `11Pvyb7RFGTuIeboU9mgj8olmPMvmImPcWsFkF7XOyV0`, range `'crawlex data'!A1:H1000` → `RAW/linetypes_sheet.json`. Also save the artifact doc `config/linetypes` to `RAW/linetypes.json`: the build uses it when the sheet can't be read. Only core lines decide ads.txt Yes / No; rebroadcasting lines are read and shown, but not required.
5. Lines: crawlex kits `{kit:"All Kits"}` → `RAW/kits.json`. Collect every line whose `ssp` is in any partner's `ssps`, ignoring upper/lower case (Settings says "SmartClip ES", CrawlEX "Smartclip ES").
6. ads.txt: line_statuses returns a per-line summary on every page, so ask for at most 4 lines per call. For each group of 4 partner lines: `{lines:<group>, status:"missing", limit:700, offset:0}`, then keep calling with `offset = next_offset` until `next_offset` is absent → `RAW/miss_0.json`, `miss_1.json`, … (number the files across groups). Then line_statuses `{lines:[<first partner line>], status:"any", limit:700}` paged the same way → `RAW/any_0.json`, … If a call says "The result is too large", split the group in two (or halve the limit, not below 100) and retry the same offset.
7. Google Sheet partners (approval.mode = `gsheet` or `gsheet_reject`): get_values `spreadsheetId:<sheetId>`, `range:"'<tab>'!A:<later of domainCol/statusCol>"` → `RAW/appr_<id>.json`. `gsheet_reject` (e.g. TripleLift "Rejected Domains") means a domain on the list is Rejected. If get_values says the document is an Office file or "Spreadsheet not found or unavailable" (Rise and Adipolo keep an .xlsx), use Google Drive `download_file_content` `{fileId:<sheetId>}` instead and run `python3 pipeline/xlsx_values.py <downloaded .xlsx> "<tab>" RAW/appr_<id>.json`, which writes the same `{values:[...]}` shape from column A. Partners that share the same sheet, tab and columns (Index Exchange oRTB and Index Exchange Prebid) need only one get_values call: copy the file to each partner's `appr_<id>.json`.
8. Upload/allowlist/statuscode partners (statuscode = Magnite status-code report uploaded in the page): ArtifactData `get` `approvals/<id>` → read `activeVersion`; then `get` collection `approvals/<id>/maps`, doc `<activeVersion>` with `out_dir` → move to `RAW/active_<id>.json`. For statuscode partners the doc's `dist` (share of requests per code) drives approval and the status-code actions (Fix setup, Fix ads.txt line, Escalate throttling, Check traffic quality).
9. Previous run: ArtifactData `query` collection `runs`, `order_by createdAt desc`, `limit 1` → note its id and its `summary`, and save that run doc as `PREV/meta.json`; `list` collection `runs/<prevId>/parts` with `out_dir` = PREV. These are the backup: a source that fails today keeps the previous run's data for it.
10. Build: `python3 -I build_snapshot.py RAW OUT --run-id <yyyymmddTHHMM UTC>-schedule --start <start> --end <end> --trigger schedule --prev PREV`.
11. Write: one ArtifactData `batch` of `set` ops, each with `file_path`: every `OUT/part_<name>.json` → collection `runs/<runId>/parts`, doc `<name>`; then `OUT/meta.json` → collection `runs`, doc `<runId>` (meta last). Batch limit is 50 writes / 1 MiB; split into two batches if needed, meta in the last one. If `OUT/linetypes.json` exists, also set it as the artifact doc `config/linetypes` (existing doc: pass `ifVersion`).
12. Alerts: read `OUT/digest.json`. Send ONE PushNotification only if (a) any partner has a non-empty `top50LostLine`, or (b) a partner's `sendingWithoutAdsTxtPartnerRevenue` is higher than `summary[pid].sendAdsRev` in the run from ~7 days ago (ArtifactData `query` runs where createdAt <= now-6.5 days, order desc, limit 1). Message: partner + what changed, under 200 characters. Otherwise send nothing.
13. If a source fails, still write the run unless the domains report failed. The script copies that source's last good data from PREV and marks it `{ok:true, stale:{from, run, msg}}`, so the page keeps showing real numbers with a "showing data from <date>" warning; a source with no earlier data stays `{ok:false}`. If the domains report failed, write nothing (the page keeps showing the last run) and push "Readiness daily run failed: <reason>".
14. Ads.txt Kit Creator approvals (after step 11 wrote the run; skip if the run was not written). The Kit Creator uses these approvals instead of CrawlEX GDA.
   - `KC=$(mktemp -d)`, then `python3 -I "/Users/ben.ezra/Library/CloudStorage/GoogleDrive-ben.ezra@ex.co/My Drive/Personal/Personal Codes/adstxt-kit-creator/sync/readiness_approvals.py" RAW/config.json OUT KC --run-id <runId> --run-at <meta createdAt>`. It reads `OUT/part_status_<id>.json` and writes `KC/c0.json`, `c1.json`, … and `KC/meta.json`.
   - Copy the KC files into the adstxt-kit-creator folder's `.sync-out/` (db_write_files refuses /tmp), then db_write_files to slug `5e246420-b9e5-432e-a7c3-54bced21405d`: each `c<i>.json` → `readiness/approvals/chunks/c<i>` (op set), then `meta.json` → `readiness/approvals` (op set) last, in the same call. These documents already exist: read each one first (db_get) and pass its version as ifVersion; a piece that doesn't exist yet takes no ifVersion.
   - If this step fails, note it and carry on: the Kit Creator keeps the previous copy and shows its date.


## Weekly digest (Mondays 08:13 Asia/Jerusalem)

1. ArtifactData `query` `runs` order_by createdAt desc limit 1 → latest. Save that doc as `LATEST/meta.json` and `list` `runs/<latestId>/parts` with out_dir LATEST.
2. `query` `runs` where createdAt <= latest.createdAt minus 6.5 days, order desc, limit 1 → `list` its parts into WEEKAGO (status docs only matter). If none, leave WEEKAGO empty.
3. For each partner with approval mode upload/allowlist/statuscode: `get` `approvals/<id>` → `get` `approvals/<id>/versions/<activeVersion>` → save as `AP/version_<id>.json`.
3b. Ignores: query the artifact collection `ignores` (all docs) and save each doc as JSON into IGN/ (status, expires, domain, partner, op are what matter).
4. `python3 -I weekly_digest.py LATEST WEEKAGO AP DIGEST.md IGN` → prints a one-line summary. The digest lists new opportunity/optimization items per partner (skipping active ignores) and the top 10 domains to connect.
5. PushNotification with that line plus the artifact link.
