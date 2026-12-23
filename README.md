# Skyglide V0.1

超低延迟 Windows 桌面操控引擎原型（Python 3.11+），围绕以下 5 个核心设计构建：

1. **纯文本模态 Gemini Live API**：`client.aio.live.connect` + `response_modalities=["TEXT"]`（WebSocket 长连接，默认 `v1beta`）。
2. **动作批处理（Action Batching）**：单工具 `execute_actions(actions, done)`，连续动作按 `30~50ms` 间隔连发，减少网络往返。
3. **DXGI 极速抓屏 + 动态画面防抖**：`dxcam` 抓屏 + 降采样帧间差分（变化后稳定 `150ms` 立即采样，最大超时 `1.2s`）+ 等比缩放最大宽度 `1280px` / JPEG 质量 `75`。
4. **Win32 原生输入与 DPI 精准映射**：启动时调用 `SetProcessDpiAwareness(2)`，统一 `0~1000` 归一化坐标换算到真实物理分辨率，`type` 一律走剪贴板 + `Ctrl+V` 瞬间粘贴。
5. **物理急停**：后台守护线程监听全局键盘，`0.5s` 内连按两次 `Esc` 立刻触发全局 `STOP_EVENT` 并中断会话。

## 目录结构

```text
Skyglide/
├── main.py              # CLI 入口与每轮耗时统计
├── requirements.txt     # Python 依赖
├── README.md
└── core/
    ├── __init__.py
    ├── screen.py        # FastScreen（DXGI 抓屏、动态防抖、JPEG 压缩）
    ├── executor.py      # Win32 SendInput 原生注入、DPI 映射、批处理执行
    ├── safety.py        # 全局双击 Esc 急停监听
    └── agent.py         # Gemini Live API 异步客户端与主闭环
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
# 直接传入目标
python main.py "打开记事本并输入 Hello Skyglide"

# 交互式输入目标
python main.py

# 可选参数（默认使用 gemini-4-live + Live API WebSocket 长连接）
python main.py "打开计算器计算 123*456" --action-delay 40 --max-steps 20

# 如需切换回 Interactions API（如 gemini-4-hydrogen）
python main.py "打开记事本并输入 Hello Skyglide" --model gemini-4-hydrogen --transport interactions
```

运行过程中，随时在 **`0.5s` 内连按两次 `Esc`** 即可触发急停中断。

## 模型兼容性提示

> **重要**：默认模型按要求设为 `gemini-4-hydrogen`。根据官方 Gemini API 文档：
> - `gemini-4-hydrogen` 当前支持 `Computer use` / `Function calling` / 隐式上下文缓存，但 **不支持 Live API（`BidiGenerateContent` WebSocket）**。
> - 如果连接时服务端返回不支持 Live API 的错误，可通过 `--model` 或 `SKYGLIDE_MODEL` 环境变量切换到支持 Live API 的模型（如 `gemini-4-live`），或在后续 V0.2 中为 `gemini-4-hydrogen` 增加 Interactions API / `generate_content` 通道适配器。
