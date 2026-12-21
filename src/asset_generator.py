import os
import json
import time
import base64
import shutil

from io import BytesIO
from pathlib import Path
from urllib.parse import quote

import requests
from PIL import Image, UnidentifiedImageError
from dotenv import load_dotenv

from src.schema import DramaIR


# ==================================================
# 1. Cloudflare Workers AI 設定
# ==================================================

load_dotenv()

CLOUDFLARE_BASE_URL = "https://api.cloudflare.com/client/v4"

CLOUDFLARE_MODEL = os.getenv(
    "CLOUDFLARE_IMAGE_MODEL",
    "@cf/black-forest-labs/flux-2-klein-4b"
).strip()

MAX_REFERENCE_IMAGES = 4

# 參考圖必須小於 512 x 512。
REFERENCE_MAX_SIZE = 480

# None 代表不限人工重新生成次數
MAX_MANUAL_REGENERATIONS = None


# ==================================================
# 2. 通用工具
# ==================================================

def _text(value):

    if value is None:
        return "未指定"

    return str(value).strip() or "未指定"


def _is_unspecified(value):

    return _text(value).lower() in {
        "",
        "未指定",
        "unknown",
        "none",
        "null",
        "n/a"
    }


def _format_state(state):

    if not state:
        return "未指定"

    return json.dumps(
        state,
        ensure_ascii=False,
        indent=2
    )


def _write_manifest(records, manifest_path):

    manifest_path = Path(manifest_path)

    manifest_path.write_text(
        json.dumps(
            records,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )


def _save_image_bytes(image_bytes, output_path):

    output_path = Path(output_path)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    try:

        image = Image.open(
            BytesIO(image_bytes)
        )

        image.load()

        image.convert("RGB").save(
            output_path,
            format="PNG"
        )

    except (
        UnidentifiedImageError,
        OSError,
        ValueError
    ) as e:

        raise RuntimeError(
            f"回傳內容不是有效圖片：{e}"
        ) from e

    return output_path


def _prepare_reference_image(image_path):

    """
    將參考圖片縮小至 480 x 480 以內。
    保留比例，不裁切主體。
    """

    image_path = Path(image_path)

    with Image.open(image_path) as image:

        image = image.convert("RGB")

        image.thumbnail(
            (
                REFERENCE_MAX_SIZE,
                REFERENCE_MAX_SIZE
            ),
            Image.Resampling.LANCZOS
        )

        buffer = BytesIO()

        image.save(
            buffer,
            format="PNG"
        )

        buffer.seek(0)

        return buffer


def _open_image_for_review(image_path):

    print("\n請檢查這張圖片：", image_path)

    try:

        if os.name == "nt":

            os.startfile(str(image_path))

        else:

            print("請手動開啟圖片檢視。")

    except Exception as e:

        print("無法自動開啟圖片。")
        print("原因：", e)


def _contains_any(text, keywords):

    text = str(text).lower()

    return any(
        keyword.lower() in text
        for keyword in keywords
    )

# ==================================================
# 風格預設與英文欄位工具
# ==================================================

STYLE_PRESETS = {
    "cinematic": (
        "Cinematic still from a live-action drama, 35mm film look, "
        "soft natural light, muted color grading, shallow depth of field, "
        "natural skin texture, subtle film grain"
    ),
    "illustration": (
        "Soft watercolor storyboard illustration, clean line art, "
        "warm flat colors, consistent character design"
    ),
    "anime": (
        "Clean anime-style storyboard frame, soft cel shading, "
        "gentle pastel colors, consistent character design"
    ),

        "short_drama": (
        "Candid photograph of real actors in a contemporary Asian short drama, "
        "shot on a full-frame camera with an 85mm lens, "
        "bright natural window light, realistic skin with visible pores and fine detail, "
        "natural makeup, slightly imperfect everyday realism, "
        "true-to-life colors, documentary-style framing"
    ),

        "short_drama_soft": (
        "Frame from a contemporary Asian drama series, real actors, "
        "soft natural daylight, gentle contrast, true-to-life skin texture, "
        "muted clean color palette, shot on a cinema camera, natural film look"
    ),

            "manhua_cg": (
        "Highly polished semi-realistic digital illustration, "
        "Chinese donghua CG style, glamorous young East Asian characters, "
        "delicate doll-like faces, large bright expressive eyes, "
        "flawless smooth fair skin with a soft glow, "
        "soft cinematic backlighting with warm light flare, "
        "dreamy bokeh background, ultra-refined detailed rendering"
    ),


}


STYLE_VARIANTS = {
    "manhua_cg": {
        # 人物參考圖：保留臉部與皮膚風格，拿掉背景與打光詞，才能維持乾淨背景
        "character": (
            "Highly polished semi-realistic digital illustration, "
            "Chinese donghua CG style, glamorous young East Asian character, "
            "delicate doll-like face, large bright expressive eyes, "
            "flawless smooth fair skin with a soft glow, "
            "ultra-refined detailed rendering"
        ),
        # 道具、動物、場景：不放任何跟臉有關的詞
        "objects": (
            "Highly polished semi-realistic digital illustration, "
            "Chinese donghua CG style, "
            "soft cinematic backlighting with warm light flare, "
            "ultra-refined detailed rendering"
        ),
    },
}


def _style_for_character(style):
    return STYLE_VARIANTS.get(style, {}).get("character", _style_text(style))


def _style_for_objects(style):
    return STYLE_VARIANTS.get(style, {}).get("objects", _style_text(style))

DEFAULT_STYLE = "cinematic"

_ORDINALS = ["first", "second", "third", "fourth"]


def _style_text(style):
    return STYLE_PRESETS.get(style, STYLE_PRESETS[DEFAULT_STYLE])


def _en(english_value, fallback=""):
    """優先用英文欄位，空白時退回 fallback。"""
    if not _is_unspecified(english_value):
        return str(english_value).strip()
    return _text(fallback)

def _noun(text):
    """去掉開頭的冠詞，方便接在 'an empty, unoccupied' 後面。"""
    text = str(text).strip()
    for article in ("an ", "a ", "the "):
        if text.lower().startswith(article):
            return text[len(article):]
    return text


def _is_placeholder_place(text):
    return str(text).strip().lower().startswith("an ordinary neutral place")

def _scene_key(shot):
    """場景分組用的 key：中文地點未指定時，改用英文地點。"""
    if not _is_unspecified(shot.location):
        return _text(shot.location)
    return _en(shot.location_en, "未指定")

# ==================================================
# 3. Cloudflare API 錯誤類別
# ==================================================

class CloudflareFreeLimitExceeded(RuntimeError):
    """Cloudflare 每日免費額度已經用完。"""


# ==================================================
# 4. Cloudflare Workers AI Client
# ==================================================

class CloudflareImageClient:

    def __init__(self):

        self.account_id = os.getenv(
            "CLOUDFLARE_ACCOUNT_ID",
            ""
        ).strip()

        self.api_token = os.getenv(
            "CLOUDFLARE_API_TOKEN",
            ""
        ).strip()

        if not self.account_id:

            raise RuntimeError(
                "找不到 CLOUDFLARE_ACCOUNT_ID，"
                "請檢查 .env。"
            )

        if not self.api_token:

            raise RuntimeError(
                "找不到 CLOUDFLARE_API_TOKEN，"
                "請檢查 .env。"
            )

        self.url = (
            f"{CLOUDFLARE_BASE_URL}/accounts/"
            f"{self.account_id}/ai/run/"
            f"{quote(CLOUDFLARE_MODEL, safe='@/')}"
        )

        self.session = requests.Session()

        self.headers = {

            "Authorization": (
                f"Bearer {self.api_token}"
            )

        }

    @staticmethod
    def _read_error(response):

        try:

            payload = response.json()

        except ValueError:

            return (
                None,
                response.text[:1000]
            )

        errors = payload.get(
            "errors",
            []
        )

        if errors:

            first_error = errors[0]

            return (
                first_error.get("code"),
                first_error.get("message", str(first_error))
            )

        return (
            None,
            str(payload)[:1000]
        )

    def generate_image(
        self,
        prompt,
        output_path,
        width=768,
        height=512,
        reference_paths=None
    ):

        reference_paths = [
            Path(path)
            for path in (reference_paths or [])
            if Path(path).exists()
        ]

        if len(reference_paths) > MAX_REFERENCE_IMAGES:

            raise ValueError(
                f"最多只能使用 {MAX_REFERENCE_IMAGES} 張參考圖。"
            )

        if not (256 <= width <= 1920):

            raise ValueError("圖片寬度必須介於 256 到 1920。")

        if not (256 <= height <= 1920):

            raise ValueError("圖片高度必須介於 256 到 1920。")

        print(
            "\n========== Cloudflare Workers AI =========="
        )

        print("圖片模型：", CLOUDFLARE_MODEL)

        print("輸出尺寸：", f"{width} x {height}")

        print("參考圖片數量：", len(reference_paths))

        print("正在生成圖片...")

        response = None

        # 文字欄位也放進 multipart。
        # 不要自行設定 Content-Type，
        # requests 會自動產生正確的 boundary。

        for attempt in range(3):

            try:

                files = [

                    (
                        "prompt",
                        (None, prompt)
                    ),

                    (
                        "width",
                        (None, str(width))
                    ),

                    (
                        "height",
                        (None, str(height))
                    )

                ]

                with requests.Session() as upload_session:

                    # 保留 multipart 參考圖串流，
                    # 每次重試都重新開啟圖片。

                    image_buffers = []

                    try:

                        for index, image_path in enumerate(
                            reference_paths
                        ):

                            buffer = _prepare_reference_image(
                                image_path
                            )

                            image_buffers.append(buffer)

                            files.append(

                                (
                                    f"input_image_{index}",

                                    (
                                        image_path.name,
                                        buffer,
                                        "image/png"
                                    )

                                )

                            )

                        response = upload_session.post(

                            self.url,

                            headers=self.headers,

                            files=files,

                            timeout=(30, 300)

                        )

                    finally:

                        for buffer in image_buffers:

                            buffer.close()

                # 正常回應
                if response.ok:
                    break

                error_code, error_message = self._read_error(
                    response
                )

                message_lower = str(
                    error_message
                ).lower()

                # 每日免費額度用完：
                # 立即停止，不繼續消耗請求。

                if (
                    str(error_code) == "3036"
                    or "daily free allocation" in message_lower
                ):

                    raise CloudflareFreeLimitExceeded(
                        "Cloudflare 每日 10,000 Neurons "
                        "免費額度已用完。"
                        "請等每日額度重置後再執行。"
                        "程式不會自動轉成付費方案。"
                    )

                # Token 權限錯誤

                if response.status_code in [401, 403]:

                    if (
                        str(error_code) == "5035"
                        or "workers paid plan" in message_lower
                    ):

                        raise RuntimeError(
                            "目前帳戶或模型要求 Workers Paid。"
                            "請先檢查是否使用正確的免費模型 ID。"
                        )

                    raise RuntimeError(
                        "Cloudflare 身分驗證或權限錯誤。"
                        "請檢查 Account ID、API Token，"
                        "以及 Workers AI Read / Edit 權限。"
                    )

                # 免費額度以外的暫時容量錯誤

                temporary_capacity = (
                    str(error_code) == "3040"
                    or "capacity temporarily exceeded"
                    in message_lower
                )

                temporary_server_error = (
                    response.status_code
                    in [408, 500, 502, 503, 504]
                )

                if (
                    temporary_capacity
                    or temporary_server_error
                ):

                    if attempt == 2:

                        raise RuntimeError(
                            f"Cloudflare 暫時無法生成圖片："
                            f"HTTP {response.status_code}，"
                            f"{error_message}"
                        )

                    wait_time = 3 * (attempt + 1)

                    print(
                        "Cloudflare 服務暫時繁忙。"
                    )

                    print(
                        f"{wait_time} 秒後重試..."
                    )

                    time.sleep(wait_time)

                    continue

                raise RuntimeError(
                    f"Cloudflare API 錯誤："
                    f"HTTP {response.status_code}，"
                    f"{error_message}"
                )

            except CloudflareFreeLimitExceeded:

                raise

            except requests.RequestException as e:

                if attempt == 2:

                    raise RuntimeError(
                        f"Cloudflare 網路連線失敗：{e}"
                    ) from e

                wait_time = 3 * (attempt + 1)

                print(
                    f"網路錯誤，{wait_time} 秒後重試..."
                )

                time.sleep(wait_time)

        if response is None:

            raise RuntimeError(
                "Cloudflare 沒有回傳任何結果。"
            )

        # --------------------------------------------------
        # 讀取 Cloudflare 回傳的 Base64 圖片
        # --------------------------------------------------

        content_type = response.headers.get(
            "Content-Type",
            ""
        ).lower()

        if content_type.startswith("image/"):

            image_bytes = response.content

        else:

            try:

                payload = response.json()

            except ValueError as e:

                raise RuntimeError(
                    "Cloudflare 回傳內容不是有效 JSON。"
                ) from e

            result = payload.get(
                "result",
                {}
            )

            image_b64 = result.get(
                "image"
            )

            if not image_b64:

                raise RuntimeError(
                    "Cloudflare 回傳成功，但找不到 result.image。"
                    f" 回應：{str(payload)[:500]}"
                )

            if image_b64.startswith("data:"):

                image_b64 = image_b64.split(
                    ",",
                    1
                )[1]

            try:

                image_bytes = base64.b64decode(
                    image_b64
                )

            except Exception as e:

                raise RuntimeError(
                    f"Base64 圖片解碼失敗：{e}"
                ) from e

        saved_path = _save_image_bytes(
            image_bytes,
            output_path
        )

        with Image.open(saved_path) as image:

            print("圖片生成成功：", saved_path)

            print("圖片尺寸：", image.size)

        print(
            "檔案大小：",
            saved_path.stat().st_size,
            "bytes"
        )

        return saved_path


# ==================================================
# 5. 人物參考圖片提示詞
# ==================================================

def build_character_prompt(character, style=DEFAULT_STYLE):

    gender = _text(
        getattr(character, "gender", "未指定")
    ).lower().strip()

    if gender in ["female", "女", "女性", "女生", "女人"]:
        default_identity = "an adult woman with ordinary natural features"
    elif gender in ["male", "男", "男性", "男生", "男人"]:
        default_identity = "an adult man with ordinary natural features"
    else:
        default_identity = "an adult person with ordinary natural features"

    identity = _en(character.identity_en, default_identity)
    clothing = _en(character.clothing_en, "simple neutral everyday clothing")

    return (
        f"{_style_for_character(style)}. "
        f"Waist-up portrait of {identity}, wearing {clothing}. "
        "Facing the camera, relaxed neutral expression, face clearly visible. "
        "The entire head and shoulders are visible with empty space around them. "
        "Plain light gray studio background, soft even lighting. "
        "One person only."
    )

# ==================================================
# 6. 道具與動物判斷
# ==================================================

def _is_leash_like(prop):

    """
    判斷某個 prop 是否是寵物配件，例如狗繩、項圈、牽引繩。
    用於決定是否與動物合併成組合參考圖。
    """

    text = (
        _text(prop.name)
        + " "
        + _text(prop.description)
    ).lower()

    keywords = [
        "繩", "绳", "項圈", "项圈",
        "牽引", "牵引", "牽繩", "牵绳",
        "狗鏈", "狗链", "帶子", "带子",
        "leash", "collar", "harness"
    ]

    return _contains_any(
        text,
        keywords
    )


def _is_animal(prop):

    # 配件類道具（狗繩、項圈等）本身不是動物。
    # 即使 description 提到動物，例如「牽引白色小狗的狗繩」，
    # 也不能被當成動物。
    if _is_leash_like(prop):
        return False

    name_text = _text(prop.name).lower()

    # 名字本身就是配件名稱時，直接排除。
    accessory_name_keywords = [
        "繩", "绳", "項圈", "项圈",
        "牽引", "牵引", "牽繩", "牵绳",
        "狗鏈", "狗链",
        "leash", "collar"
    ]

    if _contains_any(name_text, accessory_name_keywords):
        return False

    text = (
        _text(prop.name)
        + " "
        + _text(prop.description)
    ).lower()

    keywords = [

        "狗", "小狗", "犬", "貓", "小貓",
        "兔子", "小鳥", "馬", "動物",

        "dog", "puppy", "cat", "kitten",
        "rabbit", "bird", "horse", "animal"

    ]

    return _contains_any(
        text,
        keywords
    )


def _needs_standalone_prop_reference(prop):

    # 固定在場景的物件放進場景圖，
    # 不另外生成孤立商品照。

    if getattr(
        prop,
        "is_fixed_in_scene",
        False
    ):

        return False

    name = _text(prop.name).lower()

    description = _text(
        prop.description
    )

    # 普通且沒有具體描述的餐點，
    # 直接放在鏡頭情境中描述即可。

    generic_food = [
        "餐點",
        "食物",
        "餐食",
        "飯菜",
        "food",
        "meal"
    ]

    if (
        name in generic_food
        and _is_unspecified(description)
    ):

        return False

    return True


def _find_animal_accessory_props(ir, animal_prop):

    """
    V2.5：找出與指定動物應該合併成組合參考圖的配件道具。

    規則：
    1. 動物與配件必須在同一個鏡頭中同時出現。
    2. 該鏡頭中的動物數量必須恰好為 1。
    3. 配件必須是牽繩類物件（狗繩、項圈、牽引繩等）。

    多隻動物時不合併，避免系統亂猜哪條繩子屬於哪隻動物。
    """

    if not _is_animal(animal_prop):
        return []

    # 統計每個鏡頭裡的動物數量
    animal_count_per_shot = {}

    for shot in ir.shots:

        count = 0

        for pid in shot.prop_ids:

            prop = ir.props.get(pid)

            if prop is not None and _is_animal(prop):

                count += 1

        animal_count_per_shot[shot.shot_id] = count

    accessories = []

    for other_id, other in ir.props.items():

        if other_id == animal_prop.prop_id:
            continue

        if not _is_leash_like(other):
            continue

        for shot in ir.shots:

            if (
                animal_prop.prop_id in shot.prop_ids
                and other_id in shot.prop_ids
            ):

                if animal_count_per_shot.get(shot.shot_id, 0) == 1:

                    accessories.append(other_id)
                    break

    return accessories


# ==================================================
# 7. 道具與動物參考圖片提示詞
# ==================================================

def build_prop_prompt(prop, style=DEFAULT_STYLE):

    description = _en(prop.description_en, _en(prop.name_en, prop.name))

    if _is_animal(prop):
        return (
            f"{_style_for_objects(style)}. Reference image of {description}. "
            "One complete animal standing naturally, head, body and all four "
            "legs visible, face clearly visible. "
            "Plain neutral background, soft even lighting."
        )

    return (
        f"{_style_for_objects(style)}. Reference image of {description}. "
        "One complete object, shape, color and material clearly visible. "
        "Simple neutral background, soft even lighting."
    )


def build_animal_with_accessory_prompt(animal, accessories, style=DEFAULT_STYLE):

    animal_text = _en(animal.description_en, _en(animal.name_en, animal.name))

    accessories_text = " and ".join(
        _en(a.description_en, _en(a.name_en, a.name))
        for a in accessories
    )

    return (
        f"{_style_for_objects(style)}. Reference image of {animal_text}, "
        f"with {accessories_text} attached to it. "
        "One complete animal standing naturally, head, body and all four "
        "legs visible, face clearly visible. "
        "Plain neutral background, soft even lighting."
    )

# ==================================================
# 8. 場景參考圖片提示詞
# ==================================================

def build_scene_prompt(
    location,
    shots,
    story_text="",
    props=None,
    style=DEFAULT_STYLE
):

    props = props or {}

    place = _en(shots[0].location_en, location)

    scene_parts = []
    elements = []
    lights = []

    for shot in shots:

        for value, bucket in (
            (shot.scene_en, scene_parts),
            (shot.lighting_en, lights),
        ):
            if not _is_unspecified(value) and value not in bucket:
                bucket.append(value)

        for item in shot.environment_en:
            if not _is_unspecified(item) and item not in elements:
                elements.append(item)

        for prop_id in shot.prop_ids:
            prop = props.get(prop_id)

            if prop is not None and getattr(prop, "is_fixed_in_scene", False):
                item = _en(
                    prop.description_en,
                    _en(prop.name_en, prop.name)
                )
                if item not in elements:
                    elements.append(item)

    sentences = [
        _style_for_objects(style),
            f"Wide establishing shot of an empty, unoccupied {_noun(place)}",
    ]

    if scene_parts:
        sentences.append(scene_parts[0])

    if elements:
        sentences.append("Clearly visible: " + ", ".join(elements))

    if lights:
        sentences.append(lights[0])

    sentences.append("Only the static environment is shown")

    return ". ".join(
        s.strip().rstrip(".") for s in sentences if s
    ) + "."

# ==================================================
# 9. 三鏡頭關鍵畫面提示詞
# ==================================================

def build_shot_keyframe_prompt(
    ir,
    shot,
    story_text="",
    reference_labels=None,
    text_only_labels=None
):

    style = _style_text(getattr(ir, "style", DEFAULT_STYLE))

    people = []

    for char_id in shot.character_ids:
        c = ir.characters.get(char_id)
        if c is None:
            continue
        people.append(
            f"{_en(c.name_en, c.name)}: {_en(c.identity_en, 'a person')}, "
            f"wearing {_en(c.clothing_en, c.current_clothing)}"
        )

    objects = []

    for prop_id in shot.prop_ids:
        p = ir.props.get(prop_id)
        if p is None:
            continue
        objects.append(_en(p.description_en, _en(p.name_en, p.name)))

    refs = []

    for i, label in enumerate((reference_labels or [])[:len(_ORDINALS)]):
        kind, sep, name = label.partition(": ")
        refs.append(
            f"the {_ORDINALS[i]} reference image shows {name} ({kind})"
        )

    setting = [
        x for x in (shot.location_en, shot.scene_en)
        if not _is_unspecified(x) and not _is_placeholder_place(x)
    ]

    sentences = [
        style,
        f"{_en(shot.shot_type_en, shot.shot_type)}, {shot.camera_angle}",
        _en(shot.action_en, shot.action),
    ]

    if people:
        sentences.append("Characters: " + "; ".join(people))

    if objects:
        sentences.append("Objects: " + "; ".join(objects))

    if setting:
        sentences.append("Setting: " + ", ".join(setting))

    visible = [x for x in shot.environment_en if not _is_unspecified(x)]

    if visible:
        sentences.append("Visible in the scene: " + ", ".join(visible))

    if not _is_unspecified(shot.lighting_en):
        sentences.append(shot.lighting_en)

    if refs:
        sentences.append("Reference images: " + "; ".join(refs))

    if text_only_labels:
        sentences.append("Also in the scene: " + ", ".join(text_only_labels))

    if refs:
        sentences.append(
            "Keep the exact same faces, hair and clothing as the character references"
        )

    sentences.append(
        "Natural mid-action pose, calm relaxed expression, "
        "head level, face clearly visible"
    )

    return ". ".join(
        s.strip().rstrip(".") for s in sentences if s
    ) + "."


# ==================================================
# 10. 圖片生成與人工審核（V2.5：R 使用 image-to-image）
# ==================================================

def _generate_and_review_asset(
    *,
    generator,
    records,
    manifest_path,
    asset_type,
    asset_id,
    name,
    output_path,
    prompt,
    generate_function,
    review=True,
    overwrite=False,
    extra_record_fields=None,
    review_context=""
):

    output_path = Path(output_path)

    was_existing = (
        output_path.exists()
        and not overwrite
    )

    record = {
        "asset_type": asset_type,
        "asset_id": asset_id,
        "name": name,
        "file": output_path.name,
        "status": "existing" if was_existing else "generated",
        "review_status": (
            "pending_review" if review else "not_required"
        ),
        "review_note": "",
        "canonical_reference": False,
        "prompt": prompt,
        "review_context": review_context,
        "revision_history": [],
        "edit_history": [],
        "regeneration_count": 0
    }

    if extra_record_fields:
        record.update(extra_record_fields)

    current_prompt = prompt

    regeneration_count = 0

    # 保存每次使用者提出的修改要求
    feedback_history = []

    # --------------------------------------------------
    # 顯示圖片用途與劇情資訊
    # --------------------------------------------------

    def show_image_context():

        print("\n" + "=" * 55)
        print("目前生成／審核的圖片")
        print("=" * 55)

        print("素材類型：", asset_type)
        print("素材名稱：", name)
        print("圖片檔案：", output_path.name)

        if asset_type == "character":

            print("圖片用途：全劇共用的人物參考圖")

            print("這不是某一個鏡頭，而是用來固定人物外觀。")

        elif asset_type == "prop":

            print("圖片用途：全劇共用的道具／動物參考圖")

            print("這不是完整劇情鏡頭。")

        elif asset_type == "scene":

            print("圖片用途：場景參考圖")

            print("這張圖用來固定鏡頭中的環境。")

        elif asset_type == "keyframe":

            print("圖片用途：正式劇情分鏡關鍵畫面")

            print("這張圖片代表一個具體的劇情段落。")

        if review_context:

            print("\n【這張圖片對應的劇情內容】")

            print(review_context)

        print("\n目前重新生成次數：", regeneration_count)

        print("=" * 55)

    # --------------------------------------------------
    # 內部呼叫包裝：支援把「目前圖片」當成編輯參考
    # --------------------------------------------------

    def _call_generate(
        prompt_text,
        path,
        edit_reference_paths=None
    ):

        try:

            generate_function(
                prompt_text,
                path,
                extra_reference_paths=edit_reference_paths
            )

        except TypeError:

            # 舊版閉包不支援 extra_reference_paths，
            # 退化為純文字重生成（不理想但不會崩潰）。
            generate_function(prompt_text, path)

    try:

        # --------------------------------------------------
        # 第一次生成
        # --------------------------------------------------

        show_image_context()

        if not was_existing:

            _call_generate(
                current_prompt,
                output_path
            )

        # --------------------------------------------------
        # 人工審核
        # --------------------------------------------------

        if review:

            while True:

                _open_image_for_review(
                    output_path
                )

                show_image_context()

                print("\n請確認圖片是否符合上述劇情。")

                print("[Y] 滿意，接受圖片")

                print("[R] 不滿意，用目前圖片進行修改（不限次數）")

                print("[N] 不接受，拒絕圖片")

                print("[S] 暫停審核")

                choice = input(
                    "\n請輸入 Y / R / N / S："
                ).strip().lower()

                # ------------------------------------------
                # 接受圖片
                # ------------------------------------------

                if choice == "y":

                    record["review_status"] = "approved"

                    record["review_note"] = "使用者確認通過"

                    if asset_type in [
                        "character", "prop", "scene"
                    ]:

                        record["canonical_reference"] = True

                    break

                # ------------------------------------------
                # 拒絕圖片
                # ------------------------------------------

                elif choice == "n":

                    record["review_status"] = "rejected"

                    record["review_note"] = "使用者拒絕圖片"

                    break

                # ------------------------------------------
                # 暫停審核
                # ------------------------------------------

                elif choice == "s":

                    record["review_status"] = "pending_review"

                    record["review_note"] = "使用者暫停審核"

                    break

                # ------------------------------------------
                # 重新生成（V2.5：真正 image-to-image）
                # ------------------------------------------

                elif choice == "r":

                    if (
                        MAX_MANUAL_REGENERATIONS is not None
                        and regeneration_count >= MAX_MANUAL_REGENERATIONS
                    ):

                        print("已達重新生成上限。")

                        continue

                    feedback = input(
                        "\n請描述你希望修改的地方：\n"
                    ).strip()

                    if feedback:

                        feedback_history.append(
                            feedback
                        )

                    regeneration_count += 1

                    # --------------------------------------
                    # 組合所有修改要求
                    # --------------------------------------

                    if feedback_history:

                        revision_text = "\n".join(

                            f"{index + 1}. {item}"

                            for index, item
                            in enumerate(feedback_history)

                        )

                        current_prompt = (

                            prompt

                            + "\n\n"
                            + "USER REVISION HISTORY:\n"
                            + revision_text

                            + "\n\n"
                            + """IMPORTANT REVISION RULES:

1. Follow all user revision requirements.
2. Preserve every earlier requirement that does not conflict.
3. If two revision instructions conflict,
   follow the most recent instruction.
4. Preserve the original story and character identity.
5. Do not introduce unrelated people or objects.
6. Correct the specific visual problems described by the user.
7. The LAST reference image is the PREVIOUS VERSION
   of this exact asset.
   Treat the last reference image as the base image to be edited.
   Modify only the parts the user asked to change.
   Preserve everything else from that image
   (identity, clothing, pose, composition, environment).
"""

                        )

                    else:

                        current_prompt = prompt

                    print(
                        f"\n準備重新生成第 {regeneration_count} 次..."
                    )

                    print("目前累積修改要求：")

                    for index, item in enumerate(
                        feedback_history,
                        start=1
                    ):

                        print(f"{index}. {item}")

                    # --------------------------------------
                    # 把目前圖片複製成編輯參考，傳回模型
                    # --------------------------------------

                    edit_ref_path = None

                    if (
                        output_path.exists()
                        and output_path.stat().st_size > 0
                    ):

                        edit_ref_path = (
                            output_path.parent
                            / (
                                f"_edit_ref_"
                                f"{output_path.stem}_"
                                f"v{regeneration_count:02d}.png"
                            )
                        )

                        shutil.copy2(
                            output_path,
                            edit_ref_path
                        )

                        print(
                            "以目前圖片作為編輯基礎：",
                            edit_ref_path.name
                        )

                    # --------------------------------------
                    # 執行重新生成
                    # --------------------------------------

                    _call_generate(
                        current_prompt,
                        output_path,
                        edit_reference_paths=(
                            [edit_ref_path]
                            if edit_ref_path is not None
                            else None
                        )
                    )

                    record["status"] = "generated"

                    record["review_status"] = "pending_review"

                    record["prompt"] = current_prompt

                    record["revision_history"] = list(
                        feedback_history
                    )

                    record["regeneration_count"] = regeneration_count

                    record.setdefault(
                        "edit_history", []
                    ).append({

                        "regeneration": regeneration_count,

                        "feedback": feedback,

                        "edit_reference_file": (
                            edit_ref_path.name
                            if edit_ref_path is not None
                            else None
                        )

                    })

                    # 回到 while True，重新開啟圖片讓使用者檢查

                    continue

                else:

                    print(
                        "輸入不正確，請輸入 Y、R、N 或 S。"
                    )

    except CloudflareFreeLimitExceeded as e:

        record["status"] = "failed"

        record["review_status"] = "pending_review"

        record["fatal_quota"] = True

        record["error"] = str(e)

    except Exception as e:

        record["status"] = "failed"

        record["review_status"] = "pending_review"

        record["error"] = str(e)

        print("\n素材生成失敗：", name)

        print("錯誤：", e)

    record["revision_history"] = list(
        feedback_history
    )

    record["regeneration_count"] = regeneration_count

    records.append(record)

    _write_manifest(
        records,
        manifest_path
    )

    return record


# ==================================================
# 11. 判斷圖片是否已通過審核
# ==================================================

def _asset_approved(record, review):

    if record["status"] not in [
        "generated",
        "existing"
    ]:

        return False

    if not review:
        return True

    return (
        record.get("review_status")
        == "approved"
    )


def _add_blocked_keyframe(
    records,
    manifest_path,
    shot,
    reason
):

    record = {

        "asset_type": "keyframe",

        "asset_id": f"shot_{shot.shot_id}",

        "name": f"Shot {shot.shot_id}",

        "file": f"keyframe_shot_{shot.shot_id:02d}.png",

        "status": "blocked",

        "review_status": "pending_review",

        "reason": reason,

        "shot_id": shot.shot_id

    }

    records.append(record)

    _write_manifest(
        records,
        manifest_path
    )

    print(
        f"\nShot {shot.shot_id} 暫停：{reason}"
    )


# ==================================================
# 12. 動態生成所有參考圖片與三鏡頭
# ==================================================

def generate_reference_assets(
    ir: DramaIR,
    output_dir: Path,
    only_first_character=False,
    generate_props=True,
    overwrite=False,
    story_text="",
    review=True
):

    output_dir = Path(output_dir)

    output_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    manifest_path = (
        output_dir / "asset_manifest.json"
    )

    records = []

    print(
        "\n========== Cloudflare Dynamic Asset Generator (V2.5) =========="
    )

    print("人物數量：", len(ir.characters))

    print("道具數量：", len(ir.props))

    print("鏡頭數量：", len(ir.shots))

    print("圖片模型：", CLOUDFLARE_MODEL)

    print("每個鏡頭最多參考圖片：", MAX_REFERENCE_IMAGES)

    try:

        generator = CloudflareImageClient()

    except Exception as e:

        print("\nCloudflare 設定錯誤：", e)

        records.append({

            "asset_type": "system",

            "asset_id": "cloudflare_setup",

            "name": "Cloudflare 設定",

            "file": "",

            "status": "failed",

            "review_status": "pending_review",

            "error": str(e)

        })

        for shot in ir.shots:

            _add_blocked_keyframe(
                records,
                manifest_path,
                shot,
                "Cloudflare API 設定未完成。"
            )

        _write_manifest(
            records,
            manifest_path
        )

        return records

    quota_stopped = False

    character_paths = {}

    prop_paths = {}

    scene_paths = {}

    # --------------------------------------------------
    # A. 人物參考圖片
    # --------------------------------------------------

    characters = list(
        ir.characters.items()
    )

    if only_first_character:

        characters = characters[:1]

    for char_id, character in characters:

        output_path = (
            output_dir
            / f"ref_char_{char_id}.png"
        )

        prompt = build_character_prompt(
            character,
            style=ir.style
        )


        def generate_character(
            prompt_text,
            path,
            extra_reference_paths=None
        ):

            return generator.generate_image(

                prompt_text,

                path,

                width=512,

                height=768,

                reference_paths=(
                    extra_reference_paths or []
                )

            )

        record = _generate_and_review_asset(

            generator=generator,

            records=records,

            manifest_path=manifest_path,

            asset_type="character",

            asset_id=char_id,

            name=character.name,

            output_path=output_path,

            prompt=prompt,

            generate_function=generate_character,

            review=review,

            overwrite=overwrite

        )

        if _asset_approved(record, review):

            character_paths[char_id] = output_path

        if record.get("fatal_quota"):

            quota_stopped = True

            break

    # --------------------------------------------------
    # B. 可移動道具／動物參考圖片（V2.5：動物＋配件組合）
    # --------------------------------------------------

    handled_prop_ids = set()

    if generate_props and not quota_stopped:

        for prop_id, prop in ir.props.items():

            if prop_id in handled_prop_ids:
                continue

            if not _needs_standalone_prop_reference(prop):

                print(
                    f"\n略過獨立道具圖：{prop.name}"
                )

                print(
                    "原因：固定場景元素或一般性物品，"
                    "改由場景／分鏡圖片呈現。"
                )

                continue

            # ------------------------------------------
            # V2.5：動物＋配件組合參考圖
            # ------------------------------------------

            if _is_animal(prop):

                accessory_ids = _find_animal_accessory_props(
                    ir,
                    prop
                )

                if accessory_ids:

                    accessories = [
                        ir.props[aid]
                        for aid in accessory_ids
                        if aid in ir.props
                    ]

                    output_path = (
                        output_dir
                        / f"ref_animal_{prop_id}_group.png"
                    )

                    prompt = build_animal_with_accessory_prompt(
                        prop,
                        accessories,
                        style=ir.style
                    )

                    def generate_animal_group(
                        prompt_text,
                        path,
                        extra_reference_paths=None
                    ):

                        return generator.generate_image(

                            prompt_text,

                            path,

                            width=512,

                            height=512,

                            reference_paths=(
                                extra_reference_paths or []
                            )

                        )

                    record = _generate_and_review_asset(

                        generator=generator,

                        records=records,

                        manifest_path=manifest_path,

                        asset_type="prop",

                        asset_id=prop_id,

                        name=(
                            f"{prop.name}（含配件組合圖）"
                        ),

                        output_path=output_path,

                        prompt=prompt,

                        generate_function=generate_animal_group,

                        review=review,

                        overwrite=overwrite,

                        extra_record_fields={

                            "grouped_prop_ids": (
                                [prop_id] + list(accessory_ids)
                            ),

                            "is_animal_group": True

                        }

                    )

                    if _asset_approved(record, review):

                        prop_paths[prop_id] = output_path

                        for aid in accessory_ids:

                            if aid in ir.props:

                                prop_paths[aid] = output_path

                                handled_prop_ids.add(aid)

                    handled_prop_ids.add(prop_id)

                    if record.get("fatal_quota"):

                        quota_stopped = True

                        break

                    continue

            # ------------------------------------------
            # 一般動物或道具：單獨一張
            # ------------------------------------------

            output_path = (
                output_dir
                / f"ref_prop_{prop_id}.png"
            )

            prompt = build_prop_prompt(
                prop,
                style=ir.style
            )

            def generate_prop(
                prompt_text,
                path,
                extra_reference_paths=None
            ):

                return generator.generate_image(

                    prompt_text,

                    path,

                    width=512,

                    height=512,

                    reference_paths=(
                        extra_reference_paths or []
                    )

                )

            record = _generate_and_review_asset(

                generator=generator,

                records=records,

                manifest_path=manifest_path,

                asset_type="prop",

                asset_id=prop_id,

                name=prop.name,

                output_path=output_path,

                prompt=prompt,

                generate_function=generate_prop,

                review=review,

                overwrite=overwrite

            )

            if _asset_approved(record, review):

                prop_paths[prop_id] = output_path

            handled_prop_ids.add(prop_id)

            if record.get("fatal_quota"):

                quota_stopped = True

                break

    # --------------------------------------------------
    # C. 場景參考圖片
    # --------------------------------------------------

    scene_groups = {}

    for shot in ir.shots:

        location = _scene_key(shot)

        scene_groups.setdefault(
            location,
            []
        ).append(shot)

    if not quota_stopped:

        for index, (location, scene_shots) in enumerate(
            scene_groups.items(),
            start=1
        ):

            scene_id = f"scene_{index:03d}"

            output_path = (
                output_dir
                / f"ref_{scene_id}.png"
            )

            prompt = build_scene_prompt(

                location=location,

                shots=scene_shots,

                story_text=story_text,

                props=ir.props,

                style=ir.style
            )

            def generate_scene(
                prompt_text,
                path,
                extra_reference_paths=None
            ):

                return generator.generate_image(

                    prompt_text,

                    path,

                    width=1024, height=576,

                    reference_paths=(
                        extra_reference_paths or []
                    )

                )

            record = _generate_and_review_asset(

                generator=generator,

                records=records,

                manifest_path=manifest_path,

                asset_type="scene",

                asset_id=scene_id,

                name=location,

                output_path=output_path,

                prompt=prompt,

                generate_function=generate_scene,

                review=review,

                overwrite=overwrite,

                extra_record_fields={

                    "shot_ids": [
                        shot.shot_id
                        for shot in scene_shots
                    ]

                }

            )

            if _asset_approved(record, review):

                scene_paths[location] = output_path

            if record.get("fatal_quota"):

                quota_stopped = True

                break

    # --------------------------------------------------
    # D. 三個鏡頭的關鍵畫面
    # --------------------------------------------------

    for shot in ir.shots:

        if quota_stopped:

            _add_blocked_keyframe(

                records,

                manifest_path,

                shot,

                "Cloudflare 每日免費額度已用完，"
                "停止後續圖片請求。"

            )

            continue

        location = _scene_key(shot)
        missing = []

        for char_id in shot.character_ids:

            if char_id not in character_paths:

                char = ir.characters.get(
                    char_id
                )

                missing.append(
                    f"人物：{char.name if char else char_id}"
                )

        if location not in scene_paths:

            missing.append(
                f"場景：{location}"
            )

        for prop_id in shot.prop_ids:

            prop = ir.props.get(
                prop_id
            )

            if prop is None:
                continue

            if (
                generate_props
                and _needs_standalone_prop_reference(prop)
                and prop_id not in prop_paths
            ):

                missing.append(
                    f"道具／動物：{prop.name}"
                )

        if missing:

            _add_blocked_keyframe(

                records,

                manifest_path,

                shot,

                "必要參考圖片未通過審核或生成失敗："
                + "、".join(missing)

            )

            continue

        # 參考圖片順序：
        # 人物 → 場景 → 重要道具／動物

        reference_items = []

        seen_paths = set()

        for char_id in shot.character_ids:

            character = ir.characters[char_id]

            path = character_paths[char_id]

            if path in seen_paths:
                continue

            seen_paths.add(path)

            reference_items.append(

                (
                    "character",
                    _en(character.name_en, character.name),
                    path
                )

            )

        path = scene_paths[location]

        if path not in seen_paths:

            seen_paths.add(path)

            reference_items.append(

                (
                    "scene",
                    _en(shot.location_en, location),
                    path
                )

            )

        for prop_id in shot.prop_ids:

            prop = ir.props.get(
                prop_id
            )

            if prop is None:
                continue

            if prop_id in prop_paths:

                path = prop_paths[prop_id]

                if path in seen_paths:
                    continue

                seen_paths.add(path)

                reference_items.append(

                    (
                        "prop_or_animal",
                        _en(prop.name_en, prop.name),
                        path
                    )

                )

        selected_items = reference_items[
            :MAX_REFERENCE_IMAGES
        ]

        text_only_items = reference_items[
            MAX_REFERENCE_IMAGES:
        ]

        if MAX_REFERENCE_IMAGES == 0:
            text_only_items = []

        selected_paths = [
            item[2]
            for item in selected_items
        ]

        reference_labels = [

            f"{kind}: {name}"

            for kind, name, path in selected_items

        ]

        text_only_labels = [

            f"{kind}: {name}"

            for kind, name, path in text_only_items

        ]

        prompt = build_shot_keyframe_prompt(

            ir=ir,

            shot=shot,

            story_text=story_text,

            reference_labels=reference_labels,

            text_only_labels=text_only_labels

        )

        output_path = (

            output_dir
            / f"keyframe_shot_{shot.shot_id:02d}.png"

        )

        # 用 closure 工廠固定本次迭代的 selected_paths，
        # 避免未來改動迴圈結構時出現閉包捕獲錯誤。

        def _make_keyframe_generator(
            base_paths,
            cf_generator
        ):

            def generate_keyframe(
                prompt_text,
                path,
                extra_reference_paths=None
            ):

                extras = list(extra_reference_paths or [])

                refs = (
                    list(base_paths)[:MAX_REFERENCE_IMAGES - len(extras)]
                    + extras
                )

                return cf_generator.generate_image(

                    prompt_text,

                    path,

                    width=1024,

                    height=576,

                    reference_paths=refs

                )

            return generate_keyframe

        generate_keyframe = _make_keyframe_generator(
            list(selected_paths),
            generator
        )

        record = _generate_and_review_asset(

            generator=generator,

            records=records,

            manifest_path=manifest_path,

            asset_type="keyframe",

            asset_id=f"shot_{shot.shot_id}",

            name=f"Shot {shot.shot_id}",

            output_path=output_path,

            prompt=prompt,

            generate_function=generate_keyframe,

            review=review,

            overwrite=overwrite,

            extra_record_fields={

                "shot_id": shot.shot_id,

                "reference_images_used": [
                    item[2].name
                    for item in selected_items
                ],

                "reference_images_text_only": [
                    f"{kind}:{name}"
                    for kind, name, path in text_only_items
                ]

            },

            # 顯示這張圖片對應的真正劇情段落
            review_context=(

                f"原始劇情：{story_text}\n"

                f"鏡頭位置：Shot {shot.shot_id} / {len(ir.shots)}\n"

                f"本鏡頭場景：{_text(shot.location)}\n"

                f"本鏡頭要呈現的動作：{_text(shot.action)}\n"

                f"畫面描述：{_text(shot.visual_description)}\n"

                f"景別：{_text(shot.shot_type)}\n"

                f"拍攝時間：{shot.duration_seconds} 秒\n"

                "環境元素："

                + "、".join(
                    getattr(shot, "environment_elements", [])
                )

            )

        )

        if record.get("fatal_quota"):

            quota_stopped = True

    # --------------------------------------------------
    # E. V2.5：寫出 reference_bindings.json
    # --------------------------------------------------

    bindings = {}

    for shot in ir.shots:

        binding = {

            "shot_id": shot.shot_id,

            "characters": {},

            "props": {},

            "scene": None

        }

        for char_id in shot.character_ids:

            if char_id in character_paths:

                binding["characters"][char_id] = (
                    character_paths[char_id].name
                )

        for prop_id in shot.prop_ids:

            if prop_id in prop_paths:

                binding["props"][prop_id] = (
                    prop_paths[prop_id].name
                )

        location = _scene_key(shot)

        if location in scene_paths:

            binding["scene"] = (
                scene_paths[location].name
            )

        bindings[f"shot_{shot.shot_id:02d}"] = binding

    bindings_path = (
        output_dir / "reference_bindings.json"
    )

    bindings_path.write_text(
        json.dumps(
            bindings,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    # --------------------------------------------------
    # F. 最終統計
    # --------------------------------------------------

    success_count = sum(

        1 for item in records

        if item["status"] in [
            "generated",
            "existing"
        ]

    )

    failed_count = sum(

        1 for item in records

        if item["status"] == "failed"

    )

    blocked_count = sum(

        1 for item in records

        if item["status"] == "blocked"

    )

    approved_count = sum(

        1 for item in records

        if item.get("review_status") == "approved"

    )

    rejected_count = sum(

        1 for item in records

        if item.get("review_status") == "rejected"

    )

    pending_count = sum(

        1 for item in records

        if item.get("review_status") == "pending_review"

    )

    print(
        "\n========== Cloudflare 圖片生成完成 =========="
    )

    print("素材總數：", len(records))

    print("生成成功：", success_count)

    print("生成失敗：", failed_count)

    print("暫停鏡頭：", blocked_count)

    print("人工審核通過：", approved_count)

    print("人工拒絕：", rejected_count)

    print("等待審核：", pending_count)

    print("素材清單：", manifest_path)

    print("參考綁定：", bindings_path)

    if quota_stopped:

        print(
            "\n⚠️ 已停止後續生成，"
            "原因是 Cloudflare 每日免費額度用完。"
        )

    return records