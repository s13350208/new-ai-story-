import csv
import itertools
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModel, CLIPModel, CLIPProcessor

from src.schema import DramaIR

torch.set_grad_enabled(False)

clip = CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval()
clip_proc = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
dino = AutoModel.from_pretrained("facebook/dinov2-small").eval()
dino_proc = AutoImageProcessor.from_pretrained("facebook/dinov2-small")


def norm(v):
    return torch.nn.functional.normalize(v, dim=-1)[0]


def dino_vec(path):
    img = Image.open(path).convert("RGB")
    out = dino(**dino_proc(images=img, return_tensors="pt"))
    return norm(out.last_hidden_state[:, 0])


def clip_img(path):
    img = Image.open(path).convert("RGB")
    return norm(clip.get_image_features(**clip_proc(images=img, return_tensors="pt")))


def clip_txt(text):
    inputs = clip_proc(text=[text], return_tensors="pt", padding=True, truncation=True)
    return norm(clip.get_text_features(**inputs))


def cos(a, b):
    return float(a @ b)


rows = []

for run in sorted((ROOT / "outputs/exp").glob("[AB]_*/s*")):
    cond, story = run.parent.name, run.name

    if not (run / "drama_ir.json").exists():
        continue

    ir = DramaIR.model_validate_json((run / "drama_ir.json").read_text(encoding="utf-8"))
    ref = next(iter(sorted(run.glob("ref_char_*.png"))), None)

    shots = [(s, run / f"keyframe_shot_{s.shot_id:02d}.png") for s in ir.shots]
    shots = [(s, p) for s, p in shots if p.exists()]

    if ref is None or len(shots) < 2:
        continue

    ref_vec = dino_vec(ref)
    vecs = {s.shot_id: dino_vec(p) for s, p in shots}
    pair = [cos(vecs[a], vecs[b]) for a, b in itertools.combinations(vecs, 2)]
    pair_mean = sum(pair) / len(pair)

    for s, p in shots:
        rows.append({
            "condition": cond,
            "story_id": story,
            "shot_id": s.shot_id,
            "dino_to_ref": cos(vecs[s.shot_id], ref_vec) if len(ir.characters) == 1 else "",
            "dino_pair_mean": pair_mean,
            "clip_text": cos(clip_img(p), clip_txt(s.action_en)),
        })

out_path = ROOT / "experiments/results/metrics.csv"

with open(out_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)

print("完成：", out_path, "共", len(rows), "筆")