from typing import Any, Optional
from pydantic import BaseModel, Field


class CharacterState(BaseModel):
    character_id: str
    name: str
    gender: str = "未指定"
    appearance: str = "未指定"
    current_clothing: str = "未指定"

    # 給圖像模型用的英文欄位（由 Story Planner 一次產生，全程固定）
    name_en: str = ""
    identity_en: str = ""    # "a man in his late 20s, short black hair, slim build, oval face"
    clothing_en: str = ""    # "a plain black crewneck sweater and dark jeans"


class PropState(BaseModel):
    prop_id: str
    name: str
    description: str = "未指定"
    original_owner: Optional[str] = "未指定"
    current_holder: Optional[str] = "未指定"
    current_wearer: Optional[str] = "未指定"
    current_location: str = "未指定"
    status: str = "未指定"

    # 固定在場景中的物件，例如垃圾桶、門、桌子、路燈。
    is_fixed_in_scene: bool = False

    # 英文欄位
    name_en: str = ""
    description_en: str = ""  # "a small white fluffy dog wearing a red collar"


class Shot(BaseModel):
    shot_id: int
    location: str = "未指定"
    scene_description: str = "未指定"
    environment_elements: list[str] = Field(default_factory=list)

    character_ids: list[str] = Field(default_factory=list)
    prop_ids: list[str] = Field(default_factory=list)

    action: str
    visual_description: str = "未指定"
    shot_type: str = "中景"
    camera_angle: str = "平視"
    camera_movement: str = "固定鏡頭"
    duration_seconds: float = 5.0
    expressions: dict[str, str] = Field(default_factory=dict)
    lighting: str = "自然光"

    state_before: dict[str, Any] = Field(default_factory=dict)
    state_after: dict[str, Any] = Field(default_factory=dict)

    # 英文欄位
    location_en: str = ""
    scene_en: str = ""
    environment_en: list[str] = Field(default_factory=list)
    shot_type_en: str = ""
    action_en: str = ""      # 一句看得見的肯定句動作
    lighting_en: str = ""


class DramaIR(BaseModel):
    story_id: str = "short_story"
    style: str = "cinematic"   # 全域風格預設，對應 STYLE_PRESETS 的 key
    characters: dict[str, CharacterState] = Field(default_factory=dict)
    props: dict[str, PropState] = Field(default_factory=dict)
    shots: list[Shot] = Field(default_factory=list)


class CompiledShot(BaseModel):
    shot_id: int
    prompt_text: str
    control_mode: str
    required_assets: list[str] = Field(default_factory=list)
    unsatisfiable_constraints: list[str] = Field(default_factory=list)