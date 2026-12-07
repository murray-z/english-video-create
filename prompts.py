"""通用画风与角色提示词：任何场景都复用同一套风格，人物形象由分镜自动生成。"""

STYLE_PROMPT = (
    "扁平插画风格（flat vector illustration），现代治愈系绘本质感。"
    "深棕色柔和粗描边，线宽统一，不使用纯黑描边；"
    "低饱和暖色板（米白、暖黄、砖红、墨绿、灰蓝），不使用高饱和荧光色；"
    "扁平色块加少量柔和渐变，不使用写实光影和复杂阴影；"
    "背景为简化的室内或室外环境（墙面、地面、必要的家具与道具），"
    "不绘制繁杂细节，但不要出现大片纯白空白背景。"
)

COMPOSITION_PROMPT = (
    "构图要求：人物必须占满画面高度的 80% 以上，全身完整入画，"
    "头顶距画面上边缘不超过画面高度的 8%，脚底或腿部底端贴近画面下边缘；"
    "绝对不要出现人物过小、只占画面中间一小块的情况；"
    "不要裁掉腿部或脚，不要在人物周围留出大面积空白。"
    "参考图只用于保持人物长相与服装配色，构图必须按本场景描述重新安排，"
    "不要照搬参考图中的留白比例。"
)

NO_TEXT = "画面中不要出现任何文字、字幕或水印。"

DEFAULT_SIZE = "1920*1080"

# 项目固定主角：所有视频里学习者角色都用这一形象，保证跨集一致
PROTAGONIST_PROMPT = (
    "固定主角：中国年轻女性，26岁左右，鹅蛋脸，杏眼，笑容阳光自然，"
    "乌黑齐肩短发，发尾微卷，肤色白皙，身材匀称。"
    "固定装束：暖黄色针织开衫、白色圆领T恤、浅蓝色直筒牛仔裤、小白鞋、米白色帆布单肩包。"
    "暖黄色针织开衫是标志性元素，必须始终出现。"
)


def build_character_prompt(role: dict) -> str:
    """把分镜里推断出的角色设定转成固定形象描述。"""
    gender = "男性" if role.get("gender") == "male" else "女性"
    age = role.get("age") or ""
    return (
        f"固定角色「{role.get('name', '')}」：{age}{gender}，{role.get('appearance', '')}。"
        "该角色在所有画面里必须保持同一张脸、同一发型、同一套服装。"
    )


def build_scene_prompt(scene: str, roles: list[dict]) -> str:
    """场景图专用：场景描述放最前，避免参考图权重压过场景要求。"""
    parts = [f"场景画面：{scene}", STYLE_PROMPT]
    parts += [build_character_prompt(role) for role in roles]
    parts += [COMPOSITION_PROMPT, NO_TEXT]
    return "\n".join(parts)


def build_portrait_prompt(role: dict) -> str:
    """角色定妆图：用于后续所有场景的人物参考。"""
    return "\n".join([
        "单人角色定妆图：全身站立，正面朝向镜头，表情自然放松。",
        STYLE_PROMPT,
        build_character_prompt(role),
        "人物占满画面高度的 85% 以上，全身完整入画，背景为干净的浅米色纯色墙面。",
        NO_TEXT,
    ])
