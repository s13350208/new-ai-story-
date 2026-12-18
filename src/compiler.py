from src.schema import DramaIR, CompiledShot
from src.asset_generator import (
    _en, _is_unspecified, _style_text, _is_placeholder_place
)

# 把 IR 裡的運鏡（可能是英文或中文）轉成影片模型看得懂的句子
CAMERA_MOVES = [
    (("static", "fixed", "固定"), "the camera stays static on a tripod"),
    (("tracking", "follow", "跟拍", "跟隨"), "the camera smoothly tracks the subject"),
    (("pan", "搖"), "the camera slowly pans"),
    (("tilt", "俯仰"), "the camera slowly tilts"),
    (("zoom in", "push in", "dolly in", "推"), "the camera slowly pushes in"),
    (("zoom out", "pull out", "dolly out", "拉"), "the camera slowly pulls back"),
    (("handheld", "手持"), "gentle handheld camera movement"),
]


def _camera_text(movement):
    value = str(movement).lower()
    for keys, text in CAMERA_MOVES:
        if any(key in value for key in keys):
            return text
    return "the camera stays steady"


def _join(sentences):
    return ". ".join(
        s.strip().rstrip(".") for s in sentences if s and s.strip()
    ) + "."


def compile_to_tool(
    ir: DramaIR,
    tool_config: dict
) -> list[CompiledShot]:
    """
    把每個鏡頭編譯成影片模型用的短英文 prompt。

    有關鍵畫面可當首幀時（reference_image）：
        畫面長相已經由關鍵畫面決定，prompt 只描述「動作與運鏡」。
    沒有參考圖時（text_only）：
        prompt 要自己交代人物外觀、服裝與場景。
    """

    compiled_shots = []
    tool_name = tool_config.get("tool_name", "Unknown")
    supports_reference = tool_config.get("supports_reference_image", False)
    max_reference_images = tool_config.get("max_reference_images", 0)

    for index, shot in enumerate(ir.shots):

        # ---------- 人物 ----------
        anchors = []      # reference 模式：簡短身份錨點
        full_people = []  # text_only 模式：完整描述

        for char_id in shot.character_ids:
            char = ir.characters.get(char_id)
            if char is None:
                continue

            name = _en(char.name_en, char.name)
            identity = _en(char.identity_en, "a person")
            clothing = _en(char.clothing_en, char.current_clothing)

            anchors.append(f"{name} in {clothing}")
            full_people.append(f"{name}: {identity}, wearing {clothing}")

        # ---------- 道具 ----------
        objects = []

        for prop_id in shot.prop_ids:
            prop = ir.props.get(prop_id)
            if prop is None:
                continue

            # 地點不要被當成手持道具
            if str(prop.name).strip().lower() == str(shot.location).strip().lower():
                continue

            objects.append(
                _en(prop.description_en, _en(prop.name_en, prop.name))
            )

        # ---------- 場景 ----------
        setting = [
            x for x in (shot.location_en, shot.scene_en)
            if not _is_unspecified(x) and not _is_placeholder_place(x)
        ]

        visible = [
            x for x in shot.environment_en
            if not _is_unspecified(x)
        ]

        # ---------- 其他 ----------
        action = _en(shot.action_en, shot.action)
        shot_type = _en(shot.shot_type_en, shot.shot_type).lower()
        camera = _camera_text(shot.camera_movement)

        previous_action = ""
        if index > 0:
            prev = ir.shots[index - 1]
            previous_action = _en(prev.action_en, prev.action)

        # ---------- 控制模式 ----------
        required_assets = [f"keyframe_shot_{shot.shot_id:02d}.png"]
        unsatisfiable = []

        if supports_reference and max_reference_images >= 1:
            control_mode = "reference_image"
        else:
            control_mode = "text_only"
            if supports_reference and max_reference_images < 1:
                unsatisfiable.append(
                    "影片工具設定的參考圖片上限小於 1，無法附加本鏡頭關鍵畫面。"
                )

        # ---------- 組 prompt ----------
        if control_mode == "reference_image":

            sentences = [
                f"Animate the provided first frame into one continuous {shot_type}",
                "Keep the exact faces, hair, clothing, colors, lighting and "
                "setting of the first frame",
                f"Action: {action}",
                f"Camera: {camera}",
            ]

            if anchors:
                sentences.append("Characters: " + "; ".join(anchors))

            if objects:
                sentences.append("Objects: " + "; ".join(objects))

            if visible:
                sentences.append("Visible in the scene: " + ", ".join(visible))

            if previous_action:
                sentences.append(
                    "This shot continues directly from the previous one, "
                    f"where {previous_action}"
                )

            sentences.append("Smooth, natural, realistic motion")

        else:

            sentences = [
                "One continuous live-action shot",
                f"Visual look: {_style_text(getattr(ir, 'style', 'cinematic'))}",
                f"Shot: {shot_type}, {camera}",
                f"Action: {action}",
            ]

            if full_people:
                sentences.append("Characters: " + "; ".join(full_people))

            if objects:
                sentences.append("Objects: " + "; ".join(objects))

            if setting:
                sentences.append("Setting: " + ", ".join(setting))

            if visible:
                sentences.append("Visible in the scene: " + ", ".join(visible))

            if not _is_unspecified(shot.lighting_en):
                sentences.append(f"Lighting: {shot.lighting_en}")

            if previous_action:
                sentences.append(
                    "This shot continues directly from the previous one, "
                    f"where {previous_action}"
                )

            sentences.append("Smooth, natural, realistic motion")

        compiled_shots.append(
            CompiledShot(
                shot_id=shot.shot_id,
                prompt_text=_join(sentences),
                control_mode=control_mode,
                required_assets=required_assets,
                unsatisfiable_constraints=unsatisfiable
            )
        )

    return compiled_shots