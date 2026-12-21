import argparse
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

parser = argparse.ArgumentParser()
parser.add_argument("--ir-only", action="store_true", help="只產生 IR")
parser.add_argument("--images-only", action="store_true", help="只生圖，不呼叫 Gemini")
parser.add_argument("--only", nargs="+", help="只跑指定劇情，例如 --only s02")
parser.add_argument("--limit", type=int, help="最多跑前 N 句")
args = parser.parse_args()

ALL_STORIES = json.loads((ROOT / "experiments/stories.json").read_text(encoding="utf-8"))
STORIES = ALL_STORIES
if args.only:
    STORIES = [s for s in STORIES if s["id"] in args.only]
if args.limit:
    STORIES = STORIES[: args.limit]
if not STORIES:
    print("沒有符合條件的劇情。")
    sys.exit(1)

EXP = ROOT / "outputs/exp"
IR_DIR = EXP / "ir"
RESULTS = ROOT / "experiments/results"
IR_DIR.mkdir(parents=True, exist_ok=True)
RESULTS.mkdir(parents=True, exist_ok=True)

# ---------- 階段 1：產生並保存 Drama IR ----------
if not args.images_only:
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

    # 只有跑全部 10 句時才覆蓋 ir_stats.csv
    if stats and len(STORIES) == len(ALL_STORIES):
        with open(RESULTS / "ir_stats.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(stats[0].keys()))
            writer.writeheader()
            writer.writerows(stats)

if args.ir_only:
    print("只產生 IR，略過圖片生成。")
    sys.exit(0)


# ---------- 階段 2：A/B 兩種條件生成圖片 ----------
def done(out):
    return all((out / f"keyframe_shot_{i:02d}.png").exists() for i in (1, 2, 3))


def collect_ref_counts(node, found):
    """遞迴找 manifest 裡所有 reference_images_used，記錄每個的長度。"""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "reference_images_used" and isinstance(v, list):
                found.append(len(v))
            else:
                collect_ref_counts(v, found)
    elif isinstance(node, list):
        for v in node:
            collect_ref_counts(v, found)


def check_manipulation(out, cond):
    mf = out / "asset_manifest.json"
    if not mf.exists():
        print(f"  [檢查] {cond}: 找不到 asset_manifest.json")
        return
    found = []
    collect_ref_counts(json.loads(mf.read_text(encoding="utf-8")), found)
    total = sum(found)
    print(f"  [檢查] {cond}: 關鍵畫面參考圖數量 = {found}（合計 {total}）")
    if cond.startswith("A") and total != 0:
        print("  !!! 警告：A 條件不應該有參考圖，實驗操縱失敗")
    if cond.startswith("B") and total == 0:
        print("  !!! 警告：B 條件沒有送出任何參考圖，實驗操縱失敗")


CONDITIONS = [("A_no_ref", 0), ("B_with_ref", 4)]

for s in STORIES:
    ir_path = IR_DIR / f"{s['id']}.json"
    if not ir_path.exists():
        print("缺少 IR，略過：", s["id"])
        continue

    ir = DramaIR.model_validate_json(ir_path.read_text(encoding="utf-8"))
    out_a = EXP / "A_no_ref" / s["id"]

    for cond, max_refs in CONDITIONS:
        out = EXP / cond / s["id"]

        # B 必須等 A 完整做完，才能共用同一批參考圖
        if cond == "B_with_ref" and not done(out_a):
            print(f"{s['id']}: A 尚未完成，先不跑 B")
            continue

        if done(out):
            print(f"{cond} / {s['id']}: 已完成，略過")
            continue

        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(ir_path, out / "drama_ir.json")

        if cond == "B_with_ref":
            for ref in out_a.glob("ref_*.png"):
                shutil.copy(ref, out / ref.name)

        print(f"\n===== {cond} / {s['id']} =====")
        ag.MAX_REFERENCE_IMAGES = max_refs
        try:
            records = ag.generate_reference_assets(
                ir=ir,
                output_dir=out,
                story_text=s["text"],
                review=False,
                overwrite=False,
            )
        except Exception as e:
            print(f"{cond} / {s['id']} 失敗：{e}")
            continue

        if any(r.get("fatal_quota") for r in records):
            print("Cloudflare 每日額度用完，整批停止。明天重跑同一指令即可。")
            sys.exit(0)

        check_manipulation(out, cond)