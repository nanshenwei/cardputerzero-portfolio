# CardputerZero Portfolio

**简体中文** · [English](README.en.md)

这是一个可自托管的 A 股持仓与行情看板。用 Windows 或 Mac 电脑部署，在本机浏览器中看行情、记成交；也可以把后台放在普通 Linux 服务器上，让电脑和手机访问同一本 SQLite 账本。CardputerZero 是可选的桌面小屏，独立网页版包含完整的持仓、图表、监控墙和导入功能。

## 界面预览

以下均为像素主题。持仓、资金、成交和行情全部为演示数据，已关闭脱敏。点击截图可打开原图，查看小字和图表细节。

**Web 总览** · 在持仓列表中选中一只股票，右侧即可查看它的分时走势。

[![像素风 Web 总览，左侧为持仓和迷你分时图，右侧为所选证券的分时与成交量](docs/screenshots/web-overview.png)](docs/screenshots/web-overview.png)

**K 线监控墙** · 开启全屏盯盘后，4 列 × 3 行同时显示 12 只证券的日 K、均线、成交量和买卖点。

[![像素风 Web 监控墙，全屏 4 列 × 3 行展示十二只证券的日 K、均线和成交量](docs/screenshots/web-kline-wall.png)](docs/screenshots/web-kline-wall.png)

| Zero 首页 | Zero 日 K |
| --- | --- |
| [![Zero 像素首页，显示虚构账户的总资产、当日盈亏和仓位](docs/screenshots/zero-home.png)](docs/screenshots/zero-home.png) | [![Zero 像素日 K 线，显示蜡烛、三条均线、成交量与周期切换栏](docs/screenshots/zero-daily.png)](docs/screenshots/zero-daily.png) |

<details>
<summary>查看 Web 交易流水截图</summary>

[![完整交易页面，展示模拟买卖与银证转账的股数、成交价、金额和费用](docs/screenshots/web-activity.png)](docs/screenshots/web-activity.png)

</details>

## 能看什么

| 功能 | 独立网页版 | 可选 Zero 屏幕 |
| --- | --- | --- |
| 账户 | 查看持仓浮盈、已实现盈亏、累计盈亏和逐笔流水 | 一屏查看总资产、当日盈亏、仓位和可用现金 |
| 持仓与自选 | 管理自选分组，把多只股票放到监控墙上，也可以全屏看图 | 用键盘切换列表，扫一眼每行的迷你分时图，按 Enter 展开个股走势 |
| 个股走势 | 用滚轮缩放、拖动平移，悬停或点按买卖点查看成交股数和价格 | 分时、分钟 K、日 K、周 K 和月 K，支持均线、成本线与买卖点 |
| 记账 | 记录买卖、费用及银证转账，校准持仓快照，导入券商导出表 | 查看网页录入后的持仓和盈亏 |

日 K 会把同一天的多笔买入合成一个红色 **B**，多笔卖出合成一个绿色 **S**，分别按股数计算成交均价。分时图按你填写的实际成交时间定位；只知道日期的旧记录放在大图的当日摘要里。

## 在自己的电脑上运行网页版

安装 Python 3.11 或更高版本，把终端切换到仓库根目录。以下命令使用 Python 标准库，直接启动网页、行情服务和本地账本，无需额外安装 Zero App、Pillow 或数据库服务。首次运行会创建 `data/` 和 `logs/`。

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

如果 Windows 上用 `python` 启动 Python 3，把最后一行的 `py -3` 换成 `python`。保持终端运行，按 Ctrl+C 停止服务。独立 Web 配置默认只监听 `127.0.0.1:8080`，已有的本机配置会继续使用。[独立 Web 配置](config/web.example.json)

在浏览器打开 [本机看板](http://127.0.0.1:8080/)。「自选股分组」可以直接添加证券，例如输入 `600519` 查看分时和 K 线。要跟踪自己的账户，先到「交易与流水」里的「持仓快照校准」录入当前持股和现金，此后按实际成交记买卖。

已有持仓表时，可以导入长江证券汇智版或同花顺导出的 CSV／TSV，核对预览再写入。截图识别是可选功能，需要配置兼容的视觉模型服务；使用识别时，所选截图会发送给配置的服务商。

## 部署到普通 Linux 服务器

可以按上面的 Linux 命令以前台方式运行。长期运行时，仓库提供 **systemd 用户服务**。把仓库放在部署账户的 `~/cardputerzero-portfolio` 下，确保该账户可以写入 `config/`、`data/` 和 `logs/`。模板使用 `/usr/bin/python3`；如果仓库目录或解释器路径不同，在安装后的单元文件中调整 `WorkingDirectory` 或 `ExecStart`。先停止同一端口上的前台实例，再启用服务。

```sh
cd ~/cardputerzero-portfolio
(umask 077; test -f config/local.json || cp config/web.example.json config/local.json)
install -Dm644 deploy/linux/carputer-portfolio-web.service ~/.config/systemd/user/carputer-portfolio-web.service
systemctl --user daemon-reload
systemctl --user enable --now carputer-portfolio-web.service
systemctl --user is-active carputer-portfolio-web.service
```

服务应显示 `active`。用 `journalctl --user -u carputer-portfolio-web.service` 查看日志。需要在用户未登录时也开机运行，可由管理员为部署账户启用 linger（`loginctl enable-linger 用户名`）。更新代码后从同一工作目录运行 `systemctl --user restart carputer-portfolio-web.service`，继续使用原账本。

**从另一台电脑访问**：保留回环监听，在电脑上运行 `ssh -N -L 18080:127.0.0.1:8080 用户名@服务器`，然后打开 [隧道中的看板](http://127.0.0.1:18080/)。如果希望手机在可信局域网直连，将服务端 `config/local.json` 的 `web_host` 改成 `0.0.0.0`，重启后访问 `http://服务器局域网地址:8080/`。写入 PIN 只保护写操作，公网服务器建议使用 SSH 隧道。

## 可选：装到 CardputerZero

**不用填写内网网段或子网掩码。** Zero 根据系统路由取得自己的局域网 IPv4 地址。第一次从电脑部署时，你需要知道 SSH 该连哪台设备。可以在 Zero 上运行 `hostname -I`，或在路由器的设备列表中查看地址。已配置 SSH 别名 `cardputerzero` 的用户可以直接使用下面的命令。

### 首次安装

设备需要 ARM64 Linux、APPLaunch 和 Python 3。LCD 渲染需要 Pillow；NumPy 可加速帧缓冲写入。随仓库提供的 systemd 服务和启动器使用设备账户 `pi` 及目录 `/home/pi/carputerStock`。

1. 将开发电脑和 Zero 接入同一局域网，确认 SSH 能用密钥登录。如果没有设置别名，把下面的 `cardputerzero` 换成 `pi@设备主机名` 或 `pi@设备IP`。首次连接时先用普通 SSH 核对主机指纹。同步脚本使用非交互登录。
2. 在开发电脑的仓库根目录执行以下命令。第一行验证登录，第二行同步代码，第三行进入设备。

```sh
ssh -o BatchMode=yes cardputerzero true
bash deploy/deploy_to_zero.sh cardputerzero
ssh -t cardputerzero
```

3. 在 Zero 上创建本地配置并安装。已有的配置会继续使用。

```sh
cd /home/pi/carputerStock
(umask 077; test -f config/local.json || cp config/local.example.json config/local.json)
bash deploy/install_applaunch.sh
systemctl is-active carputer-stock.service
```

服务状态应为 `active`。从 APPLaunch 打开 **Portfolio**，在设备状态页找到「后台」网址，用同一局域网的电脑或手机打开。默认端口为 `8080`。如果显示 `127.0.0.1`，该地址只供设备自身使用；检查 Zero 的网络连接，必要时用 `hostname -I` 确认同一局域网的地址。长按 Esc 约 1.5 秒返回启动器，后台继续更新行情。

### 更新已有安装

从开发电脑再次运行同步命令。后端 Python 代码更新后，在设备上运行 `sudo systemctl restart carputer-stock.service`；屏幕代码更新后，退出并重开 Portfolio；仅更新网页资源时刷新浏览器即可。启动器名称、图标或服务定义有变动时，再运行首次安装步骤中的注册脚本。

同步脚本打包运行代码、安装资源、测试和项目说明。在 Git 工作区内，新代码文件需先纳入 Git 才会随包同步。设备自己的 `config/local.json`、账本和备份留在设备上。

## 账本与访问

行情来自腾讯、新浪和东方财富的公开接口。持仓、成交和资金流水由你录入，软件不会连接券商交易账户或提交委托。

默认账本位于 `data/ledger.db`，备份位于 `data/backups/`，分时与 K 线另存于 `data/market_cache.db`。个人数据、日志和本地配置均已加入 Git 忽略规则。独立 Web 示例默认仅监听本机，Zero 安装示例默认监听所有网络接口，便于在可信局域网使用。`write_pin` 可保护网页写入操作，账本查看接口仍可从监听地址访问。[Web 配置](config/web.example.json) · [Zero 配置](config/local.example.json)

### 可选的本地 OCR 模型

行情和手工记账可以直接使用默认配置。如果需要识别截图，在**实际运行后台的那台机器**配置模型。在「系统与设置」中保存模型的接口地址、模型名和所需的 API key。若想让「本地 Ollama」按钮自动填入自己的接口，可在该机器的 `config/local.json` 中设置 `ocr.local_preset_endpoint`。这个字段只是按钮预设，实际请求使用 `ocr.endpoint_url`。模型运行在另一台电脑时，地址必须能从运行后台的电脑、服务器或 Zero 访问；这里的 `127.0.0.1` 始终指后台所在的主机。在同一服务上更换模型或接口路径时，API key 留空会沿用已保存的值。协议、主机或端口变化时，请输入新服务的密钥；留空会清除旧密钥。真实地址、API key 和写入 PIN 只放在本机配置中。

## 设计参考与致谢

感谢 **ChrisOr-Dev** 创作并公开了 **zero-stocks**。本项目的 CardputerZero 屏幕界面有部分设计借鉴自该仓库，包括 320 × 170 小屏上的高对比列表布局、每行嵌入的迷你分时曲线，以及长按退出时的进度提示。把股票走势放进列表行，让人不用逐只打开图表就能扫一眼盘面，是我们尤其喜欢的一处设计。[ChrisOr-Dev / zero-stocks](https://github.com/ChrisOr-Dev/zero-stocks)

像素界面使用 TakWolf 的 Fusion Pixel Font（缝合像素字体）。

## 许可证

本项目的原创软件代码采用 GNU 通用公共许可证第 3 版，或由使用者选择自由软件基金会发布的任何后续版本（`GPL-3.0-or-later`）。[许可证全文](LICENSE)

随项目分发的 Fusion Pixel Font 继续遵循其 SIL Open Font License 1.1。[字体版权声明与许可证](assets/fonts/OFL.txt)
