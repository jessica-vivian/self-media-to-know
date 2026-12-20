#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Self Media to Know (SMTK) — deterministic post-processing CLI.

Input: 浏览器采集后的 data/ 目录（profile.json、work_*.json、works_index.json、可选 image_audit.json / analysis.json）
Output: 人物画像报告.md/.html、works.csv、comments.csv、evidence.csv、sensitive_findings.csv、联系表、敏感证据目录

边界：只处理公开页面采集到的数据；不联网查询非公开信息；不反向画像评论者。
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import yaml
except Exception:  # pragma: no cover
    yaml = None

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageFont = None

try:
    import imageio_ffmpeg  # type: ignore
except Exception:  # pragma: no cover
    imageio_ffmpeg = None

CST = timezone(timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_RULES = SKILL_ROOT / "references" / "sensitive_rules.yaml"
WARNING_TEXT = "⚠️ 含个人敏感信息，仅限本人本地查看，勿外发。"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36")


# ---------------------------------------------------------------------------
# IO helpers
# ---------------------------------------------------------------------------

def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[warn] 读取失败 {path}: {e}", file=sys.stderr)
        return default


def save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def write_csv(path: Path, header: List[str], rows: Iterable[List[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])


def fmt_ts(ts: Any) -> str:
    if not isinstance(ts, (int, float)) or not ts:
        return ""
    # 抖音 createTime / create_time 常见为秒；若明显是毫秒则换算
    v = float(ts)
    if v > 1e11:
        v = v / 1000.0
    return datetime.fromtimestamp(v, CST).strftime("%Y-%m-%d %H:%M")


def safe_text(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip()


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def normalize_stats(raw: Dict[str, Any]) -> Dict[str, int]:
    raw = raw or {}
    def pick(*keys: str) -> int:
        for k in keys:
            if k in raw and raw[k] is not None:
                try:
                    return int(float(raw[k]))
                except Exception:
                    pass
        return 0
    return {
        "diggCount": pick("diggCount", "digg_count"),
        "commentCount": pick("commentCount", "comment_count"),
        "shareCount": pick("shareCount", "share_count"),
        "collectCount": pick("collectCount", "collect_count"),
        "playCount": pick("playCount", "play_count"),
    }


def normalize_work(obj: Dict[str, Any], fallback_id: str = "") -> Dict[str, Any]:
    # raw API response
    if "aweme_detail" in obj and isinstance(obj["aweme_detail"], dict):
        obj = obj["aweme_detail"]

    wid = safe_text(obj.get("awemeId") or obj.get("aweme_id") or fallback_id)
    stats = normalize_stats(obj.get("stats") or obj.get("statistics") or {})
    desc = safe_text(obj.get("desc") or obj.get("caption") or "")

    hashtags: List[str] = []
    for h in (obj.get("hashtags") or []):
        if h and str(h) not in hashtags:
            hashtags.append(str(h))
    for te in (obj.get("textExtra") or obj.get("text_extra") or []):
        if isinstance(te, dict):
            name = te.get("hashtagName") or te.get("hashtag_name") or te.get("text")
            if name and str(name) not in hashtags:
                hashtags.append(str(name))

    images: List[Dict[str, Any]] = []
    for im in (obj.get("images") or []):
        if not isinstance(im, dict):
            continue
        urls = im.get("urls") or im.get("url_list") or []
        try:
            w = int(im.get("w") or im.get("width") or 0)
            h = int(im.get("h") or im.get("height") or 0)
        except Exception:
            w = h = 0
        images.append({
            "w": w, "h": h, "uri": im.get("uri") or "",
            "urls": [u for u in urls if isinstance(u, str) and u.startswith("http")],
        })

    vraw = obj.get("video") or {}
    vdur = vraw.get("duration") or 0
    try:
        vdur_f = float(vdur)
    except Exception:
        vdur_f = 0.0
    duration_sec = round(vdur_f / 1000.0, 1) if vdur_f > 1000 else vdur_f

    def urls_from(x: Any) -> List[str]:
        if isinstance(x, list):
            return [u for u in x if isinstance(u, str)]
        if isinstance(x, dict):
            arr = x.get("url_list") or x.get("urlList") or []
            return [u for u in arr if isinstance(u, str)]
        return []

    play_urls = vraw.get("play") if isinstance(vraw.get("play"), list) else urls_from(vraw.get("play_addr"))
    cover_urls = vraw.get("cover") if isinstance(vraw.get("cover"), list) else urls_from(vraw.get("cover"))
    origin_cover = vraw.get("origin_cover") if isinstance(vraw.get("origin_cover"), list) else urls_from(vraw.get("origin_cover"))
    video = {
        "duration_sec": duration_sec,
        "play": [u for u in play_urls if u.startswith("http")],
        "cover": [u for u in cover_urls if u.startswith("http")],
        "origin_cover": [u for u in origin_cover if u.startswith("http")],
    }

    comments: List[Dict[str, Any]] = []
    for c in (obj.get("comments") or []):
        if not isinstance(c, dict):
            continue
        text = safe_text(c.get("text"))
        comments.append({
            "user": safe_text(c.get("user")),
            "user_url": safe_text(c.get("user_url")),
            "text": text,
            "has_text": bool(text),
            "meta": safe_text(c.get("meta")),
            "likes": safe_text(c.get("likes")) or "0",
            "is_reply": bool(c.get("is_reply")),
        })

    return {
        "url": safe_text(obj.get("url")) or (f"https://www.douyin.com/video/{wid}" if wid else ""),
        "awemeId": wid,
        "desc": desc,
        "itemTitle": safe_text(obj.get("itemTitle")),
        "createTime": obj.get("createTime") or obj.get("create_time"),
        "mediaType": obj.get("mediaType") or obj.get("media_type"),
        "awemeType": obj.get("awemeType") or obj.get("aweme_type"),
        "stats": stats,
        "hashtags": hashtags,
        "images": images,
        "video": video,
        "music": obj.get("music") if isinstance(obj.get("music"), dict) else None,
        "poi": obj.get("poi"),
        "comments": comments,
    }


def load_works(data_dir: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    index = load_json(data_dir / "works_index.json", []) or []
    files = {}
    for p in sorted(data_dir.glob("work_*.json")):
        obj = load_json(p, None)
        if not isinstance(obj, dict):
            continue
        wid = safe_text(obj.get("awemeId") or obj.get("aweme_id")) or p.stem.replace("work_", "")
        if not wid or wid == "undefined":
            continue
        files[wid] = normalize_work(obj, wid)

    works: List[Dict[str, Any]] = []
    seen = set()
    for i, item in enumerate(index):
        wid = safe_text(item.get("id"))
        if not wid or wid in seen:
            continue
        seen.add(wid)
        w = files.get(wid)
        if not w:
            continue
        w["_order"] = i + 1
        w["_index"] = item
        w["_source"] = item.get("source") or "profile_visible"
        works.append(w)

    # 未在 index 中的补采作品
    rest = [w for wid, w in files.items() if wid not in seen]
    rest.sort(key=lambda x: (x.get("createTime") or 0), reverse=True)
    for w in rest:
        seen.add(w["awemeId"])
        w["_order"] = len(works) + 1
        w["_index"] = {}
        w["_source"] = "extra"
        works.append(w)
    return works, index


# ---------------------------------------------------------------------------
# Privacy rules & comment classification
# ---------------------------------------------------------------------------

def load_rules(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {"categories": []}
    if yaml is None:
        print("[warn] 未安装 PyYAML，敏感规则无法加载；请 pip install pyyaml", file=sys.stderr)
        return {"categories": []}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {"categories": []}


def scan_one_text(text: str, rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return raw matches (category, matched_text, context, confidence, note)."""
    text = safe_text(text)
    if not text:
        return []
    out: List[Dict[str, Any]] = []
    for cat in rules.get("categories", []):
        cid = cat.get("id") or "unknown"
        label = cat.get("label") or cid
        found_by_regex = False
        seen_match = set()
        for p in cat.get("patterns", []) or []:
            rx = p.get("regex") if isinstance(p, dict) else str(p)
            if not rx:
                continue
            try:
                for m in re.finditer(rx, text):
                    val = m.group(0)
                    key = (cid, val)
                    if key in seen_match:
                        continue
                    seen_match.add(key)
                    st, en = max(0, m.start() - 24), min(len(text), m.end() + 24)
                    out.append({
                        "category_id": cid,
                        "category_label": label,
                        "matched_text": val,
                        "context": text[st:en],
                        "confidence": "高（格式规则命中）",
                        "note": (p.get("note") if isinstance(p, dict) else "") or "",
                    })
                    found_by_regex = True
            except re.error as e:
                print(f"[warn] 敏感规则正则错误 {cid}: {e}", file=sys.stderr)
        # 关键词命中（仅当没有正则命中时，避免同类重复）
        if not found_by_regex:
            for kw in (cat.get("keywords") or []):
                if kw and kw in text:
                    out.append({
                        "category_id": cid,
                        "category_label": label,
                        "matched_text": kw,
                        "context": text,
                        "confidence": "中（关键词命中，待人工核实）",
                        "note": "仅出现敏感关键词，未匹配到具体号码/格式",
                    })
                    break
    return out


def scan_all_sensitive(profile: Dict[str, Any], works: List[Dict[str, Any]],
                       image_audit: Dict[str, Any], rules: Dict[str, Any]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []

    def add(source_type: str, field: str, text: str, work_id: str, url: str) -> None:
        for m in scan_one_text(text, rules):
            findings.append({
                "category_id": m["category_id"],
                "category_label": m["category_label"],
                "matched_text": m["matched_text"],
                "context": m["context"],
                "source_type": source_type,
                "source_field": field,
                "work_id": work_id,
                "url": url,
                "confidence": m["confidence"],
                "note": m["note"],
            })

    add("主页", "昵称", safe_text(profile.get("nickname")), "", safe_text(profile.get("profile_url")))
    add("主页", "简介", safe_text(profile.get("bio")), "", safe_text(profile.get("profile_url")))
    for link in profile.get("bio_links") or []:
        add("主页", "简介链接", safe_text(link), "", safe_text(profile.get("profile_url")))

    for w in works:
        add("作品文案", "desc", w.get("desc"), w["awemeId"], w.get("url"))
        for i, c in enumerate(w.get("comments") or []):
            add("评论/回复", f"comment[{i + 1}]", c.get("text"), w["awemeId"], w.get("url"))

    for f in (image_audit.get("findings") or []):
        if not isinstance(f, dict):
            continue
        cid = safe_text(f.get("category")) or "visual"
        findings.append({
            "category_id": cid,
            "category_label": safe_text(f.get("label")) or cid or "画面审阅命中",
            "matched_text": safe_text(f.get("description")),
            "context": safe_text(f.get("description")),
            "source_type": "画面审阅",
            "source_field": safe_text(f.get("evidence_file")),
            "work_id": safe_text(f.get("work_id")),
            "url": "",
            "confidence": safe_text(f.get("confidence")) or "中（画面观察）",
            "note": "来自 image_audit.json 的人工/AI 画面审阅",
        })

    # 去重并编号
    dedup: List[Dict[str, Any]] = []
    seen = set()
    for f in findings:
        key = (f["category_id"], f["matched_text"], f["work_id"], f["source_type"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(f)
    for i, f in enumerate(dedup, 1):
        f["id"] = f"S{i:02d}"
    return dedup


NOISE_RE = re.compile(
    r"^(?:哈+|h+|6+|笑死(?:我了)?|草|好美(?:呀)?|太美了?|好看|帅|牛|绝了|气质|支持|赞|顶|"
    r"啊+|awsl|爱了爱了|路过|打卡|沙发|第一|美|太棒了?)[！!。.，,~～\s]*$",
    re.I,
)
AD_RE = re.compile(r"(加微|加v|私信|主页领|代购|刷单|兼职|优惠券|领券|点击主页|点我头像)", re.I)
INFO_RE = re.compile(
    r"(天津|北京|上海|重庆|河北|河南|山东|山西|广东|广西|四川|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|"
    r"湖北|湖南|陕西|甘肃|云南|贵州|海南|中国香港|香港|澳门|台湾|英国|美国|日本|韩国|"
    r"岁|学校|大学|学院|专业|工作|上班|公司|画师|画家|画画|手绘|临摹|摄影|拍照|喝酒|喝多|"
    r"对象|男朋友|女朋友|老公|老婆|伴侣|恋人|失恋|感情|睡眠|失眠|食欲|宠物|狗|猫|腊肠|巧克力|"
    r"体重|奶茶|咖啡|吃|饭|住|搬家|考研|高考|毕业|老师|同学|朋友|旅行|哪|怎么|为什么|可以|请问|"
    r"吗[？?]?$)"
)


def classify_comment(text: str, user: str, meta: str, is_author: bool, is_reply: bool) -> Tuple[str, str]:
    t = safe_text(text)
    if not t:
        return "空文本/表情", "无文字（可能是图片/表情回复），保留记录"
    if NOISE_RE.match(t):
        return "噪音", "纯情绪/夸奖/刷屏短句"
    if AD_RE.search(t):
        return "噪音", "广告/导流话术"
    if is_author and (is_reply or len(t) <= 20):
        if len(t) <= 2 and not INFO_RE.search(t):
            return "低信息量/互动", "作者短回复，无具体事实"
        return "有信息量", "作者本人回复"
    if "?" in t or "？" in t or INFO_RE.search(t):
        return "有信息量", "含地点/职业/关系/宠物/具体经历/提问等线索"
    if len(t) >= 6:
        return "低信息量/互动", "有具体语义但暂无明确画像事实"
    return "低信息量/互动", "短句互动"


def parse_meta(meta: str) -> Tuple[str, str]:
    meta = safe_text(meta)
    if "·" in meta:
        a, b = meta.rsplit("·", 1)
        return a.strip(), b.strip()
    return meta, ""


# ---------------------------------------------------------------------------
# Media download & contact sheets
# ---------------------------------------------------------------------------

def _ext_from_url(url: str, default: str = "jpg") -> str:
    path = url.split("?")[0]
    m = re.search(r"\.([A-Za-z0-9]{3,5})$", path)
    if m:
        e = m.group(1).lower()
        if e in ("jpg", "jpeg", "png", "webp", "gif", "bmp", "mp4", "webm", "mov"):
            return "jpg" if e == "jpeg" else e
    return default


def download_file(url: str, dest: Path, timeout: int = 30) -> bool:
    if dest.exists() and dest.stat().st_size > 0:
        return True
    if requests is None:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": UA, "Referer": "https://www.douyin.com/"}
    try:
        r = requests.get(url, headers=headers, timeout=timeout, stream=True)
        if r.status_code != 200:
            return False
        tmp = dest.with_suffix(dest.suffix + ".part")
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
        if tmp.stat().st_size < 100:
            tmp.unlink(missing_ok=True)
            return False
        tmp.replace(dest)
        return True
    except Exception:
        return False


def download_one_image(urls: List[str], dest_stem: Path) -> Optional[Path]:
    for u in urls[:3]:
        ext = _ext_from_url(u, "jpg")
        dest = dest_stem.with_suffix("." + ext)
        if download_file(u, dest, timeout=25):
            return dest
    return None


def ffmpeg_exe() -> Optional[str]:
    if imageio_ffmpeg is not None:
        try:
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).exists():
                return exe
        except Exception:
            pass
    return shutil.which("ffmpeg")


def extract_video_frames(video_path: Path, out_dir: Path, duration_sec: float,
                         count: int = 6) -> List[Path]:
    exe = ffmpeg_exe()
    if not exe or not video_path.exists():
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    dur = duration_sec if duration_sec and duration_sec > 0 else 12.0
    frames: List[Path] = []
    for i in range(count):
        frac = (i + 0.5) / count
        t = max(0.0, min(dur - 0.1, dur * frac))
        out = out_dir / f"frame_{i + 1:02d}.jpg"
        if not out.exists():
            try:
                subprocess_run = __import__("subprocess").run
                subprocess_run([exe, "-y", "-ss", f"{t:.2f}", "-i", str(video_path),
                                "-frames:v", "1", "-q:v", "2", str(out)],
                               stdout=__import__("subprocess").DEVNULL,
                               stderr=__import__("subprocess").DEVNULL, timeout=25)
            except Exception:
                pass
        if out.exists() and out.stat().st_size > 100:
            frames.append(out)
    return frames


def download_all_media(works: List[Dict[str, Any]], profile: Dict[str, Any], out_dir: Path,
                       skip_video: bool = False) -> Tuple[Dict[str, List[Path]], Dict[str, Any]]:
    """Download avatar/images/covers/videos; return per-work image paths and video frame paths."""
    media: Dict[str, List[Path]] = {}
    video_frames: Dict[str, List[Path]] = {}
    img_root = out_dir / "images"
    vid_root = out_dir / "videos"
    img_root.mkdir(parents=True, exist_ok=True)

    # avatar
    avatar_url = safe_text(profile.get("avatar_url"))
    if avatar_url:
        ext = _ext_from_url(avatar_url, "jpg")
        download_file(avatar_url, img_root / f"avatar.{ext}", timeout=25)

    jobs = []
    for w in works:
        wid = w["awemeId"]
        media.setdefault(wid, [])
        for idx, im in enumerate(w.get("images") or [], 1):
            dest_dir = img_root / wid
            dest_stem = dest_dir / f"img_{idx:02d}"
            jobs.append(("image", wid, idx, im.get("urls") or [], dest_stem))
        v = w.get("video") or {}
        if v.get("cover") or v.get("origin_cover"):
            cover_urls = v.get("cover") or v.get("origin_cover") or []
            jobs.append(("cover", wid, 0, cover_urls, img_root / wid / "video_cover"))

    def run_job(job):
        kind, wid, idx, urls, stem = job
        p = download_one_image(urls, stem)
        return kind, wid, idx, p

    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = [ex.submit(run_job, j) for j in jobs]
        for fut in as_completed(futs):
            try:
                kind, wid, idx, p = fut.result()
            except Exception:
                continue
            if not p:
                continue
            if kind == "image":
                media.setdefault(wid, []).append(p)
            elif kind == "cover":
                # 封面只加入 media 仅当没有图片
                if not any(x.name.startswith("img_") for x in media.get(wid, [])):
                    media.setdefault(wid, []).append(p)

    # videos & frames (sequential-ish, usually 0-1 video)
    for w in works:
        v = w.get("video") or {}
        if not (v.get("play") or []) or skip_video:
            continue
        wid = w["awemeId"]
        vid_path = vid_root / f"{wid}.mp4"
        ok = False
        for u in (v.get("play") or [])[:2]:
            if download_file(u, vid_path, timeout=60):
                ok = True
                break
        if ok:
            frames = extract_video_frames(vid_path, out_dir / "video_frames" / wid,
                                          float(v.get("duration_sec") or 0))
            video_frames[wid] = frames
    return media, video_frames


def _font(size: int = 16):
    if ImageFont is None:
        return None
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def make_contact_sheet(items: List[Dict[str, Any]], out_path: Path,
                       cols: int = 4, cell_w: int = 300, cell_h: int = 310,
                       thumb: int = 265, title: str = "") -> bool:
    """items: [{label, path, sub}]."""
    if Image is None or ImageDraw is None or not items:
        return False
    font = _font(16)
    title_font = _font(22)
    rows = (len(items) + cols - 1) // cols
    top = 52 if title else 12
    canvas = Image.new("RGB", (cols * cell_w + 12, top + rows * cell_h + 12), "white")
    d = ImageDraw.Draw(canvas)
    if title:
        d.text((14, 14), title, fill=(20, 20, 20), font=title_font)
    for i, it in enumerate(items):
        r, c = divmod(i, cols)
        x = 6 + c * cell_w
        y = top + 4 + r * cell_h
        d.rectangle([x, y, x + cell_w - 8, y + cell_h - 8], outline=(210, 210, 210), width=1)
        p = Path(it["path"])
        try:
            im = Image.open(p)
            im = im.convert("RGB")
            im.thumbnail((thumb, thumb))
            ix = x + (cell_w - 8 - im.width) // 2
            iy = y + 26 + (thumb - im.height) // 2
            canvas.paste(im, (ix, iy))
        except Exception:
            d.text((x + 10, y + 90), "(image decode failed)", fill=(200, 0, 0), font=font)
        label = str(it.get("label") or "")
        sub = str(it.get("sub") or "")
        d.text((x + 6, y + 4), label, fill=(180, 0, 0), font=font)
        if sub:
            d.text((x + 6, y + cell_h - 26), sub[:38], fill=(80, 80, 80), font=_font(13))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=88)
    return True


# ---------------------------------------------------------------------------
# Evidence / analysis helpers
# ---------------------------------------------------------------------------

def default_evidence(profile: Dict[str, Any], works: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ev: List[Dict[str, Any]] = []
    purl = safe_text(profile.get("profile_url"))

    def add(dim, conclusion, etype, conf, source_id, source_url, quote):
        if not conclusion:
            return
        ev.append({
            "id": f"E{len(ev) + 1:02d}", "dimension": dim, "conclusion": conclusion,
            "type": etype, "confidence": conf, "source_work_id": source_id,
            "source_url": source_url, "quote": quote,
        })

    stats = profile.get("stats") or {}
    add("基础身份", f"昵称：{profile.get('nickname', '')}", "平台明示", "高", "", purl, safe_text(profile.get("nickname")))
    if profile.get("douyin_id"):
        add("基础身份", f"抖音号：{profile.get('douyin_id')}", "平台明示", "高", "", purl, safe_text(profile.get("douyin_id")))
    if profile.get("ip_location"):
        add("所在地", f"IP属地：{profile.get('ip_location')}", "平台明示", "高", "", purl, safe_text(profile.get("ip_location")))
    if profile.get("age_text"):
        add("年龄", f"平台年龄标签：{profile.get('age_text')}", "平台明示", "高", "", purl, safe_text(profile.get("age_text")))
    if profile.get("bio"):
        add("简介/关系线索", f"简介：{profile.get('bio')}", "平台明示", "高", "", purl, safe_text(profile.get("bio")))
    if stats:
        add("账号体量", f"关注 {stats.get('following', '')} / 粉丝 {stats.get('followers', '')} / 获赞 {stats.get('likes_received', '')}",
            "平台明示", "高", "", purl, str(stats))
    # 作品内容线索（自动，来自标签/文案）
    draw_works = [w for w in works if any(k in ((w.get("desc") or "") + " " + " ".join(w.get("hashtags") or [])) for k in ("手绘", "临摹", "画", "虞姬", "宫本", "浪客行"))]
    if draw_works:
        ids = ",".join(w["awemeId"] for w in draw_works[:8])
        add("兴趣/技能", f"多条作品涉及手绘/临摹/绘画题材（{len(draw_works)} 条命中）", "本人自述+画面线索", "中-高",
            ids, draw_works[0].get("url"), "；".join((w.get("desc") or "无文案")[:30] for w in draw_works[:4]))
    return ev


def build_analysis_context(profile: Dict[str, Any], works: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "profile": profile,
        "works": [{k: v for k, v in w.items() if k not in ("comments",)} for w in works],
    }


def load_analysis(data_dir: Path, profile: Dict[str, Any], works: List[Dict[str, Any]]) -> Dict[str, Any]:
    a = load_json(data_dir / "analysis.json", None)
    if isinstance(a, dict):
        return a
    # fallback: 自动生成最小分析骨架，要求后续由 Agent 完善
    ev = default_evidence(profile, works)
    return {
        "one_line": "自动骨架：请补充 analysis.json 以获得完整人物画像判读。",
        "summary": [
            f"已采集作品 {len(works)} 条；主页展示信息已提取。",
            "AI 画像结论未写入，请由 Agent 在采集后补充 analysis.json。",
        ],
        "evidence": ev,
        "dimensions": [],
        "low_confidence": [
            {"id": "L01", "clue": "待补充低置信线索", "why": "analysis.json 未提供", "needed": "完成画像判读"}
        ],
        "risks": ["请检查敏感规则命中项，并逐图审阅联系表。"],
        "content_notes": "",
        "comment_notes": "",
        "limitations": ["自动骨架未包含完整判读。"],
        "privacy_conclusion": "见第6节规则扫描结果。",
        "privacy_suggestions": ["如发现敏感信息，请仅本地保存并避免外发。"],
    }


# ---------------------------------------------------------------------------
# Highlighting
# ---------------------------------------------------------------------------

def highlight_for_md(text: str, matches: List[str]) -> str:
    text = safe_text(text)
    if not text or not matches:
        return text
    spans = []
    for m in matches:
        if not m:
            continue
        for mm in re.finditer(re.escape(m), text):
            spans.append((mm.start(), mm.end(), m))
    spans.sort()
    # merge/drop overlaps
    merged = []
    last = 0
    for st, en, m in spans:
        if st < last:
            continue
        merged.append((st, en, m)); last = en
    if not merged:
        return text
    out, cur = [], 0
    for st, en, m in merged:
        out.append(text[cur:st])
        out.append(f'<span style="color:#c00;font-weight:700">{m}</span>⚠️【敏感信息·注意隐私保护】')
        cur = en
    out.append(text[cur:])
    return "".join(out)


def highlight_for_html(text: str, matches: List[str]) -> str:
    raw = highlight_for_md(text, matches)
    # convert md span into class; escape outside parts first is tricky -> simple token protect
    token = "\x00S\x00"
    store = []
    def keep(m):
        store.append(('<span class="sensitive">' + html.escape(m.group(1)) + '</span>'
                      ' <span class="tag">⚠️ 敏感信息·注意隐私保护</span>'))
        return f"{token}{len(store) - 1}{token}"
    tmp = re.sub(r'<span style="color:#c00;font-weight:700">(.*?)</span>⚠️【敏感信息·注意隐私保护】', keep, raw)
    esc = html.escape(tmp)
    for i, s in enumerate(store):
        esc = esc.replace(html.escape(f"{token}{i}{token}"), s)
    return esc


def inline_md_to_html(s: str) -> str:
    # protect md sensitive spans
    store = []
    def keep(m):
        store.append('<span class="sensitive">' + html.escape(m.group(1)) + '</span> <span class="tag">⚠️ 敏感信息·注意隐私保护</span>')
        return f"\x00M{len(store)-1}\x00"
    s = re.sub(r'<span style="color:#c00;font-weight:700">(.*?)</span>⚠️【敏感信息·注意隐私保护】', keep, s)
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<a href="\2" target="_blank" rel="noreferrer">\1</a>', s)
    for i, val in enumerate(store):
        s = s.replace(html.escape(f"\x00M{i}\x00"), val)
    return s


def md_to_html(md: str, title: str) -> str:
    lines = md.splitlines()
    body: List[str] = []
    i = 0
    in_ul = in_ol = False
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            if in_ul: body.append("</ul>"); in_ul = False
            if in_ol: body.append("</ol>"); in_ol = False
            i += 1; continue
        if line.startswith("```"):
            j = i + 1
            code = []
            while j < len(lines) and not lines[j].startswith("```"):
                code.append(lines[j]); j += 1
            body.append("<pre><code>" + html.escape("\n".join(code)) + "</code></pre>")
            i = j + 1; continue
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|\s*-", lines[i + 1]):
            header = [c.strip() for c in line.strip("|").split("|")]
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append([c.strip() for c in lines[j].strip("|").split("|")])
                j += 1
            body.append("<div class='table-wrap'><table><thead><tr>" + "".join(f"<th>{inline_md_to_html(h)}</th>" for h in header) + "</tr></thead><tbody>")
            for r in rows:
                body.append("<tr>" + "".join(f"<td>{inline_md_to_html(c)}</td>" for c in r) + "</tr>")
            body.append("</tbody></table></div>")
            i = j; continue
        if line.startswith("### "):
            if in_ul: body.append("</ul>"); in_ul = False
            if in_ol: body.append("</ol>"); in_ol = False
            body.append(f"<h3>{inline_md_to_html(line[4:])}</h3>"); i += 1; continue
        if line.startswith("## "):
            if in_ul: body.append("</ul>"); in_ul = False
            if in_ol: body.append("</ol>"); in_ol = False
            body.append(f"<h2>{inline_md_to_html(line[3:])}</h2>"); i += 1; continue
        if line.startswith("# "):
            body.append(f"<h1>{inline_md_to_html(line[2:])}</h1>"); i += 1; continue
        if line.startswith("> "):
            if in_ul: body.append("</ul>"); in_ul = False
            if in_ol: body.append("</ol>"); in_ol = False
            body.append(f"<blockquote>{inline_md_to_html(line[2:])}</blockquote>"); i += 1; continue
        if line.strip() == "---":
            body.append("<hr>"); i += 1; continue
        m_ul = re.match(r"^-\s+(.*)$", line)
        m_ol = re.match(r"^\d+\.\s+(.*)$", line)
        if m_ul:
            if in_ol: body.append("</ol>"); in_ol = False
            if not in_ul: body.append("<ul>"); in_ul = True
            body.append(f"<li>{inline_md_to_html(m_ul.group(1))}</li>"); i += 1; continue
        if m_ol:
            if in_ul: body.append("</ul>"); in_ul = False
            if not in_ol: body.append("<ol>"); in_ol = True
            body.append(f"<li>{inline_md_to_html(m_ol.group(1))}</li>"); i += 1; continue
        if in_ul: body.append("</ul>"); in_ul = False
        if in_ol: body.append("</ol>"); in_ol = False
        body.append(f"<p>{inline_md_to_html(line)}</p>")
        i += 1
    if in_ul: body.append("</ul>")
    if in_ol: body.append("</ol>")
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root{{--red:#c00000;--bg:#fbfbfb;--line:#e5e5e5;}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;line-height:1.72;color:#222;background:var(--bg);margin:0;padding:0 0 60px;}}
.warn{{position:sticky;top:0;z-index:9;background:#c00000;color:#fff;padding:10px 18px;font-weight:700;box-shadow:0 2px 8px rgba(0,0,0,.15);}}
main{{max-width:1080px;margin:24px auto;background:#fff;padding:30px 36px;border:1px solid var(--line);border-radius:10px;}}
h1{{font-size:26px;border-bottom:3px solid var(--red);padding-bottom:10px;}}
h2{{font-size:20px;margin-top:30px;border-left:5px solid var(--red);padding-left:10px;}}
h3{{font-size:17px;margin-top:22px;color:#333;}}
blockquote{{margin:12px 0;padding:10px 14px;background:#fff7f7;border-left:4px solid var(--red);color:#444;}}
.sensitive{{color:var(--red);font-weight:700;background:#fff1f0;padding:1px 4px;border-radius:3px;}}
.tag{{color:#fff;background:var(--red);font-size:12px;padding:1px 6px;border-radius:4px;}}
.table-wrap{{overflow-x:auto;margin:12px 0;}}
table{{border-collapse:collapse;width:100%;font-size:14px;}}
th,td{{border:1px solid #ddd;padding:7px 9px;vertical-align:top;text-align:left;}}
th{{background:#f4f4f4;white-space:nowrap;}}
a{{color:#0b57d0;}}
code{{background:#f2f2f2;padding:1px 4px;border-radius:3px;}}
hr{{border:0;border-top:1px solid var(--line);margin:24px 0;}}
</style></head><body>
<div class="warn">{html.escape(WARNING_TEXT)}</div>
<main>{''.join(body)}</main>
</body></html>"""


# ---------------------------------------------------------------------------
# Build main
# ---------------------------------------------------------------------------

def build(args: argparse.Namespace) -> int:
    data_dir = Path(args.input).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sensitive_evidence").mkdir(exist_ok=True)

    profile = load_json(data_dir / "profile.json", {}) or {}
    works, index = load_works(data_dir)
    image_audit = load_json(data_dir / "image_audit.json", {}) or {}
    rules = load_rules(Path(args.rules).resolve() if args.rules else DEFAULT_RULES)
    analysis = load_analysis(data_dir, profile, works)

    # 1) privacy scan
    findings = scan_all_sensitive(profile, works, image_audit, rules)
    # map work_id -> matched texts for highlighting
    matches_by_work: Dict[str, List[str]] = {}
    for f in findings:
        if f.get("work_id"):
            matches_by_work.setdefault(f["work_id"], []).append(f["matched_text"])
    profile_matches = [f["matched_text"] for f in findings if not f.get("work_id")]

    # 2) classify comments & build CSVs
    work_rows = []
    comment_rows = []
    comment_stats = {"total": 0, "有信息量": 0, "低信息量/互动": 0, "噪音": 0, "空文本/表情": 0}
    info_comments: List[Dict[str, Any]] = []
    author_replies = 0
    sec_uid = safe_text(profile.get("sec_uid"))
    nickname = safe_text(profile.get("nickname"))

    for w in works:
        wid = w["awemeId"]
        meta = w.get("_index") or {}
        desc = w.get("desc") or ""
        w_stats = w.get("stats") or {}
        captured = len(w.get("comments") or [])
        need = w_stats.get("commentCount", 0)
        notes = []
        if w.get("_source") == "test_link":
            notes.append("测试链接入口（不在主页前18条列表）")
        if need and captured < need:
            notes.append(f"评论抓到{captured}/{need}，部分回复需登录/未展开")
        if w.get("_source") == "profile_visible" and (profile.get("coverage") or {}).get("gate_note"):
            pass

        work_rows.append([
            w["_order"], wid, "视频" if w.get("mediaType") == 4 or (w.get("video") or {}).get("duration_sec", 0) > 0 else "图文",
            fmt_ts(w.get("createTime")), desc, "、".join(w.get("hashtags") or []),
            w_stats.get("diggCount", 0), need, captured, w_stats.get("collectCount", 0), w_stats.get("shareCount", 0),
            len(w.get("images") or []), (w.get("video") or {}).get("duration_sec", 0) if (w.get("video") or {}).get("duration_sec") else "",
            ((w.get("music") or {}).get("title") or ""), w.get("url") or f"https://www.douyin.com/note/{wid}",
            "；".join(notes)
        ])

        for ci, c in enumerate(w.get("comments") or [], 1):
            is_author = bool((sec_uid and sec_uid in (c.get("user_url") or "")) or
                             (nickname and c.get("user") in (nickname, nickname + "作者")))
            cat, reason = classify_comment(c.get("text", ""), c.get("user", ""), c.get("meta", ""),
                                           is_author, bool(c.get("is_reply")))
            comment_stats["total"] += 1
            comment_stats[cat] = comment_stats.get(cat, 0) + 1
            if is_author:
                author_replies += 1
            matched_cats = []
            for f in findings:
                if f.get("work_id") == wid and f.get("source_type") == "评论/回复" and f.get("matched_text") and f["matched_text"] in (c.get("text") or ""):
                    matched_cats.append(f["id"] + ":" + f["category_label"])
            time_text, ip = parse_meta(c.get("meta", ""))
            c_note = []
            if not c.get("has_text"):
                c_note.append("原文为空（图片/表情）")
            if is_author:
                c_note.append("作者/账号主回复")
            comment_rows.append([
                wid, ci, c.get("user", ""), c.get("user_url", ""),
                c.get("text", ""), c.get("meta", ""), c.get("likes", "0"),
                "是" if c.get("is_reply") else "否", cat, reason,
                "、".join(matched_cats), "；".join(c_note)
            ])
            if cat == "有信息量":
                info_comments.append({
                    "work_id": wid, "index": ci, "user": c.get("user", ""), "text": c.get("text", ""),
                    "meta": c.get("meta", ""), "is_reply": bool(c.get("is_reply")), "is_author": is_author,
                    "url": w.get("url") or f"https://www.douyin.com/note/{wid}",
                })

    write_csv(out_dir / "works.csv",
              ["序号", "作品ID", "类型", "发布时间", "文案", "话题", "点赞", "页面评论数", "实抓评论数",
               "收藏", "分享", "图片数", "视频时长秒", "音乐/原声", "链接", "采集备注"],
              work_rows)
    write_csv(out_dir / "comments.csv",
              ["作品ID", "评论序号", "评论者公开昵称", "评论者主页(不访问)", "评论原文", "时间与IP", "点赞",
               "是否回复", "信息类别", "判定理由", "命中敏感规则", "备注"],
              comment_rows)

    # 3) evidence
    evidence = analysis.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        evidence = default_evidence(profile, works)
    write_csv(out_dir / "evidence.csv",
              ["编号", "画像维度", "结论", "证据类型", "置信度", "来源作品ID", "来源链接", "原文/观察"],
              [[e.get("id", ""), e.get("dimension", ""), e.get("conclusion", ""), e.get("type", ""),
                e.get("confidence", ""), e.get("source_work_id", ""), e.get("source_url", ""),
                e.get("quote", "")] for e in evidence])

    write_csv(out_dir / "sensitive_findings.csv",
              ["编号", "类别", "命中内容(完整保留)", "上下文", "来源类型", "来源字段", "作品ID", "链接",
               "置信度", "说明", "处置建议"],
              [[f["id"], f["category_label"], f["matched_text"], f["context"], f["source_type"],
                f["source_field"], f["work_id"], f["url"], f["confidence"], f["note"],
                "正文完整展示并标红；注意隐私保护，仅本地查看，勿外发"] for f in findings])

    # 4) media & contact sheets
    media: Dict[str, List[Path]] = {}
    video_frames: Dict[str, List[Path]] = {}
    if not args.no_download:
        try:
            media, video_frames = download_all_media(works, profile, out_dir, skip_video=args.skip_video)
        except Exception as e:
            print(f"[warn] 媒体下载失败：{e}", file=sys.stderr)
    else:
        # try existing files
        for w in works:
            wid = w["awemeId"]
            media[wid] = sorted((out_dir / "images" / wid).glob("img_*")) if (out_dir / "images" / wid).exists() else []
            video_frames[wid] = sorted((out_dir / "video_frames" / wid).glob("frame_*.jpg")) if (out_dir / "video_frames" / wid).exists() else []

    sheet_written = []
    if not args.no_sheet and Image is not None:
        # full sheet
        items = []
        overview = []
        for w in works:
            wid = w["awemeId"]
            label_w = f"W{w['_order']:02d}"
            imgs = list(media.get(wid, []))
            if not imgs:
                # fallback download failed; try index cover path not saved
                pass
            for j, p in enumerate(imgs, 1):
                items.append({"label": f"{label_w}-{j}", "path": p,
                              "sub": f"{wid[-6:]} {fmt_ts(w.get('createTime'))[:10]}"})
            if imgs:
                overview.append({"label": label_w, "path": imgs[0],
                                 "sub": f"{wid[-6:]} {fmt_ts(w.get('createTime'))[:10]}"})
            for j, fp in enumerate(video_frames.get(wid, []), 1):
                items.append({"label": f"{label_w}-V{j}", "path": fp,
                              "sub": f"video frame {wid[-6:]}"})
        # avatar first
        avatar = next(iter((out_dir / "images").glob("avatar.*")), None)
        if avatar:
            overview.insert(0, {"label": "AVATAR", "path": avatar, "sub": "公开头像"})
        if items:
            if make_contact_sheet(items, out_dir / "contact_sheet_01.jpg", cols=4, title="全部图片 / 视频帧联系表"):
                sheet_written.append("contact_sheet_01.jpg")
        if overview:
            if make_contact_sheet(overview, out_dir / "contact_sheet_overview.jpg", cols=4, title="每作品首图总览"):
                sheet_written.append("contact_sheet_overview.jpg")

    # 5) sensitive evidence folder
    ev_dir = out_dir / "sensitive_evidence"
    for old in ev_dir.glob("*"):
        if old.is_file():
            old.unlink()
    if findings:
        for f in findings:
            # copy source image if visual finding references existing file
            copied = ""
            display_file = ""
            if f["source_type"] == "画面审阅" and f["source_field"]:
                src = out_dir / f["source_field"]
                if src.exists():
                    dst = ev_dir / f"{f['id']}_{f['category_id']}{src.suffix}"
                    shutil.copy2(src, dst)
                    copied = f"原图：{dst.name}"
                    display_file = dst.name
            if not copied and Image is not None and ImageDraw is not None:
                # 文本证据卡（明确标注不是页面截图）
                W, H = 1100, 260
                card = Image.new("RGB", (W, H), "white")
                d = ImageDraw.Draw(card)
                d.rectangle([0, 0, W - 1, H - 1], outline=(192, 0, 0), width=3)
                f1, f2 = _font(22), _font(17)
                d.text((24, 18), f"{f['id']}｜{f['category_label']}｜文本证据卡（非页面截图）", fill=(192, 0, 0), font=f1)
                txt = f"命中内容：{f['matched_text']}\n来源：{f['source_type']} / {f['source_field']} / 作品 {f['work_id'] or '主页'}\n上下文：{f['context'][:160]}"
                y = 62
                for line in txt.splitlines():
                    # simple wrap by chars
                    while len(line) > 54:
                        d.text((24, y), line[:54], fill=(20, 20, 20), font=f2); y += 26; line = line[54:]
                    d.text((24, y), line, fill=(20, 20, 20), font=f2); y += 28
                card.save(ev_dir / f"{f['id']}_{f['category_id']}_证据卡.png")
                display_file = f"{f['id']}_{f['category_id']}_证据卡.png"
            if display_file:
                f["_evidence_file"] = display_file
        (ev_dir / "README.txt").write_text(
            "敏感证据目录\n- 文件名以 S01、S02… 对应 sensitive_findings.csv 的编号。\n"
            "- 来源为图片的命中：复制原图；来源为文本的命中：生成“文本证据卡（非页面截图）”。\n"
            "- 所有内容仅限本人本地核对，请勿外发。\n", encoding="utf-8")
    else:
        (ev_dir / "README.txt").write_text(
            "本次未命中 sensitive_rules.yaml 中的敏感信息规则，也没有画面审阅敏感发现。\n"
            "如后续发现新类型，请追加规则并重新运行 smtk.py build。\n", encoding="utf-8")

    # 6) markdown report
    md: List[str] = []
    title = f"{nickname or '账号'}｜公开账号人物画像与个人隐私泄露审计"
    md.append(f"# {title}\n")
    md.append(f"> {WARNING_TEXT}")
    md.append(f"> 采集时间：{profile.get('collected_at', '')} ｜ 平台：抖音 ｜ 采集方式：Browser Use 公开页面（{(profile.get('coverage') or {}).get('login_state', '状态未知')}）")
    md.append(f"> 输出深度：深度标准版 ｜ 报告生成：{datetime.now(CST).strftime('%Y-%m-%d %H:%M')} (UTC+8)\n")

    md.append("## 0. 一页结论\n")
    md.append(f"- **账号是谁**：{nickname or '—'}（抖音号：{profile.get('douyin_id') or '—'}；主页 IP 属地：{profile.get('ip_location') or '—'}；年龄标签：{profile.get('age_text') or '—'}）")
    md.append(f"- **内容是什么**：采集 {len(works)} 条作品；图文 {sum(1 for w in works if not ((w.get('video') or {}).get('duration_sec', 0) > 0))} 条 / 视频 {sum(1 for w in works if (w.get('video') or {}).get('duration_sec', 0) > 0)} 条。")
    for s in (analysis.get("summary") or [])[:4]:
        md.append(f"- {highlight_for_md(s, profile_matches)}")
    md.append(f"- **隐私暴露风险**：{highlight_for_md(analysis.get('privacy_conclusion') or ('未命中当前敏感规则' if not findings else f'命中 {len(findings)} 项，详见第6节'), [f['matched_text'] for f in findings])}")
    cv = profile.get("coverage") or {}
    md.append(f"- **覆盖限制**：主页显示 {cv.get('claimed_works', '—')} 条作品，公开页面采集 {len(works)} 条（可见 {cv.get('visible_works', '—')} + 链接补采 {cv.get('extra_by_link', '—')}）；{(cv.get('gate_note') or '')}\n")

    md.append("## 1. 账号档案（平台明示）\n")
    md.append("| 字段 | 页面原文 | 来源 |")
    md.append("|---|---|---|")
    purl = profile.get("profile_url", "")
    md.append(f"| 昵称 | {highlight_for_md(profile.get('nickname', ''), profile_matches)} | [主页]({purl}) |")
    md.append(f"| 抖音号 | {highlight_for_md(profile.get('douyin_id', ''), profile_matches)} | 主页 |")
    md.append(f"| IP属地 | {profile.get('ip_location', '') or '—'} | 主页 |")
    md.append(f"| 年龄标签 | {profile.get('age_text', '') or '—'} | 主页 |")
    md.append(f"| 简介 | {highlight_for_md(profile.get('bio', '') or '—', profile_matches)} | 主页 |")
    st = profile.get("stats") or {}
    md.append(f"| 关注 / 粉丝 / 获赞 | {st.get('following', '—')} / {st.get('followers', '—')} / {st.get('likes_received', '—')} | 主页 |")
    md.append(f"| 作品数 / 喜欢 | {st.get('works_count', '—')} / {st.get('likes_given', '—')} | 主页 |")
    if profile.get("bio_links"):
        md.append(f"| 简介关联 | {highlight_for_md('；'.join(profile.get('bio_links')), profile_matches)} | 主页 |")
    md.append(f"| UID / sec_uid | {profile.get('uid', '—')} / `{profile.get('sec_uid', '—')}` | 主页 URL/SSR |\n")

    md.append("## 2. 覆盖范围与采集说明\n")
    md.append(f"- 主页显示作品总数：**{cv.get('claimed_works', '—')}**")
    md.append(f"- 实际采集：**{len(works)}** 条（主页公开可见 {cv.get('visible_works', '—')} 条 + 测试链接补采 {cv.get('extra_by_link', '—')} 条）")
    md.append(f"- 登录门槛说明：{cv.get('gate_note', '—')}")
    md.append(f"- 评论抓取：原始 **{comment_stats['total']}** 条；有信息量 **{comment_stats['有信息量']}** 条；低信息量/互动 **{comment_stats['低信息量/互动']}** 条；噪音 **{comment_stats['噪音']}** 条；空文本/表情 **{comment_stats['空文本/表情']}** 条。")
    md.append(f"- 评论缺失说明：{cv.get('comments_note', '—')}（逐条见 `comments.csv`）")
    md.append(f"- 图片/视频：已下载图片 {sum(len(v) for v in media.values())} 张；视频帧 {sum(len(v) for v in video_frames.values())} 张；联系表 {', '.join(sheet_written) if sheet_written else '未生成（缺少 Pillow 或图片）'}。\n")

    md.append("## 3. 人物画像\n")
    if analysis.get("dimensions"):
        md.append("### 3.1 画像维度\n")
        for d in analysis["dimensions"]:
            md.append(f"- **{d.get('dimension', '')}**（置信度：{d.get('confidence', '未标注')}）：{highlight_for_md(d.get('conclusion', ''), [f['matched_text'] for f in findings])}")
        md.append("")
    md.append("### 3.2 证据表摘要\n")
    md.append("| 编号 | 维度 | 结论 | 证据类型 | 置信度 | 来源 |")
    md.append("|---|---|---|---|---|---|")
    for e in evidence:
        src = ""
        if e.get("source_work_id"):
            src = f"{e.get('source_work_id')}"
            if e.get("source_url"):
                src = f"[{src}]({e.get('source_url')})"
        else:
            src = "主页"
        md.append(f"| {e.get('id', '')} | {e.get('dimension', '')} | {highlight_for_md(e.get('conclusion', ''), [f['matched_text'] for f in findings])} | {e.get('type', '')} | {e.get('confidence', '')} | {src} |")
    md.append("\n> 完整证据表见 `evidence.csv`。\n")

    md.append("## 4. 作品内容分析\n")
    if analysis.get("content_notes"):
        md.append(analysis["content_notes"] + "\n")
    # basic stats
    type_counts: Dict[str, int] = {}
    for w in works:
        k = "视频" if (w.get("video") or {}).get("duration_sec", 0) > 0 or w.get("mediaType") == 4 else "图文"
        type_counts[k] = type_counts.get(k, 0) + 1
    total_digg = sum((w.get("stats") or {}).get("diggCount", 0) for w in works)
    total_comments = sum((w.get("stats") or {}).get("commentCount", 0) for w in works)
    md.append(f"- 内容类型：图文 {type_counts.get('图文', 0)} 条 / 视频 {type_counts.get('视频', 0)} 条")
    md.append(f"- 采集作品点赞合计：{total_digg}；页面评论数合计：{total_comments}")
    # time range
    ts = [w.get("createTime") for w in works if w.get("createTime")]
    if ts:
        md.append(f"- 采集作品时间跨度：{fmt_ts(min(ts))[:10]} ～ {fmt_ts(max(ts))[:10]}")
    tag_count: Dict[str, int] = {}
    for w in works:
        for t in w.get("hashtags") or []:
            tag_count[t] = tag_count.get(t, 0) + 1
    if tag_count:
        md.append("- 高频话题：" + "、".join(f"{k}（{v}）" for k, v in sorted(tag_count.items(), key=lambda x: -x[1])[:10]))
    md.append("- 逐条作品摘要与采集备注见 `works.csv`。\n")

    md.append("## 5. 评论区分析\n")
    md.append(f"- 原始评论 **{comment_stats['total']}** 条；去噪后“有信息量” **{comment_stats['有信息量']}** 条；低信息量/互动 **{comment_stats['低信息量/互动']}** 条；噪音 **{comment_stats['噪音']}** 条（只计数）；空文本/表情 **{comment_stats['空文本/表情']}** 条。")
    md.append(f"- 作者/账号主回复 **{author_replies}** 条。")
    md.append("")
    if analysis.get("comment_notes"):
        md.append(analysis["comment_notes"])
    md.append("\n### 有信息量评论（重点留意）\n")
    if info_comments:
        for i, c in enumerate(info_comments, 1):
            tags = []
            if c["is_author"]:
                tags.append("作者回复")
            if c["is_reply"]:
                tags.append("楼中楼回复")
            tag_s = ("｜" + "、".join(tags)) if tags else ""
            txt = highlight_for_md(c["text"], matches_by_work.get(c["work_id"], []))
            md.append(f"{i}. **{c['user'] or '匿名'}**（{c['meta']}）：「{txt}」{tag_s} — 来源：[{c['work_id']}]({c['url']})")
    else:
        md.append("_本次没有抓取到“有信息量”评论；原始评论见 `comments.csv`，噪音只计数。_")
    md.append("\n> 去噪口径：纯夸奖/情绪/刷屏/广告只计数；原始评论全量保留在 `comments.csv`。未访问任何评论者主页、粉丝或其他作品，不做反向画像。\n")

    md.append("## 6. 个人隐私泄露审计\n")
    md.append("### 6.1 规则命中\n")
    if findings:
        md.append(f"共命中 **{len(findings)}** 条；以下完整展示原文并标红，便于核对真实性。\n")
        for f in findings:
            ctx = highlight_for_md(f["context"], [f["matched_text"]])
            src = f"{f['source_type']} / {f['source_field']}"
            if f.get("_evidence_file"):
                src = f"证据文件 `sensitive_evidence/{f['_evidence_file']}`（{f['source_type']}）"
            if f.get("work_id"):
                src += f" / 作品 {f['work_id']}"
            md.append(f"- **{f['id']}｜{f['category_label']}**：{highlight_for_md(f['matched_text'], [f['matched_text']])}；来源：{src}；置信度：{f['confidence']}；{f['note']}；⚠️ 注意隐私保护。")
            md.append(f"  - 上下文：{ctx}")
    else:
        md.append("本次未命中 `references/sensitive_rules.yaml` 中的敏感信息规则。")
    md.append("\n### 6.2 人工/AI 画面审阅\n")
    md.append(f"- 已审阅图片：{image_audit.get('reviewed_images', sum(len(v) for v in media.values()))} 张；视频帧：{sum(len(v) for v in video_frames.values())} 张。")
    md.append(f"- 观察结论：{image_audit.get('notes') or '未提供 image_audit.json；请人工/AI 逐图查看联系表后补充。'}")
    if image_audit.get("findings"):
        for fnd in image_audit["findings"]:
            if not isinstance(fnd, dict):
                continue
            label = fnd.get("label") or fnd.get("category") or "画面线索"
            wid = fnd.get("work_id") or ""
            conf = fnd.get("confidence") or ""
            md.append(f"- ⚠️ **{label}**（作品 {wid}；置信度：{conf}）：已在 6.1 列为敏感命中并生成证据文件，详见 `sensitive_evidence/`。")
    md.append("\n### 6.3 风险建议\n")
    for r in (analysis.get("privacy_suggestions") or ["如后续发现敏感信息，请仅本地保存并避免外发。"]):
        md.append(f"- {highlight_for_md(r, profile_matches)}")
    if analysis.get("risks"):
        for r in analysis["risks"]:
            md.append(f"- {highlight_for_md(r, profile_matches)}")
    md.append("")

    md.append("## 7. 低置信度 / 待核实（不删除）\n")
    md.append("| 编号 | 低置信线索 | 为什么低置信 | 需要什么证据 |")
    md.append("|---|---|---|---|")
    for lc in (analysis.get("low_confidence") or []):
        md.append(f"| {lc.get('id', '')} | {highlight_for_md(lc.get('clue', ''), [f['matched_text'] for f in findings])} | {lc.get('why', '')} | {lc.get('needed', '')} |")
    md.append("")

    md.append("## 8. 局限与未决问题\n")
    for lim in (analysis.get("limitations") or ["平台展示信息可能过期。"]) :
        md.append(f"- {lim}")
    md.append("")

    md.append("## 9. 附件清单\n")
    md.append("- `works.csv`：全量作品明细")
    md.append("- `comments.csv`：全量评论原文（含信息类别与噪音计数列）")
    md.append("- `evidence.csv`：画像证据表")
    md.append("- `sensitive_findings.csv`：敏感信息命中表")
    md.append("- `contact_sheet_01.jpg`：全部图片/视频帧联系表")
    md.append("- `contact_sheet_overview.jpg`：每作品首图总览")
    md.append("- `sensitive_evidence/`：敏感证据截图/证据卡（如有）")
    md.append("- `人物画像报告.html`：带红色高亮的本地预览版")
    md.append("- `images/`、`video_frames/`、`videos/`：下载的媒体")

    report_md = "\n".join(md) + "\n"
    (out_dir / "人物画像报告.md").write_text(report_md, encoding="utf-8")
    (out_dir / "人物画像报告.html").write_text(md_to_html(report_md, title), encoding="utf-8")

    # 7) summary json for validation / user
    summary = {
        "platform": "douyin",
        "account": nickname,
        "works_collected": len(works),
        "works_claimed": cv.get("claimed_works"),
        "comments_total": comment_stats["total"],
        "comments_info": comment_stats["有信息量"],
        "comments_low": comment_stats["低信息量/互动"],
        "comments_noise": comment_stats["噪音"],
        "comments_empty": comment_stats["空文本/表情"],
        "sensitive_findings": len(findings),
        "images_downloaded": sum(len(v) for v in media.values()),
        "video_frames": sum(len(v) for v in video_frames.values()),
        "contact_sheets": sheet_written,
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "warning": WARNING_TEXT,
    }
    save_json(out_dir / "build_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------------------
# Validate
# ---------------------------------------------------------------------------

def validate(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).resolve()
    required = ["人物画像报告.md", "人物画像报告.html", "works.csv", "comments.csv",
                "evidence.csv", "sensitive_findings.csv", "build_summary.json", "sensitive_evidence"]
    errors = []
    for f in required:
        if not (out_dir / f).exists():
            errors.append(f"缺少 {f}")
    summary = load_json(out_dir / "build_summary.json", {}) or {}
    report_md = (out_dir / "人物画像报告.md").read_text(encoding="utf-8") if (out_dir / "人物画像报告.md").exists() else ""
    report_html = (out_dir / "人物画像报告.html").read_text(encoding="utf-8") if (out_dir / "人物画像报告.html").exists() else ""
    if WARNING_TEXT not in report_md:
        errors.append("Markdown 报告缺少顶部隐私警告")
    if WARNING_TEXT not in report_html:
        errors.append("HTML 报告缺少顶部隐私警告")
    if ".sensitive" not in report_html:
        errors.append("HTML 报告缺少 .sensitive 红色样式")
    if "低置信度" not in report_md:
        errors.append("报告缺少低置信度区块")

    def csv_len(name):
        p = out_dir / name
        if not p.exists():
            return -1
        with open(p, "r", encoding="utf-8-sig") as f:
            return max(0, sum(1 for _ in csv.reader(f)) - 1)

    works_n = csv_len("works.csv")
    comments_n = csv_len("comments.csv")
    sens_n = csv_len("sensitive_findings.csv")
    if summary.get("works_collected") != works_n:
        errors.append(f"works.csv 行数 {works_n} != summary {summary.get('works_collected')}")
    if summary.get("comments_total") != comments_n:
        errors.append(f"comments.csv 行数 {comments_n} != summary {summary.get('comments_total')}")
    if summary.get("sensitive_findings") != sens_n:
        errors.append(f"sensitive_findings.csv 行数 {sens_n} != summary {summary.get('sensitive_findings')}")
    if sens_n > 0:
        for i in range(1, sens_n + 1):
            sid = f"S{i:02d}"
            if not any((out_dir / "sensitive_evidence").glob(sid + "_*")):
                errors.append(f"敏感命中 {sid} 缺少对应证据文件")
    result = {"ok": not errors, "errors": errors, "out_dir": str(out_dir),
              "works": works_n, "comments": comments_n, "sensitive": sens_n}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(prog="smtk.py", description="Self Media to Know post-processing CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="从采集数据生成报告、CSV 与联系表")
    b.add_argument("--input", required=True, help="包含 profile.json / work_*.json 的 data 目录")
    b.add_argument("--out", required=True, help="输出目录")
    b.add_argument("--rules", default="", help="可选：自定义 sensitive_rules.yaml 路径")
    b.add_argument("--no-download", action="store_true", help="不重新下载媒体（使用已有 images/video_frames）")
    b.add_argument("--skip-video", action="store_true", help="不下载/抽帧视频")
    b.add_argument("--no-sheet", action="store_true", help="不生成联系表")
    b.set_defaults(func=build)

    v = sub.add_parser("validate", help="校验输出完整性与一致性")
    v.add_argument("--out", required=True, help="输出目录")
    v.set_defaults(func=validate)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())