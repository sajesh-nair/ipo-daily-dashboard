# IPO Daily — 1-Stop India IPO Intelligence Dashboard

## Option 1: GitHub + Netlify + Automated Cron (Recommended)
1. Unzip this folder and push all files (including `.github/workflows/update-ipo.yml` and `scripts/fetch_ipo_data.py`) to a GitHub repository.
2. Connect that GitHub repo to **Netlify** (Build command: leave blank, Publish directory: `.`).
3. Enable GitHub Actions in your repo (**Actions** tab). The cron workflow runs automatically during Indian market hours (9:30 AM, 11:30 AM, 1:30 PM, 3:30 PM, 4:15 PM IST Mon–Fri) to update `ipo-data.json`.
4. Your live Netlify dashboard polls `./ipo-data.json` every 5 minutes and updates automatically.

## Option 2: Instant Static Deploy (Netlify Drop)
Drag and drop the unzipped folder onto https://app.netlify.com/drop. Use **Update / Export JSON** in the dashboard anytime to apply updates from your IPO agent emails.
