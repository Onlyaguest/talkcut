"""长素材分说话人回归（11-23）：片段 ≥2048 且不给人数时 FunASR 走 UMAP，
torch 张量直接交给 umap 会在 numpy 2.x 上报「Cannot interpret 'torch.float32'」。
用法：python tests/umap_cluster.py   → 打印 ok 说明补丁生效"""
import torch
from funasr.models.campplus.cluster_backend import ClusterBackend
from talkcut.transcribe import _patch_umap_input

_patch_umap_input()
torch.manual_seed(0)
c = torch.randn(3, 192)
X = torch.cat([c[i] + 0.05 * torch.randn(800, 192) for i in range(3)])  # 2400 段 > 2048，走 UMAP
n = len(set(ClusterBackend()(X).tolist()))
assert n == 3, n
print("ok：2400 段、不给人数，分出", n, "个说话人")
