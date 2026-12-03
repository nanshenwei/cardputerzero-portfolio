# CardputerZero Portfolio

[简体中文](README.md) · **English**

A self-hosted dashboard for mainland China A-share portfolios. Run it on a Windows PC or Mac to track quotes and record trades in your browser, or host it on a Linux server so your computer and phone share one SQLite ledger. CardputerZero is an optional desk display. The standalone web app includes holdings, charts, the monitor wall, and imports.

## Screenshots

All five views use the pixel theme. Prices, holdings, balances, and trades are synthetic, with privacy mode off so the figures are visible. Click any screenshot to open the full-resolution image.

**Web dashboard** · Select a stock in the holdings table to see its intraday price and volume on the right.

[![Pixel dashboard with holdings and sparklines on the left and the selected stock’s intraday chart on the right](docs/screenshots/web-overview.png)](docs/screenshots/web-overview.png)

**Candlestick monitor wall** · Fullscreen mode shows twelve daily charts in four columns and three rows, with moving averages, trading volume, and trade markers.

[![Fullscreen four-by-three monitor wall with twelve daily candlestick charts, moving averages, and volume](docs/screenshots/web-kline-wall.png)](docs/screenshots/web-kline-wall.png)

| Zero home screen | Zero daily candlesticks |
| --- | --- |
| [![Zero home screen with demo account balances, daily profit and loss, and allocation](docs/screenshots/zero-home.png)](docs/screenshots/zero-home.png) | [![Daily candlesticks on the Zero with three moving averages, volume, and the period selector](docs/screenshots/zero-daily.png)](docs/screenshots/zero-daily.png) |

<details>
<summary>View the web transaction history</summary>

[![Full transaction workspace showing synthetic buys, sells, and cash transfers, including quantities, prices, amounts, and fees](docs/screenshots/web-activity.png)](docs/screenshots/web-activity.png)

</details>

## What you can do

| Feature | Standalone web dashboard | Optional Zero display |
| --- | --- | --- |
| Account | See unrealized, realized, and cumulative P&L alongside your transaction history. | Check total assets, daily P&L, the percentage invested, and available cash at a glance. |
| Holdings and watchlists | Organize watchlists into groups or compare several charts on a full-screen monitor wall. | Scan the intraday chart in each row, then press Enter to open the selected security. |
| Charts | Zoom with the scroll wheel, drag to pan, and hover over or tap a trade marker to see quantities and execution prices. | Switch between intraday, minute, daily, weekly, and monthly charts with moving averages, a cost basis line, and trade markers. |
| Ledger | Record trades, fees, and cash transfers. Reconcile a holdings snapshot or import a broker export. | See holdings and P&L update after an entry in the web dashboard. |

On a daily chart, buys on the same day share a red **B** and sells share a green **S**. Each marker shows the volume-weighted average execution price for that side. On an intraday chart, a trade appears at the execution time you entered. Older entries with only a date appear in the full chart’s daily summary.

## Run the standalone web app on your computer

Install Python 3.11 or later and open a terminal in the repository root. These commands use the Python standard library to start the dashboard, quote service, and local ledger. You do not need a Zero app, Pillow, or a separate database server. The first run creates `data/` and `logs/`.

**macOS / Linux**

```sh
(umask 077; test -f config/local.json || cp config/web.example.json config/local.json)
PYTHONPATH=src python3 -m carputer_stock --config config/local.json --mode headless
```

**Windows PowerShell**

```powershell
if (-not (Test-Path config/local.json)) { Copy-Item config/web.example.json config/local.json }
$env:PYTHONPATH = "src"
py -3 -m carputer_stock --config config/local.json --mode headless
```

If your Python 3 installation uses the `python` command, replace `py -3` in the last line with `python`. Keep the terminal open while using the dashboard. Press Ctrl+C to stop it. The standalone configuration listens on `127.0.0.1:8080` by default and the commands preserve any existing local configuration. [Standalone web configuration](config/web.example.json)

Open the [local dashboard](http://127.0.0.1:8080/). To try the charts, open **自选股分组** (watchlist groups) and add a security such as `600519`. To track your own account, open **交易与流水** (trades and transfers), enter your current holdings and cash under **持仓快照校准** (holdings reconciliation), then record trades as they happen.

You can also import a holdings file in CSV or TSV format exported by 长江证券汇智版 or 同花顺. Review the preview before applying it to the ledger. Optional screenshot recognition sends the selected image to the vision model provider you configure.

## Deploy to a Linux server

The Linux command above also runs in the foreground on a server. For a persistent deployment, the repository includes a **systemd user service**. Place the checkout at `~/cardputerzero-portfolio` under the deployment account and make sure the account can write to `config/`, `data/`, and `logs/`. The unit uses `/usr/bin/python3`. If the checkout or interpreter is elsewhere, adjust `WorkingDirectory` or `ExecStart` in the installed unit. Stop any foreground instance using the same port before enabling the service.

```sh
cd ~/cardputerzero-portfolio
(umask 077; test -f config/local.json || cp config/web.example.json config/local.json)
install -Dm644 deploy/linux/carputer-portfolio-web.service ~/.config/systemd/user/carputer-portfolio-web.service
systemctl --user daemon-reload
systemctl --user enable --now carputer-portfolio-web.service
systemctl --user is-active carputer-portfolio-web.service
```

The service should report `active`. Read its logs with `journalctl --user -u carputer-portfolio-web.service`. To start at boot even when the user is logged out, an administrator can enable lingering for the deployment account with `loginctl enable-linger USERNAME`. After updating the checkout, run `systemctl --user restart carputer-portfolio-web.service` to keep using the same ledger.

**Connect from another computer.** With the default loopback binding, run `ssh -N -L 18080:127.0.0.1:8080 username@server` on your computer and open the [dashboard through the tunnel](http://127.0.0.1:18080/). For direct access from a phone on a trusted LAN, set `web_host` to `0.0.0.0` in the server’s `config/local.json`, restart the service, and open `http://<server LAN address>:8080/`. The write PIN protects writes only. Use the SSH tunnel for a public server.

## Optional: install on CardputerZero

**You do not need to enter a subnet or netmask.** The Zero obtains its own LAN IPv4 address from the system routing table. For the first deployment, your computer needs an SSH destination. Run `hostname -I` on the Zero or look it up in your router’s device list. If you already have an SSH alias named `cardputerzero`, you can use the commands below as written.

### First installation

The device needs ARM64 Linux, APPLaunch, and Python 3. The LCD renderer uses Pillow, and NumPy can accelerate framebuffer writes. The supplied systemd service and launcher use the device account `pi` and the directory `/home/pi/carputerStock`.

1. Connect the computer and the Zero to the same LAN and set up SSH key authentication. Without an alias, replace `cardputerzero` below with `pi@device-hostname` or `pi@device-IP`. On the first connection, verify the host fingerprint in a normal SSH session. The sync script uses non-interactive SSH.
2. Run the following commands from the repository root on the development computer to verify login, sync the files, and open a session on the Zero.

```sh
ssh -o BatchMode=yes cardputerzero true
bash deploy/deploy_to_zero.sh cardputerzero
ssh -t cardputerzero
```

3. On the Zero, create the local configuration and install the app. An existing configuration is preserved.

```sh
cd /home/pi/carputerStock
(umask 077; test -f config/local.json || cp config/local.example.json config/local.json)
bash deploy/install_applaunch.sh
systemctl is-active carputer-stock.service
```

The service should report `active`. Open **Portfolio** in APPLaunch. The device status page shows the dashboard URL next to **后台**. Open it from a computer or phone on the same LAN. The default port is `8080`. If the display shows `127.0.0.1`, only the device itself can use that address. Check its network connection and use `hostname -I` to identify the address on your LAN. Hold Esc for about 1.5 seconds to return to the launcher while quotes continue updating in the background.

### Update an existing installation

Run the sync command again from the development computer. After updating backend Python code, run `sudo systemctl restart carputer-stock.service` on the Zero. After updating the screen app, exit and reopen Portfolio. For web-only changes, reload the browser. Rerun the registration script from the installation steps when changing the launcher name, icon, or service definition.

The sync script packages runtime code, installation assets, tests, and project documentation. In a Git checkout, add new code files to Git before syncing them. The device keeps its own `config/local.json`, ledger, and backups.

## Ledger and network access

Quotes and chart data come from public Tencent, Sina, and East Money endpoints. You enter your own holdings, trades, and cash transfers. The application does not sign in to a brokerage account or submit orders.

The ledger is stored in `data/ledger.db`, backups in `data/backups/`, and chart history in `data/market_cache.db`. Git ignores personal data, logs, and local configuration. The standalone web example binds to loopback. The Zero installation example listens on all interfaces for use on a trusted LAN. Setting `write_pin` protects write operations. Anyone who can reach the listening address can still read the ledger. [Web configuration](config/web.example.json) · [Zero configuration](config/local.example.json)

### Optional local OCR model

Quotes and manual recordkeeping work with the default configuration. To recognize screenshots, configure the model on **the machine running the backend**. In **系统与设置** (system settings), save the model endpoint, model name, and any API key required by the provider. To prefill your own endpoint when clicking **本地 Ollama**, set `ocr.local_preset_endpoint` in that machine’s `config/local.json`. This is a button preset. OCR requests use `ocr.endpoint_url`. If the model runs on another computer, use an address reachable from the backend host. Here, `127.0.0.1` refers to the PC, server, or Zero running the backend. Leave the API key blank to reuse it when changing the model or path on the same service. If the scheme, host, or port changes, enter the new service’s key. Leaving it blank clears the previous key. Keep actual endpoint addresses, API keys, and the write PIN in local configuration.

## Design inspiration and acknowledgments

Thank you to **ChrisOr-Dev** for creating and sharing **zero-stocks**. Parts of our CardputerZero interface draw on that project, including its high-contrast layout for a 320 × 170 display, intraday sparklines embedded in list rows, and the progress indicator when holding a key to exit. We particularly liked being able to scan several stocks without opening each chart. [ChrisOr-Dev / zero-stocks](https://github.com/ChrisOr-Dev/zero-stocks)

The pixel interface uses TakWolf’s Fusion Pixel Font.

## License

The original software in this project is licensed under the GNU General Public License, version 3 or, at your option, any later version published by the Free Software Foundation (`GPL-3.0-or-later`). [Full license text](LICENSE)

The bundled Fusion Pixel Font remains under the SIL Open Font License 1.1. [Font copyright and license](assets/fonts/OFL.txt)
