# 贡献指南 / Contributing Guide

欢迎为 **StellaSora Gacha Analyzer（星塔旅人抽卡分析仪）** 贡献代码、卡池数据、词典映射或界面优化！

---

## 一、 零代码贡献：补充新卡池与旅人/秘纹词典（最欢迎！）

本项目将所有游戏静态数据与核心代码完全解耦，你可以直接修改 `configs/` 目录下的 JSON 并提交 PR：

1. **新增限定卡池** → 编辑 `configs/banners.json`
   - 保持 `banner_id` 全局唯一（推荐命名：`YYYYMMDD_<英文名>_trekker` 或 `_disc`）；
   - 时间格式严格为 `YYYY-MM-DD HH:MM:SS` 且满足 `start_at <= end_at`；
   - `rate_up_5star` 填写当期 UP 的标准简体中文名（需与 `configs/items.json` 一致）。
2. **新增旅人或秘纹** → 编辑 `configs/items.json`
   - 保持 `id` 全局唯一（前缀 `tk_` 表示旅人，`dc_` 表示秘纹）；
   - 建议在 `aliases` 中补充繁体中文名与英文官方译名，方便多区服自动归并。
3. **适配实机接口 / 新区服缓存路径** → 编辑 `configs/api_profile.json`
   - `allowed_hosts` 仅接受官方域名或子域名通配符（禁止 `*` 或裸 IP）；
   - `url_pattern` 与 `game_path_regex` 不得包含会导致 ReDoS 的嵌套量词，且长度 `<= 256`。

修改任意配置文件后，请务必运行配置校验测试确认通过：

```powershell
.\.venv\Scripts\pytest.exe tests/test_config_and_db.py tests/test_security.py
```

---

## 二、 代码开发与提交流程

### 1. 搭建本地开发环境

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[ui,ui-test,dev]"
```

### 2. 提交 PR 前必跑本地门禁

```powershell
ruff check src tests
mypy src
pytest -v
```

### 3. 安全红线（PR 审查强制要求）

- 禁止引入 `eval`、`exec`、`subprocess`、`pickle`、`yaml.load` 等高危原语；
- 禁止向外部第三方服务器上传任何用户抽卡记录、UID 或鉴权凭据；
- 禁止持久化保存 `authkey`/`token` 明文，禁止放松 HTTPS 强制与 `allowed_hosts` 主机白名单；
- 所有外部来源文本进入 Qt 展示控件时必须采用 `Qt.TextFormat.PlainText` 或 `html.escape`。

### 4. Commit 规范建议

推荐使用 Conventional Commits（双语或简明中文均可）：
- `feat(analytics): 新增复刻卡池统计支持 / support rerun banner tracking`
- `data(banners): 补充 2026-03 新旅人卡池配置 / add March 2026 trekker banner`
- `fix(security): 收紧重定向同源校验 / tighten same-origin redirect validation`
