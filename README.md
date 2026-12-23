# Network Domain Readiness

One view of every domain detected under **Ad Source Owner = Network** on OVP and, for each demand partner:

1. **Ads.txt**: are all of the partner's mandatory (core) lines on the domain (CrawlEX, `All Kits`; core or rebroadcasting comes from the "crawlex data" sheet). Rebroadcasting lines are shown but not required
2. **Approval**: the partner's domain approval (uploaded file, Google Sheet, reject list, Magnite status-code report, or not required)
3. **Connection**: is the partner getting ad requests and serving impressions on the domain (OVP demand report)
4. **Flag**: where these disagree (sending without ads.txt or approval, needs review, ready but not connected)

Live page (Claude artifact): https://claude.ai/artifact/QhBfE8NmP6zmNxPMtd8bTE

## What's in this repo

| Path | What it is |
|---|---|
| `network-domain-readiness.html` | The artifact page. React + the EX.CO design system (`window.EXCO`). Reads and writes the artifact's database, calls EXCO TOOLS and Google Sheets connectors for **Run now**, takes approval uploads and exports .xlsx. |
| `exco/` | EX.CO design system assets the page loads (tokens, component bundle, React 18.3.1). |
| `pipeline/build_snapshot.py` | Builds one run from raw connector output. Used by the scheduled daily refresh; mirrors the page's `computeStatus()`. |
| `pipeline/weekly_digest.py` | Monday digest: new "Sending without…" flags, top 10 "Ready, not connected", stale approval files. |
| `pipeline/RUNBOOK.md` | Step-by-step for the scheduled Claude tasks (daily 06:47, weekly Monday 08:13, Asia/Jerusalem). |

## Partners and approval sources

| Partner | OVP `demandPartner` | CrawlEX SSP(s) | Approval source |
|---|---|---|---|
| TripleLift | Triplelift | Triplelift | Google Sheet reject list ("Triplelift - Ex.co Domain Approval" → Rejected Domains) |
| Nexxen (Unruly) | Unruly | Unruly | Uploaded allowlist (on list = Approved) |
| PubMatic oRTB | Pubmatic (demandType RTB) | Pubmatic- oRTB | Uploaded status file |
| Index Exchange | Indexexchange | Index oRTB + Index- Prebid | Google Sheet (Approval Status, D = domain, H = status; latest row wins; reason on hover) |
| Magnite | Magnite, Rubicon | Rubicon | Magnite status-code report (upload; most-requested code per domain: 0/10/55/64 Approved, 21 Rejected, others Needs review; see DP-4738) |

Partners are config, not code: add one with **Add partner** (Overview or Settings) with its OVP demandPartner value, its CrawlEX SSP name(s) and an approval source.

## Status logic

- **Ads.txt**: Yes · Yes - invalid format · No · No - ads.txt unreadable · No - not in CrawlEX
- **Approval**: Approved · Rejected · Pending · Failed · Not submitted · Not on allowlist · Not rejected · Needs review · No code yet · Not required
- **Connection**: Live (impressions > 0) · Requests, no imps · Not connected
- **Flag**: Sending without ads.txt / approval / both · Needs review · Ready, not connected · Ready, no imps

The reference check (Nov 23–29 2026 window) matches the hand-built `Network_Domains_AdsTxt_Approvals.xlsx` on every Live / Requests / Not connected count and partner revenue.
