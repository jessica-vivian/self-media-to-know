# Self Media to Know

> 面向创作者的本地隐私自查工具，帮助检查本人或明确授权账号的内容是否无意间泄露个人信息。
>
> **Local privacy self-audit for creators**, with synthetic examples and private reports.
>
> 仅用于本人或获得明确授权的账号；公开可见不等于已获授权。 / Use only with your own or explicitly authorized accounts.

[![Skill](https://img.shields.io/badge/type-Agent%20Skill-blue)](#)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

## 流程演示 / Workflow preview

以下是使用虚构数据的概念流程，不是实测截图。 / Illustrative workflow using synthetic data, not a measured result.

```mermaid
flowchart LR
  A[虚构创作者内容 / Synthetic content] --> B[本地隐私风险检查 / Privacy review]
  B --> C[脱敏报告 / Redacted summary]
```

现有虚构输入格式示例：[`examples/demo_input/`](examples/demo_input/)。

## 它做什么

- **溯源作者**：从抖音短链/作品页拿到 `sec_uid`，进入作者主页。
- **公开信息采集**：主页档案、公开作品（图文/视频）、文案、话题、IP 属地、公开评论区。
- **人物画像**：按“平台明示 / 本人自述 / 画面线索 / 第三方评论 / 推断”分级，标注置信度；**低置信度不删除**，单列“待核实”区块。
- **隐私泄露审计**：用可增量维护的规则扫描文本 + 逐图审阅联系表；命中项在报告正文完整展示并标红，同时生成 `sensitive_evidence/` 证据文件。
- **可复现交付**：固定输出 `人物画像报告.md/.html`、`works.csv`、`comments.csv`、`evidence.csv`、`sensitive_findings.csv`、图片/视频帧联系表。

> ⚠️ **不是人肉工具**：只处理公开页面，不查非公开数据、不联系账号主人/评论者、不反向画像评论者、不绕过登录/验证码/风控。采集结果仅限本人本地查看，请勿将含真实账号数据的 `output/` 上传公开仓库或外发。

## 目录结构

```text
self-media-to-know/
├── SKILL.md                         # Agent Skill 入口（触发词、流程、边界、输出契约）
├── README.md                        # GitHub 说明
├── LICENSE                          # MIT
├── requirements.txt                 # Python 依赖
├── .gitignore
├── agents/
│   └── doubao.yaml                  # 豆包技能面板中文显示名
├── references/
│   ├── collect_playbook.md          # 抖音 Browser Use 采集手册 + 数据 Schema
│   ├── profile_rubric.md            # 证据分级、置信度、画像维度、去噪口径
│   ├── sensitive_rules.yaml         # 可增量维护的敏感类型/正则/关键词
│   └── report_template.md           # 报告模板与 HTML 红色标注规范
├── scripts/
│   └── smtk.py                      # 确定性后处理：扫描、CSV、联系表、报告、校验
└── examples/
    └── demo_input/                  # 合成数据示例（无真实账号）
```

## 安装

要求：Python 3.10+；Agent 运行环境支持 Browser Use（如 `omni_device_use` / 浏览器工具）。

```bash
git clone <your-repo-url> self-media-to-know
cd self-media-to-know
pip install -r requirements.txt
# 可选：让视频自动抽帧（不装则仅使用视频封面）
pip install imageio-ffmpeg
```

作为 Agent Skill 使用时，把整个目录放到 `workspace/.user_skills/self-media-to-know/`（或对应客户端 Skill 目录），触发 `SKILL.md` 的 description 即可。

## 快速开始

### 1）让 Agent 采集

对 Agent 说：

> 用 Self Media to Know 自查我本人或明确授权的账号：`https://v.douyin.com/...`

Agent 按 `SKILL.md` 和 `references/collect_playbook.md`：

1. 用 Browser Use 解析短链、打开作者主页；
2. 采集 `data/profile.json`、`data/works_index.json`、`data/work_<id>.json`；
3. 下载媒体并审阅联系表，写入 `data/image_audit.json`；
4. 写 `data/analysis.json`；
5. 跑脚本出报告与校验。

未登录时抖音主页通常只加载前 18 条作品，报告会如实标注 `19/49` 这类覆盖缺口；需要全量时请用户在浏览器接管登录，不要绕过风控。

### 2）跑确定性后处理

```bash
python scripts/smtk.py build \
  --input output/抖音_<昵称>_深度画像_<日期>/data \
  --out   output/抖音_<昵称>_深度画像_<日期>

python scripts/smtk.py validate --out output/抖音_<昵称>_深度画像_<日期>
```

`build` 常用参数：

| 参数 | 说明 |
|---|---|
| `--input` | 采集数据目录（含 `profile.json`、`work_*.json` 等） |
| `--out` | 输出目录 |
| `--rules` | 自定义 `sensitive_rules.yaml` 路径 |
| `--no-download` | 不重新下载媒体，复用已有 `images/`、`video_frames/` |
| `--skip-video` | 不下载/抽帧视频 |
| `--no-sheet` | 不生成联系表 |

### 3）查看结果

- `人物画像报告.html`：本地打开，敏感命中标红，顶部固定隐私警告；
- `人物画像报告.md`：可复制的深度报告；
- `works.csv` / `comments.csv`：全量明细（`utf-8-sig`，Excel 可直接打开）；
- `sensitive_findings.csv` + `sensitive_evidence/`：隐私审计命中与证据；
- `contact_sheet_overview.jpg`、`contact_sheet_01.jpg`：每作品首图总览 / 全部图片与视频帧联系表；
- `build_summary.json`：机器可读结果摘要。

## 输入数据 Schema

`--input` 目录示例：

```text
data/
├── profile.json
├── works_index.json
├── work_7619766003492939706.json
├── work_...
├── image_audit.json        # 可选：逐图审阅结论
└── analysis.json           # 可选：Agent 判读（不提供则生成骨架）
```

`work_<id>.json` 关键字段：

```json
{
  "url": "https://www.douyin.com/note/<id>",
  "awemeId": "<id>",
  "desc": "文案",
  "createTime": 1796039952,
  "mediaType": 2,
  "stats": {"diggCount": 13, "commentCount": 3, "shareCount": 0, "collectCount": 0},
  "hashtags": ["手绘"],
  "images": [{"w": 2270, "h": 2160, "uri": "...", "urls": ["https://..."]}],
  "video": {"duration_sec": 11.9, "play": ["https://..."], "cover": ["https://..."]},
  "comments": [
    {"user": "公开昵称", "text": "评论原文", "meta": "2周前·广东", "likes": "0", "is_reply": false}
  ]
}
```

完整说明、DOM/SSR 提取代码与视频详情取法见 [`references/collect_playbook.md`](references/collect_playbook.md)。

## 自定义敏感规则

编辑 `references/sensitive_rules.yaml` 追加类别即可，无需改脚本：

```yaml
- id: my_new_type
  label: 新敏感类型
  patterns:
    - regex: '你的正则'
      note: 规则说明
  keywords: ['关键词1', '关键词2']
```

内置基础类型：身份证/护照、手机号、微信号/QQ、银行卡/支付码、家庭住址/门牌、车牌、快递单/机票火车票、户口本/社保卡/结婚证/出生证、学校/孩子信息、实时位置/行程、工牌/内部文件；测试中还新增了「交通违法/车辆轨迹截图」。画面类敏感信息由 Agent 逐图审阅后写入 `image_audit.json`，脚本同样会纳入报告与 `sensitive_evidence/`。

## 隐私与安全边界

- 仅采集**公开页面**；不登录他人账号、不绕过验证码/风控/付费墙。
- 不打开评论者主页、不抓取评论者粉丝/其他作品、不做反向画像。
- 低置信度线索不删除、不隐藏，统一列入“低置信度/待核实”。
- 报告正文完整展示敏感命中内容（用于本人核对真实性）并标红；含敏感数据的输出目录请勿提交公开仓库（`.gitignore` 已默认忽略 `output/`）。
- 本项目不提供法律/心理/身份认定意见；画像结论仅为公开信息整理，不能替代事实核验。

## 测试与验证 / Test data

仓库提供[虚构测试数据](examples/demo_input/)，用于检查输入格式。真实账号链接、测试记录和生成报告仅保留在本机，不随仓库发布。

Synthetic examples illustrate the input format. Real account links, test records and generated reports must remain local and must not be published with the repository.

## 许可

MIT License，见 [LICENSE](LICENSE)。