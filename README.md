# Skyglide V0.2

低延迟、可验证的 Windows AI 桌面操控引擎（Python 3.11+）。

V0.2 彻底告别传统“截屏 → 盲猜长脚本 → 一口气跑完”的回合制模式，采用 **“主线原子拆解 · 单步闭环 · 边做边验 · 双层缓存 · 局部增量视觉”** 架构。

## 核心特性

1. **主线原子拆解与纠偏（`core/planner.py`）**
   - 任务启动时调用一次 Planner，将自然语言目标拆解为有序的原子步骤 `[S1..SN]`（末尾强制追加 `verify` 全屏验收）。
   - 本地 `TaskPlan` 状态机掌握完成权（`pending / active / recovering / done / failed`），绝不允许 LLM 跳过未完成步骤提前退出。
   - 任何一步画面无变化或语义验收未通过时，就地进入纠偏微循环，避免带着错误继续盲点。
2. **双层本地缓存与真实窗口感知（`core/cache.py`）**
   - **应用启动缓存**：记住常用应用启动动作；启动前先用 Win32 `EnumWindows` 检查目标软件是否已打开（如 `powerpnt.exe`、`notepad.exe`），已打开直接前置到最前，跳过重复启动与慢速视觉验收。
   - **UI 控件坐标缓存**：按 `(process_name, screen_w, screen_h, control_key)` 持久化到 `.cache/skyglide_cache.json`（仅存元数据，不存截图和密钥）；验证无变化时立刻自动淘汰。
3. **DXGI 极速抓屏 + ROI 变化区域裁剪（`core/screen.py`）**
   - 使用 `dxcam` 抓屏 + 降采样灰度帧间差分防抖（变化后稳定 `250ms` 立即采样，最大超时 `1.2s`）。
   - 变化面积 **`< 35%`** 时自动裁剪带边距的 ROI 局部 JPEG 用于语义验收，大幅减少 Token 与编码耗时；大变化或首帧自动使用全屏。
4. **Win32 原生输入、平滑指针与穿透式虚拟鼠标（`core/executor.py`、`core/overlay.py`）**
   - 启动时启用 `SetProcessDpiAwareness(2)`，统一 `0~1000` 归一化坐标映射到真实物理分辨率。
   - 支持 `click` / `double_click` / `right_click` / `drag` / `type`（剪贴板 + `lctrl+v` 硬件扫描码）/ `key` / `hotkey` / `scroll`。
   - 鼠标移动采用 cubic ease-out 平滑滑动；虚拟指针覆盖层为高对比度青色箭头 + 点击波纹，完全穿透点击，并通过 `WDA_EXCLUDEFROMCAPTURE` 对 `dxcam` 抓屏隐身。
5. **Skydive 风格极简悬浮窗（`core/hud.py`）**
   - `python main.py --ui` 启动 `560×56` 置顶胶囊窗口（可拖动、对抓屏隐身），实时显示主线进度、耗时、缓存命中与纠偏状态，支持一键切换极速/精准模式、展开日志抽屉、急停与关闭。
   - 任务结束后常驻显示 `✓ 已完成`，不退出窗口。
6. **物理急停与完整调试日志（`core/safety.py`、`core/logger.py`）**
   - 后台守护线程监听全局键盘：**`0.5s` 内连按两次 `Esc`** 立刻触发全局 `STOP_EVENT` 中断会话。
   - 每次运行自动将带毫秒时间戳的完整日志实时写入 `logs/skyglide_YYYYMMDD_HHMMSS.log`。

## 目录结构

```text
Skyglide/
├── main.py              # CLI / --ui 入口与汇总统计
├── requirements.txt     # Python 依赖
├── README.md
└── core/
    ├── __init__.py
    ├── planner.py       # 主线原子拆解与 TaskPlan 状态机
    ├── cache.py         # 双层本地缓存 + Win32 前景/窗口前置
    ├── screen.py        # FastScreen（DXGI 抓屏、防抖、ROI 裁剪）
    ├── executor.py      # Win32 SendInput 注入、平滑滑动与拖拽
    ├── overlay.py       # 穿透式高对比度虚拟指针与点击波纹
    ├── hud.py           # Skydive 风格置顶悬浮窗（--ui）
    ├── safety.py        # 全局双击 Esc 急停监听
    ├── logger.py        # 控制台 + logs/ 文件实时日志
    └── agent.py         # V0.2 主线单步闭环调度器
```

## 安装与环境配置

```powershell
# 1. 安装依赖（建议使用虚拟环境）
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. 设置 Gemini API Key
$env:GEMINI_API_KEY="你的_GEMINI_API_KEY"
```

## 运行方式

```powershell
# 推荐：启动置顶悬浮窗（含虚拟指针与实时状态）
python main.py --ui

# CLI 直接传入目标
python main.py "打开记事本并输入 Hello Skyglide"

# CLI 交互式输入目标
python main.py

# 切换模型与通道
python main.py "打开ppt软件，新建空白ppt" --model gemini-4-hydrogen --transport interactions
python main.py "打开记事本并输入 Hello Skyglide" --model gemini-4-live --transport live
```

### 常用参数

| 参数 | 说明 |
|---|---|
| `--ui` | 启动置顶悬浮输入与状态窗口 |
| `--model` | 指定模型（默认 `gemini-4-hydrogen`，可用环境变量 `SKYGLIDE_MODEL` 覆盖） |
| `--transport` | 通信通道：`auto`（默认）/ `interactions` / `live` |
| `--max-steps` | 最大执行轮次（默认 `35`） |
| `--action-delay` | 动作间隔毫秒数（默认 `90`） |
| `--no-cursor` | 关闭透明虚拟鼠标覆盖层 |
| `--quiet` | 减少控制台日志输出 |

运行过程中，随时在 **`0.5s` 内连按两次 `Esc`**（或点击悬浮窗的 **`■`**）即可触发急停中断。

## 模型通道说明

- **`gemini-4-hydrogen`（默认，`interactions` 通道）**：空间定位与复杂多步验收更准，支持 `Function calling` 与 `thinking_level="low"`；不支持 Live API WebSocket（`BidiGenerateContent`）。
- **`gemini-4-live`（`live` 通道）**：原生 WebSocket 长连接，响应极快（通常 `1~2s` / 轮），仅支持 `AUDIO` 输出模态（本地自动丢弃音频字节，只响应工具调用）。
- 在 `--ui` 悬浮窗中可点击 **`⚡ / 🎯`** 图标一键切换两种模式。
