"""核心逻辑自测（不需要视频、不需要模型）：python tests/test_core.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from talkcut.ops import apply_ops  # noqa: E402
from talkcut.project import Project, write_json  # noqa: E402
from talkcut.timeline import Index, build, empty_timeline, resolve  # noqa: E402


def fake_sentences():
    out, t = [], 1.0
    texts = ["嗯，我们今天聊创业。", "好的，你先说说。", "我是二零一五年开始做的。", "当时很难。", "嗯。",
             "为什么难呢？", "因为没有钱，也没有人。", "后来呢？", "后来找到了第一个客户。", "这个故事很好。"]
    spk = ["S0", "S1", "S0", "S0", "S1", "S1", "S0", "S1", "S0", "S1"]
    from talkcut.transcribe import _tokenize
    for i, (tx, sp) in enumerate(zip(texts, spk), 1):
        toks = []
        for tk in _tokenize(tx):
            toks.append([tk, round(t, 3), round(t + 0.2, 3)])
            t += 0.22
        out.append({"id": f"S{i:04d}", "spk": sp, "start": toks[0][1], "end": toks[-1][2], "text": tx, "tokens": toks})
        t += 1.5 if i % 3 else 0.3
    return out


CFG = {"name": "t", "cameras": {"A": {"file": "a.mp4", "offset": 0}, "B": {"file": "b.mp4", "offset": 2.0}},
       "speakers": {"S0": {"name": "嘉宾", "camera": "A"}, "S1": {"name": "主持", "camera": "B"}},
       "canvas": {"width": 1920, "height": 1080, "fps": 30}}


def check_cut(cut):
    # 帧对齐、首尾相接、atoms 覆盖全片
    t = 0.0
    for pc in cut.pieces:
        assert abs(pc.out_s - t) < 1e-9, (pc.out_s, t)
        assert abs(round(pc.out_s * 30) - pc.out_s * 30) < 1e-6
        t = pc.out_e
    assert abs(t - cut.duration) < 1e-9
    t = 0.0
    for at in cut.atoms:
        assert abs(at.out_s - t) < 1e-6, (at, t)
        t = at.out_e
    assert abs(t - cut.duration) < 1e-6


def main():
    sents = fake_sentences()
    idx = Index(sents)
    tl, msgs = apply_ops(empty_timeline(), idx, CFG, [{"op": "keep-all"}])
    cut = build(tl, idx, CFG)
    check_cut(cut)
    full = cut.duration
    print("全片", round(full, 2), "秒；镜头", [(round(s.out_s, 2), s.camera) for s in cut.shots])

    # 解析指代
    assert resolve("S3-S5", tl, idx, cut)["ids"] == ["S0003", "S0004", "S0005"]
    assert resolve("s2", tl, idx, cut)["ids"] == ["S0002"]
    assert resolve("段1", tl, idx, cut)["kind"] == "section"
    assert resolve("S1:0", tl, idx, cut) == {"kind": "words", "sid": "S0001", "idx": [0]}

    # 删一句 → 变短
    tl2, m = apply_ops(tl, idx, CFG, [{"op": "delete", "refs": ["S4"]}])
    c2 = build(tl2, idx, CFG)
    check_cut(c2)
    assert c2.duration < full and "S0004" not in tl2["sections"][0]["items"], m

    # 去语气词：S1 开头的「嗯，」删字，S5 整句「嗯。」删掉
    tl3, m = apply_ops(tl, idx, CFG, [{"op": "fillers"}])
    assert tl3["word_cuts"].get("S0001") == [0], tl3["word_cuts"]
    assert "S0005" not in tl3["sections"][0]["items"], m
    check_cut(build(tl3, idx, CFG))

    # 分段 + 挪段：把「后来」那段挪到最前
    tl4, m = apply_ops(tl, idx, CFG, [{"op": "split", "at": "S6", "name": "为什么难"},
                                      {"op": "split", "at": "S8", "name": "后来"},
                                      {"op": "move", "ref": "段3", "before": "段1"}])
    assert [s["name"] for s in tl4["sections"]] == ["后来", "全片", "为什么难"], tl4["sections"]
    assert tl4["sections"][0]["items"][0] == "S0008"
    c4 = build(tl4, idx, CFG)
    check_cut(c4)
    assert abs(c4.duration - full) < 1.0, (c4.duration, full)   # 只换顺序，时长基本不变（新接口处气口不同）

    # 挪句子到另一句后面
    tl5, m = apply_ops(tl, idx, CFG, [{"op": "move", "ref": "S9-S10", "after": "S2"}])
    assert tl5["sections"][0]["items"][:4] == ["S0001", "S0002", "S0009", "S0010"], tl5["sections"]

    # 指定机位：S3 强制 B（本来嘉宾说话是 A）
    tl6, m = apply_ops(tl, idx, CFG, [{"op": "set", "values": {"min_shot": 0.1}},
                                      {"op": "camera", "refs": ["S3"], "camera": "B", "cameras": ["A", "B"]}])
    c6 = build(tl6, idx, CFG)
    check_cut(c6)
    sp3 = next(sp for pc in c6.pieces for sp in pc.spans if sp.sid == "S0003")
    cams = [a.camera for a in c6.atoms if a.out_s <= sp3.out_s + 0.01 < a.out_e]
    assert cams == ["B"], cams
    # 机位偏移在 atom 里不改 src（偏移在出草稿时加）
    # 成片时间指代：@ 某时刻 → 那一句
    assert resolve(f"@{sp3.out_s + 0.1:.2f}", tl6, idx, c6)["ids"] == ["S0003"]

    # 自动切机位：S0 说话用 A，S1 用 B（min_shot 小的时候）
    tl7, _ = apply_ops(tl, idx, CFG, [{"op": "set", "values": {"min_shot": 0.1}}])
    c7 = build(tl7, idx, CFG)
    for pc in c7.pieces:
        for sp in pc.spans:
            mid = (sp.out_s + sp.out_e) / 2
            cam = next(a.camera for a in c7.atoms if a.out_s <= mid < a.out_e)
            assert cam == CFG["speakers"][sp.spk]["camera"], (sp.sid, cam)

    # 撤回 / 重做 / 回到某版
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "剪辑工程"
        p = Project(root)
        write_json(p.config_path, CFG)
        write_json(p.sentences_path, sents)
        p.commit(tl, "v1", [])
        p.commit(tl2, "v2", [])
        p.commit(tl3, "v3", [])
        assert p.undo() == 2 and p.timeline() == tl2
        assert p.redo() == 3
        p.undo()
        assert p.checkout(3) == 3 and p.state() == {"head": 3, "top": 3}   # 回到刚撤回的版本 = 重做，不另存
        assert p.history()[-1]["message"] == "v3"
        p.undo(2)
        p.commit(tl4, "v2b", [])        # 撤回后再改：v2、v3 不能再 redo
        assert p.state() == {"head": 2, "top": 2}
        assert p.checkout(1) == 3 and p.timeline() == tl
        assert [h["message"] for h in p.history()] == ["v1", "v2b", "回到第 1 版"]

    # 包装：转场（段间）、滤镜、标题跟着句子走、删掉
    tlf, m = apply_ops(tl4, idx, CFG, [{"op": "fx", "kind": "transition", "at": "段间", "name": "叠化"},
                                       {"op": "fx", "kind": "filter", "name": "暖食", "strength": 50},
                                       {"op": "fx", "kind": "title", "at": "S8", "text": "后来", "style": "章节"},
                                       {"op": "fx", "kind": "zoom", "refs": ["S2"], "to": 1.2}])
    assert [f["kind"] for f in tlf["fx"]].count("transition") == 2, tlf["fx"]
    cf = build(tlf, idx, CFG)
    check_cut(cf)
    starts = {round(pc.out_s, 4) for pc in cf.pieces}
    from talkcut.fx import sentence_start
    for f in tlf["fx"]:
        if f["kind"] == "transition":
            assert round(sentence_start(cf, f["sid"]), 4) in starts or any(abs(sentence_start(cf, f["sid"]) - x) < 0.2 for x in starts)
    tlr, m = apply_ops(tlf, idx, CFG, [{"op": "fx-remove", "which": ["转场"]}])
    assert not any(f["kind"] == "transition" for f in tlr["fx"]), m
    try:
        apply_ops(tl, idx, CFG, [{"op": "fx", "kind": "transition", "at": "S3", "name": "不存在的转场名"}])
        raise AssertionError("应该报错")
    except ValueError as e:
        assert "没有" in str(e) or "对不上" in str(e)

    # 操作失败不改任何东西
    try:
        apply_ops(tl, idx, CFG, [{"op": "delete", "refs": ["S4"]}, {"op": "delete", "refs": ["S99"]}])
        raise AssertionError("应该报错")
    except ValueError as e:
        assert "没有这句" in str(e)

    # 去口吃：「因为因为」「我我我」删前面多说的；叠词「爸爸妈妈」不动；整句「是是是」不动；能撤回（再跑一次没变化）
    test_stutter_and_checks()
    print("全部通过 ✅")


def _sents(rows):
    from talkcut.transcribe import _tokenize
    out, t = [], 1.0
    for i, (tx, sp) in enumerate(rows, 1):
        toks = []
        for tk in _tokenize(tx):
            toks.append([tk, round(t, 3), round(t + 0.2, 3)])
            t += 0.22
        out.append({"id": f"S{i:04d}", "spk": sp, "start": toks[0][1], "end": toks[-1][2], "text": tx, "tokens": toks})
        t += 0.4
    return out


def test_stutter_and_checks():
    from talkcut.checks import find_restarts, find_stutters, host_shares, lead_word_issues
    rows = [("然后因为因为我们没有钱，", "S1"), ("我我我觉得爸爸妈妈都很好。", "S0"), ("是是是。", "S1"),
            ("你应该好好迭代，", "S0"), ("你应该好好做产品。", "S0"), ("的的确确是这样，这这样才对。", "S0")]
    idx = Index(_sents(rows))
    cfg = {"name": "t", "cameras": {"A": {"file": "a.mp4", "offset": 0}},
           "speakers": {"S0": {"name": "嘉宾"}, "S1": {"name": "主持", "role": "节目主持人"}},
           "canvas": {"width": 1920, "height": 1080, "fps": 30}}
    tl, _ = apply_ops(empty_timeline(), idx, cfg, [{"op": "keep-all"}])
    hits = find_stutters(tl, idx)
    got = {(h["sid"], h["word"]): h["idx"] for h in hits}
    assert got.get(("S0001", "因为因为")) == [2, 3], hits         # 然,后,因,为,因,为 → 删第一遍「因为」
    assert got.get(("S0002", "我我我")) == [0, 1], hits           # 留最后一个「我」
    assert ("S0006", "这这") in got, hits                          # 「的的确确」不算，「这这样」算
    assert not any(h["sid"] == "S0003" for h in hits), hits        # 整句附和不动
    assert not any("爸" in h["word"] or "妈" in h["word"] or "的" in h["word"] for h in hits), hits
    rs = find_restarts(tl, idx)
    assert [(r["first"], r["second"]) for r in rs] == [("S0004", "S0005")], rs
    tl2, m = apply_ops(tl, idx, cfg, [{"op": "stutter"}])
    assert "去口吃 3 处" in m[0] and "重说" in m[0], m
    assert tl2["word_cuts"]["S0002"] == [0, 1], tl2["word_cuts"]
    check_cut(build(tl2, idx, cfg))
    assert build(tl2, idx, cfg).duration < build(tl, idx, cfg).duration
    tls, m = apply_ops(tl, idx, cfg, [{"op": "stutter", "skip": ["S0002:0-1"]}])   # 复核没过的那处保持原样
    assert "S0002" not in tls.get("word_cuts", {}) and "1 处复核没过" in m[0], (tls.get("word_cuts"), m)
    assert tls["stutter_kept"] == ["S0002:0-1"] and not find_stutters(tls, idx)    # 记下来，之后不再报
    tl3, _ = apply_ops(tl2, idx, cfg, [{"op": "stutter"}])
    assert tl3 == tl2                                              # 删干净了，再跑没变化（不存新版本）
    assert not find_stutters(tl2, idx)
    # 段开头虚词：第一段以「然后」起头 → 给出删字序号
    li = lead_word_issues(tl2, idx)
    assert li and li[0]["word"] == "然后" and li[0]["idx"] == [0, 1], li
    # 主持人占比：头衔里有「主持」的算主持人；--host 标过的优先；段不足 30 秒不报警
    hs = host_shares(build(tl2, idx, cfg), tl2, cfg)
    assert hs["hosts"] == ["S1"] and 0 < hs["overall"] < 0.5 and not any(r["low"] for r in hs["sections"]), hs
    cfg2 = dict(cfg, speakers={"S0": {"name": "嘉宾", "host": True}, "S1": {"name": "主持", "role": "节目主持人"}})
    assert host_shares(build(tl2, idx, cfg2), tl2, cfg2)["hosts"] == ["S0"]
    long_rows = [("主持人问一句话。", "S1")] + [("嘉宾讲了很长很长的一段内容在这里。", "S0")] * 12
    idx2 = Index(_sents(long_rows))
    tlb, _ = apply_ops(empty_timeline(), idx2, cfg, [{"op": "keep-all"}])
    hs2 = host_shares(build(tlb, idx2, cfg), tlb, cfg)
    assert hs2["sections"][0]["seconds"] >= 30 and hs2["sections"][0]["low"], hs2
    tlc, _ = apply_ops(tlb, idx2, cfg, [{"op": "set", "values": {"host_min": 0}}])
    assert not host_shares(build(tlc, idx2, cfg), tlc, cfg)["sections"][0]["low"]



if __name__ == "__main__":
    main()
