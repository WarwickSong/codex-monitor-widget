# 多额度池悬浮窗（Codex + Antigravity）设计 Spec

日期：2026-12-26
分支：`dev`（纯 Codex 版已冻结为 `v0.1.0` / `release/v0.1`）
状态：已确认（见第 9 节）
原型：[docs/prototypes/quota_widget_three_themes.html](prototypes/quota_widget_three_themes.html)（示例数据）

## 1. 目标

在现有 Codex 悬浮窗里同时显示三个额度池，并提供三种可切换的外观：

- 额度池：Codex、Antigravity 的 Gemini 组、Antigravity 的 Claude/GPT 组（界面上叫"Claude Opus"，用户在这个组里只用 Opus）
- 每个池子显示同一套信息：本周剩余、5 小时剩余、还能撑几天和距重置几天、剩余等价 token、具体模型的 tok/s
- 外观：透明玻璃、深色玻璃（默认）、精密仪器，在右键菜单和托盘菜单里切换，选择写入 `settings.json`

非目标：多账号；Google Workspace / Team 共享额度；macOS；读取官方未提供的接口。

## 2. 数据源

### 2.1 Codex

沿用现有 `usage.py`（`~/.codex/auth.json` + `wham/usage`）和 `tokens.py`（`~/.codex/sessions`），逻辑不变。

### 2.2 Antigravity 额度：`agy usage --json`

2026-12-26 在本机用 `agy 1.6.4` 实测（已登录 Google OAuth，无需重新登录）。返回结构的关键部分：

```json
{
  "status": "SUCCESS",
  "command": {
    "name": "usage",
    "data": {
      "description": "... Quota is consumed proportionally to the cost of the tokens ...",
      "groups": [
        {
          "name": "Gemini Models",
          "description": "Models within this group: Gemini Neon, Gemini Carbon, Gemini Helium, Gemini Hydrogen, Orchestrator (Neon), Orchestrator (Carbon)",
          "buckets": [
            { "id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.9696, "reset_time": "2027-01-02T08:57:17Z" },
            { "id": "gemini-5h", "window": "5h", "remaining_fraction": 0.8854, "reset_time": "2026-12-26T13:57:17Z" }
          ]
        },
        {
          "name": "Claude and GPT models",
          "description": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
          "buckets": [
            { "id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.5957, "reset_time": "2027-01-02T08:48:16Z" },
            { "id": "3p-5h", "window": "5h", "remaining_fraction": 0.1913, "reset_time": "2026-12-26T13:48:16Z" }
          ]
        }
      ]
    }
  }
}
```

解析规则：

- 按 `bucket.window`（`weekly` / `5h`）区分窗口，不依赖 `id` 或显示名；`remaining_fraction` 乘 100 得剩余百分比；`reset_time` 是 UTC ISO 时间
- 分组用 `bucket.id` 前缀识别（`gemini-*` → Gemini 组，`3p-*` → Claude/GPT 组）。遇到未知分组时照样显示，不报错
- 实测发现：周窗口从当周第一次使用开始计时（Gemini 周窗口起点 08:57Z，正好是当天第一次用 Gemini 的时间），不是固定在某一天重置
- 官方说明额度"按 token 成本扣除"：缓存命中和便宜的模型扣得少。所以同一个池子里"1% ≈ 多少 token"会随模型组合变化

调用方式：

- 先在 `PATH` 里找 `agy`，找不到再找 `%LOCALAPPDATA%\agy\bin\agy.exe`
- `subprocess.run([...,"usage","--json"], timeout=20, creationflags=CREATE_NO_WINDOW)`，在后台线程里运行
- 轮询间隔 60 秒，和 Codex 一致。`agy usage` 只查状态、不跑模型：实测返回里 `num_turns` 和各项 token 都是 0，官方文档也说明它不发起模型调用，所以不消耗额度。连续失败时把间隔逐步放宽到 5 分钟，成功后恢复
- 用 API Key 登录时 `agy usage` 不可用（官方文档说明），这种情况按"未登录"处理

### 2.3 Antigravity token 与速度：本地 `transcript.jsonl`

路径：`~/.gemini/antigravity/brain/<会话ID>/.system_generated/logs/transcript.jsonl`。每条 `type == "PLANNER_RESPONSE"` 的记录都有：

`model`（如 `gemini-4-carbon-high`、`claude-opus-5-5-high`）、`input_tokens`、`cache_read_tokens`、`output_tokens`、`created_at`

- 模型归组：`gemini-*` → Gemini 组；`claude-*`、`gpt-*` → Claude/GPT 组
- 解析方式和 `tokens.py` 一样：按文件的修改时间和大小做增量缓存，只读有变化的文件
- 已知限制，需要在界面和代码里说明：
  - 这个格式没有官方文档，升级后可能变化。解析失败时只隐藏 token 相关数字，不影响额度显示
  - tok/s 用相邻两步 `created_at` 的时间差估算，这段时间里包含读取输入和思考，结果只是大概值
  - 没有单独的思考 token 字段
  - 只统计 Antigravity 桌面软件的会话，不统计 CLI（用户只用桌面软件）。额度本身是账号级的，桌面软件、CLI、IDE 插件共用：实测桌面软件里用掉的 Claude 5 小时额度，`agy usage` 里同步可见

### 2.4 "1% ≈ 多少 token" 的校准

`transcript.jsonl` 里没有当时的已用百分比，所以要和 `agy usage` 的轮询记录对齐：同一个周窗口里，取两次快照之间已用百分比的增量，和这段时间内该组的 token 增量相除。至少走过 1 个百分点才出数，之前显示"校准中"。

口径（已确认）：本次会话实测 1480 万 token 里，**92% 是缓存读取**。"1% ≈ token"显示含缓存的总量，同时标出缓存占比；"剩余等价 token"用最近若干个 1% 的中位数来算。

## 3. 数据模型

```python
@dataclass(frozen=True)
class PoolSnapshot:
    pool_id: str            # "codex" | "gemini" | "claude"
    label: str
    weekly: Optional[RateWindow]
    five_hour: Optional[RateWindow]
    fetched_at: float
    error: Optional[str] = None
```

- `RateWindow` 沿用 `usage.py` 现有定义
- `history.jsonl` 每行新增 `"pool"` 字段；读到旧数据时缺这个字段一律当作 `codex`，保证向后兼容
- `forecast.py` 不改算法，按池子分别传入各自的历史快照

## 4. 计算规则

- 还能撑几天："每天都用"和"只在工作日用"两种口径都直接调用 `forecast.py`，不用原型里的 `× 5/7` 近似公式
- 状态：5 小时剩余低于 20% 记为"5 小时暂停"；按每天都用的速度撑不到重置，记为"撑不到重置"；其余为正常
- 小窗只显示一个池子，按顺序挑：处于"5 小时暂停"的 → 撑不到重置、且差得最多的 → 本周剩余最少的
- 换池建议只写"可先用 X"或"可多用 X"，不写具体数字
- 数据过期：某个来源超过 3 个轮询周期没有成功读取，就标记为过期，显示上次成功读到的数据，并写明原因

## 5. 界面

### 5.1 信息结构（三种风格共用）

- 小窗：最紧那个池子的图标、关键数字和一句状态；鼠标移上去时，最右侧出现置顶图钉
- 展开面板：顶部是结论和建议，中间是三行池子，底部是更新时间
- 每行：图标、名称、本周 %；"可撑 X 天 · 重置 Y 天"、"剩 ≈ N 万"；"5h %"、"模型名 tok/s"
- 点某一行展开详情：1% 换算的趋势折线（中位数虚线）、两种口径的续航、缓存命中率、本周输入和输出 token
- 右键菜单：立即刷新、打开用量页、外观（三选一）、窗口置顶、收起到托盘、退出。托盘菜单同步增加"外观"
- 第三个池子显示为"Claude Opus"，配 Claude 图标；详情里注明"与同组其他模型共用额度"

### 5.2 代码结构

- 新增 `themes/` 目录：一个 `Theme` 接口，加三个实现（`DarkGlass`、`ClearGlass`、`Instrument`），只负责绘制，数据和状态统一由同一个视图模型提供
- 小窗、弹出面板、右键菜单、托盘菜单都从当前主题取样式；切换主题时这几处一起重绘

### 5.3 Windows 上的玻璃效果

- 深色玻璃：不做实时模糊，底色不透明度约 0.9，加渐变、边缘高光和 `QPainterPath` 28px 圆角。这是最稳的实现，作为默认风格
- 透明玻璃：Windows 11 自带的 Acrylic 磨砂效果只能用系统默认的约 8px 圆角，不适合。先写一个几十行的小样，验证"读取壁纸 → 裁出窗口背后那块 → 高斯模糊 → 按 28px 圆角裁切"这条路；要同时测试多显示器、壁纸填充方式和壁纸轮播。如果效果不行，透明玻璃就降级为"更透明的深色玻璃"
- 精密仪器：不透明的浅色面板，没有这个风险

## 6. 错误处理

| 情况 | 表现 |
| --- | --- |
| 找不到 `agy` | 两个 Antigravity 池子显示"未安装 agy"，Codex 正常 |
| 未登录 / 用 API Key 登录 | 显示"未登录"，提示在终端运行 `agy login` |
| 超时、返回非 0、JSON 解析失败 | 保留上次数据并标记为过期，底部显示错误原因 |
| `transcript.jsonl` 解析失败 | 只隐藏 token 和速度，额度照常显示 |

## 7. 测试

- `agy` 解析：用本次真实输出做测试样例（不含账号信息），另加缺字段、未知分组、`status` 非成功等情况
- 模型归组、`transcript.jsonl` 增量解析、两步时间差算 tok/s
- 1% 校准：合成快照序列加 token 序列，覆盖跨周重置
- 历史兼容：旧格式（没有 `pool` 字段）的 `history.jsonl` 能被正确读成 Codex
- 状态和选池规则
- 现有 41 个单测全部继续通过；运行方式不变：`.venv\Scripts\python.exe -m unittest discover -s tests -v`

## 8. 实施顺序

1. `agy.py`：调用和解析，加测试
2. `history.py` 按池子分开记录，`forecast.py` 按池子调用
3. Antigravity 的 token 和速度统计，以及 1% 校准
4. 主题接口，先完成深色玻璃，替换现有界面
5. 精密仪器风格
6. 透明玻璃的模糊小样 → 决定实现方式
7. 右键菜单、托盘菜单、图钉悬停显示

## 9. 已确认的决定（2026-12-26）

1. 第三个池子叫"Claude Opus"
2. `agy usage` 每 60 秒查一次（不消耗额度）
3. "1% ≈ token"含缓存，同时标出缓存占比
4. 只统计桌面软件的会话，不统计 CLI
5. 小窗上的置顶图钉改为鼠标移上去时才显示，右键菜单保留"窗口置顶"
