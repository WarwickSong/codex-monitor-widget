<div align="center">

# Codex & Antigravity Quota Monitor

**盯着你的 AI 编程额度还剩多少「净鱼肉」，而不只是毛重百分比**

一款轻量、原生的 Windows 桌面悬浮窗，同时监控 **Codex**、**Antigravity Gemini** 和 **Antigravity Claude Opus** 三个周额度池，提供三套可右键切换的外观、净有效 token 校准、双模式续航预估，以及三池重叠余量走势图。

![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4?style=flat-square&logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52?style=flat-square&logo=qt&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-100%20passing-34D961?style=flat-square)

<br>

<img src="docs/images/hero-three-themes.png" alt="三套可切换外观：透明玻璃、深色玻璃、精密仪器" width="100%">

<sub>从左到右：<b>透明玻璃（Clear Glass）</b>、<b>深色玻璃（Dark Glass，默认）</b>、<b>精密仪器（Instrument）</b>——上方为平时常驻的小窗胶囊，下方为鼠标悬停展开的面板。</sub>

</div>

---

## 为什么做它

同时在 Codex 和 Antigravity 里写代码时，最常遇到三个麻烦：

1. **额度分散**：三个池子各有独立的 5 小时限流窗口和周重置时间，切窗口查网页太打断思路。
2. **只看百分比心里没底**：同样剩 40%，有的池子明天就重置，有的只够再撑两天。
3. **“含缓存总 token”容易误导**：Agent 工具循环每跑一步都会反复读取上下文缓存。如果把缓存和真正的新输入 1:1 相加，谁拆的步子碎、缓存重放多，账面上反而显得“给得多”——就像买鱼只称带鳞带骨的毛重，而不是真正能下锅的净鱼肉。

这个悬浮窗把三个池子收进桌面角落的一颗小胶囊里，平时不挡视线，悬停展开就能一眼看清**哪个池子最紧、还能撑多久、按净有效 token 算还剩多少量**。

---

## 核心特性

### 1. 三池聚合 · 聚焦最紧的那个
收起状态的小窗用**三环活动圈**（玻璃主题）或**点阵指示灯**（精密仪器主题）同时映射三个池子的状态，文字只突出当前最需要关注的池子：
- 有池子触发 5 小时突发限流（剩余 `< 20%`）→ 优先提示恢复倒计时，并建议切换到更宽裕的替代池。
- 没有突发限流，但有池子按当前速度撑不到周重置 → 红色预警。
- 三个池子都健康 → 展示本周余量最紧的池子与重置天数。
- 未安装 `agy`（Antigravity CLI）时自动降级，只监控 Codex，不报错也不弹框。

### 2. 三套可右键切换的外观
- **深色玻璃（默认）**：原生半透明圆角玻璃底色与折射高光描边，零后台抓屏开销，拖动手感最轻。
- **透明玻璃**：通过 Win32 `WDA_EXCLUDEFROMCAPTURE` + 按需合并 `BitBlt` + 后台金字塔模糊，透出悬浮窗正后方的**真实软件窗口或网页**。拖动期间自动切换为「`1:1` 物理分辨率模糊快照 + 预烘焙前景层 + 单次 `UpdateLayeredWindow` 原子提交」（双窗合计实测 **`1.86 ms`/帧**），避免拖动撕裂与旧背景甩尾。
- **精密仪器**：暖灰纸面质感、等宽数字、水平刻度尺与橙色警示点，高对比度适合亮色桌面。

### 3. 「净有效 token」校准（不含缓存）
- **1% ≈ token** 与 `剩 ≈ xxx万` 统一按 **`非缓存新输入 + 输出`** 统计（Codex 侧自动从含缓存的 `input_tokens` 扣减 `cached_input_tokens`；Antigravity 侧直接取非缓存的 `input_tokens + output_tokens`）。
- 缓存读取量不再混进总量里虚增，而是单独放在详情的**「缓存命中」**一行（例如 `97%（7978万）`），既能横着比三家实际到手量，也能看出缓存有没有正常命中。

### 4. 双模式续航预估 + 三池重叠走势图
- **双模式续航**：基于本地历史快照同时计算**「只在工作日用」**和**「每天都用」**两种口径，并对周末刚开窗或样本不足 24 小时的冷启动场景做了平滑处理，避免刚用掉一点就误报红字。
- **三池重叠余量走势**：展开面板底部常驻 `0%–100%` 三线重叠折线（`Codex` / `Gemini` / `Opus`），点击即可在 **`24小时` / `7天`** 之间切换并自动记忆选择。
- **实时模型速率**：自动抓取近 60 分钟内**最近一次活跃**的模型名和输出速度（`tok/s`），切换模型后会及时跟过去。

### 5. 面向 Windows 11 的日常细节
- **睡眠唤醒 DPI 自愈**：监听显示器变化与系统唤醒消息（`WM_DPICHANGED` / `WM_DISPLAYCHANGE` / `WM_POWERBROADCAST`），遇到 Qt 6 无边框 `Tool` 窗口在现代待机唤醒后卡在 `1.0×` 缩水的问题时，自动重建原生句柄恢复正常比例。
- **悬停图钉 + 托盘驻留**：平时隐藏图钉让胶囊更干净，鼠标移上时显示，一键切换置顶状态；支持托盘菜单显隐、切主题、立即刷新与退出。
- **故障退避与过期提示**：`agy` 连续失败时按指数退避（上限 300 秒）；任一来源连续失败 3 次后界面柔和变暗并明确标注「数据未更新」，不会拿旧数误导。

---

## 详情抽屉与数据维度

点击展开面板中的任意池子行，会原地展开它的详情抽屉，再次点击自动回缩：

<div align="center">
  <img src="docs/images/detail-drawer.png" alt="深色玻璃 Codex 详情抽屉与精密仪器 Claude Opus 详情抽屉" width="84%">
</div>

- **`1% ≈ token（不含缓存）` + 迷你折线**：展示中位值、最近值以及跨周的净有效 token 变化曲线（带中位虚线与周分界点）。
- **双模式续航**：分别对比「只在工作日用」与「每天都用」的可撑天数与剩余天数。
- **缓存命中 & 本周新输入 / 输出**：清晰拆分缓存读取量与真正的新输入、输出。
- **共享池提示**：第三方池（如 Claude Opus）底部注明「与同组其他模型共用额度」。

---

## 快速开始

### 环境要求
- Windows 10 / 11
- Python 3.10+
- 至少一个可用数据源：
  - **Codex**：本机已登录 Codex Desktop / CLI（存在 `~/.codex/auth.json`）
  - **Antigravity**（可选）：已安装并登录 [`agy` CLI](https://antigravity.google)（位于 `PATH` 或 `%LOCALAPPDATA%\agy\bin\agy.exe`）

### 安装与启动

```powershell
git clone https://github.com/WarwickSong/codex-monitor-widget.git
cd codex-monitor-widget
.\install.cmd
.\start.cmd
```

`install.cmd` 会自动创建 `.venv`、安装 `requirements.txt` 中的两个依赖（`PySide6`、`requests`），并询问/注册开机自启快捷方式。如果不想开机自启，随时运行 `.\uninstall-startup.cmd` 即可移除。

### 常用交互

| 操作 | 效果 |
| --- | --- |
| 鼠标移到小窗上 | 显示置顶图钉，并展开三池汇总面板 |
| 拖动小窗 | 自由移动位置（松手自动记住） |
| 单击小窗 | 打开 Codex 用量网页 |
| 点击展开面板中的某一行 | 展开 / 收起该池子的详情抽屉 |
| 点击面板底部的「余量走势」卡片 | 切换 `24小时` / `7天` 走势范围 |
| 右键小窗 / 展开面板 / 托盘图标 | 切换外观（透明玻璃 / 深色玻璃 / 精密仪器）、置顶、刷新、收起到托盘或退出 |

---

## 数据来源、隐私与已知限制

所有计算和历史记录均在**本机完成**，程序本身不设任何第三方后端或遥测上报：

| 数据 | 读取来源 | 说明 |
| --- | --- | --- |
| Codex 额度 | `https://chatgpt.com/backend-api/wham/usage`（使用本地 `~/.codex/auth.json`） | 只读状态查询，不发起模型推理 |
| Codex token 与速度 | `~/.codex/sessions/**/rollout-*.jsonl` | 本地增量解析（带 `mtime` 缓存） |
| Antigravity 额度 | `agy usage --json` | 只查状态、不消耗额度 |
| Antigravity token 与速度 | `~/.gemini/antigravity/brain/*/transcript.jsonl` | 非官方日志格式，若未来版本变更只会隐藏 token 统计，不影响额度百分比 |
| 本地历史与配置 | `~/.codex-quota-widget/`（`history.jsonl`、`settings.json`、`run.log`） | 记录采样历史、窗口位置、主题与走势区间 |

**已知限制：**
- **「透明玻璃」在系统截图里不可见**：为了抓取浮窗正后方的真实窗口而不拍到自己，启用「透明玻璃」期间会对悬浮窗设置 Win32 `WDA_EXCLUDEFROMCAPTURE`。切换回「深色玻璃」或「精密仪器」时会立即恢复为正常可见状态。
- **速度 `tok/s` 为近似值**：Antigravity 日志中缺少精确的首 token 时间戳，耗时按相邻步骤时间戳差估算，包含部分思考与输入读取时间。
- 仅面向 **Windows** 桌面环境（使用了 Win32 置顶、DPI 检测与分层窗口 API）。

---

## 项目结构与测试

```text
codex-monitor-widget/
├── main.py                # 入口、单实例互斥体、后台轮询线程
├── config.py              # 路径、轮询间隔与 UI 常量
├── usage.py               # Codex 额度拉取
├── agy.py                 # Antigravity 额度 CLI 解析
├── tokens.py              # Codex 会话日志统计与净有效 token 校准
├── agy_tokens.py          # Antigravity transcript 统计与 1% 校准
├── forecast.py            # 双模式（工作日/每天）续航预估与冷启动平滑
├── history.py             # 本地历史分池存取与走势降采样
├── viewmodel.py           # 多池状态汇总、焦点规则、退避与趋势序列组装
├── widget.py              # 主悬浮窗、展开面板、走势图与 DPI 自愈逻辑
├── themes/
│   ├── base.py            # 主题基类与颜色解析
│   ├── glass.py           # 深色玻璃 / 透明玻璃绘制
│   ├── instrument.py      # 精密仪器主题绘制
│   ├── icons.py           # 矢量模型图标、活动三环、点阵与刻度尺
│   ├── live_backdrop.py   # 透明玻璃后台合并抓屏、金字塔模糊与原子拖动
│   └── wallpaper.py       # 壁纸模糊回退缓存
├── tests/                 # 100 项单元测试
└── docs/                  # 设计文档、HTML 原型与展示截图
```

运行全部单元测试（共 100 项）：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

如果觉得有用，欢迎 Star 或提 Issue 反馈你的桌面环境与使用体验。

## 许可证

本项目采用 [MIT + NO CLAUDE License（MITNC-1.0）](LICENSE)。第三方材料遵循各自的许可条款。
