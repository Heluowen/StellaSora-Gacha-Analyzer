# StellaSora Gacha Analyzer（星塔旅人抽卡分析仪）

> 面向《星塔旅人》（Stella Sora）玩家的开源、纯本地化、Python 驱动的高颜值桌面抽卡记录采集、多卡池统计与欧非智能评估工具。  
> An open-source, local-first, Python-powered gacha history analyzer & statistical luck evaluator for *Stella Sora* (《星塔旅人》).

---

## 核心特性 / Key Features

- **星辉暗夜 & 晴空晨星双主题原生桌面端**：基于 `PySide6` + `PySide6-Fluent-Widgets` 与自定义 `QPainter` 星辉极光组件，内置 6 大页面（总览仪表盘、卡池深度分析、抽卡采集中心、欧非鉴定报告、历史明细校对、规则与设置），支持侧边栏一键切换明暗主题。
- **双轨保底精准追踪**：原生适配《星塔旅人》公测默认规则（5★ `2.0%` / 4★ `8.0%` / 3★ `90.0%`），独立计算 **旅人限时 160 跨池共享硬保底**（歪常驻不清零）与 **120 当期单池直领井**，以及 **秘纹限时 120 保底** 与 **新手 30 抽保底**；全部规则配置化，可在设置页自定义并随时一键恢复默认。
- **统计学欧非智能量化引擎**：基于 NumPy 向量化 **50,000 次蒙特卡洛模拟** + 精确泊松二项分布（自动排除硬保底必得 UP）+ 小样本贝叶斯置信平滑（$N_0=60$），输出综合评分、超越全服理论玩家百分比、四维血统雷达图、EX~D 六档血统称号与离线规划建议。
- **星辉高清 PNG 战报长图**：纯 Pillow + 2x 超采样抗锯齿渲染，软件内可先实时预览再导出，并内置 **「战报隐藏 UID」** 隐私保护开关。
- **本地缓存明文提取 + HTTP 分页采集 + 开放格式互通**：
  - 流式只读扫描游戏本地 WebView/日志缓存提取最新 HTTPS 链接，支持 `end_id`/`page` 双分页模式、礼貌限流退避与命中本地历史锚点提前早停；
  - 支持开放标准 **SSGF v1 JSON** 与 Excel 双击无乱码的 **UTF-8-BOM CSV** 异步后台导入导出；
  - SQLite 本地持久化（`RLock` 线程安全 + 多账号/多区服管理 + `remote_id` 与 SHA256 指纹双重幂等去重）。

---

## 项目进度

- [x] **Phase 1**：Python 3.11 工程骨架、配置化卡池规则与接口模板、Pydantic 数据模型与 SQLite 本地持久化层
- [x] **Phase 2**：双轨保底统计引擎、NumPy 蒙特卡洛欧非智能评估引擎与高清星辉 PNG 战报长图
- [x] **Phase 3**：本地缓存流式明文提取、HTTP 分页采集与 SSGF JSON / Excel CSV 无损导入导出
- [x] **Phase 4**：PySide6 + Fluent Widgets 星辉视觉桌面客户端（6 大页面、主题同步图表、战报预览弹窗）
- [x] **Phase 5**：S1–S12 + R1–R5 全量安全加固、带哈希依赖锁、PyInstaller 打包脚本与 GitHub Actions CI/Release 流水线

---

## 快速开始 / Quick Start

### 方式一：源码一键运行（推荐 Python 3.11）

```powershell
# 1. 创建并激活 Python 3.11 虚拟环境
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装桌面版全部依赖（或使用带哈希校验的锁定文件安装）
pip install -e ".[ui,ui-test,dev]"
# 严格校验哈希安装依赖：
# pip install --require-hashes -r requirements.lock && pip install --no-deps -e .

# 3. 启动桌面应用（双击根目录 launch.vbs 全程零黑窗，或通过下方命令行启动）
.\.venv\Scripts\python.exe -m stella_gacha
```

首次启动可直接点击首页右上角 **「示例数据」** 按钮导入内置 40 抽样例档案，立刻体验双轨保底、图表与战报长图导出。

### 方式二：自行打包 Windows 便携版 EXE

```powershell
pip install -e ".[ui,build]"
.\.venv\Scripts\python.exe scripts/build_exe.py
```

打包产物（`.zip` 便携包与 `SHA256SUMS.txt`）输出在 `dist/` 目录；如需单文件 EXE 可追加 `--onefile` 参数。

---

## 实机接口配置指南（`configs/api_profile.json`）

不同区服或版本更新若调整了本地缓存路径或抽卡历史接口字段，**无需修改 Python 源码**，直接前往软件 **「规则与设置」→「缓存与 HTTP 接口适配配置」**（或编辑 `configs/api_profile.json`）即可热适配：

- `cache_discovery`：配置游戏 `Player.log` 路径与相对缓存路径 `webCaches/*/Cache/Cache_Data/data_2`；
- `url_extraction.allowed_hosts`：配置允许请求的官方域名白名单（默认仅放行 Yostar / StellaSora 官方域名）；
- `pagination`：配置分页模式（`end_id` 或 `page`）、卡池编号映射 `pool_code_map` 与限流间隔；
- `response_mapping`：配置 JSON 列表路径（如 `data.list`）及各字段键名。

---

## 安全与隐私架构说明 / Security & Privacy

1. **严格主机白名单与强制 HTTPS**：默认仅接受 `https://` 且命中 `allowed_hosts` 的官方域名，拒绝 `http://` 明文传输、泛通配符与裸 IP，防止 `authkey` 外泄或被中间人窃取。
2. **严格重定向保护与敏感头限制**：默认禁用跨源自动重定向，仅允许同源且命中白名单的 HTTPS 重定向（上限 3 跳），并禁止在配置中附加 `Authorization`/`Cookie`/`X-API-Key` 等敏感头。
   > **行为说明**：若服务端在游戏维护或授权失效时将请求 302 重定向至无鉴权参数的 `/login` 或维护公告页，工具会出于安全策略主动中止跟随，并提示确认游戏状态后重新打开「招募记录」刷新链接。
3. **鉴权参数设计取舍**：`normalize_and_validate_url` 默认要求鉴权参数存在于 URL `query` 查询串中（配合 `allowed_hosts` 降低误匹配风险）；同时 `mask_sensitive_url` 会对 URL 的 `path`、`query` 与 `fragment` 进行全段打码脱敏。
4. **流式解析与 Windows/POSIX 访问控制**：缓存默认采用 1 MB 滑窗流式直读不落盘（单文件上限 128 MB），仅在文件排他锁冲突时落盘至私密临时目录并在解析后覆写清零删除；敏感本地目录/数据库/备份文件在 POSIX 下设置 `0o700/0o600`，在 Windows 下通过原生 Win32 API（`win32security`，零 `subprocess` 调用）设置仅当前用户 + `SYSTEM` 可访问的受保护 DACL。
5. **本地明文存储与分享隐私提醒**：本地 SQLite（`data/stella_gacha.db`）及导出的 `.db`/`.json`/`.csv` 文件以明文保存您的抽卡历史（绝不含账号密码或授权 Token），请妥善保管个人备份；公开分享 PNG 战报前可在「欧非鉴定报告」页开启 **「战报隐藏 UID」**。
6. **供应链安全与验证**：仓库提供带 SHA256 哈希的 `requirements.lock`、GitHub Actions 自动门禁（`ruff` + `mypy` + `pytest` + `pip-audit`）以及带 `SHA256SUMS.txt` 与 GitHub Build Provenance Attestation 的 Release 流水线。

---

## 本地测试与质量门禁

```powershell
.\.venv\Scripts\ruff.exe check src tests scripts
.\.venv\Scripts\mypy.exe src
.\.venv\Scripts\pytest.exe -v
```

---

## 免责声明与开源协议

本项目为开源玩家社区辅助分析软件，与《星塔旅人》官方及悠星网络（Yostar）无任何隶属关系。  
基于 [MIT License](LICENSE) 开源，欢迎通过 Issue 与 PR 共同维护卡池与词典数据（详见 [CONTRIBUTING.md](CONTRIBUTING.md)）。
