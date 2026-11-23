# 放进达芬奇「工作区 → 脚本」里运行（免费版也能跑内部脚本）。
# 读 /tmp/talkcut_pack.json 里的交付包路径 → 新建项目 → 导入 时间线.xml 和 时间线.otio、字幕.srt → 把结果写到 /tmp/resolve_result.json
import json, os, time, traceback

res = {"started": time.time(), "steps": []}
OUT = "/tmp/resolve_result.json"


def save():
    with open(OUT, "w") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


def tl_info(tl):
    info = {"name": tl.GetName(), "start": tl.GetStartFrame(), "end": tl.GetEndFrame(),
            "fps": tl.GetSetting("timelineFrameRate"), "tracks": {}}
    for kind in ("video", "audio", "subtitle"):
        n = tl.GetTrackCount(kind) or 0
        tracks = []
        for i in range(1, n + 1):
            items = tl.GetItemListInTrack(kind, i) or []
            its = []
            for it in items:
                d = {"name": it.GetName(), "start": it.GetStart(), "end": it.GetEnd()}
                try:
                    mpi = it.GetMediaPoolItem()
                    d["file"] = mpi.GetClipProperty("File Path") if mpi else None
                    d["offline"] = (not d["file"]) or (not os.path.exists(d["file"]))
                except Exception as e:
                    d["err"] = str(e)
                try:
                    d["zoom"] = it.GetProperty("ZoomX")
                except Exception:
                    pass
                its.append(d)
            tracks.append({"name": tl.GetTrackName(kind, i), "items": its})
        info["tracks"][kind] = tracks
    try:
        info["markers"] = {str(k): v for k, v in (tl.GetMarkers() or {}).items()}
    except Exception as e:
        info["markers_err"] = str(e)
    return info


try:
    try:
        r = resolve  # noqa: F821  达芬奇内部脚本自带
    except NameError:
        r = bmd.scriptapp("Resolve")  # noqa: F821
    res["product"] = r.GetProductName() + " " + r.GetVersionString()
    cfg = json.load(open("/tmp/talkcut_pack.json"))
    pack, media = cfg["pack"], cfg["media"]
    pm = r.GetProjectManager()
    p = pm.CreateProject("talkcut导入测试-%d" % int(time.time())) or pm.GetCurrentProject()
    res["project"] = p.GetName()
    p.SetSetting("timelineFrameRate", str(cfg.get("fps", 30)))
    mp = p.GetMediaPool()
    tls = {}
    for kind in ("xml", "otio"):
        f = os.path.join(pack, "时间线." + kind)
        step = {"kind": kind, "file": f}
        try:
            tl = mp.ImportTimelineFromFile(f, {"timelineName": "talkcut-" + kind, "importSourceClips": True,
                                               "sourceClipsPath": media})
            step["ok"] = bool(tl)
            if tl:
                tls[kind] = tl
                step["timeline"] = tl_info(tl)
        except Exception:
            step["error"] = traceback.format_exc()
        res["steps"].append(step)
        save()
    tl = tls.get("xml") or tls.get("otio")
    if tl:
        p.SetCurrentTimeline(tl)
        srt = os.path.join(pack, "字幕.srt")
        try:
            items = mp.ImportMedia([srt]) or []
            res["srt_import"] = [i.GetName() for i in items]
            if items:
                ok = mp.AppendToTimeline(items)
                res["srt_append"] = bool(ok)
                res["after_srt"] = tl_info(tl)
        except Exception:
            res["srt_error"] = traceback.format_exc()
        r.OpenPage("edit")
        pm.SaveProject()
except Exception:
    res["error"] = traceback.format_exc()
res["done"] = time.time()
save()
