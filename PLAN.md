# 《星塔旅人》本地抽卡分析与欧非评估工具 —— 实施计划书（v2.1 定稿）

> **项目名称建议**：`StellaSora-Gacha-Analyzer`（星塔旅人抽卡分析仪 / 星塔欧非鉴定仪）  
> **文档状态**：核心选型已全部确认（数据采集已切换为**本地缓存明文提取 + HTTP 接口拉取**），可直接作为编码与验收基准。

---

## 一、 已定稿核心决策摘要

| 决策项 | 最终确定方案 | 说明与考量 |
| :--- | :--- | :--- |
| **开发语言与运行环境** | **Python 3.11**（独立 `.venv` 隔离，兼容 `>=3.11,<3.14`） | 依赖极其精简，摆脱重型视觉/OCR 依赖，打包体积小、启动快 |
| **桌面 UI 框架（方案 A）** | **`PySide6` + `PySide6-Fluent-Widgets`** | Windows 11 原生 Fluent Design 高颜值界面，支持深/浅色主题自适应，打包独立 `.exe` 质感极佳 |
| **数据采集策略** | **主通道：读取本地游戏缓存明文链接 → 分页调用 HTTP 接口**<br>**辅通道：手动粘贴链接拉取 + `SSGF` JSON / CSV 导入导出** | 直接复刻星铁抽卡工具的一键体验，支持官方记录 ID 精准去重与增量早停；缓存路径与接口字段全配置化 |
| **本地持久化方案** | **本地 `SQLite` 数据库** + 多账号管理 + 增量去重 | 所有记录与欧非快照纯离线存于本地 `data/stella_gacha.db`，授权链接仅内存临时使用、不落盘不上传 |
| **默认卡池规则** | **公测默认规则（写入可编辑 `configs/rules.json`）** | 5★ `2.0%`、4★ `8.0%`、3★ `90.0%`；旅人限时 `160` 共享硬保底 + `120` 单池直领井；秘纹限时 `120` 保底 |
| **开源协议与定位** | **MIT License** 开源桌面项目 | 核心逻辑与游戏配置解耦，社区可通过 PR 更新新卡池、词典及接口适配模板 |

---

## 二、 参考项目对标与超越规划

以 [wmlsj/Star_Rail_Analysis](https://github.com/wmlsj/Star_Rail_Analysis) 为参考原型，沿用其最受玩家欢迎的「缓存链接 → HTTP 接口拉取」采集范式，并针对《星塔旅人》及开源桌面端定位进行全面增强：

| 功能模块 | 参考项目（Star_Rail_Analysis） | 本项目（StellaSora Gacha Analyzer） |
| :--- | :--- | :--- |
| **记录采集** | 手动输入/读取米哈游 `authKey` 调 HTTP 接口 | **自动扫描本地游戏缓存提取明文链接（防文件锁拷贝）** + 手动粘贴 URL + `httpx` 限流分页拉取与增量早停 |
| **数据存储** | 前端内存态 + 手动导出 CSV | **SQLite 持久化 + 多账号/多区服切换 + 原生记录 ID / 指纹双重精确去重** |
| **保底追踪** | 单一 90 抽硬保底计数 | **160 抽共享硬保底 + 120 抽当期单池井双轨同步可视化** |
| **图表可视化** | README 规划中的 ECharts | **原生流畅图表（`Matplotlib` Fluent 主题同步）+ 横向出金间隔彩色进度条** |
| **欧非评估** | 仅展示平均出金抽数 | **蒙特卡洛分位数（超越全服 XX%）+ 贝叶斯小样本平滑 + 四维雷达图 + 战报长图导出** |

---

## 三、 总体系统架构与技术栈

### 1. 系统分层架构

```mermaid
flowchart TD
    subgraph UI["表现层：PySide6 + PySide6-Fluent-Widgets"]
        Nav["FluentWindow 侧边栏导航"]
        Dash["总览仪表盘\nKPI卡片 & 160/120双轨保底"]
        Pool["卡池深度分析\n出金序列条 & 图表"]
        Scan["抽卡采集中心\n一键读缓存 / 粘贴URL / 导入导出"]
        Luck["欧非鉴定报告\n四维雷达图 & 战报长图导出"]
        Hist["历史明细与管理\n检索 / 修正 / 备份"]
        Conf["规则与系统设置\n多账号 / rules.json / api_profile"]
    end

    subgraph Core["核心业务层（纯 Python，与 UI 严格解耦）"]
        BaseCol["BaseCollector 采集接口"]
        CacheExt["CacheUrlExtractor\n(本地缓存/日志只读扫描 + 正则提取)"]
        HttpCol["HttpGachaCollector\n(httpx 分页拉取 + 限流重试 + 增量早停)"]
        FileCol["FileIOAdapter\n(SSGF JSON / CSV 导入导出)"]
        Dedup["原生ID优先 + 指纹兜底去重引擎"]
        Stats["双轨保底与多卡池统计引擎"]
        LuckEng["LuckEngine 欧非量化引擎\n(NumPy 蒙特卡洛 + 贝叶斯平滑)"]
        Card["ShareCardRenderer\n(Pillow PNG 战报长图)"]
    end

    subgraph Data["本地数据与外部配置层"]
        DB[("SQLite 本地库\ndata/stella_gacha.db")]
        ApiCfg["configs/api_profile.json\n缓存路径 / URL正则 / 字段映射"]
        Rules["configs/rules.json\n概率与保底规则"]
        Banners["configs/banners.json\n历期卡池与UP表"]
        Items["configs/items.json\n旅人/秘纹全量词典"]
    end

    Nav --> Dash & Pool & Scan & Luck & Hist & Conf
    Scan --> BaseCol
    BaseCol --> CacheExt & HttpCol & FileCol
    CacheExt --> HttpCol
    HttpCol & FileCol --> Dedup --> DB
    ApiCfg --> CacheExt & HttpCol
    Rules & Banners & Items --> HttpCol & Stats & LuckEng
    DB --> Stats & LuckEng
    Stats --> Dash & Pool
    LuckEng --> Luck & Card
    DB --> Hist
```

### 2. 核心依赖清单（`pyproject.toml`）

| 类别 | 依赖包 | 核心职责 |
| :--- | :--- | :--- |
| **桌面 UI** | `PySide6`, `PySide6-Fluent-Widgets` | 原生 Win11 Fluent 窗口、导航、表格、主题、弹窗与信息条 |
| **HTTP 采集** | `httpx>=0.27` | 现代同步/异步 HTTP 客户端，支持超时控制、重试、限流与 `MockTransport` 单元测试 |
| **图表与长图** | `matplotlib`, `Pillow` | 高 DPI 主题自适应饼图/柱状图/雷达图/折线图；一键渲染 PNG 战报长图 |
| **数据与统计** | `pydantic>=2.6`, `numpy` | 严格数据模型校验；向量化 50,000 次蒙特卡洛概率模拟（毫秒级） |
| **开发与打包** | `pytest`, `pytest-qt`, `ruff`, `mypy`, `pyinstaller` | 单元与 UI 冒烟测试、代码风格与静态类型检查、轻量 Windows `.exe` 打包 |

---

## 四、 默认卡池规则与接口配置化设计（`configs/`）

所有游戏静态数值、词典以及 HTTP 缓存采集参数完全外置，实现“改配置即可适配新卡池或接口调整”。

### 1. 默认规则配置（`configs/rules.json`）

```json
{
  "schema_version": "1.0",
  "game_version_note": "星塔旅人公测默认规则（支持在软件设置页自定义）",
  "pull_cost": {
    "currency_name": "青辉石",
    "per_pull": 150
  },
  "pools": {
    "limited_trekker": {
      "display_name": "旅人限时招募",
      "item_category": "trekker",
      "rates": { "5": 0.02, "4": 0.08, "3": 0.90 },
      "rate_up_share_5star": 0.50,
      "hard_pity": 160,
      "hard_pity_carries_over": true,
      "hard_pity_resets_on": "rate_up_5star",
      "spark_threshold": 120,
      "spark_carries_over": false,
      "spark_resets_hard_pity": false,
      "soft_pity_start": null,
      "four_star_guarantee": 10
    },
    "limited_disc": {
      "display_name": "秘纹限时招募",
      "item_category": "disc",
      "rates": { "5": 0.02, "4": 0.08, "3": 0.90 },
      "rate_up_share_5star": 0.75,
      "hard_pity": 120,
      "hard_pity_carries_over": true,
      "hard_pity_resets_on": "rate_up_5star",
      "spark_threshold": null,
      "spark_carries_over": false,
      "spark_resets_hard_pity": false,
      "soft_pity_start": null,
      "four_star_guarantee": 10
    },
    "standard_trekker": {
      "display_name": "常驻旅人招募",
      "item_category": "trekker",
      "rates": { "5": 0.02, "4": 0.08, "3": 0.90 },
      "rate_up_share_5star": null,
      "hard_pity": 160,
      "hard_pity_carries_over": true,
      "hard_pity_resets_on": "any_5star",
      "spark_threshold": null,
      "soft_pity_start": null,
      "four_star_guarantee": 10
    },
    "standard_disc": {
      "display_name": "常驻秘纹招募",
      "item_category": "disc",
      "rates": { "5": 0.02, "4": 0.08, "3": 0.90 },
      "rate_up_share_5star": null,
      "hard_pity": 120,
      "hard_pity_carries_over": true,
      "hard_pity_resets_on": "any_5star",
      "spark_threshold": null,
      "soft_pity_start": null,
      "four_star_guarantee": 10
    },
    "beginner": {
      "display_name": "新手启程招募",
      "item_category": "trekker",
      "rates": { "5": 0.02, "4": 0.08, "3": 0.90 },
      "rate_up_share_5star": null,
      "hard_pity": 30,
      "max_pulls": 30,
      "hard_pity_carries_over": false,
      "hard_pity_resets_on": "any_5star",
      "spark_threshold": null,
      "soft_pity_start": null,
      "four_star_guarantee": 10
    }
  }
}
```

### 2. 缓存与 HTTP 接口配置（`configs/api_profile.json`）

> [!WARNING]
> **工程适配提示**：请结合实际本机安装的《星塔旅人》客户端（国服/国际服）核实其 WebView/日志缓存路径及实际接口字段。如某区服版本接口字段或 URL 参数发生调整，只需修改 `configs/api_profile.json` 即可热适配，无需修改 Python 源码。

`configs/api_profile.json` 统一声明：
- **日志与缓存探测规则 (`cache_discovery`)**：
  - 支持从游戏 `Player.log` / `output_log.txt` 读取客户端安装路径；
  - 支持扫描游戏目录及 `%LOCALAPPDATA%` 下 Chromium / WebView2 缓存块（如 `webCaches/*/Cache/Cache_Data/data_2`）与日志文件；
  - 支持用户手动指定游戏目录或单个缓存文件。
- **明文 URL 提取规则 (`url_extraction`)**：
  - 配置匹配抽卡历史接口的正则表达式（自动取文件末尾最新写入的 URL）及必备认证查询参数键（如 `authkey` / `token` / `ticket`）；
  - 可配置网页前端 URL 到后端 JSON API Endpoint 的转换规则（若游戏内嵌页地址与数据接口地址分离）。
- **分页请求参数与限流策略 (`pagination`)**：
  - 配置 `pool_type` 到接口卡池编号的映射表（`pool_code_map`）；
  - 支持 **页码分页 (`page` + `size`)** 与 **游标分页 (`end_id` + `size`)** 两种主流二游接口模式；
  - 配置请求间隔（默认 `0.4s`）、超时（`10s`）、最大重试次数（`3` 次）与错误码提示（如认证过期/频率超限）。
- **响应体字段映射 (`response_mapping`)**：
  - 配置 JSON 列表路径（如 `data.list`）、成功状态码（`retcode == 0` / `code == 0`）、以及 `id`、`uid`、`item_name`、`item_type`、`rarity`、`pulled_at`、`pool_code` 等字段映射。

### 3. 卡池时间表（`configs/banners.json`）与词典（`configs/items.json`）
- **`banners.json`**：维护每期限定卡池的 `banner_id`、名称、`pool_type`、起止时间（ISO 8601）、`rate_up_5star` 与 `rate_up_4star` 列表；拉取入库时按 `pulled_at` 自动归属期数并判定 `is_rate_up`。
- **`items.json`**：收录全量已知 5★/4★/3★ 旅人与秘纹的中文名、别名、类型与星级，支持接口仅返回物品 ID 时反查中文名与属性。

---

## 五、 本地数据库与增量去重设计

### 1. SQLite 核心表结构（`data/stella_gacha.db`）

```sql
-- 账号表（支持多账号/多区服）
CREATE TABLE accounts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL,
    nickname    TEXT NOT NULL DEFAULT '旅人账号',
    region      TEXT NOT NULL DEFAULT 'cn',        -- cn / global / jp
    created_at  TEXT NOT NULL,
    UNIQUE(uid, region)
);

-- 抽卡明细表
CREATE TABLE gacha_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    remote_id     TEXT,                            -- HTTP 接口返回的官方唯一记录ID（最精准去重依据）
    pool_type     TEXT NOT NULL,                   -- limited_trekker / limited_disc / ...
    banner_id     TEXT,                            -- 自动匹配的卡池ID，可为空
    item_name     TEXT NOT NULL,
    item_type     TEXT NOT NULL,                   -- trekker / disc / unknown
    rarity        INTEGER NOT NULL CHECK(rarity IN (3, 4, 5)),
    is_rate_up    INTEGER,                         -- 1=当期UP, 0=歪池/常驻, NULL=不适用
    pulled_at     TEXT NOT NULL,                   -- YYYY-MM-DD HH:MM:SS
    seq_in_batch  INTEGER NOT NULL DEFAULT 0,      -- 同秒十连内的稳定序号 (0..9)
    record_hash   TEXT NOT NULL UNIQUE,            -- SHA256 确定性防重指纹
    source        TEXT NOT NULL DEFAULT 'http_cache', -- http_cache / http_manual_url / import / manual
    raw_payload   TEXT,                            -- 可选留存单条精简JSON便于排错（不含token）
    created_at    TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_records_acct_remote
    ON gacha_records(account_id, remote_id) WHERE remote_id IS NOT NULL;
CREATE INDEX idx_records_acct_pool_time
    ON gacha_records(account_id, pool_type, pulled_at, seq_in_batch);

-- 欧非历史快照表（用于绘制欧气长期趋势线）
CREATE TABLE luck_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    total_pulls     INTEGER NOT NULL,
    composite_score REAL NOT NULL,
    grade           TEXT NOT NULL,
    title           TEXT NOT NULL,
    snapshot_json   TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

-- 应用设置与自定义路径缓存表
CREATE TABLE app_settings (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
```

### 2. 双重精确去重与增量早停机制
1. **官方记录 ID 优先去重**：当 HTTP 接口返回每条记录的 `remote_id` 时，依托 `(account_id, remote_id)` 唯一索引实现零误差去重，同时以 `remote_id` 字典序/数值序严格保证十连抽内部先后顺序。
2. **确定性指纹兜底去重**：针对无 `remote_id` 的接口或 CSV/手动导入记录，以 `SHA256(account_id|pool_type|pulled_at|seq_in_batch|item_name|rarity)` 作为 `record_hash` 保证幂等合并。
3. **增量拉取早停（Incremental Early Stop）**：分页从最新记录向历史拉取时，在「增量模式」下只要遇到已存在于本地 SQLite 的 `remote_id` / `record_hash`，即刻终止当前卡池的翻页请求（同时提供「全量强制补齐模式」以防中间有历史断层）。

### 3. 开放数据交换格式（`SSGF v1` & `CSV`）
- **导出/导入 JSON (`SSGF v1`)**：包含 `info`（版本、导出时间、UID、区服、工具版本）与 `list`（全量标准化抽卡数组，保留 `remote_id`），支持完整跨机迁移与社区互通；
- **导出/导入 CSV**：UTF-8 with BOM 编码（双击 Excel 不乱码），含时间、卡池、名称、类型、星级、是否 UP、当次出金间隔。

---

## 六、 核心模块一：缓存明文提取与 HTTP 采集管线

### 1. 采集流水线设计

```mermaid
flowchart LR
    A["1. 定位缓存\n读取配置/日志定位\ndata_2 或游戏日志"] --> B["2. 防锁只读拷贝\n复制到临时目录\n避免游戏占用报错"]
    B --> C["3. 明文 URL 提取\n按二进制分段切片\n正则匹配最新授权链接"]
    C --> D["4. URL 规范化校验\n解析域名/参数\n校验时效性"]
    D --> E["5. 分卡池 HTTP 拉取\nhttpx 限流 + 重试\n增量命中即早停"]
    E --> F["6. 字段映射与入库\nResponseMapper 规范化\nSQLite 事务写入"]
```

### 2. 关键工程与安全细节
- **游戏运行中无冲突读取**：Chromium / WebView2 缓存文件 `data_2` 在游戏运行时常被进程加独占写锁。提取器先尝试以只读共享方式拷贝至系统临时文件再解析，并在读取完毕后立即删除临时副本。
- **二进制缓存块切片解析**：Chromium `data_2` 以 `1/0/` 或空白字节分隔历史 URL 条目；提取器按字节流切片反向扫描，优先取**最后一条**符合 `api_profile.json` 正则的完整 URL（确保拿到最新未过期的 `authkey`/`token`）。
- **零凭据落盘安全原则**：提取到的含鉴权参数链接**仅驻留在本次同步任务的内存对象中**，绝不写入 SQLite 数据库、日志文件和导出 JSON，界面显示时自动对 `authkey`/`token` 等敏感参数做打码脱敏（如 `authkey=****a9f2`）。
- **优雅错误处理与状态反馈**：在后台 `QThread` 异步执行网络拉取，避免阻塞 Fluent 界面；针对「未找到缓存（提示先在游戏内打开一次招募记录页）」「链接已过期（提示重新打开记录页刷新缓存）」「网络超时 / 接口限流」给出清晰的中文引导提示。
- **双入口兜底**：除一键读缓存外，界面始终提供 **「手动粘贴 URL 拉取」** 输入框（适合跨设备或自带代理/脚本获取链接的场景）与 **「SSGF JSON / CSV 文件导入」**。

---

## 七、 核心模块二：智能欧非量化评估引擎（`LuckEngine`）

### 1. 双轨保底与基础统计（`StatsEngine`）
- **独立卡池统计**：总抽数、总青辉石估算、5★/4★/3★ 数量与占比、平均出金抽数、平均 UP 出金抽数、不歪率、历史出金间隔序列；
- **限定旅人池双轨精确追踪**：
  - **轨道 1（160 共享硬保底）**：跨全部 `limited_trekker` 卡池持续累计，抽到当期 UP 5★ 重置为 0，歪常驻 5★ **不重置**（严格贴合规则配置 `hard_pity_resets_on`）；
  - **轨道 2（120 单池直领井）**：按当前活跃 `banner_id` 单独累计，提示距离 120 抽直领还差多少抽，并标注“领取 120 井不影响 160 共享硬保底计数”。

### 2. 欧非智能算法数学模型
针对用户每个有效卡池及全账号合并表现，在本地执行 **NumPy 向量化蒙特卡洛模拟**（$S = 50,000$ 名同等抽数虚拟玩家，耗时 $< 80\text{ms}$）：

1. **四大维度分位数（$0 \sim 100$ 分）**：
   - **出金频率 $U_{\text{gold}}$（权重 45%）**：同等抽数 $N$ 下，模拟玩家获得 5★ 总数（按期望折算当前未出金垫抽进度 $\Delta = r / \mathbb{E}[T]$）小于等于用户实际表现的经验累积概率（CDF）。
   - **定向不歪 $U_{\text{up}}$（权重 30%）**：限定池已出 $K$ 个 5★ 中命中 $K_{\text{up}}$ 个当期 UP 的精确二项分布中位分位数：
     $$U_{\text{up}} = 100 \times \left[ P(\text{Bin}(K, q) < K_{\text{up}}) + 0.5 \cdot P(\text{Bin}(K, q) = K_{\text{up}}) \right]$$
   - **避保底力 $U_{\text{pity}}$（权重 15%）**：结合提前出金比例、吃满硬保底（160/120）次数惩罚，以及“十连双金/三金”高光爆发加分计算。
   - **紫光手气 $U_{\text{4star}}$（权重 10%）**：4★ 综合出率对比理论含保底出率的二项分位数。

2. **小样本贝叶斯平滑（防止 10 抽出金误判终极欧皇）**：
   设先验样本数 $N_0 = 60$，对原始加权分 $U_{\text{raw}}$ 做向中位数 `50.0` 的贝叶斯收缩：
   $$\text{Score}_{\text{final}} = \frac{N}{N + N_0} \cdot U_{\text{raw}} + \frac{N_0}{N + N_0} \cdot 50.0$$
   并输出置信度分级：
   - $N < 50$：`样本偏少（仅供参考）`
   - $50 \le N < 200$：`中等样本（初步定性）`
   - $N \ge 200$：`高置信度（血统认证）`

3. **六档血统称号与离线诊断文案**：

| 综合评分 | 评级 | 称号 | 典型特征 |
| :--- | :---: | :--- | :--- |
| `95.0 ~ 100` | **EX** | 星辉天选·终极欧皇 | 超越全服 95% 以上玩家，高频早出且极少歪池 |
| `80.0 ~ 94.9` | **S** | 闪耀欧洲贵族 | 出金显著快于期望，抽卡体验极佳 |
| `60.0 ~ 79.9` | **A** | 小欧怡情旅人 | 稳步高于理论期望，小有惊喜 |
| `40.0 ~ 59.9` | **B** | 祥和平稳亚洲人 | 贴合官方期望分布，稳健正常 |
| `20.0 ~ 39.9` | **C** | 非洲见习探险家 | 出金偏慢或歪率偏高，需攒井护体 |
| `0.0 ~ 19.9` | **D** | 160 保底战神 | 深度体验硬保底机制，建议“有井再下池” |

同时自动提取并生成结构化诊断摘要：**最欧一金、最痛吃保底、十连多金次数、最大连歪次数、以及基于当前 160/120 双轨进度的下池抽卡规划建议**。

---

## 八、 PySide6 + Fluent Widgets 桌面端页面蓝图

采用 `qfluentwidgets.FluentWindow` 主框架，支持自动跟随系统/手动切换 **深色模式 & 浅色模式**，主配色呼应《星塔旅人》星辉紫金色系：

1. **总览仪表盘（`DashboardInterface`）**
   - 顶部 4 枚 KPI 卡片：总抽数、消耗青辉石估算、5★ 总数 & 平均抽数、当前综合欧非评级徽章；
   - **双轨保底追踪卡片区**：清晰并排展示「旅人限时 160 共享保底进度条」+「当期 120 井进度条」+「秘纹限时 120 保底进度条」；
   - 快捷操作栏：一键读取缓存同步、一键查看欧非报告、快速切换账号。
2. **卡池深度分析（`AnalyticsInterface`）**
   - 顶部 `Pivot` 标签页切换五大卡池；
   - **横向彩色出金间隔序列条**（对标并升级星铁分析器：$\le 30$ 抽翠绿超欧、$31 \sim 60$ 抽天蓝、$61 \sim 100$ 抽琥珀黄、$> 100$ 抽绯红警示，并标注“UP”或“歪”徽标）；
   - 嵌入式主题同步图表：星级分布环形图 + 历次出金抽数柱状图 + 欧气走势折线图。
3. **抽卡采集中心（`CollectorInterface`）**
   - **缓存一键同步卡片**：自动探测游戏路径状态、可选手动指定游戏/缓存目录、同步模式开关（增量同步 / 全量补齐）、「一键读取缓存并拉取」主按钮；
   - **手动链接拉取卡片**：粘贴脱敏显示 URL 输入框 + 立即校验拉取；
   - **实时拉取进度与日志区**：按卡池展示当前页码、已新增条数、去重跳过条数及异常提示；
   - **本地导入/导出区**：一键导入/导出 `SSGF JSON`、`CSV`，以及「导入示例数据体验」快捷按钮。
4. **欧非鉴定报告（`LuckReportInterface`）**
   - 顶部血统认证大卡片（评级徽章、超越全服 XX.X% 玩家、置信度标识）；
   - 左栏：四维欧气雷达图（出金频率 / 定向不歪 / 避保底力 / 紫光手气）；
   - 右栏：高光与扎心瞬间清单 + 下池保底策略建议；
   - 右上角：**「一键生成高清 PNG 战报长图」**（Pillow 绘制精美卡片式长图，自动保存并支持打开所在目录）。
5. **历史明细与管理（`HistoryInterface`）**
   - 完整筛选工具条（按卡池、星级、类型、关键词搜索）；
   - `TableWidget` 展示全量明细，支持手动补录单条、修正 UP 标记、删除异常条目。
6. **规则与系统设置（`SettingsInterface`）**
   - 多账号增删改与区服管理；
   - **游戏接口与缓存配置面板**（查看/编辑 `api_profile.json` 中的缓存路径与接口参数）；
   - **卡池规则参数编辑器**（读写用户覆盖版 `rules.json`，支持一键恢复公测默认规则）；
   - 主题切换（浅色/深色/跟随系统）、本地数据库备份与恢复、开源免责声明与关于页。

---

## 九、 开源工程目录结构与 CI/CD 规范

```text
stella-sora-gacha-analyzer/
├─ pyproject.toml                    # 项目元数据、依赖声明、ruff/mypy/pytest 配置
├─ LICENSE                           # MIT License
├─ README.md                         # 中英双语说明、功能预览、安装、接口适配说明与免责声明
├─ CONTRIBUTING.md                   # 社区贡献指南（PR 更新卡池/词典/api_profile 适配）
├─ configs/                          # 游戏规则、词典与接口配置（与代码彻底解耦）
│  ├─ api_profile.json               # 缓存扫描路径、明文URL正则、分页与响应字段映射
│  ├─ rules.json                     # 默认公测卡池概率与 160/120 双轨保底规则
│  ├─ banners.json                   # 历期卡池配置与当期 UP 映射
│  └─ items.json                     # 旅人/秘纹全量词典与 ID/别名映射表
├─ assets/                           # 图标、字体、示例数据
│  └─ sample_gacha_ssgf.json         # 供体验与测试用的完整模拟抽卡记录样例
├─ src/
│  └─ stella_gacha/
│     ├─ __init__.py
│     ├─ __main__.py                 # 支持 python -m stella_gacha 启动
│     ├─ app.py                      # PySide6 应用启动入口与 DPI 感知初始化
│     ├─ paths.py                    # 统一路径管理（兼容源码运行与 PyInstaller 冻结态）
│     ├─ config_loader.py            # api_profile/rules/banners/items 加载、校验与用户覆盖合并
│     ├─ models/
│     │  ├─ schema.py                # Pydantic v2 核心模型（GachaRecord, PoolRule, LuckReport 等）
│     │  └─ database.py              # SQLite 连接管理、表初始化、CRUD 与快照存取
│     ├─ collectors/
│     │  ├─ base.py                  # BaseCollector 抽象基类与采集进度回调定义
│     │  ├─ cache_extractor.py       # 本地游戏日志/WebView缓存防锁拷贝与明文URL提取
│     │  ├─ http_collector.py        # httpx 分页拉取、限流重试、增量早停与 ResponseMapper
│     │  ├─ dedup.py                 # 原生 remote_id 优先 + SHA256 指纹兜底去重引擎
│     │  └─ file_io.py               # SSGF JSON / CSV 导入导出适配器
│     ├─ analytics/
│     │  ├─ stats.py                 # 各卡池出金序列、160共享保底与120单池井双轨统计
│     │  ├─ luck_engine.py           # 向量化蒙特卡洛分位数、贝叶斯平滑、称号与诊断文案
│     │  └─ share_card.py            # Pillow 高清 PNG 欧非战报长图生成器
│     └─ ui/
│        ├─ main_window.py           # FluentWindow 主窗口与路由组装
│        ├─ workers.py               # QThread 异步同步工作线程（防界面卡顿）
│        ├─ widgets/                 # 自定义控件（PityCard、PullBarWidget、ChartCanvas）
│        └─ pages/                   # 6 大功能页面（dashboard / analytics / collector / luck_report / history / settings）
├─ tests/
│  ├─ test_config_and_db.py          # 配置校验、SQLite 多账号与唯一索引测试
│  ├─ test_dedup.py                  # remote_id 去重、同秒定序与指纹兜底测试
│  ├─ test_stats_and_luck.py         # 160/120 双轨保底、蒙特卡洛分位数单调性、贝叶斯平滑测试
│  ├─ test_file_io.py                # SSGF JSON / CSV 往返无损导入导出测试
│  ├─ test_http_collector.py         # 模拟 Chromium data_2 缓存提取 + httpx.MockTransport 分页早停测试
│  ├─ test_share_card.py             # PNG 战报渲染输出校验
│  └─ test_ui_smoke.py               # pytest-qt 无头主窗口启动与核心页面切换冒烟测试
├─ scripts/
│  └─ build_exe.py                   # PyInstaller 打包脚本（体积精简，自动收集 configs）
└─ .github/
   └─ workflows/
      ├─ ci.yml                      # Ruff + Mypy + Pytest 自动门禁
      └─ release.yml                 # Tag 触发自动打包 Windows ZIP 发布包
```

---

## 十、 分阶段实施计划与验收标准

### Phase 1：工程骨架、配置集与本地数据层
- **工作内容**：创建 Python 3.11 `.venv` 与 `pyproject.toml`、MIT 协议与目录骨架；编写 `configs/api_profile.json`、`rules.json`、`banners.json`、`items.json` 及示例数据；实现 Pydantic 数据模型与 SQLite 本地持久化层（含 `remote_id` 唯一索引）。
- **验收标准**：`pytest tests/test_config_and_db.py` 全绿；配置校验与多账号增删查改、快照存取零异常。

### Phase 2：双轨统计引擎与欧非智能量化引擎
- **工作内容**：实现多卡池统计（含 160 共享硬保底 + 120 单池井独立计数）；实现 NumPy 向量化蒙特卡洛欧非分位数引擎、小样本贝叶斯平滑、四维评分、六档称号与诊断文案生成；实现 Pillow PNG 战报长图导出。
- **验收标准**：单元测试覆盖极端欧皇/极品非酋/小样本/双轨跨池继承边界场景；单次 50,000 次蒙特卡洛计算耗时 $< 0.2\text{s}$；成功生成清晰中文 PNG 战报。

### Phase 3：本地缓存明文提取、HTTP 分页采集与文件导入导出
- **工作内容**：实现 `cache_extractor.py`（日志寻址、防锁临时拷贝、二进制缓存切片正则提取与脱敏显示）；实现 `http_collector.py`（`httpx` 分页拉取、游标/页码双模式、限流退避、增量命中早停、配置化响应映射）；实现 `dedup.py` 与 `file_io.py`（`SSGF JSON` / `CSV` 无损导入导出）。
- **验收标准**：`test_http_collector.py` 通过模拟 `data_2` 缓存文件与 `httpx.MockTransport` 全链路跑通（含多页拉取、鉴权过期报错、限流重试、增量早停、100% 幂等去重）。

### Phase 4：PySide6 + Fluent Widgets 桌面端界面整合
- **工作内容**：搭建 6 大 Fluent 页面、双轨保底卡片、彩色横向出金序列条、主题同步统计图表、异步缓存同步与手动 URL 拉取界面、历史明细管理、以及 `api_profile.json` / `rules.json` 可视化设置页；内置一键导入示例数据按钮方便直接预览完整效果。
- **验收标准**：应用本地正常启动渲染无报错，深浅色主题切换流畅，所有核心操作链路（缓存/URL/文件导入 → 仪表盘刷新 → 卡池分析 → 欧非报告 → 长图导出 → 历史管理）全部跑通。

### Phase 5：全量测试、开源文档与打包发版就绪
- **工作内容**：运行 `ruff`、`mypy`、`pytest`（含 `pytest-qt` UI 冒烟测试）；补齐中英双语 `README.md`、`CONTRIBUTING.md`、实机抓包配置 `api_profile.json` 指南、隐私与免责声明、PyInstaller 打包脚本与 GitHub Actions 工作流。
- **验收标准**：静态检查与全部自动化测试 100% 通过；开源仓库达到开箱可运行、可配置适配、可一键打包发布标准。
