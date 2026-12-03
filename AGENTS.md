# CardputerZero Portfolio 开发入口（AGENTS.md）

## 1. 项目简介

**CardputerZero Portfolio** 是可在 Windows、macOS 或普通 Linux 服务器独立部署的个人 A 股持仓 Web 应用，也提供可选的 CardputerZero 屏幕前台（初始面向长江证券持仓场景）。

- **核心模式**：后台主机独立拉取公开免费 A 股实时行情 + 本地维护持仓账本，实时计算并展示**总资产、当日盈亏、总盈亏、实时仓位与个股明细**。
- **多端协作**：电脑和手机浏览器通过同一个 Web 服务同步持仓变动（快照校准、记买卖成交、导出表导入及可选的截图 OCR 识别）。
- **安全边界**：不接入、不存储任何券商资金账号或交易密码；不执行自动下单；个人实盘持仓数据文件（如 `data/` 下账本与备份）严禁提交到版本库。

---

## 2. 目录结构与边界

```text
.
├── AGENTS.md                           # 本文件：项目入口、约定与规范索引
└── docs/
    ├── engineering-standard/           # 开发者本机的可选工程规范，Git 忽略
    │   ├── engineering-guidelines.md   # 规范正文（按需分点读取）
    │   ├── README.md                   # 模板移植说明
    │   └── .clang-format               # C/C++ 格式化基准（若涉及 C/C++ 时启用）
    ├── plan/                           # 规划文档（兼进度与验收表），旧计划归档至 archive/
    └── todo/                           # 活跃任务清单
```

> 源码位于 `src/carputer_stock/{domain,service,infra,ui,web,platform}`，测试在 `tests/`，实机部署入口在 `deploy/`。公开克隆包含 `docs/plan/` 和 `docs/todo/`；本机的 `docs/engineering-standard/` 独立维护。

---

## 3. 技术栈与项目专属约定

- **可选硬件平台**：CardputerZero（Debian 13 `trixie` ARM64，SSH 连接使用本机配置的别名 `cardputerzero`）；日常开发与逻辑单测在 macOS 上完成。
- **实机硬件与 APPLaunch 规范（已实机核实）**：
  - 屏显：`/dev/fb0` 原生 `320×170 @ 16bpp`（`ioctl + mmap`），预装 `Pillow 11.1.0`、`numpy` 及字体 `/usr/share/APPLaunch/share/font/AlibabaPuHuiTi-3-55-Regular.ttf`。
  - 输入与外设：键盘 `/dev/input/by-path/platform-3f804000.i2c-event`（长按 `ESC` 1.5s 退出回启动器），背光 `/sys/class/backlight/backlight`，电量 `/sys/class/power_supply/bq27220-0`。
  - 启动器集成：`.desktop` 注册到 `/usr/share/APPLaunch/applications/carputer-stock.desktop`，80×80 PNG 图标安装到 `/usr/share/APPLaunch/share/images/carputer-stock.png`。
- **实现语言与风格**：
  - 优先采用 **Python 3**（轻量依赖，控制 512MB 内存占用），确需底层硬件驱动时再评估 C/C++。
  - 缩进统一 **4 个空格**，UTF-8、LF、末尾换行，行宽 ≤ 120 列；严格执行规范 §2.8 的 **R1–R8** 人工可读性验收。
  - 注释以简明中文为主，API、协议字段与专有名词保留原名；文件头说明职责与边界。
- **验证与实机区分**：
  - 本机逻辑单测通过 ≠ CardputerZero 实机验收通过；未在实机验证的屏幕渲染、按键输入、开机自启与长时间运行项必须如实标为未验证。
- **操作授权与工作区保护**：
  - 保护用户已有未提交改动；默认不自动执行 `git commit`、`git push`、合并、打 tag。
  - 向 CardputerZero 远程写入文件、安装系统包、修改 systemd 服务或重启设备前，须遵守当前用户明确授权。

---

## 4. 部署与发布验证

- **独立 Web 部署**使用 `--mode headless` 和 `config/web.example.json`，默认仅监听回环。Windows、macOS 与普通 Linux 的 Web 启动路径应只依赖 Python 标准库，不探测设备节点。Linux 常驻运行可使用 `deploy/linux/carputer-portfolio-web.service` 用户单元，配置和账本归部署账户所有。
- **Zero 部署的 SSH 目标**由操作者指定。默认别名为 `cardputerzero`，也可向 `deploy/deploy_to_zero.sh` 或 `deploy/probe_zero.sh` 传入 `pi@主机名` 或 `pi@设备IP`。同步使用非交互 SSH。设备账户和安装目录须与启动器、systemd 单元一致。
- **Zero 屏幕显示的网页地址**使用设备按系统路由取得的 IPv4 和配置中的 `web_port`。无需配置网段。设备状态页显示访问地址；路由探测失败会显示回环地址。核对实际地址可在 Zero 上执行 `hostname -I`。
- **Zero 首次安装**按中英文 README 先同步代码，在设备端从示例创建本地配置，再运行注册脚本；更新已有安装时只重载变更涉及的部分。同步从源码工作区按清单读取文件，新增代码须纳入 Git。完整步骤见 [中文 README](README.md) 和 [English README](README.en.md)。
- **私有设置**留在运行后台那台机器的 `config/local.json`。区分本地模型按钮预设 `ocr.local_preset_endpoint` 与实际接口 `ocr.endpoint_url`。同源接口可沿用已保存的密钥，切换服务清除旧密钥并禁止跨源转发认证和截图。真实密钥、PIN、账本、日志、配置临时文件及本地工程规范均不得进入提交或发布包。
- **发布前核对**实际待发布文件清单和 Git 历史；在使用示例配置、临时账本的副本执行 Python 与 Web 图表测试，并核对网页入口和部署包。引用日志和扫描结果时只记录类型、位置与验证结果。实机验证另行记录。

## 5. 开发规范分点读取指引

本地开发可在 `docs/engineering-standard/` 放置工程规范；如已配置，按下表查阅 `engineering-guidelines.md`。该目录由开发者自行维护。

> **已配置本地规范时**：开发、设计与正式审查按当前任务主题查阅对应小节，无需每次任务全量通读；手写生产代码、测试及脚本必须执行 §2.1 / §2.7 / §2.8；格式工具检查、人工命名/分段/契约核对与功能验证须分别记录，未检维度不得写通过。

| 任务场景 | 必读章节（`engineering-guidelines.md`） | 关注重点 |
| :--- | :--- | :--- |
| **架构设计 / 新增模块 / 接口契约** | §1 核心原则、§3 架构与模块化、§4.2–4.4 | 分层边界、DTO/快照契约、适配器隔离、ADR-lite、数据兼容 |
| **编码实现 / 缺陷修复 / 重构** | §2.1–2.7、**§2.8（强制 R1–R8）**、§4.1 | 命名、错误处理、防御性校验、线程安全、文件头/函数注释、排版分段、统一日志与计数 |
| **CardputerZero 屏显 / Web UI** | **附录 B（B.1–B.5）** | 表现层只交互展示、绘制不做重活/IO、消费只读快照、样式集中、平台差异封装 |
| **行情轮询 / 设备状态 / 硬件交互** | **附录 A（A.4–A.8）**（按需） | 显式状态机、链路状态 ≠ 业务状态、错误降级重试、可观测计数器、配置唯一来源 |
| **范围裁剪 / 扩展点预留** | §5 完整性与有意预留 | 禁止假完整；未实现能力（如未来 QMT 桥接）须隐藏或显式标注并留痕 |
| **测试、验证与交付自查** | §6 测试与验证策略、§10 交付自查清单 | 最小充分验证、如实区分本机单测与实机验收、提交前逐项核对 |
| **Git 分支与提交** | §7 版本与协作规范（重点 §7.2–7.5） | 一功能单元一提交、`<type>: 简短总结（详细变更）`、不自动提交、无 `Co-Authored-By` 尾注 |
| **多阶段推进与代理边界** | §8 AI 代理纪律、§9 推进方法论 | 澄清边界、以 `docs/plan/` 文档为主线推进与验收 |
