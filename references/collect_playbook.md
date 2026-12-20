# 抖音公开信息采集手册（Browser Use）

本 Skill 默认用 **Browser Use** 采集抖音公开页面，不依赖纯 Python 请求 Web API。原因：抖音 Web 接口带动态签名，未登录直连会返回 403 或空数据；浏览器页面里的 SSR 数据与 DOM 才是稳定来源。

> 采集前确认：只访问公开页面；不登录他人账号；不绕过验证码/风控；不批量抓取与当前任务无关的账号。

## 1. 解析入口链接

1. 打开用户给的分享短链（`https://v.douyin.com/...`）。
2. 记录跳转后的最终 URL：
   - 图文：`https://www.douyin.com/note/<note_id>`
   - 视频：`https://www.douyin.com/video/<aweme_id>`
3. 从页面 SSR 或分享 URL 中找到作者 `secUid`，或打开作者主页：
   - `https://www.douyin.com/user/<sec_uid>`
4. 记录测试入口对应作品，即使它不在主页前 18 条公开列表内。

## 2. 作者主页与公开作品列表

未登录桌面端常见门槛：主页只渲染前 18 条，底部显示「登录后查看更多作品」。不要绕过；在 `profile.json.coverage` 里写明：

- `claimed_works`：主页显示的作品总数
- `visible_works`：实际加载出的作者作品数
- `extra_by_link`：通过测试链接额外进入的作品数
- `gate_note`：登录门槛说明

提取作品卡片时，只取作者作品容器，避免把“推荐/搜索”卡片混进来：

```js
// 在主页 tab 执行
return Array.from(document.querySelectorAll('[data-e2e="user-post-list"] a[href*="/note/"], [data-e2e="user-post-list"] a[href*="/video/"]'))
  .map(a => {
    const m = (a.getAttribute('href') || '').match(/\/(note|video)\/(\d+)/);
    return m ? {
      id: m[2],
      type: m[1],
      card_text: (a.innerText || '').replace(/\s+/g, ' ').trim(),
      cover: (a.querySelector('img') || {}).src || ''
    } : null;
  })
  .filter(Boolean);
```

主页字段（昵称、抖音号、IP属地、年龄、粉丝、获赞、关注、简介）直接读页面文本或 DOM；记录原始展示值，不要自行换算“1.5万”为精确数字。

## 3. 图文作品详情（SSR）

图文页的完整详情通常在 Flight SSR 脚本里，脚本以 `self.__pace_f.push([1,"...` 开头，内部是转义后的 JSON-ish 字符串。通用解析思路：

```js
function parseNoteDetail() {
  const out = [];
  for (const sc of Array.from(document.scripts)) {
    const t = sc.textContent || '';
    if (!t.includes('awemeId') || !t.includes('self.__pace_f.push')) continue;
    const m = t.match(/^self\.__pace_f\.push\(\[1,"([\s\S]*)"\]\)$/);
    if (!m) continue;
    try {
      const s = JSON.parse('"' + m[1] + '"');
      const body = s.slice(s.indexOf(':') + 1).trim();
      const j = JSON.parse(body.replace(/\$undefined/g, 'null'));
      const walk = (o) => {
        if (!o || typeof o !== 'object') return null;
        if (o.aweme && o.aweme.detail) return o.aweme.detail;
        for (const k of Object.keys(o)) {
          const r = walk(o[k]);
          if (r) return r;
        }
        return null;
      };
      const d = walk(j);
      if (d) out.push(d);
    } catch (e) {}
  }
  return out;
}
```

取出 `awemeId`、`desc`、`createTime`、`mediaType`、`awemeType`、`stats`（注意字段在 `stats` 内：`diggCount` / `commentCount` / `shareCount` / `collectCount` / `playCount`）、`textExtra`（话题）、`images`（`uri` / `width` / `height` / `urlList`）、`music`、`poiInfo`、`video`。

如果某页 SSR 没取到：先看 `document.scripts` 里是否有别的 `aweme.detail` 节点；再退回 DOM 文本与图片；不要直接请求带签名的接口硬拼参数。

## 4. 视频作品详情

视频页的详情通常不直接放在 Flight 脚本里，而是页面请求：

```text
https://www.douyin.com/aweme/v1/web/aweme/detail/?...&aweme_id=<id>&...
```

做法：

1. 打开视频页，等待加载。
2. 在浏览器网络记录中找到 `/aweme/v1/web/aweme/detail/` 的请求 URL（例：`await tab.getNetworkRequests('/detail')`）。
3. 在页面上下文里同源 `fetch(url, {credentials:'include'})`，拿 JSON：
   - 顶层 `aweme_detail`
   - 字段为 snake_case：`aweme_id`、`desc`、`create_time`、`statistics.digg_count` / `comment_count`、`video.duration`、`video.play_addr.url_list`、`video.cover.url_list`、`text_extra[].hashtag_name`
4. 将 `video.duration` 毫秒换算为秒；把 snake_case 统一成与图文文件一致的字段名（见第 7 节）。

不要保存带 `${...}` 或省略号的残缺 URL；请求 URL 里的 `a_bogus/msToken` 是短时参数，只当次使用，不写入交付文件。

## 5. 评论区

未登录时页面可能显示登录弹窗，但评论 DOM 往往已经加载。先直接读 DOM：

- 评论容器：`[data-e2e="comment-list"]`
- 单条评论：`[data-e2e="comment-item"]`
- 用户名：评论内 `a[href*="/user/"]` 的 `innerText`（只取公开昵称，不打开评论者主页）
- 正文：`.Sh1Da424`
- 时间与 IP：`.VAQA49VP`（页面原样显示，例如 `2周前·广东`）
- 点赞：`.VpA2NKl1`
- 是否回复：该节点是否存在祖先 `[data-e2e="comment-item"]`

注意：

1. 若列表里出现「展开N条回复」按钮，可先尝试真实点击再重抓；未登录时可能点了也不展开。
2. 抓取到的评论条数若少于作品 `stats.commentCount`，不要伪造；在 `comments.csv` 备注“N/N，部分回复需登录/未展开”。
3. 评论者昵称可能被页面截断（如 `憨包堡酱M...`），按页面原文记录，不补全。
4. 评论内容可能是空字符串（图片/表情回复），也保留一条记录并标注 `has_text=false`。

## 6. 媒体下载与画面审阅

- 图片：取 `images[i].urlList[0]`，下载到 `images/<work_id>/<序号>.<扩展名>`；签名 URL 有时效，拿到后尽快下载。
- 视频：取 `video.play_addr.url_list[0]` 下载；无 ffmpeg 时至少下载 `video.cover.url_list[0]` 作封面，在报告备注“视频未抽帧/仅封面”。
- 头像：下载作者公开头像到 `images/avatar.jpg`，仅用于画风/场景观察，不做人脸识别。
- 把所有图片做成带编号的联系表（`smtk.py build` 自动生成），由 AI 逐图审阅：
  - 画面里是否出现证件、门牌、车牌、学校/单位标识、聊天/支付/定位截图、儿童正脸等；
  - 画风、题材、工具、场景等可用于画像但非敏感的内容。
- 审阅结论写到输入目录的 `image_audit.json`（可选手写）：

```json
{
  "reviewed_images": 35,
  "findings": [],
  "notes": "逐图审阅联系表，未发现证件、门牌、车牌、聊天记录等敏感画面。"
}
```

若发现敏感画面，`findings` 每条写：`{"category":"...","description":"...","work_id":"...","evidence_file":"images/..."}`；脚本会在报告中列为疑似泄露并保留原文/原图引用。

## 7. 输入数据 Schema

采集目录（`--input`）需包含：

```text
data/
├── profile.json          # 作者主页字段、覆盖率
├── works_index.json      # 主页作品卡片顺序（可选但建议）
├── work_<id>.json        # 每条作品的详情（已统一字段）
├── image_audit.json      # 可选：AI 逐图审阅结论
└── avatar_url.txt        # 可选：头像 URL
```

`work_<id>.json` 统一字段：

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
  "video": {"duration": 11900, "cover": ["https://..."], "play": ["https://..."]},
  "comments": [
    {"user": "昵称", "user_url": "//www.douyin.com/user/...", "text": "评论原文", "meta": "2周前·广东", "likes": "0", "is_reply": false}
  ]
}
```

字段缺失时留空；不要把未核实内容写成字段。视频的 `duration` 若来源是 API 毫秒值，统一换算为秒后再写入 `duration_sec` 或保留原值并在脚本里识别（`smtk.py` 兼容两者）。

## 8. 页面提取代码放置建议

- 采集阶段：由 Agent 在浏览器 tab 中执行 `references/collect_playbook.md` 的片段，把每个作品 JSON 写到 `data/`；浏览器工具支持临时本地 HTTP 收集服务时可直接回写，不支持时手动落盘。
- 后处理阶段：只运行 `scripts/smtk.py`，不重复访问网站。
- 若小红书/B站等平台后续接入：新增对应的 `collect_<platform>.md` 和解析器，保持 `work_<id>.json` schema 不变。