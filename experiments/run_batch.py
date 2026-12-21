import csv
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import src.asset_generator as ag
from main import DRAMA_STYLE, generate_drama_ir
from src.continuity import check_continuity
from src.schema import DramaIR

STORIES = json.loads((ROOT / "experiments/stories.json").read_text(encoding="utf-8"))
EXP = ROOT / "outputs/exp"
IR_DIR = EXP / "ir"
RESULTS = ROOT / "experiments/results"
IR_DIR.mkdir(parents=True, exist_ok=True)
RESULTS.mkdir(parents=True, exist_ok=True)

# ---------- 階段 1：產生並保存 Drama IR ----------
stats = []

for s in STORIES:
    path = IR_DIR / f"{s['id']}.json"

    if not path.exists():
        try:
            ir = generate_drama_ir(s["text"])
        except Exception as e:
            print("IR 失敗：", s["id"], e)
            continue
        ir.style = DRAMA_STYLE
        path.write_text(ir.model_dump_json(indent=2), encoding="utf-8")

    ir = DramaIR.model_validate_json(path.read_text(encoding="utf-8"))
    stats.append({
        "story_id": s["id"],
        "characters": len(ir.characters),
        "props": len(ir.props),
        "shots": len(ir.shots),
        "continuity_violations": len(check_continuity(ir)),
    })

with open(RESULTS / "ir_stats.csv", "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=list(stats[0].keys()))
    writer.writeheader()
    writer.writerows(stats)

if "--ir-only" in sys.argv:
    print("只產生 IR，略過圖片生成。")
    sys.exit(0)

# ---------- 階段 2：兩種條件生成圖片 ----------
def done(out):
    return all((out / f"keyframe_shot_{i:02d}.png").exists() for i in (1, 2, 3))


for cond, max_refs in [("A_no_ref", 0), ("B_with_ref", 4)]:
    ag.MAX_REFERENCE_IMAGES = max_refs

    for s in STORIES:
        ir_path = IR_DIR / f"{s['id']}.json"
        if not ir_path.exists():
            continue

        out = EXP / cond / s["id"]
        if done(out):
            continue

        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(ir_path, out / "drama_ir.json")

        # B 共用 A 的參考圖，唯一的差別是關鍵畫面有沒有帶參考圖
        if cond == "B_with_ref":
            for ref in (EXP / "A_no_ref" / s["id"]).glob("ref_*.png"):
                shutil.copy(ref, out / ref.name)

        ir = DramaIR.model_validate_json(ir_path.read_text(encoding="utf-8"))

        print(f"\n===== {cond} / {s['id']} =====")
        ag.generate_reference_assets(
            ir=ir,
            output_dir=out,
            story_text=s["text"],
            review=False,
            overwrite=False,
        )