from pathlib import Path
from dotenv import load_dotenv

from src.asset_generator import CloudflareImageClient, STYLE_PRESETS

load_dotenv()

RUN_DIR = Path("outputs/run_20261208_101715")   # 換成你有參考圖的 run 資料夾

REF_CHAR = RUN_DIR / "ref_char_char_1.png"
REF_DOG = RUN_DIR / "ref_prop_prop_1.png"

for p in [REF_CHAR, REF_DOG]:
    if not p.exists():
        raise FileNotFoundError(f"找不到參考圖：{p}")

CONTENT = (
    "Medium shot, eye-level. "
    "The man walks a small white dog along a park path, holding the leash in his right hand. "
    "Characters: the man: a man in his late 20s, short black hair, slim build, "
    "wearing a plain black crewneck sweater and dark jeans. "
    "Objects: a small white fluffy dog on a red leash. "
    "Setting: a quiet park path lined with trees, soft overcast daylight. "
    "A candid mid-action moment, people absorbed in what they are doing."
)

OLD_STYLE = (
    "High-end commercial photography, 8k resolution, extremely detailed. "
    "Bright and clean natural daylight, soft and perfect skin texture. "
    "Looks like a frame from a high-budget Korean drama"
)

styles = {"00_old_style": OLD_STYLE, **STYLE_PRESETS}

output_dir = Path("outputs/style_test")
output_dir.mkdir(parents=True, exist_ok=True)

client = CloudflareImageClient()

for name, style in styles.items():
    out_path = output_dir / f"{name}.png"
    print(f"\n=== 生成 {name} ===")
    client.generate_image(
        f"{style}. {CONTENT}",
        out_path,
        width=1024,
        height=576,
        reference_paths=[]
    )

print("\n完成：", output_dir.resolve())