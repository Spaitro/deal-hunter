# 📦 OpenBox Hunter — Best Buy open-box deal watcher

A local web app that watches Best Buy's **Open Box API** 24/7. It scores every deal, keeps price history, and alerts you the moment something good shows up.

## Start

```bash
./run.sh            # first run creates .venv and installs deps, then opens http://127.0.0.1:8765
```

1. Go to **Settings**, paste your Best Buy API key, click **Test key**, then **Save settings**.
   *(No key yet? Turn on **Demo mode** to try everything with a simulated catalog.)*
2. Go to **Watches** and add what you care about, or click a quick-start preset.
3. Leave it running. Deals show up on the **Deals** tab and alerts go to your channels.

The key is stored only on this machine, in `data/watcher.db`. You can also set it with the env var `BESTBUY_API_KEY`.

## What it does

| | |
|---|---|
| **Watch types** | Category (with live category search), keyword search (Best Buy product search → open-box offers), specific SKUs (paste SKUs or product URLs), or everything |
| **Per-watch rules** | Conditions (excellent / certified / …), title must / must-not include words (`oled, 65\|77`), min % off, min $ saved, price range, min rating, min deal score |
| **Alert types** | 🆕 new open-box offer · 📉 price drop · 🏆 new all-time low · 🔁 back in stock |
| **Deal score 0–100** | % off (vs. the *cheapest* new price, including sales) + $ saved + rating weighted by review count + bonus for an all-time low |
| **Honest discounts** | Flags and skips open-box offers priced at or above the new item's current sale price |
| **No spam** | First scan of a new watch quietly builds a baseline · per-offer cooldown (re-alerts only if the price is lower) · max pushes per scan, with the rest sent as one digest · quiet hours |
| **Channels** | Browser pop-ups + sound, Linux desktop, Discord, Telegram, ntfy (free phone push), Pushover, email (one digest per scan), generic JSON webhook. Each has a **Test** button |
| **Dashboard** | Filter/sort deals, sparklines, full price-history chart per product, star / hide / one-click "watch this SKU", CSV export, live updates |

## API usage

Best Buy allows **5 requests/sec and 50,000/day**. The app throttles requests (4/s by default) and retries on 429 or 5xx errors, and the top bar shows today's call count. Rough cost per scan: a category watch uses 1 call per 100 offers (capped by *max pages*). A keyword watch uses about 1 call per 40 SKUs, and its product search is cached for 6 hours. "Everything" sweeps all top-level categories, so it costs the most. With a 5-minute interval and a few watches you'll stay far under the daily limit.

## Run it always (systemd user service)

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/openbox-hunter.service <<EOF
[Unit]
Description=OpenBox Hunter
[Service]
Environment=NO_BROWSER=1
ExecStart=$PWD/run.sh
Restart=on-failure
[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload && systemctl --user enable --now openbox-hunter
loginctl enable-linger $USER   # keep it running when you're logged out
```

Options: `PORT=9000 ./run.sh`. `HOST=0.0.0.0 ./run.sh` opens the dashboard to your LAN. It has no login, so only do that on a network you trust.

## Files

```
app/bestbuy.py    Best Buy API client (open box, products search, categories), throttling + retries
app/scanner.py    scan loop: fetch → diff → history → events → alert rules → notify
app/scoring.py    deal score
app/notifier.py   all alert channels
app/demo.py       simulated catalog for demo mode
app/main.py       REST API + live event stream
static/           dashboard (no build step)
data/watcher.db   your settings, watches, history (created on first run)
```
