# Tickwise

> 💻 **Windows 11 and macOS** (Windows 10 not supported). macOS 11 or later, Apple Silicon and Intel (universal app). Linux is not supported.

**Tickwise trades Polymarket's 5-minute crypto Up/Down markets automatically, on Polymarket (polymarket.com, international) or Polymarket US (polymarket.us).** It watches BTC, ETH, SOL, XRP, DOGE, BNB and HYPE (BTC, ETH, SOL and XRP on Polymarket US), prices each 5-minute window from live exchange feeds, and buys the side it rates as very likely to win in the last 15 to 80 seconds before the window closes.

This repository is the version that is running live right now: the Python trading engine, the Tickwise desktop app (Electron), and the optional Tickwise Web dashboard. Personal credentials, ledgers and logs are **not** included.

**Download:** [Windows 11: TickwiseSetup.exe](https://github.com/mknight2690-sys/tickwise/releases/latest/download/TickwiseSetup.exe) · [macOS: Tickwise.dmg](https://github.com/mknight2690-sys/tickwise/releases/latest/download/Tickwise.dmg) · **Website:** https://mknight2690-sys.github.io/tickwise/

> ⚠️ **Risk disclaimer.** Tickwise is not financial advice. In live mode it places real-money orders from your Polymarket wallet, and you can lose some or all of that money. Past results do not guarantee future results. Use it only with money you can afford to lose, and only where Polymarket is legal for you.

## How it works

1. **Feeds.** Streams spot prices from crypto exchanges and the Polymarket order book for each coin's current 5-minute market.
2. **Model.** Estimates the probability that the window closes Up or Down, using a conservative (worst-case) estimate.
3. **Entry rule (live variant `v3_late_z`).** Only enters 15 to 80 seconds before close, when the conservative probability is at least 80%, the ask is 92¢ or less, and the net edge after fees is at least 3¢. An optional fade skip (`FADE_OPP_ASK_MAX`) is off by default.
4. **Execution.** Orders are pre-signed and posted concurrently. On the live install, decision-to-post time logs at 0 to 0.5 ms.
5. **Sizing.** 10% of the wallet per bet (never below the exchange minimum). No entry-price floor. See [Bet sizing and config](#bet-sizing-and-config).
6. **Voice.** `voice/tw_voice.py` (task `TickwiseVoice`, 127.0.0.1:18896) reads the live trades ledger and announces fills, wins and losses in the app and the web dashboard using free Microsoft neural voices (edge-tts).
7. **Watchdog.** `watchdog.ps1` keeps the engine running, waits out VPN or geoblock outages (international) or network outages (Polymarket US), and never restarts inside the entry zone.
8. **Exchange.** `VENUE` in config.json picks the exchange: `international` (default) or `us`. Only the exchange adapter changes; the model, entry rule and sizing are identical. See [Polymarket US](#polymarket-us).

## Bet sizing and config

These are the defaults in `config.example.json` (copied to `config.json` by setup) and match the reference live install. Edit `%USERPROFILE%\PolyPaperLive\config.json` and restart the trader (Stop, then Start) to apply. The app's **Settings** tab shows the current values read-only.

| Key | Default | What it does | How to tune |
|---|---|---|---|
| `MIN_BET_BELOW_EQUITY` | `0` | While the live wallet is below this many dollars, every bet is the exchange-minimum order (about $1 plus fees). `0` (default) turns the minimum-bet phase off. | Raise it to use minimum-size bets until the wallet reaches that amount. |
| `LIVE_STAKE_FRAC` | `0.10` | At or above the cutoff, each live bet is this fraction of the wallet (0.10 = 10%). Never below the exchange minimum. | Smaller = slower and safer; if missing, the engine uses `STAKE_FRAC` (0.10). |
| `MIN_ENTRY_PRICE` | `0` | Live entries whose ask is below this price are skipped. Off by default (Nov 28 live defaults). | e.g. `0.30` skips asks under 30¢. |
| `LONGSHOT_MIN_PX` | `0` | Entries below this price use the minimum-size order instead of a full stake (never a skip). Off by default. | e.g. `0.30` to reduce size on cheap asks. |
| `NEAR_STRIKE_MIN_BP` | `0` | Minimum-size order when spot is within N basis points of the window's start price. | `0` = off. |
| `GUARD_ENABLED` | `false` | Drawdown / losing-streak guard. Sizing only: while active, every bet is minimum size; it never skips a trade. State is kept in `guard_state.json`. | `true` to turn it on. |
| `GUARD_DD_FRAC` | `0.20` | Guard engages when equity falls this fraction below its peak (peak is adjusted for deposits and withdrawals). | e.g. `0.15` engages sooner. |
| `GUARD_LOSS_STREAK` | `4` | Guard also engages after this many live losses in a row. | Lower = more cautious. |
| `GUARD_RECOVER_FRAC` | `0.90` | Guard releases once equity is back to this fraction of the peak and a win has broken the streak. | Higher = stays cautious longer. |
| `FADE_OPP_ASK_MAX` | `0` | Skips a side when the opposite side is already priced at or above this. Off by default (Nov 28 live defaults). | e.g. `0.8` to skip when the other side is at 80¢ or more. |
| `MAX_LIVE_PER_WINDOW` | `0` | Max live positions per 5-minute window (`0` = unlimited). Editable in Settings. | |

## Late-favorite strategy (default): paper by default, optional live

New installs run `engine/paper80.py` (`"STRATEGY": "late80"` in `config.json`; the watchdog starts it instead of `engine.py`). Set `"STRATEGY": "engine"` to use the original engine.

- **Rule:** from **20 seconds down to 2 seconds** left in a 5-minute crypto Up/Down window (BTC, ETH, SOL, XRP, DOGE, BNB, HYPE), buy **whichever side, Up or Down,** has a book mid of **80% or more**. That side's bid/ask spread must be 5c or less. The order is a fill-or-kill limit at **best ask + 1 tick, never above 0.95**. At 0.95 a win returns about 5% and a loss costs 100%, so higher prices need a hit rate above 95% just to break even. Each market gets at most one position. Everything else is skipped and logged.
- **Size:** the larger of the exchange minimum (5 shares, $1) or 5% of the bank.
- **Paper (default):** this mode uses no keys. Fills are simulated against the real order book. The starting bank is `PAPER80_BANKROLL`, default **$10**.
- **Live:** set `"MODE": "live"` and `"LIVE_CONFIRM": "I_UNDERSTAND_REAL_MONEY"`, and add your keys in the Vault. The bank is your **real pUSD wallet balance**, read from the exchange and shown in the app. Orders go through the engine's existing live executor (`executors.py`):
  - It signs and posts FOK orders with `max_price` set to the limit.
  - Fills are confirmed from the exchange response, or from the Data API activity if a response is unclear.
  - Settlement comes from the CLOB market resolution.
  - Winners are redeemed gaslessly.
- **Live safety gates:**
  - Every window and every order re-checks the geoblock. Nothing is posted while blocked.
  - It skips cleanly while the wallet is below the minimum order, and starts trading on its own once funds arrive.
  - It only touches its own FOK orders.
  - A `STOP` file (the app's Stop button) stops it, and the watchdog never relaunches it while `STOP` exists.
- **Speed:**
  - Market and token IDs are fetched before the window.
  - The CLOB client stays warm through a keep-alive.
  - Orders for near-qualifying setups are pre-signed.
  - The order books are polled about every 0.15 s inside the entry window.
  - All qualifying coins are posted concurrently.
  - Signal-to-post and decision-to-confirmed latencies are logged.
- **App:** it writes a 2-second heartbeat from its own thread, so the app never shows the trader as stale. The heartbeat also carries the live wallet balance. The trader writes ledgers in the format the app reads: `live_ledgers/LIVE_late80_tau20` when live, `v80_late80_tau20` when paper. The live-window cards show the 20 s→2 s entry window and the 80% / 95c rule.
- **Settings (`config.json`):**
  - `PAPER80_THRESH` (0.80)
  - `PAPER80_TAU_MAX` (20)
  - `PAPER80_TAU_MIN` (2)
  - `PAPER80_MAX_SPREAD` (0.05)
  - `PAPER80_PRICE_CAP` (0.95)
  - `PAPER80_STAKE_FRAC` (0.05)
  - `PAPER80_BANKROLL` (10, paper only)
- **Logs:**
  - Decisions: `engine.log` and `paper80_decisions.jsonl`
  - Fills, settlements and redeems: the ledger `trades.jsonl`

## Install on Windows 11

Windows 10 is not supported.

1. Download and run **TickwiseSetup.exe**, a standard Windows installer. You can pick the install folder, and it adds Start Menu and desktop shortcuts and an uninstaller (Settings → Apps → Tickwise). The installer is unsigned, so Windows SmartScreen may warn you: choose *More info → Run anyway*.
2. On first launch, Tickwise offers to **set up the engine**. It copies the engine to `%USERPROFILE%\PolyPaperLive`, installs Python 3.12 with winget if it is missing, creates a virtual environment, installs the requirements, writes `config.json` in **PAPER mode**, and registers the `PolyPaperLive` logon task.
3. Press **Start** in the app. Paper mode simulates trades with no real money.

## Install on macOS (11 or later, Apple Silicon or Intel)

1. Download **Tickwise.dmg**, open it and drag **Tickwise** into **Applications**.
2. **First launch (unsigned app):** Tickwise is not signed with an Apple Developer ID or notarized, so Gatekeeper blocks the first open. Right-click (or Control-click) Tickwise in Applications → **Open** → **Open**. On macOS 15 Sequoia or later: open it once, then go to **System Settings → Privacy & Security**, scroll down and click **Open Anyway**. You only do this once. (Advanced alternative: `xattr -dr com.apple.quarantine /Applications/Tickwise.app`.)
3. Tickwise offers to **set up the engine** and opens a Terminal window running `setup.sh`. It copies the engine to `~/PolyPaperLive`, uses Python 3.12 if you have it (python.org or Homebrew), otherwise downloads a private Python 3.12 with [uv](https://github.com/astral-sh/uv) into the engine folder (no admin rights), creates the venv, installs the requirements, writes `config.json` in **PAPER mode**, and registers two launchd agents in `~/Library/LaunchAgents`: `com.tickwise.polypaperlive` (runs `watchdog.sh`) and `com.tickwise.voice`.
4. When the Terminal says Done, press **Start** in the app.

How the Mac version differs from Windows:

| Windows | macOS |
|---|---|
| Scheduled task `PolyPaperLive` runs `watchdog.ps1` at logon | launchd agent `com.tickwise.polypaperlive` runs `watchdog.sh` (same restart rules, never restarts inside the entry zone) |
| `start.ps1` / `stop.ps1` / `restart.ps1` | `start.sh` / `stop.sh` / `restart.sh` |
| Vault backups encrypted with Windows DPAPI | Vault backups encrypted with AES-256-GCM using a random key stored in your login Keychain (service `Tickwise-vault`) |
| `timesync.ps1` resyncs the Windows clock | Not needed: macOS keeps its clock in sync automatically |
| Engine keeps running while the PC is awake | The engine runs under `caffeinate -i`, so the Mac does not idle-sleep while it trades. Closing the lid or a forced sleep still pauses trading |

What does not work on macOS: the optional **Tickwise Web** dashboard server (`web/`) is set up only on Windows (its runner is a PowerShell task); everything in the desktop app works. Trading only runs while you are logged in to the Mac, the same as the Windows logon task.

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

### Polymarket US

Tickwise also trades on **Polymarket US** (polymarket.us), the CFTC-regulated US exchange. Pick it in **Settings → Exchange → Polymarket US** (or when the setup dialog asks, or `setup.ps1 -Venue us` / `setup.sh --venue us`). That sets `"VENUE": "us"` in config.json; restart the trader to apply.

What you need:

1. A Polymarket US account with identity verification complete (sign up in the Polymarket US app).
2. An API key from **polymarket.us/developer**: a **Key ID** and a **Secret Key** (shown only once).
3. In Tickwise's **Vault** tab, the **Polymarket US** card: paste both values (labels optional, any order, or pick a file) and click **Verify & save**. Tickwise checks the key with a read-only account-balance call before saving it to `live\poly_us.txt` (old key backed up, encrypted).
4. Fund your Polymarket US account in the app. For live mode, follow [Going live](#going-live-real-money); the wallet balance is your Polymarket US buying power.

What is the same: the model, the entry rule, the bet sizing (10% of the wallet per bet, no entry-price floor), the guard (off by default), paper mode, the desktop and web dashboards, and the Mac and Windows installers.

What is different on Polymarket US (exchange rules, not Tickwise choices):

| | Polymarket (international) | Polymarket US |
|---|---|---|
| Coins with 5-minute Up/Down markets | BTC, ETH, SOL, XRP, DOGE, BNB, HYPE | BTC, ETH, SOL, XRP |
| Who can trade | Not US residents (geoblocked) | Verified US residents; no VPN |
| Credentials | Wallet private key (+ optional API key) | API Key ID + Secret Key (Ed25519) |
| Order book feed | Public websocket | Public REST order book (the US websocket needs an API key), polled about 3 times a second |
| Taker fee | Per-market fee rate | 0.0695 × contracts × p × (1−p), before Polymarket US's taker rebate. Tickwise prices edge with the full 0.0695 (`US_FEE_RATE` in config.json, optional) |
| Settlement | Chainlink price feed; claim/redeem winnings | CF Benchmarks BRTI index; winnings credited to cash automatically |
| Order limits | 5-share / $1 minimum | Tickwise keeps the same 5-share / $1 minimum bet; orders slower than about 5 s are rejected by the exchange |

Live trading on Polymarket US has been tested with read-only API calls and paper mode on live US market data; the first real US order should be watched.

### VPN / geoblock

Applies to Polymarket international only. Polymarket US needs no VPN (and `VENUE=us` skips the polymarket.com geoblock check).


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

macOS from source:

```bash
git clone https://github.com/mknight2690-sys/tickwise
cp -R tickwise/engine ~/PolyPaperLive && bash ~/PolyPaperLive/setup.sh   # venv, requirements, config.json (paper), launchd agents
bash ~/PolyPaperLive/start.sh      # or press Start in the app; stop.sh / restart.sh to control it
```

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
- The desktop app installs the bundled engine on first run (`setup.ps1` on Windows, `setup.sh` on macOS).
- macOS support adds bash twins of the PowerShell scripts, launchd agents, and Keychain-based backup encryption in `vault.py`. `engine.py` and `feeds.py` are byte-for-byte the live files.

## License

See [LICENSE](LICENSE). Provided as is, without warranty.
