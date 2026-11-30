# Tickwise

> 🪟 **Windows 11 only.** Tickwise currently does not run on Windows 10. Mac and Linux are not supported.

**Tickwise trades Polymarket's 5-minute crypto Up/Down markets automatically.** It watches BTC, ETH, SOL, XRP, DOGE, BNB and HYPE, prices each 5-minute window from live exchange feeds, and buys the side it rates as very likely to win in the last 15 to 80 seconds before the window closes.

This repository is the version that is running live right now: the Python trading engine, the Tickwise desktop app (Electron), and the optional Tickwise Web dashboard. Personal credentials, ledgers and logs are **not** included.

**Download:** [TickwiseSetup.exe (latest release)](https://github.com/mknight2690-sys/tickwise/releases/latest/download/TickwiseSetup.exe) · **Website:** https://mknight2690-sys.github.io/tickwise/

> ⚠️ **Risk disclaimer.** Tickwise is not financial advice. In live mode it places real-money orders from your Polymarket wallet, and you can lose some or all of that money. Past results do not guarantee future results. Use it only with money you can afford to lose, and only where Polymarket is legal for you.

## How it works

1. **Feeds.** Streams spot prices from crypto exchanges and the Polymarket order book for each coin's current 5-minute market.
2. **Model.** Estimates the probability that the window closes Up or Down, using a conservative (worst-case) estimate.
3. **Entry rule (live variant `v3_late_z`).** Only enters 15 to 80 seconds before close, when the conservative probability is at least 80%, the ask is 92¢ or less, and the net edge after fees is at least 3¢. It also skips a side when the opposite side is already priced at 80¢ or more (`FADE_OPP_ASK_MAX`).
4. **Execution.** Orders are pre-signed and posted concurrently. On the live install, decision-to-post time logs at 0 to 0.5 ms.
5. **Sizing.** Minimum-size bets until the wallet reaches $200, then 5% of the wallet per bet. Long shots under 30¢ are skipped. See [Bet sizing and config](#bet-sizing-and-config).
6. **Voice.** `voice/tw_voice.py` (task `TickwiseVoice`, 127.0.0.1:18896) reads the live trades ledger and announces fills, wins and losses in the app and the web dashboard using free Microsoft neural voices (edge-tts).
7. **Watchdog.** `watchdog.ps1` keeps the engine running, waits out VPN or geoblock outages, and never restarts inside the entry zone.

## Bet sizing and config

These are the defaults in `config.example.json` (copied to `config.json` by setup) and match the reference live install. Edit `%USERPROFILE%\PolyPaperLive\config.json` and restart the trader (Stop, then Start) to apply. The app's **Settings** tab shows the current values read-only.

| Key | Default | What it does | How to tune |
|---|---|---|---|
| `MIN_BET_BELOW_EQUITY` | `200` | While the live wallet is below this many dollars, every bet is the exchange-minimum order (about $1 plus fees). | Lower it to start percentage sizing sooner; `0` turns the minimum-bet phase off. |
| `LIVE_STAKE_FRAC` | `0.05` | At or above the cutoff, each live bet is this fraction of the wallet (0.05 = 5%). Never below the exchange minimum. | Smaller = slower and safer; if missing, the engine uses `STAKE_FRAC` (0.10). |
| `MIN_ENTRY_PRICE` | `0.30` | Live entries whose ask is below this price (30¢) are skipped. | `0` = off. Higher skips more long shots. |
| `LONGSHOT_MIN_PX` | `0.3` | Entries below this price use the minimum-size order instead of a full stake (never a skip). With `MIN_ENTRY_PRICE` at 0.30 these entries are already skipped. | `0` = off. |
| `NEAR_STRIKE_MIN_BP` | `0` | Minimum-size order when spot is within N basis points of the window's start price. | `0` = off. |
| `GUARD_ENABLED` | `false` | Drawdown / losing-streak guard. Sizing only: while active, every bet is minimum size; it never skips a trade. State is kept in `guard_state.json`. | `true` to turn it on. |
| `GUARD_DD_FRAC` | `0.20` | Guard engages when equity falls this fraction below its peak (peak is adjusted for deposits and withdrawals). | e.g. `0.15` engages sooner. |
| `GUARD_LOSS_STREAK` | `4` | Guard also engages after this many live losses in a row. | Lower = more cautious. |
| `GUARD_RECOVER_FRAC` | `0.90` | Guard releases once equity is back to this fraction of the peak and a win has broken the streak. | Higher = stays cautious longer. |
| `FADE_OPP_ASK_MAX` | `0.8` | Skips a side when the opposite side is already priced at or above this. | |
| `MAX_LIVE_PER_WINDOW` | `0` | Max live positions per 5-minute window (`0` = unlimited). Editable in Settings. | |

## Install (Windows 11 only)

1. Download and run **TickwiseSetup.exe**, a standard Windows installer. You can pick the install folder, and it adds Start Menu and desktop shortcuts and an uninstaller (Settings → Apps → Tickwise). The installer is unsigned, so Windows SmartScreen may warn you: choose *More info → Run anyway*.
2. On first launch, Tickwise offers to **set up the engine**. It copies the engine to `%USERPROFILE%\PolyPaperLive`, installs Python 3.12 with winget if it is missing, creates a virtual environment, installs the requirements, writes `config.json` in **PAPER mode**, and registers the `PolyPaperLive` logon task.
3. Press **Start** in the app. Paper mode simulates trades with no real money.

### Set up your keys (Vault tab)

Credentials are only entered in the app's **Vault** tab. Nothing is hardcoded. Tickwise needs your Polymarket **private key, API key, secret and passphrase**; there is no wallet address field.

- **Option A: load a file.** Put your private key, API key, secret and passphrase in a text file on your computer (labels optional, any order). In the Vault tab click **Choose the file Polymarket gave you**, check the masked preview, then click **Verify & save**.
- **Option B: copy-paste.** Paste each credential into its own field (Wallet private key, API key, Secret, Passphrase) and click **Verify & save**.

![Tickwise Vault tab with the four credential fields empty](docs/vault.png)

Field details:

- **Wallet private key**: from Polymarket's *Settings → Export private key*.
- You do **not** enter a wallet address: Tickwise derives it from your private key and finds your Polymarket trading wallet (deposit wallet / proxy / safe) and its signature type automatically.
- **API key / secret / passphrase** (optional): leave them blank and Tickwise derives them from your wallet key.

Paste or pick credentials with or without labels, in any order: the Vault recognises API keys, secrets, passphrases, and wallet keys by shape (an address in a file is ignored unless it matches your wallet) and shows what it detected (masked) before you save. Builder keys from polymarket.com settings are not trading keys; if you only have those, add your wallet private key and Tickwise generates trading keys automatically. The Vault checks the credentials with Polymarket (read-only) before saving. It writes them to `live\poly_clob.txt` with locked-down permissions, keeps a DPAPI-encrypted copy, and never displays them again.

### Going live (real money)

Do this only after you have watched paper mode and read the disclaimer.

1. Fund your Polymarket wallet with pUSD/USDC (the minimum order is about $1 plus fees).
2. Edit `%USERPROFILE%\PolyPaperLive\config.json`:
   - `"MODE": "live"`
   - `"LIVE_CONFIRM": "I_UNDERSTAND_REAL_MONEY"`
   - fill in `LIVE_OVERRIDE_BY_OWNER` with your name, a quote and a timestamp (the engine refuses live mode without it)
   - optionally `"LIVE_ONLY": true` to skip paper simulations (this is how the reference live install runs)
3. In Tickwise, press **Stop** and then **Start**. If the engine refuses, it writes the reason to `LIVE_REFUSED.txt`.

### VPN / geoblock

Polymarket blocks trading from some countries, including the US. The engine checks `https://polymarket.com/api/geoblock` before each start and waits while you are blocked. Follow Polymarket's terms and your local laws. Tickwise does not provide a VPN.

## Manual install (from source)

```powershell
git clone https://github.com/mknight2690-sys/tickwise
cd tickwise\engine
powershell -ExecutionPolicy Bypass -File setup.ps1   # venv, requirements, config.json (paper), logon task
# desktop app from source:
cd ..\desktop; New-Item -ItemType Directory engine; Copy-Item ..\engine\* engine\; npm install; npx electron .
```

To run the engine directly, use `venv\Scripts\python.exe engine.py`. Use `start.ps1`, `stop.ps1` and `restart.ps1` to control the watchdog task.

## Repository layout

| Path | What |
|---|---|
| `engine/` | Python engine (`engine.py`, `feeds.py`, `executors.py`, `fillmodel.py`, `criterion.py`), credential loader (`live_creds.py`), Vault helper (`vault.py`), preflight and status, watchdog and control scripts, `config.example.json` |
| `desktop/` | Tickwise desktop app (Electron): dashboard, trades, paper vs live, engine log, **Vault**, settings |
| `web/` | Optional Tickwise Web server (Node) that serves the same UI on your LAN behind a passcode. Copy `web_config.example.json` to `web_config.json` |
| `docs/` | GitHub Pages site |
| `.github/workflows/release.yml` | Builds `TickwiseSetup.exe` on Windows and attaches it to each `v*` release |

## Live results so far (small sample)

On Nov 28-29, 2026, the reference live install settled **82 real-money bets, won 52 (63%), and finished about +$168 net**. That is a small live sample, not a long track record.

## Changes from the live install

These changes were needed to publish safely. The trading logic and thresholds are unchanged.

- Personal credentials, wallet, ledgers, logs, heartbeat and calibration files were removed. `config.json` is replaced by `config.example.json`, which defaults to PAPER mode and keeps the live thresholds.
- Hardcoded `C:\Users\…` paths in the scripts now use `$PSScriptRoot`.
- The Vault tab also accepts the wallet private key (the trading wallet address is detected automatically), so a new user can set up entirely from the app. It also grants file access to the current Windows user.
- The desktop app installs the bundled engine on first run (`setup.ps1`).

## License

See [LICENSE](LICENSE). Provided as is, without warranty.
