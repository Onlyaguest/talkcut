# 参考资料（只读，理解原理用）

talkcut 把下面几个开源工程包起来用。AI 剪辑时**只调 talkcut 命令**，这些文档是让你明白背后在做什么、talkcut 的边界在哪。

| 文件 | 工程 | 版本（锁定） | talkcut 里怎么用 |
|---|---|---|---|
| pyJianYingDraft-README.md | GuanYixuan/pyJianYingDraft | 0.3.1 | `export.write_draft` 生成剪映草稿：画面轨 VideoSegment（静音）、对话轨 AudioSegment（30ms 淡入淡出）、字幕 import_srt、段落标记 TextSegment(alpha=0) |
| video-use-SKILL.md | browser-use/video-use（MIT） | commit 43cfc566 | 借用它的硬规矩：剪点落在字边界、剪点留白 30–200ms、逐段抽取再无损拼接、每段 30ms 淡入淡出、字幕最后烧、转写缓存不重转、先确认方案再动手；`talkcut look` 直接用它的 timeline_view.py |
| （见下） | modelscope/FunASR | 1.4.26 | 中文转写：paraformer-zh v2.0.4 + fsmn-vad v2.0.4 + ct-punc v2.0.4 + cam++ v2.0.2（说话人），逐字时间戳 |
| （见下） | OpenTimelineIO + otio-fcp-adapter | 0.18.1 / 1.0.0 | `talkcut xml` 出 FCP7 XML，PR 和达芬奇都能导入 |

## FunASR 调用（talkcut/transcribe.py 里就是这样，别另写）

```python
from funasr import AutoModel
model = AutoModel(model="paraformer-zh", model_revision="v2.0.4",
                  vad_model="fsmn-vad", vad_model_revision="v2.0.4",
                  punc_model="ct-punc", punc_model_revision="v2.0.4",
                  spk_model="cam++", spk_model_revision="v2.0.2", disable_update=True)
res = model.generate(input="16k单声道.wav", batch_size_s=300, preset_spk_num=2, hotword="人名 公司名")
# res[0]["sentence_info"] = [{"text", "start"(ms), "end"(ms), "timestamp"[[ms,ms]…逐字], "spk"}]
```

## 已知边界

- 新版剪映（7+）的草稿文件是加密的：talkcut 只写不读，用户在剪映里手改的内容不会回到 talkcut。
- 自动导出只支持 Windows 剪映 6 及以下；其它情况在剪映里手动导出。
- 达芬奇免费版 21.1 起不能跑外部脚本，所以达芬奇走 XML 导入，不走 MCP。
