"""talkcut 命令行。AI 剪辑师只能通过这些命令改片子；每次修改存一版，可撤回。

talkcut help 看全部命令。常用：
  talkcut status                 现在第几版、多长、几段
  talkcut script                 生成并查看成片稿（带成片时间、句子编号、机位）
  talkcut delete S0012           删一句
  talkcut move 段3 --before 段1   挪段落
  talkcut cam @03:12 B           这句切 B 机位
  talkcut undo                   撤回一步
"""
from __future__ import annotations

import argparse
import time
import json
import os
import sys
from pathlib import Path

from . import __version__
from .project import DEFAULT_SETTINGS, PROJECT_DIRNAME, Project, read_json, write_json
from .timeline import Index, build, empty_timeline, settings_of
from .transcribe import fmt_t


def _utf8_stdout():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _load(proj: Project):
    cfg = proj.config()
    idx = Index(proj.sentences())
    return cfg, idx



def _parse_val(v: str):
    low = v.lower()
    if low in ("true", "yes", "on", "是", "开"):
        return True
    if low in ("false", "no", "off", "否", "关"):
        return False
    if low in ("none", "null", "无", ""):
        return None
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        return v


# ---------------- 修改之后统一做的事 ----------------

def _after_edit(proj: Project, version: int, message: str, prev_dur: float | None) -> None:
    from .export import write_cut_sheet, write_draft

    cfg, idx = _load(proj)
    tl = proj.timeline()
    cut = build(tl, idx, cfg)
    st = settings_of(tl)
    write_cut_sheet(proj, cut, idx, tl, version)
    delta = "" if prev_dur is None else f"（{'+' if cut.duration >= prev_dur else '−'}{abs(cut.duration - prev_dur):.1f} 秒）"
    tgt = f"，目标 {st['target_minutes']} 分钟" if st.get("target_minutes") else ""
    print(f"✔ 第 {version} 版：{message}")
    print(f"  成片 {fmt_t(cut.duration)}{delta}{tgt}；{len(tl['sections'])} 段，{len(cut.shots)} 个镜头")
    if cfg.get("auto_draft", True):
        try:
            p = write_draft(proj, cut, idx, tl, version)
            print(f"  剪映草稿已更新：{p.name}（剪映里退出草稿再重新打开就能看到）")
        except Exception as e:  # 草稿失败不影响时间线
            print(f"  ⚠ 剪映草稿没更新：{e}")


def _edit(proj: Project, ops: list[dict], message: str | None = None) -> None:
    from .ops import apply_ops

    cfg, idx = _load(proj)
    st = proj.state()
    if st["head"] == 0:
        cur, prev_dur = empty_timeline(), None
    else:
        cur = proj.timeline()
        prev_dur = build(cur, idx, cfg).duration if cur["sections"] else None
    try:
        new, msgs = apply_ops(cur, idx, cfg, ops)
    except (ValueError, KeyError) as e:
        raise SystemExit(f"✘ 没改：{e}")
    if new == cur:
        print("没有变化，不存新版本。")
        return
    msg = message or "；".join(msgs)
    n = proj.commit(new, msg, ops)
    _after_edit(proj, n, msg, prev_dur)


# ---------------- 命令 ----------------

def cmd_init(a):
    from . import media

    master = Path(a.master).resolve()
    if not master.exists():
        raise SystemExit(f"找不到文件：{master}")
    root = Path(a.dir).resolve() if a.dir else master.parent / PROJECT_DIRNAME
    if (root / "project.json").exists() and not a.force:
        raise SystemExit(f"这里已经有剪辑工程了：{root}（要重来加 --force，旧的版本记录会保留）")
    root.mkdir(parents=True, exist_ok=True)
    proj = Project(root)
    mi = media.info(master)
    cams: dict[str, dict] = {}
    for spec in a.camera or []:
        name, _, path = spec.partition("=")
        p = Path(path).resolve()
        if not p.exists():
            raise SystemExit(f"找不到机位文件：{p}")
        cams[name] = {"file": str(p), "offset": 0.0}
    if not cams:
        if not mi["has_video"]:
            raise SystemExit("主音轨是纯音频，请用 --camera A=机位文件 指定至少一个机位")
        cams["A"] = {"file": str(master), "offset": 0.0}
    first = media.info(next(iter(cams.values()))["file"])
    cfg = {
        "name": a.name or master.stem,
        "talkcut_version": __version__,
        "master_audio": str(master),
        "cameras": cams,
        "speakers": {},
        "canvas": {"width": first["width"], "height": first["height"],
                   "fps": a.fps or round(first["fps"] or 30)},
        "draft_dir": a.draft_dir,
        "auto_draft": True,
    }
    proj.save_config(cfg)
    print(f"✔ 剪辑工程建好了：{root}")
    print(f"  主音轨：{master.name}（{fmt_t(mi['duration'])}）；机位：{', '.join(cams)}；画布 {cfg['canvas']}")
    print("  下一步：talkcut transcribe --speakers 2")


def cmd_cameras(a):
    from . import media
    from .sync import find_offset

    proj = Project.find()
    cfg = proj.config()
    if a.action == "add":
        p = Path(a.path).resolve()
        if not p.exists():
            raise SystemExit(f"找不到：{p}")
        cam = {"file": str(p), "offset": float(a.offset or 0)}
        if a.zoom and a.zoom > 1:
            cam.update({"zoom": float(a.zoom), "cx": float(a.cx), "cy": float(a.cy)})
        cfg["cameras"][a.name] = cam
        proj.save_config(cfg)
        extra = f"（放大 {a.zoom} 倍，对准画面 {a.cx:.2f},{a.cy:.2f}）" if a.zoom and a.zoom > 1 else ""
        print(f"✔ 加了机位 {a.name}：{p.name}{extra}。如果它和主音轨不是同一时刻开机，运行 talkcut cameras sync")
    elif a.action == "sync":
        synced: dict[str, float] = {}
        for name, c in cfg["cameras"].items():
            if Path(c["file"]) == Path(cfg["master_audio"]):
                c["offset"] = 0.0
                print(f"  {name}：就是主音轨文件，偏移 0")
                continue
            if c["file"] in synced:          # 同一文件的虚拟近景，跟原机位一样
                c["offset"] = synced[c["file"]]
                print(f"  {name}：和同一文件的机位一样，偏移 {c['offset']} 秒")
                continue
            off, conf = find_offset(cfg["master_audio"], c["file"])
            c["offset"] = synced[c["file"]] = off
            flag = "" if conf > 3 else "  ⚠ 把握不大，请在剪映里抽查口型"
            print(f"  {name}：机位比主音轨 {'晚' if off >= 0 else '早'} {abs(off):.3f} 秒开机（置信度 {conf:.1f}）{flag}")
        proj.save_config(cfg)
    else:
        for name, c in cfg["cameras"].items():
            i = media.info(c["file"])
            who = [k for k, v in cfg["speakers"].items() if v.get("camera") == name]
            z = f"  放大{c['zoom']}倍@{c['cx']:.2f},{c['cy']:.2f}" if c.get("zoom") else ""
            print(f"  {name}：{Path(c['file']).name}  {i['width']}x{i['height']}  {fmt_t(i['duration'])}  偏移 {c.get('offset', 0)} 秒{z}  拍的是 {','.join(who) or '—'}")


def cmd_speaker(a):
    proj = Project.find()
    cfg = proj.config()
    sp = cfg.setdefault("speakers", {})
    if a.spk not in sp:
        raise SystemExit(f"没有说话人 {a.spk}。现有：{', '.join(sp) or '（还没转写）'}")
    if a.name:
        sp[a.spk]["name"] = a.name
    if getattr(a, "role", None):
        sp[a.spk]["role"] = a.role
    if getattr(a, "host", None) is not None:
        sp[a.spk]["host"] = a.host
    if a.camera:
        if a.camera not in cfg["cameras"]:
            raise SystemExit(f"没有机位 {a.camera}。现有：{', '.join(cfg['cameras'])}")
        sp[a.spk]["camera"] = a.camera
    proj.save_config(cfg)
    from .transcribe import write_script_md
    write_script_md(proj, proj.sentences())
    print(f"✔ {a.spk} = {sp[a.spk]['name']}，说话时用 {sp[a.spk].get('camera') or '默认'} 机位" +
          {True: "，算主持人", False: "，不算主持人"}.get(sp[a.spk].get("host"), ""))
    if proj.state()["head"]:
        _after_edit(proj, proj.state()["head"], "更新说话人设置", None)


def cmd_transcribe(a):
    from .transcribe import run_transcribe

    proj = Project.find()
    run_transcribe(proj, a.speakers, a.hotwords or "")
    cfg = proj.config()
    print("  下一步：看 稿子.md 认人，然后 talkcut speaker S0 --name 名字 --camera A")
    for k, v in cfg["speakers"].items():
        sents = [s for s in proj.sentences() if s["spk"] == k]
        print(f"  {k}：{len(sents)} 句，例：「{sents[0]['text'][:30] if sents else ''}」")


def cmd_proxy(a):
    from .render import ensure_proxies

    ensure_proxies(Project.find())
    print("✔ 代理文件好了")


def cmd_status(a):
    proj = Project.find()
    cfg = proj.config()
    st = proj.state()
    print(f"工程：{cfg['name']}  ({proj.root})")
    print(f"机位：{', '.join(f'{k}' for k in cfg['cameras'])}；说话人：" +
          "，".join(f"{k}={v.get('name')}→{v.get('camera') or '默认'}" for k, v in cfg.get("speakers", {}).items()))
    if not proj.sentences_path.exists():
        print("还没转写：talkcut transcribe --speakers 2")
        return
    idx = Index(proj.sentences())
    print(f"素材：{len(idx.list)} 句，{fmt_t(idx.list[-1]['end'])}")
    if st["head"] == 0:
        print("时间线：空（还没粗剪）")
        return
    tl = proj.timeline()
    cut = build(tl, idx, cfg)
    stt = settings_of(tl)
    print(f"当前：第 {st['head']} 版（共 {st['top']} 版）  成片 {fmt_t(cut.duration)}" +
          (f"  目标 {stt['target_minutes']} 分钟" if stt.get("target_minutes") else ""))
    for i, (sec, (s, e)) in enumerate(zip(tl["sections"], cut.section_ranges), 1):
        first = sec["items"][0] if sec["items"] else "-"
        print(f"  段{i}「{sec['name']}」 {fmt_t(s)}–{fmt_t(e)}（{e - s:.0f} 秒，{len(sec['items'])} 句，从 {first} 起）")
    locks = tl.get("locks") or []
    if locks:
        print(f"人改锁：{len(locks)} 处（人在达芬奇 / PR / Final Cut 里改过、读回来的，AI 改片子不许盖掉；talkcut locks 看）")
    changed = {k: v for k, v in stt.items() if DEFAULT_SETTINGS.get(k) != v}
    if changed:
        print("参数：" + "，".join(f"{k}={v}" for k, v in changed.items()))
    if float(stt.get("section_gap") or 0) > 0:
        sp = [x for pc in cut.pieces for x in pc.spans]
        gs = [(y.sec, y.out_s - x.out_e) for x, y in zip(sp, sp[1:]) if x.sec != y.sec]
        want = float(stt["section_gap"])
        print("段间口气（上一段最后一个字到下一段第一个字）：" +
              "，".join(f"段{k + 1}前 {g:.1f} 秒" for k, g in gs))
        short = [k + 1 for k, g in gs if g < want * 0.7]
        if short:
            print(f"  ⚠ {'、'.join(f'段{k}' for k in short)} 前原素材里没有那么长的停顿（说话人接得紧），剪辑台只用真实停顿、不垫静音；"
                  "要更长就在剪映副本里把后一段往后拖")
    _print_checks(tl, idx, cfg, cut)


def _print_checks(tl, idx, cfg, cut):
    """status 末尾的机械检查：主持人占比、段开头虚词、口吃余量。"""
    from .checks import find_restarts, find_stutters, host_shares, lead_word_issues, words_ref

    hs = host_shares(cut, tl, cfg)
    names = cfg.get("speakers", {})
    if not hs["hosts"]:
        print("主持人占比：没标主持人，不检查（talkcut speaker S1 --host 标上；两位都是嘉宾的对谈就不用标）")
    else:
        who = "、".join(names.get(k, {}).get("name") or k for k in hs["hosts"])
        floor = f"下限 {hs['floor']:.0%}" if hs["floor"] > 0 else "不设下限"
        print(f"主持人占比（{who}；{floor}，不足 30 秒的段不查）：全片 {hs['overall']:.0%}；" +
              "，".join(f"段{r['sec'] + 1} {r['share']:.0%}" + ("·短" if r["short"] else "") for r in hs["sections"]))
        for r in hs["sections"]:
            if r["low"]:
                print(f"  ⚠ 段{r['sec'] + 1}「{r['name']}」主持人只占 {r['share']:.0%}，低于下限 {hs['floor']:.0%}："
                      "补主持人的提问或回应，或者交片时说明这段为什么是嘉宾独白（talkcut set host_min=0.15 调下限，0 不查）")
    for x in lead_word_issues(tl, idx):
        print(f"  ⚠ 段{x['sec'] + 1}「{x['name']}」开头是「{x['word']}」（{x['text'][:20]}）："
              f"talkcut delete {words_ref(x['sid'], x['idx'])} 删掉，或换个开头")
    st, rs = find_stutters(tl, idx), find_restarts(tl, idx)
    kept = len(tl.get("stutter_kept") or [])
    if st or rs or kept:
        print(f"口吃：还有 {len(st)} 处" + (f"，重说 {len(rs)} 处" if rs else "") +
              (f"；另有 {kept} 处复核没删干净、保持原样（剪映副本里手动剪）" if kept else "") +
              ("（talkcut stutter --dry 看清单，talkcut stutter 一次删掉口吃；重说要看意思再删）" if st or rs else ""))


def cmd_script(a):
    from .export import write_cut_sheet

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline()
    p = write_cut_sheet(proj, build(tl, idx, cfg), idx, tl, proj.state()["head"])
    if a.print:
        print(p.read_text(encoding="utf-8"))
    else:
        print(f"成片稿：{p}")


def cmd_show(a):
    from .timeline import locate, resolve

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline() if proj.state()["head"] else empty_timeline()
    cut = build(tl, idx, cfg) if tl["sections"] else None
    spans = {}
    if cut:
        for pc in cut.pieces:
            for sp in pc.spans:
                spans.setdefault(sp.sid, sp)
    names = {k: v.get("name") or k for k, v in cfg.get("speakers", {}).items()}
    for ref in a.refs:
        r = resolve(ref, tl, idx, cut)
        ids = tl["sections"][r["index"]]["items"] if r["kind"] == "section" else ([r["sid"]] if r["kind"] == "words" else r["ids"])
        for sid in ids:
            s = idx.by_id[sid]
            loc = locate(tl, sid)
            where = f"段{loc[0] + 1} 成片 {fmt_t(spans[sid].out_s)}" if loc and sid in spans else "不在成片里"
            cutw = tl.get("word_cuts", {}).get(sid)
            print(f"[{sid}] {names.get(s['spk'], s['spk'])} 原 {fmt_t(s['start'])}–{fmt_t(s['end'])} | {where}"
                  + (f" | 句内删了字 {cutw}" if cutw else ""))
            print(f"   {s['text']}")
            if a.tokens:
                print("   " + " ".join(f"{i}:{t[0]}" for i, t in enumerate(s["tokens"])))


def cmd_find(a):
    from .timeline import locate

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline() if proj.state()["head"] else empty_timeline()
    words = a.text
    n = 0
    for s in idx.list:
        if all(w in s["text"] for w in words):
            loc = locate(tl, s["id"])
            print(f"[{s['id']}] {s['spk']} 原 {fmt_t(s['start'])} {'段' + str(loc[0] + 1) if loc else '（已删）'}  {s['text']}")
            n += 1
            if n >= a.limit:
                print(f"…只列前 {a.limit} 条")
                break
    if n == 0:
        print("没找到。转写可能有错字，换个说法或少写几个字再找。")


def _refs_op(op):
    def f(a):
        _edit(Project.find(), [{"op": op, "refs": a.refs}], a.m)
    return f


def cmd_keep_all(a):
    _edit(Project.find(), [{"op": "keep-all"}], a.m)


def cmd_rough(a):
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    secs = plan["sections"] if isinstance(plan, dict) else plan
    ops = [{"op": "rough", "sections": secs}]
    if isinstance(plan, dict) and plan.get("settings"):
        ops.append({"op": "set", "values": plan["settings"]})
    _edit(Project.find(), ops, a.m or (plan.get("message") if isinstance(plan, dict) else None))


def cmd_move(a):
    _edit(Project.find(), [{"op": "move", "ref": a.ref, "before": a.before, "after": a.after, "to": a.to, "name": a.name}], a.m)


def cmd_split(a):
    _edit(Project.find(), [{"op": "split", "at": a.at, "name": a.name}], a.m)


def cmd_rename(a):
    _edit(Project.find(), [{"op": "rename", "section": a.section, "name": a.name}], a.m)


def cmd_merge(a):
    _edit(Project.find(), [{"op": "merge", "section": a.section}], a.m)


def cmd_cam(a):
    _edit(Project.find(), [{"op": "camera", "refs": a.refs, "camera": a.camera}], a.m)


def cmd_fillers(a):
    _edit(Project.find(), [{"op": "fillers", "words": a.words}], a.m)


def cmd_stutter(a):
    from .checks import find_restarts, find_stutters, words_ref

    proj = Project.find()
    cfg, idx = _load(proj)
    if not proj.state()["head"]:
        raise SystemExit("时间线还是空的：先粗剪（talkcut rough / keep-all）再去口吃")
    tl = proj.timeline()
    hits, rs = find_stutters(tl, idx), find_restarts(tl, idx)
    for h in hits:
        print(f"  {words_ref(h['sid'], h['idx']):<14}「{h['word']}」→ {h['after'][:40]}")
    if rs:
        print(f"重说 {len(rs)} 处（同一个人下一句把上一句开头又说一遍；规则不删，看意思用 talkcut delete 删掉多余那句）：")
        for r in rs:
            print(f"  {r['first']}「{r['first_text'][:20]}」‖ {r['second']}「{r['second_text'][:20]}」")
    if not hits:
        print("成片里没有要删的口吃。")
        return
    if a.dry:
        print(f"口吃 {len(hits)} 处（{len({h['sid'] for h in hits})} 句）。只看，没改；talkcut stutter 一次删掉，删错的用 talkcut restore S0412:3 加回")
        return
    skip: list[str] = []
    from .transcribe import models_ready
    if a.no_check:
        print("⚠ 没复核（--no-check）：字级时间戳偏了的地方可能没删干净，出预览后听一下这几处")
    elif not models_ready():
        print("⚠ 转写模型没装好，没法复核：字级时间戳偏了的地方可能没删干净，出预览后听一下这几处")
    else:
        from .verify import check_stutters
        print(f"复核：把 {len({h['sid'] for h in hits})} 句删前、删后的声音各转写一遍，听删干净没有（每句约 1–2 秒）…")
        bad = check_stutters(cfg["master_audio"], idx, tl, hits)
        skip = [words_ref(h["sid"], h["idx"]) for h in bad]
        if bad:
            print(f"复核没过 {len(bad)} 处，保持原样（字级时间戳在这里偏了，按字删不干净；要删就在剪映副本里手动剪）：")
            for h in bad:
                print(f"  {words_ref(h['sid'], h['idx']):<14}「{h['word']}」{h['why']}；删后听到的是「{h['heard'][:30]}」")
        if len(bad) == len(hits):
            print("全部没过复核，字不动，只记下这几处（以后 status 不再报）。")
    _edit(proj, [{"op": "stutter", "skip": skip}], a.m)


def cmd_set(a):
    vals = {}
    for kv in a.pairs:
        k, _, v = kv.partition("=")
        vals[k.strip()] = _parse_val(v.strip())
    _edit(Project.find(), [{"op": "set", "values": vals}], a.m)


def cmd_apply(a):
    data = json.loads(Path(a.file).read_text(encoding="utf-8"))
    ops = data["ops"] if isinstance(data, dict) else data
    _edit(Project.find(), ops, a.m or (data.get("message") if isinstance(data, dict) else None))


def cmd_undo(a):
    proj = Project.find()
    n = proj.undo(a.steps)
    v = read_json(proj.version_path(n))
    _after_edit(proj, n, f"撤回到第 {n} 版（{v['message'][:40]}）", None)


def cmd_redo(a):
    proj = Project.find()
    n = proj.redo(a.steps)
    v = read_json(proj.version_path(n))
    _after_edit(proj, n, f"重做到第 {n} 版（{v['message'][:40]}）", None)


def cmd_checkout(a):
    from .nle import check_locks

    proj = Project.find()
    if proj.state()["head"] and not a.force:
        locks = proj.timeline().get("locks") or []
        target = read_json(proj.version_path(a.version))
        if locks and target:
            _, idx = _load(proj)
            t = dict(target["timeline"], locks=locks)
            bad = check_locks(t, idx)
            if bad:
                raise SystemExit("✘ 没回：回到第 {} 版会盖掉人在剪辑软件里改过的地方：\n  {}\n  人明说要回去，再加 --force"
                                 .format(a.version, "\n  ".join(bad[:5])))
    n = proj.checkout(a.version)
    _after_edit(proj, n, f"回到第 {a.version} 版的样子", None)


def cmd_history(a):
    proj = Project.find()
    for h in proj.history():
        mark = "👉" if h["current"] else ("  (已撤回)" if h["undone"] else "  ")
        print(f"{mark} 第 {h['version']} 版  {h['time']}  {h['message']}")


def cmd_draft(a):
    from .export import write_draft

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline()
    p = write_draft(proj, build(tl, idx, cfg), idx, tl, proj.state()["head"])
    print(f"✔ 剪映草稿：{p}")


def cmd_render(a):
    from .export import captions, write_srt
    from .render import ensure_proxies, render

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline()
    cut = build(tl, idx, cfg)
    if not a.full:
        ensure_proxies(proj)
    srt = write_srt(proj.out_dir / "字幕.srt", captions(cut, idx, int(settings_of(tl).get("sub_max_chars") or 18), tl.get("text_fix")))
    out = Path(a.o) if a.o else proj.out_dir / f"{'成片' if a.full else '预览'}_第{proj.state()['head']}版.mp4"
    print(f"· 渲染 {len(cut.atoms)} 个画面小段、{len(cut.pieces)} 个声音片段…")
    ass, n_titles = None, 0
    if not a.no_titles:   # 预览里也画出标题 / 人名条 / 金句 / 章节（近似样式，以剪映里为准）
        from .export import captions as _caps
        from .render import overlay_ass
        cfgc = proj.config()
        H = int(cfgc["canvas"]["height"]) if a.full else 720
        W = int(cfgc["canvas"]["width"]) if a.full else int(round(cfgc["canvas"]["width"] * 720 / cfgc["canvas"]["height"] / 2)) * 2
        caps = _caps(cut, idx, int(settings_of(tl).get("sub_max_chars") or 18), tl.get("text_fix")) if a.subs else None
        ass, n_titles = overlay_ass(cut, tl.get("fx") or [], W, H, proj.out_dir / "预览叠字.ass", caps)
        if not n_titles and not a.subs:
            ass = None
    render(proj, cut, out, full=a.full, srt=srt if a.subs else None, ass=ass, tl=tl)
    if n_titles:
        print(f"· 预览里画了 {n_titles} 个标题/人名条/金句/章节（位置照剪映预设折算，字体和动画以剪映里为准）")
    from . import media
    d = media.info(out)["duration"]
    print(f"✔ {out}（{fmt_t(d)}，时间线算的是 {fmt_t(cut.duration)}）；字幕另存 {srt.name}")


def cmd_xml(a):
    from .export import write_fcpxml, write_nle_package, write_xml

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline()
    cut = build(tl, idx, cfg)
    ver = proj.state()["head"]
    if a.o:
        o = Path(a.o)
        print(f"✔ {write_fcpxml(proj, cut, o, tl, ver) if o.suffix.lower() == '.fcpxml' else write_xml(proj, cut, o, tl, idx, ver)}")
        return
    d = write_nle_package(proj, cut, idx, tl, ver)
    print(f"✔ 达芬奇 / PR / Final Cut 交付包：{d}")
    print("  时间线.xml（达芬奇、PR）+ 时间线.fcpxml（Final Cut）+ 时间线.otio + 字幕.srt + 说明.md（哪些带过去了、改完怎么读回）")

def cmd_srt(a):
    from .export import captions, write_srt

    proj = Project.find()
    cfg, idx = _load(proj)
    tl = proj.timeline()
    p = write_srt(proj.out_dir / "字幕.srt", captions(build(tl, idx, cfg), idx, int(settings_of(tl).get("sub_max_chars") or 18), tl.get("text_fix")))
    print(f"✔ {p}")


def cmd_analyze_ref(a):
    from .style import analyze

    analyze(Project.find(), Path(a.sample).resolve())


def cmd_look(a):
    """看某个时刻的画面和波形（video-use 的 timeline_view）。默认看最新预览；--src 看原素材主机位。"""
    import subprocess

    from .timeline import parse_time

    proj = Project.find()
    cfg = proj.config()
    helper = Path(__file__).resolve().parent / "vendor_video_use" / "timeline_view.py"
    if a.src:
        cam = a.camera or next(iter(cfg["cameras"]))
        from .render import proxy_name
        f = proj.proxy_dir / proxy_name(cfg["cameras"][cam])
        f = f if f.exists() else Path(cfg["cameras"][cam]["file"])
    else:
        prev = sorted(list(proj.out_dir.glob("预览_第*版.mp4")) + list(proj.out_dir.glob("成片_第*版.mp4")),
                      key=lambda p: p.stat().st_mtime)
        if not prev:
            raise SystemExit("还没有预览。先 talkcut render")
        f = prev[-1]
    t0, t1 = parse_time(a.start), parse_time(a.end)
    out = proj.root / "检查" / f"{f.stem}_{t0:.1f}-{t1:.1f}.png"
    out.parent.mkdir(exist_ok=True)
    from .media import ffmpeg_bin
    env = dict(os.environ, PATH=os.pathsep.join([str(Path(ffmpeg_bin()[0]).parent), os.environ.get("PATH", "")]))
    subprocess.run([sys.executable, str(helper), str(f), str(t0), str(t1), "-o", str(out)], check=True, env=env)
    print(f"✔ {out}")


def cmd_doctor(a):
    import importlib
    import platform

    ok = True
    print(f"talkcut {__version__} · Python {platform.python_version()} · {platform.system()} {platform.machine()}")
    try:
        from .media import ffmpeg_bin
        print(f"✔ ffmpeg：{ffmpeg_bin()[0]}")
    except Exception as e:
        ok = False
        print(f"✘ ffmpeg：{e}")
    for mod in ("pyJianYingDraft", "funasr", "torch", "opentimelineio"):
        try:
            m = importlib.import_module(mod)
            print(f"✔ {mod} {getattr(m, '__version__', '')}")
        except Exception as e:
            ok = False
            print(f"✘ {mod}：{e}")
    try:
        import pymediainfo
        print(f"✔ MediaInfo 可用：{pymediainfo.MediaInfo.can_parse()}")
    except Exception as e:
        ok = False
        print(f"✘ MediaInfo：{e}")
    from .transcribe import models_ready
    r = models_ready()
    print(("✔" if r else "✘") + f" FunASR 中文模型{'已下载' if r else '还没下载：运行 talkcut models'}")
    ok = ok and r
    from .browser import find_browser
    b = find_browser()
    print(f"{'✔' if b else '·'} 浏览器（扒抖音、小红书、视频号参考片用）：{b or '没找到 Chrome / Edge，扒抖音和视频号前要装一个'}")
    try:
        import yt_dlp
        print(f"✔ yt-dlp {yt_dlp.version.__version__}")
    except Exception as e:
        print(f"✘ yt-dlp：{e}")
        ok = False
    from .export import default_draft_dir
    d = default_draft_dir()
    print(f"{'✔' if d else '·'} 剪映草稿文件夹：{d or '没找到（装了剪映并打开过一次后会有；也可以 init 时用 --draft-dir 指定）'}")
    print("全部正常 ✅" if ok else "有问题 ❌，把上面打 ✘ 的行发给帮你装的人")
    sys.exit(0 if ok else 1)


def cmd_models(a):
    from .transcribe import load_model

    print("· 下载 / 检查 FunASR 中文模型（约 2.2GB，只需一次；国内直连 ModelScope 较快）…")
    load_model()
    print("✔ 模型就绪")


# ---------------- 剪映包装 ----------------

def _fx_edit(a, kind, **kw):
    _edit(Project.find(), [{"op": "fx", "kind": kind, **kw}], a.m)


def cmd_transition(a):
    _fx_edit(a, "transition", at=a.at, name=a.name, dur=a.dur)


def cmd_filter(a):
    _fx_edit(a, "filter", refs=a.refs or None, name=a.name, strength=a.strength)


def cmd_effect(a):
    _fx_edit(a, "effect", refs=a.refs or None, name=a.name)


def cmd_grade(a):
    if not any(v is not None for v in (a.brightness, a.contrast, a.saturation)):
        raise SystemExit("至少给一个：--brightness / --contrast / --saturation（-1 到 1，0.1 就很明显）")
    _fx_edit(a, "grade", refs=a.refs or None, brightness=a.brightness, contrast=a.contrast, saturation=a.saturation)


def cmd_zoom(a):
    _fx_edit(a, "zoom", refs=a.refs, to=a.to)


def cmd_title(a):
    _fx_edit(a, "title", at=a.at, text=a.text, style=a.style, dur=a.dur, offset=a.offset, font=a.font, size=a.size,
             color=a.color, y=a.y, intro=a.intro, outro=a.outro, loop=a.loop, huazi=a.huazi)


def cmd_namecards(a):
    _edit(Project.find(), [{"op": "namecards", "dur": a.dur}], a.m)


def cmd_bgm(a):
    _fx_edit(a, "bgm", refs=a.refs or None, file=a.file, volume=a.volume, fade=a.fade)


def cmd_beep(a):
    _fx_edit(a, "beep", refs=a.refs)


def cmd_fade(a):
    _fx_edit(a, "fade", **{"in": a.fade_in, "out": a.fade_out})


def cmd_substyle(a):
    _fx_edit(a, "subtitle_style", font=a.font, size=a.size, color=a.color, border=a.border, y=a.y, huazi=a.huazi)


def cmd_fx(a):
    from .fx import describe

    proj = Project.find()
    lst = proj.timeline().get("fx") or [] if proj.state()["head"] else []
    if not lst:
        print("现在没有包装效果（转场、滤镜、标题、配乐…）")
    for i, f in enumerate(lst, 1):
        print(f"{i}. {describe(f)}")


def cmd_fx_remove(a):
    _edit(Project.find(), [{"op": "fx-remove", "which": a.which}], a.m)


def cmd_fix_text(a):
    pairs = {}
    for kv in a.pairs:
        old, sep, new = kv.partition("=")
        if not sep or not old:
            raise SystemExit(f"写成 错字=正字，例：talkcut fix-text 天机=天玑。看不懂：{kv}")
        pairs[old] = new
    _edit(Project.find(), [{"op": "fix-text", "pairs": pairs}], a.m)


def _ref_root() -> Path:
    from .project import PROJECT_DIRNAME

    cwd = Path.cwd()
    for c in [cwd, *cwd.parents]:
        if (c / PROJECT_DIRNAME / "project.json").exists():
            return c / "参考"
        if c.name == PROJECT_DIRNAME:
            return c.parent / "参考"
    return cwd / "参考"


def cmd_ref(a):
    from . import refs

    root = _ref_root()
    if a.action == "list":
        if not root.exists():
            print("还没有参考片。talkcut ref add <抖音/小红书/视频号/B站链接或本地文件>")
            return
        for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            info = json.loads((d / "信息.json").read_text(encoding="utf-8")) if (d / "信息.json").exists() else {}
            print(f"- {d.name}  点赞 {info.get('点赞', '—')}  {d / '拆解.md'}")
        return
    text = " ".join(a.text)
    if not text:
        raise SystemExit("把链接、分享口令或本地文件路径跟在后面：talkcut ref add https://v.douyin.com/xxxx/")
    try:
        p = refs.add(text, root, a.speakers)
    except refs.RefError as e:
        raise SystemExit(f"✘ {e}")
    print(f"✔ 参考片拆好了：{p}")
    print(f"  同目录有 画面联系表.jpg、开头10秒.jpg、视频、信息.json。读完拆解.md 和两张图，再跟用户聊能仿什么。")


def cmd_hot(a):
    from . import refs

    text = refs.hot(a.keyword)
    root = _ref_root()
    root.mkdir(parents=True, exist_ok=True)
    out = root / f"热点_{time.strftime('%Y%m%d_%H%M')}.md"
    out.write_text(text, encoding="utf-8")
    print(text[:3000])
    print(f"\n（全文存在 {out}）")


def cmd_fx_list(a):
    from .fx import CATALOG, catalog

    if not a.category:
        print("可查的类别：" + "、".join(CATALOG) + "。例：talkcut fx-list 转场 叠化")
        return
    rows = catalog(a.category, a.keyword or "", a.limit)
    if not rows:
        print("没有对得上的，换个关键词")
    print("  ".join(f"{n}{'（会员）' if v else ''}" for n, v in rows))
    print(f"（共列 {len(rows)} 个；不带「会员」的不开剪映会员也能导出）")


def cmd_import(a):
    """读回人在达芬奇 / PR / Final Cut 里改过、导出的时间线。"""
    from .nle import add_locks, guess_base, merge_onto, read_timeline, reconstruct, report_md

    proj = Project.find()
    cfg, idx = _load(proj)
    src = Path(a.file).expanduser().resolve()
    if not src.exists():
        raise SystemExit(f"找不到文件：{src}")
    st = proj.state()
    if st["head"] == 0:
        raise SystemExit("时间线还是空的，没有可以对比的版本")
    names = {Path(cfg["master_audio"]).name}
    fps = float(cfg.get("canvas", {}).get("fps") or 30)
    try:
        nt = read_timeline(src, names, fps)
    except ValueError as e:
        raise SystemExit(f"✘ 读不了：{e}")
    base_v = a.base or guess_base(nt.name)
    if not base_v:
        raise SystemExit(f"✘ 序列名「{nt.name}」里没有「第N版」，认不出是从哪一版改的。加 --base N 指定（talkcut history 看版本）")
    bv = read_json(proj.version_path(base_v))
    if bv is None or base_v > st["top"]:
        raise SystemExit(f"✘ 没有第 {base_v} 版（现在有第 1–{st['top']} 版）")
    base = bv["timeline"]
    try:
        rb = reconstruct(base, nt, idx, cfg)
    except ValueError as e:
        raise SystemExit(f"✘ 读不了：{e}")
    head = proj.timeline()
    label = f"{src.name}（{nt.fmt}）"
    merged_onto, conflicts = None, []
    if st["head"] == base_v or head == base:
        new = rb.human_tl
    else:
        merged_onto = st["head"]
        new, conflicts = merge_onto(head, base, rb.human_tl, rb.changes, idx)
    add_locks(new, rb.changes, label)
    kinds: dict[str, int] = {}
    for c in rb.changes:
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
    summary = "，".join(f"{k} {v}" for k, v in kinds.items()) or "没有改动"
    print(f"读回：{label}，序列「{nt.name}」，从第 {base_v} 版改的；人改了 {len(rb.changes)} 处（{summary}）")
    for i, c in enumerate(rb.changes, 1):
        print(f"  {i}. [{c['kind']}] 你那版 {fmt_t(c.get('at', 0.0))}：{c['text']}")
    ck = rb.check
    print(f"核对：你那版对白 {ck['pieces']} 段，剪辑台重算 {ck.get('rebuilt', 0)} 段，对上 {ck['matched']} 段，剪点最多差 {ck['max_frames']} 帧；"
          f"成片 {fmt_t(ck['duration_human'])} → 重算 {fmt_t(ck['duration_rebuilt'])}")
    for x in dict.fromkeys(rb.notes):
        print(f"  注意：{x}")
    if merged_onto:
        print(f"导出之后 AI 又改到第 {merged_onto} 版：人改的已经重放到第 {merged_onto} 版上" + ("，对不上的：" if conflicts else ""))
        for x in conflicts:
            print(f"  ⚠ {x}")
    if a.dry:
        print("（--dry：只看，没存）")
        return
    if not rb.changes and new == head:
        print("没有变化，不存新版本。")
        return
    prev_dur = build(head, idx, cfg).duration if head["sections"] else None
    msg = f"从剪辑软件读回人改（{label}，基于第 {base_v} 版）：{summary}"
    n = proj.commit(new, msg, [{"op": "import", "file": str(src), "base": base_v, "changes": len(rb.changes)}])
    md = proj.out_dir / f"人改了什么_第{n}版.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(report_md(cfg["name"], src, nt, base_v, n, rb, conflicts, merged_onto), encoding="utf-8")
    _after_edit(proj, n, msg, prev_dur)
    print(f"  人改了什么（给人看的）：{md}")
    print(f"  锁了 {sum(1 for c in rb.changes if c.get('lock_id'))} 处，AI 之后改片子不会盖掉；talkcut locks 看，人明说可以动了再 talkcut unlock 锁号")


def cmd_locks(a):
    proj = Project.find()
    locks = proj.timeline().get("locks") or []
    if not locks:
        print("没有锁着的人改。")
        return
    print(f"锁着的人改 {len(locks)} 处（AI 改片子时不会盖掉；人明说可以动了：talkcut unlock 锁号）：")
    for l in locks:
        print(f"  {l['id']}. {l.get('desc', '')}  ← {l.get('src', '')}")


def cmd_unlock(a):
    _edit(Project.find(), [{"op": "unlock", "which": a.which}], a.m)


# ---------------- 参数 ----------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="talkcut", description="访谈剪辑台：AI 通过这些命令改同一条时间线，每次修改可撤回。")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", metavar="命令")

    def add(name, fn, help_, msg=False):
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.set_defaults(fn=fn)
        if msg:
            sp.add_argument("-m", metavar="说明", help="这一版的说明（写用户的原话最好）")
        return sp

    s = add("init", cmd_init, "建剪辑工程：talkcut init 主视频或主音轨.mp4 [--camera A=a.mp4 --camera B=b.mp4]")
    s.add_argument("master")
    s.add_argument("--camera", action="append", metavar="名=文件")
    s.add_argument("--name")
    s.add_argument("--dir")
    s.add_argument("--fps", type=int)
    s.add_argument("--draft-dir", help="剪映草稿文件夹（不填自动找）")
    s.add_argument("--force", action="store_true")

    s = add("cameras", cmd_cameras, "机位：list / add 名 文件 [--offset 秒] [--zoom 1.5 --cx 0.3 --cy 0.4 虚拟近景] / sync（按声音自动对齐）")
    s.add_argument("action", choices=["list", "add", "sync"], nargs="?", default="list")
    s.add_argument("name", nargs="?")
    s.add_argument("path", nargs="?")
    s.add_argument("--offset", type=float)
    s.add_argument("--zoom", type=float, help="虚拟近景：同一个画面放大几倍（单机位也能切景别），如 1.5")
    s.add_argument("--cx", type=float, default=0.5, help="放大时对准画面哪里：横向 0=最左 1=最右")
    s.add_argument("--cy", type=float, default=0.5, help="放大时对准画面哪里：纵向 0=最上 1=最下")

    s = add("speaker", cmd_speaker, "认人：talkcut speaker S0 --name 主持人名字 --camera A --host")
    s.add_argument("spk")
    s.add_argument("--name")
    s.add_argument("--role", help="头衔，人名条第二行用")
    s.add_argument("--camera")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--host", dest="host", action="store_true", default=None, help="这位是主持人（status 按段算主持人占比）")
    g.add_argument("--guest", dest="host", action="store_false", help="这位不是主持人")

    s = add("transcribe", cmd_transcribe, "转写（FunASR，结果缓存，不重复转）")
    s.add_argument("--speakers", type=int, help="几个人说话（知道就填，分人更准）")
    s.add_argument("--hotwords", help="人名、专有名词，空格隔开，识别更准")

    add("models", cmd_models, "下载 FunASR 模型（安装时已做）")
    add("proxy", cmd_proxy, "生成 720p 代理文件（预览渲染用）")
    add("status", cmd_status, "现在第几版、多长、每段多长")
    s = add("script", cmd_script, "生成成片稿（输出/成片稿.md）：成片时间、句子编号、说话人、机位")
    s.add_argument("--print", action="store_true", help="直接打印全文")
    s = add("show", cmd_show, "看句子：talkcut show S0012 S0030-S0040 段2 @03:12 [--tokens]")
    s.add_argument("refs", nargs="+")
    s.add_argument("--tokens", action="store_true", help="列出每个字的序号（句内删字用）")
    s = add("find", cmd_find, "按文字找句子：talkcut find 创业 公司")
    s.add_argument("text", nargs="+")
    s.add_argument("--limit", type=int, default=30)

    add("keep-all", cmd_keep_all, "整条素材放进时间线（不挑，只去气口）", True)
    s = add("rough", cmd_rough, "按方案粗剪：talkcut rough 方案.json", True)
    s.add_argument("plan")
    s = add("delete", _refs_op("delete"), "删：talkcut delete S0012 S0020-S0025 S0031:0-2 段4 @05:10", True)
    s.add_argument("refs", nargs="+")
    s = add("restore", _refs_op("restore"), "把删掉的加回来（放回原来的位置）", True)
    s.add_argument("refs", nargs="+")
    s = add("move", cmd_move, "挪：talkcut move 段3 --before 段1 / move S0100-S0120 --after S0012 / --to start", True)
    s.add_argument("ref")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--before")
    g.add_argument("--after")
    g.add_argument("--to", choices=["start", "end"])
    s.add_argument("--name", help="挪出来自成一段时的段名")
    s = add("split", cmd_split, "从某句起分出新段：talkcut split S0100 --name 创业", True)
    s.add_argument("at")
    s.add_argument("--name", required=True)
    s = add("rename", cmd_rename, "段改名：talkcut rename 段2 创业那几年", True)
    s.add_argument("section")
    s.add_argument("name")
    s = add("merge", cmd_merge, "把这段并进前一段：talkcut merge 段3", True)
    s.add_argument("section")
    s = add("cam", cmd_cam, "指定机位：talkcut cam @03:12 B / cam S0100-S0110 A / cam 段2 auto", True)
    s.add_argument("refs", nargs="+")
    s.add_argument("camera", help="机位名，或 auto 恢复自动")
    s = add("fillers", cmd_fillers, "去语气词（默认 嗯/呃/额/唔）", True)
    s.add_argument("--words", nargs="+")
    s = add("stutter", cmd_stutter, "去口吃：我我/因为因为/就是就是 删前面多说的、留最后一遍（叠词不动）；--dry 只列清单", True)
    s.add_argument("--dry", action="store_true", help="只列出来，不改")
    s.add_argument("--no-check", action="store_true", help="删完不复核（复核要转写模型，每句约 1–2 秒）")
    s = add("set", cmd_set, "改参数：talkcut set max_pause=0.5 target_minutes=18 wide_camera=C", True)
    s.add_argument("pairs", nargs="+")
    s = add("apply", cmd_apply, "一次做一串修改（算一版、撤回一步）：talkcut apply 修改.json", True)
    s.add_argument("file")

    s = add("undo", cmd_undo, "撤回")
    s.add_argument("steps", type=int, nargs="?", default=1)
    s = add("redo", cmd_redo, "重做")
    s.add_argument("steps", type=int, nargs="?", default=1)
    add("history", cmd_history, "所有版本")
    s = add("checkout", cmd_checkout, "回到第 N 版（记成新的一版，还能撤回）")
    s.add_argument("version", type=int)
    s.add_argument("--force", action="store_true", help="会盖掉人改过的地方也回（要人明说）")

    s = add("import", cmd_import, "读回人在达芬奇 / PR / Final Cut 里改过的时间线：talkcut import 改好的.xml|.fcpxml|.edl|.otio [--base N]；"
                                   "说清人改了哪几处、存成新的一版、锁住不让 AI 盖掉")
    s.add_argument("file")
    s.add_argument("--base", type=int, help="是从第几版改的（序列名里有「第N版」就不用填）")
    s.add_argument("--dry", action="store_true", help="只看改了什么，不存")
    add("locks", cmd_locks, "看锁着的人改（talkcut import 读回来的，AI 不许盖掉）")
    s = add("unlock", cmd_unlock, "放开人改：talkcut unlock 3 / unlock 全部（只有人明说可以动了才用）", True)
    s.add_argument("which", nargs="+")

    add("draft", cmd_draft, "重新生成剪映草稿（每次修改会自动生成）")
    s = add("render", cmd_render, "出 mp4：默认 720p 预览；--full 原画质")
    s.add_argument("--full", action="store_true")
    s.add_argument("--subs", action="store_true", help="把字幕烧进画面")
    s.add_argument("--no-titles", action="store_true", help="预览里不画标题/人名条/金句/章节")
    s.add_argument("-o")
    s = add("xml", cmd_xml, "出达芬奇 / PR 交付包：时间线 XML（画面、对白、配乐、转场、标记）+ 字幕 SRT + 说明")
    s.add_argument("-o")
    add("srt", cmd_srt, "单独出字幕 SRT")
    s = add("analyze-ref", cmd_analyze_ref, "拆解样片的节奏：talkcut analyze-ref 样片.mp4")
    s.add_argument("sample")
    s = add("look", cmd_look, "看某段画面+波形：talkcut look 03:10 03:16 [--src --camera B]")
    s.add_argument("start")
    s.add_argument("end")
    s.add_argument("--src", action="store_true")
    s.add_argument("--camera")

    # ---- 剪映包装（都能撤回，跟着句子走）----
    s = add("transition", cmd_transition, "转场：talkcut transition S0100 叠化 [--dur 0.5] / transition 段间 叠化（每段之间）", True)
    s.add_argument("at", help="加在哪句前面：S0100 / @03:12 / 段3 / 段间")
    s.add_argument("name", nargs="?", default="叠化", help="剪映转场名（fx-list 转场 可查），默认叠化")
    s.add_argument("--dur", type=float, help="秒")
    s = add("filter", cmd_filter, "滤镜：talkcut filter 暖食 [范围…] [--strength 60]（不写范围=全片）", True)
    s.add_argument("name")
    s.add_argument("refs", nargs="*")
    s.add_argument("--strength", type=float, default=100, help="0–100")
    s = add("effect", cmd_effect, "画面特效：talkcut effect 暗角 [范围…]", True)
    s.add_argument("name")
    s.add_argument("refs", nargs="*")
    s = add("grade", cmd_grade, "调节：talkcut grade [范围…] --brightness 0.05 --contrast 0.05 --saturation 0.1", True)
    s.add_argument("refs", nargs="*")
    s.add_argument("--brightness", type=float)
    s.add_argument("--contrast", type=float)
    s.add_argument("--saturation", type=float)
    s = add("zoom", cmd_zoom, "慢慢推近：talkcut zoom S0100-S0103 [--to 1.15]", True)
    s.add_argument("refs", nargs="+")
    s.add_argument("--to", type=float, default=1.15)
    s = add("title", cmd_title, "加字：talkcut title \"文字\" --at S0100 [--style 标题|人名条|金句|章节] [--dur 3] [--font 得意黑] [--huazi 花字ID]", True)
    s.add_argument("text")
    s.add_argument("--at", required=True)
    s.add_argument("--style", default="标题", choices=["标题", "人名条", "金句", "章节"])
    s.add_argument("--dur", type=float)
    s.add_argument("--offset", type=float, help="比那句开口晚几秒出现")
    s.add_argument("--font")
    s.add_argument("--size", type=float)
    s.add_argument("--color", help="#RRGGBB")
    s.add_argument("--y", type=float, help="上下位置 -1（底）到 1（顶）")
    s.add_argument("--intro", help="文字入场动画，「无」=不要")
    s.add_argument("--outro", help="文字出场动画，「无」=不要")
    s.add_argument("--loop", help="文字循环动画")
    s.add_argument("--huazi", help="花字 ID（剪辑技能目录里的 剪映花字与气泡.md 里有）")
    s = add("namecards", cmd_namecards, "每位说话人第一次开口时加人名条（名字+头衔）", True)
    s.add_argument("--dur", type=float, default=4.0)
    s = add("bgm", cmd_bgm, "配乐：talkcut bgm 音乐.mp3 [范围…] [--volume 0.2] [--fade 2]（压在人声下面）", True)
    s.add_argument("file")
    s.add_argument("refs", nargs="*")
    s.add_argument("--volume", type=float, default=0.2, help="0–1，人声底下 0.15–0.25 合适")
    s.add_argument("--fade", type=float, default=2.0)
    s = add("beep", cmd_beep, "哔声：talkcut beep S1533:0-1 [S2001:3-4 …]（这几个字对白静音、垫一声哔；字幕打星号另用 fix-text）", True)
    s.add_argument("refs", nargs="+")
    s = add("fade", cmd_fade, "片头淡入、片尾淡出：talkcut fade --in 1 --out 1.5", True)
    s.add_argument("--in", dest="fade_in", type=float, default=1.0)
    s.add_argument("--out", dest="fade_out", type=float, default=1.5)
    s = add("subtitle-style", cmd_substyle, "字幕样式：talkcut subtitle-style --font 得意黑 --size 7 --color #FFFFFF --border --y -0.8 [--huazi ID]", True)
    s.add_argument("--font")
    s.add_argument("--size", type=float)
    s.add_argument("--color")
    s.add_argument("--border", action="store_true")
    s.add_argument("--y", type=float)
    s.add_argument("--huazi")
    s = add("fix-text", cmd_fix_text, "字幕改错字（只改字幕不改转写）：talkcut fix-text 天机=天玑 叉七零=X70；写 错字= 表示取消", True)
    s.add_argument("pairs", nargs="+")
    add("fx", cmd_fx, "列出现在加了哪些包装（带编号）")
    s = add("fx-remove", cmd_fx_remove, "去掉包装：talkcut fx-remove 3 / fx-remove 转场 / fx-remove 全部", True)
    s.add_argument("which", nargs="+")
    s = add("fx-list", cmd_fx_list, "查剪映素材库名字：talkcut fx-list 转场 叠化 / fx-list 滤镜 暖 / fx-list 字体")
    s.add_argument("category", nargs="?")
    s.add_argument("keyword", nargs="?")
    s.add_argument("--limit", type=int, default=80)
    # ---- 参考片和热点 ----
    s = add("ref", cmd_ref, "扒参考片：talkcut ref add <抖音/小红书/视频号/B站/YouTube 链接、分享口令或本地文件>；talkcut ref list")
    s.add_argument("action", choices=["add", "list"])
    s.add_argument("text", nargs="*")
    s.add_argument("--speakers", type=int)
    s = add("hot", cmd_hot, "热点速览：抖音热榜 + B站热门 [+ B站按关键词搜]：talkcut hot [关键词]")
    s.add_argument("keyword", nargs="?")
    add("doctor", cmd_doctor, "检查安装是否正常")
    return p


def main(argv: list[str] | None = None) -> None:
    _utf8_stdout()
    p = build_parser()
    a = p.parse_args(argv)
    if not getattr(a, "fn", None):
        p.print_help()
        return
    a.fn(a)


if __name__ == "__main__":
    main()
