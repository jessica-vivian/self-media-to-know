---
name: self-media-to-know
description: 当用户给出抖音作品链接或主页链接，要求溯源原作者、整理公开账号人物画像、分析评论区，或审计该账号公开内容是否泄露个人隐私时使用。仅处理公开页面，不做人肉、不深挖评论者、不生成可外发的个人信息报告；默认输出深度标准版：人物画像报告.md/.html、works.csv、comments.csv、evidence.csv、sensitive_findings.csv、图片联系表与 sensitive_evidence/。
---

# Self Media to Know（公开账号画像 + 隐私泄露审计）

## 适用与边界

- **用途**：输入一个抖音分享链接或主页链接，溯源原作者；采集主页公开资料、公开作品（图文/视频）、文案、话题、IP 属地与公开评论，输出“人物画像 + 个人隐私泄露审计”。
- **不对外交付**：采集结果与报告默认只保存在本机输出目录；含真实账号数据时禁止上传到公开仓库、群聊或外发。Skill 代码本身可按 README 发布 GitHub。
- **不是人肉**：只访问公开页面；不查非公开数据库、不联系账号主人/评论者、不绕过登录/验证码/风控。
- **评论者边界**：不打开评论者主页、不看其粉丝/作品、不做反向画像；但评论/回复里出现的敏感信息（无论属于谁）都要当证据收入隐私审计。
- **低置信度不删除**：低置信线索全部写入报告“低置信度/待核实”区块，由人决定是否采用。
- **敏感信息展示**：报告正文保留完整命中内容，用红色高亮/警示标注；同时单独生成 `sensitive_evidence/` 证据文件与 `sensitive_findings.csv`。
- **第一阶段只做抖音**；不看直播。默认“深度标准版”：全量公开作品（>300 条才分批并标注覆盖范围）+ 全部可翻页公开评论与回复。

## 工作流程

### 1. 确认入口与输出目录

1. 解析短链，记录最终作品类型与 ID（`note/<id>` 或 `video/<id>`）。
2. 从页面/URL 找到作者 `sec_uid`，打开主页。
3. 确定输出目录，例如 `output/抖音_<昵称>_深度画像_<日期>/`，在其下建 `data/` 存采集 JSON。
4. 若用户要求“只探讨/先不采集”，停在方案讨论，不启动浏览器。

### 2. 浏览器采集（Browser Use）

先读 `references/collect_playbook.md`。核心：

- 用 Browser Use 打开抖音页面，优先读页面 DOM 与 SSR 数据；不要用 Python 直连带签名的 Web API。
- 主页只取作者作品容器 `[data-e2e="user-post-list"]`，避免把推荐/搜索卡片混入。
- 图文详情解析 Flight SSR 脚本；视频详情从页面网络记录取 `/aweme/v1/web/aweme/detail/` 并在页面上下文同源 `fetch`。
- 未登录常见门槛：主页只显示前 18 条、部分回复不渲染。**如不登录，必须在 `profile.json.coverage` 与报告中写明覆盖数/缺口**；需要全量时请用户接管浏览器登录，不要绕过。
- 评论区读 `[data-e2e="comment-item"]`；有“展开N条回复”则尝试展开并重抓；抓取数少于页面 `commentCount` 时保留差异备注。
- 每条作品统一存为 `data/work_<id>.json`，Schema 见 `references/collect_playbook.md` 第 7 节。
- 媒体（图片/视频封面/视频）从详情里的签名 URL 下载；过期后回页面重新取。

### 3. 画面观察与隐私审阅

1. 运行 `scripts/smtk.py build` 生成联系表。
2. 用图像查看工具逐张审阅 `contact_sheet_overview.jpg` / `contact_sheet_01.jpg`；可疑区域放大核对（如截图、票据、车牌、门牌、聊天界面）。
3. 将观察结论写入 `data/image_audit.json`：
   - `reviewed_images` / `reviewed_video_frames`
   - `notes`
   - `findings[]`：`category`（英文短 ID，如 `traffic_violation_screenshot`）、`label`、`description`、`work_id`、`evidence_file`（相对输出目录的路径，如 `data/image_evidence/S01_xxx.png`）、`confidence`
4. 新发现的敏感类型追加到 `references/sensitive_rules.yaml`（可脚本验证的正则/关键词），再重新 build。

### 4. 画像判读与报告生成

1. 读 `references/profile_rubric.md` 的证据分级与置信度口径。
2. 在 `data/analysis.json` 写入判读结果（Schema 见 `references/report_template.md` 与 `references/collect_playbook.md`）：一页结论、维度、证据表、低置信度、风险建议、内容/评论说明、局限。
3. 运行：

```bash
python scripts/smtk.py build --input <输出目录>/data --out <输出目录>
python scripts/smtk.py validate --out <输出目录>
```

4. 校验必须 `ok: true`；如失败，按报错修正数据或证据文件，不要口头宣称完成。
5. 交付时优先展示 `人物画像报告.html`（红色高亮）与关键文件；同时给出覆盖缺口与隐私结论摘要。

## 输出契约

输出目录至少包含：

- `人物画像报告.md`：深度报告，顶部固定警告，敏感正文完整+红色内联样式
- `人物画像报告.html`：本地预览版，`.sensitive` 红色高亮 + 顶部红条警告
- `works.csv`：全量作品明细（含采集备注）
- `comments.csv`：全量原始评论（含信息类别：有信息量/低信息量/噪音/空文本）
- `evidence.csv`：画像证据表（平台明示/本人自述/画面线索/第三方评论/推断 + 置信度）
- `sensitive_findings.csv`：敏感命中表（完整命中内容 + 来源 + 置信度）
- `contact_sheet_01.jpg`、`contact_sheet_overview.jpg`：图片/视频帧联系表
- `sensitive_evidence/`：S01、S02… 证据截图/标注图或文本证据卡
- `build_summary.json`：机器可读摘要
- `images/`、`video_frames/`、`videos/`：已下载媒体（可复现）

## 常用命令

```bash
# 安装依赖（Pillow / PyYAML / requests；可选 imageio-ffmpeg 提供视频抽帧）
pip install -r requirements.txt imageio-ffmpeg

# 生成报告与联系表（默认会下载媒体；已有媒体可加 --no-download）
python scripts/smtk.py build --input output/<账号>/data --out output/<账号>

# 校验交付完整性
python scripts/smtk.py validate --out output/<账号>
```

## 参考文件（按需读取）

- `references/collect_playbook.md`：抖音 Browser Use 采集步骤、DOM/SSR 解析、数据 Schema、评论展开、视频详情
- `references/profile_rubric.md`：证据类型、置信度、画像维度、去噪口径、禁止事项
- `references/sensitive_rules.yaml`：可增量维护的敏感类型/正则/关键词/画面检查清单
- `references/report_template.md`：深度报告结构与 HTML 红色标注规范
- `README.md`：GitHub 发布说明（安装、用法、边界、许可证）

## 发布前检查

- [ ] `scripts/quick_validate.py` 校验通过（若环境有）
- [ ] 用测试链接完整跑通一次 build + validate
- [ ] 示例/仓库中不含真实账号敏感数据与本地绝对路径
- [ ] LICENSE、requirements.txt、.gitignore 齐全
- [ ] 报告中含登录/评论覆盖缺口说明与“低置信度不删除”区块