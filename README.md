# StellaSora Gacha Analyzer（星塔旅人抽卡分析仪）`v1.1.0`

> 面向《星塔旅人》（Stella Sora）玩家的开源、纯本地离线、基于视觉 OCR 识别的桌面抽卡记录采集、双轨保底统计与欧非智能评估工具。  
> An open-source, 100% offline, local visual-OCR gacha history analyzer & statistical luck evaluator for *Stella Sora* (《星塔旅人》).

---

## 核心特性 / Key Features

- **纯本地离线视觉 OCR 采集（零抓包 · 零读内存 · 零反作弊风险）**：
  - 基于本地 **RapidOCR（ONNX）** + 分辨率无关表头自适应标定 + 图形金星宽度与暖色底纹视觉判星 + 红色 `UP` 角标识别；
  - 内置 **多视角归一化 + 核心词干匹配 + 视觉形近等价组 + CTC 叠字折叠纠错引擎**，全量 157 条旅人/秘纹在 14px 模糊压缩压测下 100% 精准识别，彻底解决 PP-OCRv4 生僻缺字（`嘭`、`菈`、`♥`）与装饰符号变异难题；
  - 支持四种采集方式：**手动翻页监听（免管理员，后台异步抓拍）**、**全自动翻页连扫（支持丢击复检补点、跳页自动 `<` 回退自愈、Esc / 移鼠 / 失焦三重熔断）**、**单页识别** 与 **拖入本地游戏截图或 SSGF JSON 存档**，采集页内置可折叠 **分步使用指导**；
  - 针对游戏记录仅精确到分钟的特性，内置 **SQLite 分钟级原子窗口归并与边界重叠去重引擎**，分段扫描零重复、全量重扫自动对齐，且永久保留超过 6 个月的历史存档。
- **全量旅人与秘纹头像联动 + 星辉桌面端**：
  - 内置全量 **147 张高清旅人与秘纹官方图标**（43 名旅人 + 104 张秘纹，对应 157 条全量词典），深度融入 **战报分享图、五星出金时间线、卡池分析五星持有汇总墙、历史记录表**，并在设置页支持一键导入 `.zip` 自定义图标包覆盖；
  - 基于 `PySide6` + `PySide6-Fluent-Widgets` 与自定义 `QPainter` 星辉极光组件，提供深色 / 浅色 / 跟随系统主题、6 大精简页面与 **全局等比例缩放（75% ~ 200%）**。
- **双轨保底精准追踪、持有汇总与离线抽数规划**：
  - 原生适配《星塔旅人》卡池规则（5★ `2.0%` / 4★ `8.0%` / 3★ `90.0%`），独立追踪 **旅人限时 160 跨池共享硬保底**（歪常驻不清零）与 **120 当期单池直领井**，以及 **秘纹限时 120 保底** 与 **新手 30 抽保底**；
  - 卡池分析页提供 **五星持有汇总墙（圆形头像 + 抽取次数 + 均抽）** 与可折叠 **离线抽数 / 保底规划器**（输入青辉石与招募券，结合真实已垫保底秒算缺口与出目标 UP 概率）。
- **统计学欧非智能评估 & 头像版高清战报长图**：
  - NumPy 向量化 **50,000 次蒙特卡洛模拟** + 泊松二项分布 + 贝叶斯小样本平滑（$N_0=60$），输出综合评分、超越全服百分比、四维血统雷达图、EX~D 六档评级与保底规划建议；
  - 纯 Pillow + 2x 超采样抗锯齿生成 **星夜玻璃 Bento 头像版高清 PNG 战报长图**（支持内嵌游戏图标、实时预览、**一键复制到剪贴板** 与 **「隐藏 UID」** 隐私开关）。
- **多账号 SQLite 本地持久化、历史批量处理与数据闭环**：
  - 历史记录页支持 **复选框多选 / 全选 / 反选 / Ctrl+Shift 多选**、**批量修改（卡池/UP/星级/类型）**、**双击单条编辑（含 157 条图鉴联想补全）**、**来源与「仅未收录」异常筛选** 以及 **原子一步撤销**；
  - 设置页提供完整的数据迁移与保护闭环：**SSGF JSON 导入/导出**、**Excel UTF-8-BOM CSV 导出**、**SQLite 在线热备份** 与 **带完整性校验和恢复前自动留存副本的安全恢复**。

---

## 快速开始 / Quick Start

### 方式一：源码运行（推荐 Python 3.11，Windows 10/11）

```powershell
# 1. 创建并激活 Python 3.11 虚拟环境
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装桌面端与离线 OCR 依赖
pip install -e ".[ui,ocr]"

# 3. 双击根目录原生星辉启动器 launch.exe 无黑窗启动，或命令行运行：
.\.venv\Scripts\python.exe -P -s -m stella_gacha
```

> **关于原生启动器 `launch.exe`**：由开源源码 `scripts/launcher/Launcher.cs` 经 Windows 内置 .NET 编译器编译而成（内嵌星辉图标、无黑窗、带 `-P -s` 安全隔离与 UNC 拦截），如需重新编译可执行 `.\.venv\Scripts\python.exe scripts/build_launcher.py`。

> **实机视觉采集提示**：
> 1. 在游戏中以「窗口化」或「无边框窗口」打开 **招募记录** 界面；
> 2. 无需管理员权限可直接点 **「手动翻页监听」**，在游戏里连点下一页自动抓拍，翻完按 `Esc` 或点 **「完成入库」**；
> 3. 若需 **「自动翻页」**（国服 `xtlr.exe` 默认以管理员运行，Windows UIPI 会拦截普通权限点击），请先点 **「管理员重启」** 授权后再开始全自动连扫。

### 方式二：打包 Windows 安装程序（Setup.exe）与便携包

```powershell
pip install -e ".[ui,ocr,build]"
.\.venv\Scripts\python.exe scripts/build_exe.py --require-installer
```

本机需安装 [Inno Setup 6](https://jrsoftware.org/isinfo.php)（`winget install JRSoftware.InnoSetup`），脚本将自动在 `dist/` 目录输出：
- `StellaSora-Gacha-Analyzer-v1.1.0-Setup.exe`：标准 Windows 图形化安装向导（支持中文界面、开始菜单与桌面快捷方式、干净卸载，免配 Python 环境，内嵌离线 RapidOCR 引擎与全量 147 张旅人/秘纹头像）；
- `StellaSora-Gacha-Analyzer-v1.1.0-win64.zip`：解压即用的绿色便携包；
- `SHA256SUMS.txt`：发布产物 SHA256 校验和清单。

---

## 安全与隐私架构 / Security & Privacy

1. **零网络外联与零侵入采集**：不发起任何外部 HTTP 请求、不启动系统代理、不安装根证书、不读取或注入游戏进程内存；Win32 进程探测仅使用只读权限 `_PROCESS_QUERY_LIMITED_INFORMATION (0x1000)`，自动点击前复核前景窗口并排除浏览器/编辑器/终端误匹配。
2. **输入与文件系统边界防护**：
   - 批量截图 OCR 强制限制单批文件数（300 张）、单文件大小（32 MB）与像素上限（3600 万像素），防范图像解压炸弹 OOM；
   - UAC 重启锚定受信任目录并启用 Python `-P -s` 安全路径隔离；SQLite 只读 URI 采用标准 `Path.as_uri()` 编码；
   - 全链路拦截 UNC 网络路径与符号链接，CSV 导出中和前导空白/换行/公式注入字符，配置文件限制 16 MB 上限。
3. **本地访问控制与隐私保护**：用户数据目录、SQLite 数据库与备份导出文件在 Windows 下通过原生 `win32security` API 设置仅当前用户与 `SYSTEM` 可访问的受保护 DACL（零 `subprocess` 调用），实时日志自动脱敏 UID，分享战报支持一键隐藏 UID。

---

## 本地测试与质量门禁 / Development & Verification

```powershell
pip install -e ".[ui,ocr,ui-test,dev]"
.\.venv\Scripts\ruff.exe check src tests scripts
.\.venv\Scripts\mypy.exe src
.\.venv\Scripts\pytest.exe -v
```

---

## 免责声明与开源协议 / Disclaimer & License

本项目为开源玩家社区本地辅助分析工具，与《星塔旅人》官方及悠星网络（Yostar）无任何隶属关系。  
基于 [MIT License](LICENSE) 开源，欢迎通过 Issue 与 PR 共同完善卡池与词典数据（详见 [CONTRIBUTING.md](CONTRIBUTING.md)）。
