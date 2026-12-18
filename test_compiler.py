from pathlib import Path
from src.schema import DramaIR
from src.compiler import compile_to_tool

runs = [f for f in Path("outputs").glob("run_*") if (f / "drama_ir.json").exists()]
latest = max(runs, key=lambda f: (f / "drama_ir.json").stat().st_mtime)
print("使用：", latest)

ir = DramaIR.model_validate_json(
    (latest / "drama_ir.json").read_text(encoding="utf-8")
)

for label, tool in [
    ("有首幀模式", {"tool_name": "Test", "supports_reference_image": True, "max_reference_images": 3}),
    ("純文字模式", {"tool_name": "Test", "supports_reference_image": False, "max_reference_images": 0}),
]:
    print(f"\n########## {label} ##########")
    for s in compile_to_tool(ir, tool):
        print(f"\n--- Shot {s.shot_id} ({s.control_mode}) ---")
        print(s.prompt_text)