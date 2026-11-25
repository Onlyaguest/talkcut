"""扒参考片：抖音 / 小红书 / 视频号 / B站 / YouTube 链接，或本地文件 → 下载、转文字稿、量节奏、抽画面联系表，
写成「参考/<平台>_<作者>_<标题>/拆解.md」，给 AI 读完和用户聊「哪些能仿、怎么用在访谈里」。

- 小红书、B站、YouTube 等：yt-dlp。
- 抖音：用本机浏览器打开视频页，读页面自己取到的视频信息（yt-dlp 的抖音解析目前要签名，坏的）。
- 视频号：不登录微信拿不到视频本身。先用浏览器读标题和作者，再去 B站 搜同一条（很多作者多平台同发）；
  找不到就请用户用录屏或手机「保存」后把文件给我。
只做「看和学」：参考片放在素材文件夹的「参考」里，不进成片，不转发。
"""
from __future__ import annotations

import json
import re
import statistics as stats
import time
from pathlib import Path
from types import SimpleNamespace

from . import media

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


class RefError(RuntimeError):
    pass


# ---------------- 认链接 ----------------

def detect(text: str) -> tuple[str, str]:
    """返回 (平台, 链接或文件路径)。用户直接粘贴分享口令也行，会从里面挑出链接。"""
    p = Path(text.strip().strip('"'))
    if p.exists():
        return "file", str(p.resolve())
    m = re.search(r"https?://[^\s，。]+", text)
    if not m:
        raise RefError("没认出链接。把分享出来的整段话或链接贴过来，或者给本地视频文件的路径。")
    u = m.group(0).rstrip("~）)】」")
    host = re.sub(r"^https?://", "", u).split("/")[0].lower()
    if "douyin" in host or "iesdouyin" in host:
        return "douyin", u
    if "xhslink" in host or "xiaohongshu" in host or "rednote" in host:
        return "xhs", u
    if "weixin.qq.com" in host or "channels.weixin" in host:
        return "sph", u
    if "bilibili" in host or "b23.tv" in host:
        return "bili", u
    return "other", u


def _resolve(u: str) -> str:
    import requests

    try:
        return requests.get(u, headers={"User-Agent": UA}, timeout=15, allow_redirects=True).url
    except Exception:
        return u


def _safe(s: str, n: int = 24) -> str:
    s = re.sub(r"[#@][^\s#@]+", "", s or "")
    s = re.sub(r'[\\/:*?"<>|\s]+', "", s)
    return s[:n] or "无标题"


# ---------------- 各平台下载 ----------------

def _ytdlp(u: str, out: Path, *, cookies_browser: str | None = None) -> dict:
    import yt_dlp

    from .media import ffmpeg_bin

    opts = {"outtmpl": str(out / "视频.%(ext)s"), "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
            "merge_output_format": "mp4", "quiet": True, "noprogress": True, "writethumbnail": True,
            "ffmpeg_location": str(Path(ffmpeg_bin()[0]).parent), "retries": 3}
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(u, download=True)
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0]
    return {"标题": info.get("title"), "作者": info.get("uploader") or info.get("channel"), "时长秒": info.get("duration"),
            "点赞": info.get("like_count"), "评论": info.get("comment_count"), "收藏": info.get("favorite_count") or info.get("collect_count"),
            "转发": info.get("repost_count"), "播放": info.get("view_count"), "发布": info.get("upload_date"),
            "简介": (info.get("description") or "")[:1000], "标签": info.get("tags") or [], "原链接": info.get("webpage_url") or u}


def _download(url: str, dst: Path, headers: dict, cookies: list[dict] | None = None):
    import requests

    jar = {c["name"]: c["value"] for c in (cookies or [])}
    # B站 CDN 不带 Range 会回 567/403（11-23 实测），带上「从头要」对其他站也无害
    with requests.get(url, headers={"Range": "bytes=0-", **headers}, cookies=jar, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(dst, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    if dst.stat().st_size < 50_000:
        raise RefError("下载到的文件太小，多半被拦了。")


def fetch_bili(u: str, out: Path) -> dict:
    """B站：先 yt-dlp；被拦（412）就走 B站 自己的公开接口（不登录最高 720p）。"""
    try:
        return _ytdlp(u, out)
    except Exception as e:
        first = str(e)
    import requests

    full = _resolve(u) if "b23.tv" in u else u
    m = re.search(r"(BV[0-9A-Za-z]{10})", full)
    if not m:
        raise RefError(f"B站没取到：{first[:150]}")
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": "https://www.bilibili.com/"})
    s.get("https://www.bilibili.com/", timeout=15)
    v = s.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": m.group(1)}, timeout=15).json()
    if v.get("code") != 0:
        raise RefError(f"B站没取到：{v.get('message')}")
    d = v["data"]
    pl = s.get("https://api.bilibili.com/x/player/playurl", params={"bvid": m.group(1), "cid": d["cid"], "qn": 64, "fnval": 1},
               timeout=15).json()
    durl = ((pl.get("data") or {}).get("durl") or [])
    if not durl:
        raise RefError(f"B站没给视频地址：{pl.get('message')}")
    ck = [{"name": k, "value": v} for k, v in s.cookies.items()]
    last = None
    for x in [durl[0]["url"], *(durl[0].get("backup_url") or [])]:
        try:
            _download(x, out / "视频.mp4", {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}, ck)
            break
        except Exception as e:
            last = e
    else:
        raise RefError(f"B站视频下载失败：{last}")
    st = d.get("stat") or {}
    return {"标题": d.get("title"), "作者": (d.get("owner") or {}).get("name"), "时长秒": d.get("duration"),
            "点赞": st.get("like"), "评论": st.get("reply"), "收藏": st.get("favorite"), "转发": st.get("share"), "播放": st.get("view"),
            "发布": time.strftime("%Y-%m-%d", time.localtime(d.get("pubdate") or 0)), "简介": (d.get("desc") or "")[:1000],
            "原链接": f"https://www.bilibili.com/video/{m.group(1)}"}


def fetch_douyin(u: str, out: Path) -> dict:
    from . import browser

    full = _resolve(u) if "v.douyin" in u else u
    m = re.search(r"(?:video|note)/(\d{15,22})", full) or re.search(r"modal_id=(\d{15,22})", full)
    if not m:
        raise RefError(f"没从链接里认出抖音视频编号：{full}")
    vid = m.group(1)
    cap = browser.capture(f"https://www.douyin.com/video/{vid}", [r"/aweme/v1/web/aweme/detail/"], wait=25)
    body = max(cap["bodies"].values(), key=len, default="")
    try:
        d = json.loads(body)["aweme_detail"]
    except Exception:
        raise RefError("抖音页面没返回视频信息。浏览器窗口里要是有验证或登录，先在窗口里过一下（扫一次码以后就记住了），再试一次。")
    v = d["video"]
    urls = []
    for br in sorted(v.get("bit_rate") or [], key=lambda b: -(b.get("bit_rate") or 0)):
        if (br.get("play_addr") or {}).get("height", 9999) <= 1080:
            urls += br["play_addr"].get("url_list", [])
    urls += (v.get("play_addr") or {}).get("url_list", [])
    if not urls:
        raise RefError("这条抖音没有可下载的视频地址（可能是图文）。")
    last = None
    for x in urls:
        try:
            _download(x, out / "视频.mp4", {"User-Agent": UA, "Referer": "https://www.douyin.com/"}, cap["cookies"])
            break
        except Exception as e:
            last = e
    else:
        raise RefError(f"抖音视频下载失败：{last}")
    s = d.get("statistics") or {}
    return {"标题": d.get("desc"), "作者": (d.get("author") or {}).get("nickname"), "时长秒": round((d.get("duration") or 0) / 1000, 1),
            "点赞": s.get("digg_count"), "评论": s.get("comment_count"), "收藏": s.get("collect_count"), "转发": s.get("share_count"),
            "发布": time.strftime("%Y-%m-%d", time.localtime(d.get("create_time") or 0)),
            "标签": [t.get("hashtag_name") for t in (d.get("text_extra") or []) if t.get("hashtag_name")],
            "简介": d.get("desc"), "原链接": f"https://www.douyin.com/video/{vid}"}


def fetch_xhs(u: str, out: Path) -> dict:
    full = _resolve(u) if "xhslink" in u else u
    try:
        return _ytdlp(full, out)
    except Exception as e:
        first = str(e)
    # 退路：浏览器打开，读页面里的笔记数据
    from . import browser

    js = ("(()=>{const s=window.__INITIAL_STATE__||{};const nd=(s.note||{}).noteDetailMap||{};const k=Object.keys(nd)[0];"
          "const n=k&&nd[k].note;if(!n)return null;const st=((n.video||{}).media||{}).stream||{};"
          "const urls=[];for(const key of Object.keys(st))for(const x of (st[key]||[])){if(x.masterUrl)urls.push(x.masterUrl);(x.backupUrls||[]).forEach(u=>urls.push(u));}"
          "return JSON.stringify({type:n.type,title:n.title,desc:n.desc,user:(n.user||{}).nickname,interact:n.interactInfo,tags:(n.tagList||[]).map(t=>t.name),urls})})()")
    cap = browser.capture(full, [], wait=15, until=js)
    try:
        n = json.loads(cap["eval"])
    except Exception:
        raise RefError(f"小红书没取到（{first[:120]}）。浏览器窗口里有登录或验证的话先过一下再试；也可以把视频存到本地给我文件。")
    if n.get("type") != "video":
        raise RefError("这条小红书是图文笔记，没有视频。要参考图文的话，我可以读图和正文，但节奏分析用不上。")
    if not n.get("urls"):
        raise RefError("小红书页面里没有视频地址。")
    last = None
    for url in n["urls"]:
        try:
            _download(url.replace("http://", "https://"), out / "视频.mp4", {"User-Agent": UA, "Referer": "https://www.xiaohongshu.com/"}, cap["cookies"])
            break
        except Exception as e:
            last = e
    else:
        raise RefError(f"小红书视频下载失败：{last}")
    it = n.get("interact") or {}
    return {"标题": n.get("title"), "作者": n.get("user"), "点赞": it.get("likedCount"),
            "评论": it.get("commentCount"), "收藏": it.get("collectedCount"), "转发": it.get("shareCount"),
            "简介": (n.get("desc") or "")[:1000], "标签": n.get("tags") or [], "原链接": full}


def bili_search(keyword: str, n: int = 10) -> list[dict]:
    import requests

    r = requests.get("https://api.bilibili.com/x/web-interface/search/type",
                     params={"search_type": "video", "keyword": keyword, "page": 1},
                     headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"}, timeout=15,
                     cookies={"buvid3": "talkcut"})
    out = []
    for x in (r.json().get("data") or {}).get("result") or []:
        dur = x.get("duration", "0:0").split(":")
        out.append({"标题": re.sub(r"<[^>]+>", "", x.get("title", "")), "作者": x.get("author"), "播放": x.get("play"),
                    "时长秒": sum(int(a) * 60 ** i for i, a in enumerate(reversed(dur)) if a.isdigit()),
                    "链接": f"https://www.bilibili.com/video/{x.get('bvid')}", "发布": time.strftime("%Y-%m-%d", time.localtime(x.get("pubdate") or 0))})
        if len(out) >= n:
            break
    return out


def fetch_sph(u: str, out: Path, text: str) -> dict:
    title = author = None
    meta: dict = {}
    try:
        from . import browser

        cap = browser.capture(u, [r"finder-preview/api/feed/get_feed_info"], wait=20)
        d = json.loads(next(iter(cap["bodies"].values()), "{}")).get("data") or {}
        fi, ai = d.get("feedInfo") or {}, d.get("authorInfo") or {}
        title, author = fi.get("description"), ai.get("nickname")
        meta = {"标题": title, "作者": author, "点赞": fi.get("likeCountFmt"), "评论": fi.get("commentCountFmt"),
                "收藏": fi.get("favCountFmt"), "转发": fi.get("forwardCountFmt"), "原链接": u}
    except Exception:
        pass
    if not title:   # 分享文字里通常带标题
        t = re.sub(r"https?://\S+", "", text)
        t = re.sub(r"(#?视频号|复制|打开微信|搜一搜|查看)", " ", t).strip()
        title = t[:40] or None
    if not title:
        raise RefError("视频号不登录微信拿不到视频。请把标题或作者名告诉我，我去 B站 找同一条；"
                       "或者在电脑上录屏（Mac：Cmd+Shift+5；Windows：Win+G）后把文件给我。")
    cands = bili_search(f"{author or ''} {title}".strip(), 5) or bili_search(title, 5)
    pick = None
    for c in cands:
        a, b = set(title), set(c["标题"])
        if len(a & b) / max(1, len(a)) > 0.6:
            pick = c
            break
    if not pick:
        raise RefError(f"视频号「{title}」{('（' + author + '）') if author else ''}：B站上没找到同一条。"
                       "视频号不登录微信拿不到视频本身，请录屏（Mac：Cmd+Shift+5；Windows：Win+G）或者手机保存后把文件给我。")
    info = fetch_bili(pick["链接"], out)
    info.update({k: v for k, v in meta.items() if v})
    info["备注"] = f"视频号拿不到视频，用的是作者在 B站 发的同一条：{pick['链接']}（标题相近，时长 {pick['时长秒']} 秒）"
    return info


# ---------------- 拆解 ----------------

def _contact_sheet(src: Path, dst: Path, dur: float, n: int = 24, start: float = 0.0, end: float | None = None, cols: int = 6):
    end = end or dur
    step = max(0.5, (end - start) / n)
    media.run(["-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(src),
               "-vf", f"fps=1/{step:.3f},scale=320:-2,drawtext=text='%{{pts\\:hms}}':x=6:y=6:fontsize=16:fontcolor=white:box=1:boxcolor=black@0.5,"
                      f"tile={cols}x{max(1, (n + cols - 1) // cols)}",
               "-frames:v", "1", str(dst)])


def _q(xs):
    if not xs:
        return "—"
    xs = sorted(xs)
    pick = lambda q: xs[min(len(xs) - 1, int(q * len(xs)))]
    return f"中位 {stats.median(xs):.1f}，四分位 {pick(0.25):.1f}–{pick(0.75):.1f}"


def analyze(folder: Path, info: dict, speakers: int | None = None) -> Path:
    from .style import scene_cuts
    from .transcribe import fmt_t, transcribe_file

    video = next(folder.glob("视频.*"))
    mi = media.info(video)
    dur = mi["duration"]
    print(f"· 量节奏、转文字稿（{fmt_t(dur)}）…")
    cuts = scene_cuts(video) if mi["has_video"] else []
    shots = [b - a for a, b in zip([0.0] + cuts, cuts + [dur])]
    sents = transcribe_file(SimpleNamespace(asr_dir=folder.parent / ".转写缓存"), video, speakers=speakers) if mi["has_audio"] else []
    chars = sum(len(re.sub(r"\W", "", s["text"])) for s in sents)
    speech = sum(s["end"] - s["start"] for s in sents) or 1
    gaps = [b["start"] - a["end"] for a, b in zip(sents, sents[1:])]
    if mi["has_video"]:
        _contact_sheet(video, folder / "画面联系表.jpg", dur, 24)
        _contact_sheet(video, folder / "开头10秒.jpg", dur, 12, 0, min(10, dur), cols=6)
    spk = {}
    for s in sents:
        spk[s["spk"]] = spk.get(s["spk"], 0) + s["end"] - s["start"]
    lines = [f"# 参考片拆解 · {info.get('标题') or folder.name}", "",
             "## 基本信息", ""]
    for k in ("作者", "原链接", "发布", "点赞", "评论", "收藏", "转发", "播放", "标签", "备注"):
        if info.get(k) not in (None, "", []):
            lines.append(f"- {k}：{'、'.join(info[k]) if isinstance(info[k], list) else info[k]}")
    lines += [f"- 时长：{fmt_t(dur)}；画面 {mi.get('width')}x{mi.get('height')}（{'竖屏' if (mi.get('height') or 0) > (mi.get('width') or 1) else '横屏'}）", "",
              "## 节奏（程序量的）", "",
              f"- 镜头数 {len(shots)}，平均每分钟切 {len(shots) / max(dur / 60, 1e-6):.1f} 次；镜头长度（秒）{_q(shots)}",
              f"- 语速 {chars / speech * 60:.0f} 字/分钟；说话占全片 {speech / max(dur, 1):.0%}",
              f"- 句间停顿（秒）{_q(gaps)}",
              "- 说话人占比：" + ("，".join(f"{k} {v / speech:.0%}" for k, v in sorted(spk.items())) or "—"),
              "", "## 画面（给 AI 看图用）", "",
              "- `画面联系表.jpg`：全片平均抽 24 帧，左上角是时间", "- `开头10秒.jpg`：前 10 秒抽 12 帧，看它怎么开场、字幕和花字长什么样", "",
              "## 开头 15 秒说了什么", "", " ".join(s["text"] for s in sents if s["start"] < 15) or "（没说话）", "",
              "## 全文稿（带时间）", ""]
    lines += [f"- `{fmt_t(s['start'])}` {s['spk']}：{s['text']}" for s in sents]
    lines += ["", "## 能仿的 / 不仿的（AI 看完上面和两张图后跟用户一起填）", "",
              "- 开场怎么抓人：", "- 结构（几段、每段多长、怎么转）：", "- 节奏（剪得紧不紧、留不留气口）：",
              "- 包装（字幕样式、花字、人名条、转场、配乐）：", "- 放到我们的访谈里怎么用（对应 talkcut 的参数和命令）：",
              "- 不仿的（内容、原话、素材都不搬，只学做法）：", ""]
    p = folder / "拆解.md"
    p.write_text("\n".join(lines), encoding="utf-8")
    (folder / "信息.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def add(text: str, root: Path, speakers: int | None = None) -> Path:
    kind, u = detect(text)
    tmp = root / f".下载中_{int(time.time())}"
    tmp.mkdir(parents=True, exist_ok=True)
    names = {"douyin": "抖音", "xhs": "小红书", "sph": "视频号", "bili": "B站", "other": "网页", "file": "本地"}
    print(f"· 认出是{names[kind]}，开始取…")
    try:
        if kind == "file":
            src = Path(u)
            dst = tmp / ("视频" + src.suffix.lower())
            try:
                dst.hardlink_to(src)
            except Exception:
                import shutil
                shutil.copy2(src, dst)
            info = {"标题": src.stem, "原链接": str(src)}
        elif kind == "douyin":
            info = fetch_douyin(u, tmp)
        elif kind == "xhs":
            info = fetch_xhs(u, tmp)
        elif kind == "sph":
            info = fetch_sph(u, tmp, text)
        elif kind == "bili":
            info = fetch_bili(u, tmp)
        else:
            info = _ytdlp(u, tmp)
        info["平台"] = names[kind]
        name = f"{names[kind]}_{_safe(info.get('作者') or '', 10)}_{_safe(info.get('标题') or '')}"
        final = root / name
        if final.exists():
            import shutil
            shutil.rmtree(final)
        tmp.rename(final)
    except Exception:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return analyze(final, info, speakers)


# ---------------- 热点 ----------------

def hot(keyword: str | None = None, n: int = 30) -> str:
    import requests

    lines = [f"# 热点速览 · {time.strftime('%Y-%m-%d %H:%M')}" + (f" · 关键词「{keyword}」" if keyword else ""), ""]
    try:
        r = requests.get("https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/",
                         headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"}, timeout=15)
        words = r.json().get("word_list") or []
        lines += ["## 抖音热榜", ""] + [f"{i}. {w['word']}（热度 {w.get('hot_value', 0) // 10000} 万）" for i, w in enumerate(words[:n], 1)] + [""]
    except Exception as e:
        lines += ["## 抖音热榜", "", f"（没取到：{e}）", ""]
    try:
        r = requests.get("https://api.bilibili.com/x/web-interface/popular", params={"ps": 20},
                         headers={"User-Agent": UA}, timeout=15)
        vs = (r.json().get("data") or {}).get("list") or []
        lines += ["## B站热门", ""] + [f"{i}. {v['title']}（{v['owner']['name']}，播放 {v['stat']['view'] // 10000} 万，"
                                     f"{v['duration'] // 60}:{v['duration'] % 60:02d}）https://www.bilibili.com/video/{v['bvid']}"
                                     for i, v in enumerate(vs, 1)] + [""]
    except Exception as e:
        lines += ["## B站热门", "", f"（没取到：{e}）", ""]
    if keyword:
        try:
            lines += [f"## B站搜「{keyword}」", ""] + [f"{i}. {x['标题']}（{x['作者']}，播放 {x['播放']}，{x['时长秒'] // 60} 分钟，{x['发布']}）{x['链接']}"
                                                   for i, x in enumerate(bili_search(keyword, 15), 1)] + [""]
        except Exception as e:
            lines += [f"（B站搜索没取到：{e}）", ""]
        lines += ["抖音、小红书、视频号的关键词搜索要登录：AI 可以在剪辑台的浏览器窗口里打开搜索页给你看（第一次要扫码登录），", "或者你直接把看到的链接贴过来。", ""]
    return "\n".join(lines)
