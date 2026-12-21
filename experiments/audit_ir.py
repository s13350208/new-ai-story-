import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.schema import DramaIR

IR_DIR = ROOT / "outputs/exp/ir"
EXPR_WORDS = ["smil", "laugh", "cry", "frown", "tear", "grin", "looking down"]

rows = []

for path in sorted(IR_DIR.glob("s*.json")):
    ir = DramaIR.model_validate_json(path.read_text(encoding="utf-8"))

    chars = list(ir.characters.values())
    props = list(ir.props.values())
    descs = [p.description_en.strip().lower() for p in props]

    # 粗略估計：動物與牽繩會合併成一張圖，實際可能少一張
    max_refs = 0
    for shot in ir.shots:
        movable = [
            ir.props[pid] for pid in shot.prop_ids
            if pid in ir.props and not ir.props[pid].is_fixed_in_scene
        ]
        max_refs = max(max_refs, len(shot.character_ids) + 1 + len(movable))

    rows.append({
        "story_id": path.stem,
        "empty_name_en": sum(1 for c in chars if not c.name_en.strip()),
        "not_east_asian": sum(
            1 for c in chars
            if not c.identity_en.lower().startswith("an east asian")
        ),
        "vague_location": sum(
            1 for s in ir.shots
            if "neutral" in s.location_en.lower() or " or " in s.location_en.lower()
        ),
        "duplicate_props": len(descs) - len(set(descs)),
        "expression_in_action": sum(
            1 for s in ir.shots
            if any(w in s.action_en.lower() for w in EXPR_WORDS)
        ),
        "dict_state_values": sum(
            1 for s in ir.shots
            for v in list(s.state_before.values()) + list(s.state_after.values())
            if isinstance(v, dict)
        ),
        "max_ref_items_per_shot": max_refs,
        "over_4_refs": int(max_refs > 4),
    })

out = ROOT / "experiments/results/ir_audit.csv"

with open(out, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)

print("完成：", out)
for r in rows:
    print(r)