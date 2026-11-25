"""读回人改（talkcut import）的自测，不需要视频：python tests/test_nle.py

用 test_core 里的假句子表造一条时间线，模拟「人在软件里改过」的片段表，检查：
读成剪辑台时间线、说对改了哪几处、剪点逐帧对上、锁住不让 AI 盖掉、unlock、重放到最新版、真 PR 导出文件能读。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import CFG, fake_sentences  # noqa: E402
from talkcut import nle  # noqa: E402
from talkcut.ops import apply_ops  # noqa: E402
from talkcut.timeline import Index, build, empty_timeline  # noqa: E402

FPS = 30
CFG1 = dict(CFG, cameras={"A": {"file": "a.mp4", "offset": 0}}, master_audio="a.mp4",
            speakers={"S0": {"name": "嘉宾", "camera": "A"}, "S1": {"name": "主持", "camera": "A"}})


def clips_of(cut):
    """剪辑台导出时对白轨的样子：每个片段帧对齐的 (成片, 原素材)。"""
    out = []
    for pc in cut.pieces:
        a = round(pc.src_s * FPS)
        n = round((pc.out_e - pc.out_s) * FPS)
        r = round(pc.out_s * FPS)
        out.append([r, r + n, a, a + n])
    return out


def to_nt(rows, marks=(), name="测试 · 第1版"):
    clips, t = [], 0
    for r0, r1, a, b in rows:
        clips.append(nle.NClip(t / FPS, (t + b - a) / FPS, a / FPS, b / FPS, "a.mp4"))
        t += b - a
    return nle.NTimeline(name, FPS, "测试", clips, [nle.NMark(t, 0, n) for t, n in marks])


def base_tl(idx):
    tl, _ = apply_ops(empty_timeline(), idx, CFG1, [
        {"op": "rough", "sections": [{"name": "开场", "ranges": ["S0001-S0004"]}, {"name": "难", "ranges": ["S0006-S0010"]}]},
        {"op": "fx", "kind": "title", "at": "S0001", "text": "我们聊创业", "style": "金句"},
    ])
    return tl


def main():
    idx = Index(fake_sentences())
    base = base_tl(idx)
    cut = build(base, idx, CFG1)
    rows = clips_of(cut)
    from talkcut.export import timeline_markers
    bmarks = [(t, n) for n, t, d, c in timeline_markers(cut, base)]

    # 1) 原样读回：0 处改动、逐帧对上
    rb = nle.reconstruct(base, to_nt(rows, bmarks), idx, CFG1)
    assert rb.changes == [], rb.changes
    assert rb.check["max_frames"] == 0 and rb.check["matched"] == rb.check["pieces"], rb.check
    assert [s["items"] for s in rb.human_tl["sections"]] == [s["items"] for s in base["sections"]]
    print("原样读回 ✓", rb.check)

    # 2) 人改：删一句、挪一句到片头、拖入点吃掉一个字、加标记、改金句字
    flat = [s for sec in base["sections"] for s in sec["items"]]
    pieces = cut.pieces
    print("片段：", [(p.spans[0].sid, p.spans[-1].sid) for p in pieces])

    def piece_rows(sids):
        return [r for r, p in zip(rows, pieces) if p.spans[0].sid in sids]

    s7 = idx.by_id["S0007"]
    # 删 S0008（S0008 自成片段或在片段里：按原素材时间剃掉它那截）
    s8 = idx.by_id["S0008"]
    new_rows = []
    for r in rows:
        a, b = r[2], r[3]
        x0, x1 = round((s8["start"] - 0.05) * FPS), round((s8["end"] + 0.05) * FPS)
        if a < x0 < b or a < x1 < b or (x0 <= a and b <= x1):
            if a < x0:
                new_rows.append([0, 0, a, x0])
            if x1 < b:
                new_rows.append([0, 0, x1, b])
        else:
            new_rows.append(list(r))
    # 挪：S0009–S0010 那段放到片头
    mv = [r for r in new_rows if r[2] >= round((idx.by_id["S0009"]["start"] - 0.6) * FPS)]
    rest = [r for r in new_rows if r not in mv]
    new_rows = mv + rest
    # 拖入点：S0006 开头吃掉第一个字（入点挪到第二个字前面）
    for r in new_rows:
        if abs(r[2] / FPS - idx.by_id["S0006"]["tokens"][0][1]) < 0.3:
            r[2] = round((idx.by_id["S0006"]["tokens"][1][1] - 0.01) * FPS)
    marks = [(t, n.replace("我们聊创业", "我们聊聊创业")) for t, n in bmarks] + [(0.5, "这里加空镜")]
    rb = nle.reconstruct(base, to_nt(new_rows, marks), idx, CFG1)
    kinds = sorted(c["kind"] for c in rb.changes)
    for c in rb.changes:
        print("  ", c["kind"], c["text"])
    assert "挪顺序" in kinds and "标记" in kinds, kinds
    assert any("S0008" in c["text"] for c in rb.changes), "没认出删了 S0008"
    assert any("S0006" in c["text"] and "剪掉" in c["text"] for c in rb.changes), "没认出 S0006 入点"
    assert any("我们聊聊创业" in c["text"] for c in rb.changes), "没认出改了金句"
    assert rb.check["max_frames"] == 0, rb.check
    h = rb.human_tl
    hflat = [s for sec in h["sections"] for s in sec["items"]]
    assert hflat[:2] == ["S0009", "S0010"] and "S0008" not in hflat, hflat
    assert h["word_cuts"].get("S0006") == [0], h["word_cuts"]
    assert any(f["kind"] == "title" and f["text"] == "我们聊聊创业" for f in h["fx"])
    print("人改读回 ✓", rb.check)

    # 3) 锁：盖掉人改的修改整次不算；unlock 后可以
    nle.add_locks(h, rb.changes, "测试")
    for bad in ([{"op": "restore", "refs": ["S0008"]}], [{"op": "move", "ref": "S0009-S0010", "to": "end"}],
                [{"op": "keep-all"}], [{"op": "restore", "refs": ["S0006:0"]}]):
        try:
            apply_ops(h, idx, CFG1, bad)
            raise AssertionError(f"该拦没拦：{bad}")
        except ValueError as e:
            assert "盖掉" in str(e), e
    ok, _ = apply_ops(h, idx, CFG1, [{"op": "delete", "refs": ["S0003"]}])      # 不碰锁的照常改
    lid = next(l["id"] for l in h["locks"] if l["kind"] == "deleted")
    un, _ = apply_ops(h, idx, CFG1, [{"op": "unlock", "which": [str(lid)]}, {"op": "restore", "refs": ["S0008"]}])
    assert "S0008" in [s for sec in un["sections"] for s in sec["items"]]
    print("锁 ✓（restore / move / keep-all / 句内加回 都被拦，unlock 后能加回）")

    # 4) 导出之后 AI 又改了：人改重放到最新版
    head, _ = apply_ops(base, idx, CFG1, [{"op": "delete", "refs": ["S0002"]}])
    merged, conflicts = nle.merge_onto(head, base, rb.human_tl, rb.changes, idx)
    mflat = [s for sec in merged["sections"] for s in sec["items"]]
    assert mflat[:2] == ["S0009", "S0010"] and "S0008" not in mflat and "S0002" not in mflat, mflat
    print("重放到最新版 ✓", conflicts)

    # 5) 只拖留白（字不变）也认得出
    rows2 = [list(r) for r in rows]
    rows2[1][3] += 9          # 第二段出点往后拉 0.3 秒（落在停顿里）
    rb2 = nle.reconstruct(base, to_nt(rows2, bmarks), idx, CFG1)
    assert [c["kind"] for c in rb2.changes] == ["留白"], [(c["kind"], c["text"]) for c in rb2.changes]
    assert rb2.check["max_frames"] == 0
    print("留白 ✓", rb2.changes[0]["text"])

    # 6) 真 PR 导出的文件结构能读（片段、时间码、标记名称 / 注释）
    nt = nle.read_timeline(Path(__file__).parent / "fixtures/nle/premiere_example.xml", {"sc01_sh010_anim.mov"}, 30)
    assert nt.clips and all(c.media == "sc01_sh010_anim.mov" for c in nt.clips), nt.clips
    names = [m.name for m in nt.marks]
    assert "My MArker 1（so, this happened）" in names, names
    print("真 PR 文件 ✓", len(nt.clips), "个对白片段，标记", names)
    # 7) 人删了挂哔声的那句：哔声不能挪到别的句子上（转场、字幕条才跟着段落走）
    bb, _ = apply_ops(base, idx, CFG1, [{"op": "fx", "kind": "beep", "refs": ["S0003:0-1"]}])
    s3 = idx.by_id["S0003"]
    rows7 = [r for r in clips_of(build(bb, idx, CFG1)) if not (r[2] <= round(s3["start"] * FPS) < r[3])]
    rb7 = nle.reconstruct(bb, to_nt(rows7), idx, CFG1)
    assert all(f["sid"] == "S0003" for f in rb7.human_tl["fx"] if f["kind"] == "beep"), rb7.human_tl["fx"]
    print("哔声不乱挪 ✓")
    print("全部通过 ✅")


if __name__ == "__main__":
    main()
