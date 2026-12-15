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

# 多角色是出图最容易串的地方：必须让模型知道每张参考图对应谁
ASSIGN_PROMPT = (
    "参考图与人物严格一一对应：每个人物的脸型、发型、肤色、服装都必须来自他自己的参考图，"
    "不能把一个人的发型或衣服画到另一个人身上，也不要照参考图把同一个人画两遍；"
    "画面里只出现上面列出的人物，不要多画陌生人。"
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


def build_portrait_check_prompt(role: dict) -> str:
    """定妆图审核：一张坏的定妆图会污染全片画面，只抓一眼能看出的硬错误。"""
    gender = "男" if role.get("gender") == "male" else "女"
    return f"""你是角色定妆图的审核员。只检查一眼就能看出的硬错误。

这个角色是：{role.get('name', '')}（{gender}，{role.get('age', '')}，{role.get('appearance', '')}）

只检查这五项：
1. 人数：画面里是否恰好一个人，有没有多出第二个人或半个人。
2. 性别：是否画成了相反的性别。
3. 全身：是否全身入画（头到脚都在画面里），有没有被裁掉头或脚。
4. 文字：是否出现文字、字幕、字母或水印。
5. 畸形：是否出现多余的肢体、错位的手脚、两张脸。

服装款式细节、肤色深浅、背景墙面颜色、发型的细微差别都不算错误，「看不清」也不要判不合格。

没有硬错误返回 {{"ok": true, "issues": []}}；有就 ok 写 false，issues 每条一句话说清哪里不对。"""


def build_character_prompt(role: dict) -> str:
    """把分镜里推断出的角色设定转成固定形象描述。"""
    gender = "男性" if role.get("gender") == "male" else "女性"
    age = role.get("age") or ""
    return (
        f"固定角色「{role.get('name', '')}」：{age}{gender}，{role.get('appearance', '')}。"
        "该角色在所有画面里必须保持同一张脸、同一发型、同一套服装。"
    )


def build_scene_prompt(scene: str, roles: list[dict], refs: list[str] | None = None) -> str:
    """场景图专用：场景描述放最前，人物形象只说一次并绑定到参考图序号。"""
    refs = refs or []
    parts = [f"场景画面：{scene}", STYLE_PROMPT]
    if roles:
        lines = ["人物设定（按参考图顺序对应）："]
        for role in roles:
            name = role.get("name", "")
            if name in refs:
                lines.append(f"参考图{refs.index(name) + 1} = {name}：{role.get('appearance', '')}")
            else:
                lines.append(f"{name}（本场景没有参考图，按以下描述绘制）：{role.get('appearance', '')}")
        parts.append("\n".join(lines))
        parts.append(ASSIGN_PROMPT)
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


def build_check_prompt(scene: str, roles: list[dict]) -> str:
    """让视觉模型审核出图：只抓一眼能看出的硬错误，避免为细节反复重画。"""
    people = "；".join(
        f"{role.get('name', '')}（{'男' if role.get('gender') == 'male' else '女'}，"
        f"{role.get('appearance', '')}）"
        for role in roles
    )
    return f"""你是短视频插画的审核员。只检查一眼就能看出的硬错误，细节差异不要报。

画面要求：{scene}
画面中应当恰好有 {len(roles)} 个人物：{people}

只检查这四项：
1. 人数：画面里的人物数量是否等于 {len(roles)}，有没有多出陌生人、缺少人物，或把同一个人画了两遍。
2. 性别：有没有把某个角色画成了相反的性别。
3. 串人：有没有把某个角色的发型或上衣主色明显画到另一个人身上（例如甲穿黄色上衣却画到了乙身上）。
4. 文字：画面里是否出现文字、字幕、英文字母或水印。

下面这些都不算错误，不要因为它们判不合格：
服装款式细节（西装套裙还是长裤、鞋子款式）、肤色深浅、包的颜色和款式、
背景道具的细节、人物被柜台或其他人部分遮挡、「看不清」「无法确认」的情况、整体配色差别。

没有硬错误就返回 {{"ok": true, "issues": []}}。
有硬错误时 ok 写 false，issues 每条一句话说清哪里不对（例如「画面里只有 2 个人，少了一个」）。"""
