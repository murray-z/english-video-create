"""对话文本解析：任意角色名 → 台词 + 角色设定，并调用大模型规划分镜。

不再依赖预置的场景/角色词表：只要一行是「角色：英文台词」，就当作台词；
纯中文说明行（如「角色：…」「考核重点：…」）会被跳过。
"""

import json
import re

from media_generator import post_json
from prompts import PROTAGONIST_PROMPT

CHAT_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODEL = "qwen-plus"

# 音色池：按角色性别分配，纯女性/纯男性角色会自动错开
VOICE_POOL = {
    "female": ["Cherry", "Serena", "Maia"],
    "male": ["Ethan", "Aiden"],
}

# 「角色：内容」形式的行；角色名不含冒号和空白
_SPEAKER_RE = re.compile(r"^([^：:\s][^：:]{0,29}?)\s*[：:]\s*(.*)$")
# 明显的说明性标签，不当成说话人（按整词匹配，避免「角色名称」这种被误判）
_META_LABELS = {
    "角色", "人物", "考核重点", "考核", "主题", "标题", "场景", "时间", "地点",
    "简介", "背景", "备注", "说明", "提示", "翻译", "中文", "谐音", "情景",
    "情景模拟", "情景对话", "考核情景", "角色表", "人物表",
}
_META_SUFFIXES = ("设定", "介绍", "说明", "名单", "列表", "表格", "信息", "描述", "名称")
_LATIN_RE = re.compile(r"[A-Za-z]{2,}")
_PAREN_RE = re.compile(r"^[（(].*[）)]$")
_ZH_RE = re.compile(r"^[（(]\s*中文\s*[：:]\s*(.+?)\s*[）)]$")
_STAGE_RE = re.compile(r"^[（(][^）)]*[）)]\s*")
_TITLE_RE = re.compile(r"^(考核情景|情景模拟|情景对话|情景)")
# 只有画外音、不出现在画面里的角色
_NARRATOR_RE = re.compile(r"旁白|画外音|解说|narrator", re.IGNORECASE)
# 角色名后面的性别标注，如「顾客（女）」
_GENDER_HINT_RE = re.compile(r"[（(]\s*(男|女|男性|女性)\s*[)）]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _is_meta(label: str) -> bool:
    """判断冒号前的内容是不是说明标签。

    只做整词匹配（含「角色介绍」「角色名称」这类后缀），
    不能用子串匹配，否则「主角」「角色名称」这种正常称呼会被误杀。
    """
    text = re.sub(r"\s+", "", label)
    if text in _META_LABELS:
        return True
    for suffix in _META_SUFFIXES:
        if text.endswith(suffix) and text[:-len(suffix)] in _META_LABELS:
            return True
    return False


def _clean_label(label: str) -> str:
    """归一角色名：去掉「& B」合说标注、性别标注和中文名里的空格。"""
    text = re.sub(r"\s*(?:&|＆|和|、)\s*[A-Za-z]+\s*$", "", label.strip())
    text = _GENDER_HINT_RE.sub("", text).strip()
    if _CJK_RE.search(text):
        text = re.sub(r"\s+", "", text)
    return text


def _gender_hint(label: str) -> str:
    match = _GENDER_HINT_RE.search(label)
    if not match:
        return ""
    return "female" if match.group(1).startswith("女") else "male"


def is_narrator(name: str) -> bool:
    return bool(_NARRATOR_RE.search(name))


def _split_body(body: str) -> tuple[str, str]:
    """把一句台词拆成英文正文和括号里的中文翻译。"""
    english, zh = [], ""
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _PAREN_RE.match(line):
            match = _ZH_RE.match(line)
            if match:
                zh = match.group(1).strip()
            continue  # 谐音等辅助行不参与配音和字幕
        english.append(_STAGE_RE.sub("", line))  # 去掉行首的（走上前）这类提示
    return re.sub(r"\s+", " ", " ".join(english)).strip(), zh


def parse_script(text: str) -> tuple[str, list[dict]]:
    """解析对话文本，返回 (主题, 台词列表)。

    台词项：{"speaker": 角色名, "text": 英文, "zh": 括号里的中文翻译}
    """
    text = (text or "").replace("\r\n", "\n")
    raw_lines = [line.strip() for line in text.split("\n")]

    lines: list[dict] = []
    first_speaker = None

    i = 0
    while i < len(raw_lines):
        line = raw_lines[i]
        i += 1
        if not line:
            continue

        match = _SPEAKER_RE.match(line)
        if match and not _is_meta(match.group(1)):
            body = match.group(2).strip()
            # 支持「医生：」换行再写台词；这一行已被消费，不能再当作续行
            if not body and i < len(raw_lines) and _LATIN_RE.search(raw_lines[i]):
                body = raw_lines[i]
                i += 1
            if _LATIN_RE.search(body):
                if first_speaker is None:
                    first_speaker = i - 1
                english, zh = _split_body(body)
                if english:
                    lines.append({
                        "speaker": _clean_label(match.group(1)),
                        "text": english,
                        "zh": zh,
                        "gender_hint": _gender_hint(match.group(1)),
                    })
                continue

        # 非说话人行：中文翻译挂到上一句，英文续行并入上一句
        if not lines:
            continue
        if _PAREN_RE.match(line):
            zh_match = _ZH_RE.match(line)
            if zh_match and not lines[-1]["zh"]:
                lines[-1]["zh"] = zh_match.group(1).strip()
        elif _LATIN_RE.search(line):
            lines[-1]["text"] = f"{lines[-1]['text']} {line}".strip()

    return _extract_title(raw_lines, first_speaker), lines


def extract_hints(text: str) -> dict:
    """从文本里提取「角色 / 场景」说明，用于页面预填。

    没有 `角色：` 行时，用台词里出现的说话人兜底；
    没有 `场景：` 行时，允许用 `情景：` 这类标题作为环境提示。
    """
    hints = {"roles": "", "scene": ""}
    keys = {
        "角色": "roles", "人物": "roles",
        "场景": "scene", "地点": "scene", "环境": "scene", "背景": "scene", "情景": "scene",
    }
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        match = _SPEAKER_RE.match(raw.strip())
        if not match:
            continue
        key = match.group(1).strip()
        value = match.group(2).strip()
        if not value or _LATIN_RE.search(value):
            continue  # 含英文的是台词，不是说明
        for word, slot in keys.items():
            if key.startswith(word) and not hints[slot]:
                hints[slot] = value

    if not hints["roles"]:
        _, lines = parse_script(text)
        names = _speaker_order(lines)
        if names:
            hints["roles"] = "、".join(names)
    return hints


def _extract_title(raw_lines: list[str], first_speaker: int | None) -> str:
    head = raw_lines[:first_speaker] if first_speaker is not None else raw_lines
    title = next((line for line in head if _TITLE_RE.match(line)), "")
    if not title:
        title = next((line for line in head if line), "")
    title = _TITLE_RE.sub("", title)
    title = re.sub(r"^\s*[①②③④⑤⑥⑦⑧⑨⑩\d]*\s*[：:]\s*", "", title).strip()
    title = re.sub(r"\s*[（(][^）)]*人对话[）)]\s*$", "", title).strip()
    return title


def build_scenes(api_key, title: str, lines: list[dict], roles_hint: str = "", scene_hint: str = ""):
    """返回 (角色列表, 分镜列表, 提示信息)。"""
    note = ""
    try:
        data = _llm_plan(api_key, title, lines, roles_hint, scene_hint)
        roles = _normalize_roles(data.get("roles"), lines)
        scenes = _normalize_scenes(data.get("scenes"), lines, roles)
        if scenes and _valid(scenes, len(lines)):
            assign_voices(roles)
            return roles, scenes, "分镜与角色设定已由 AI 生成。"
        note = "AI 分镜结果不完整，已使用默认分镜。"
    except Exception as exc:  # 网络、额度、解析失败都退回默认分镜
        note = f"AI 分镜不可用（{type(exc).__name__}），已使用默认分镜。"

    roles = _default_roles(lines)
    assign_voices(roles)
    return roles, _fallback_scenes(title, lines, scene_hint), note


def assign_voices(roles: list[dict]) -> None:
    """按性别从音色池里依次分配，避免同性别角色音色重复。"""
    used = {"female": 0, "male": 0}
    for role in roles:
        gender = role.get("gender") if role.get("gender") in VOICE_POOL else "female"
        pool = VOICE_POOL[gender]
        role["voice"] = pool[used[gender] % len(pool)]
        used[gender] += 1


# ----------------------------------------------------------------------
# 大模型分镜
# ----------------------------------------------------------------------


def _llm_plan(api_key, title, lines, roles_hint: str = "", scene_hint: str = ""):
    if not api_key:
        from media_generator import API_KEY

        api_key = API_KEY

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "你是一名英语教学短视频分镜师，擅长把情景对话改写成插画分镜脚本。"},
            {"role": "user", "content": _prompt(title, lines, roles_hint, scene_hint)},
        ],
        "temperature": 0.6,
    }
    data = post_json(
        CHAT_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        payload=payload,
        timeout=120,
    )
    content = data["choices"][0]["message"]["content"]
    return json.loads(_json_content(content))


def _prompt(title, lines, roles_hint: str = "", scene_hint: str = ""):
    script = "\n".join(f"{i}. [{line['speaker']}] {line['text']}" for i, line in enumerate(lines, 1))
    role_rule = (
        f"已知角色设定（必须采用，name 与对话里的称呼保持一致）：{roles_hint}"
        if roles_hint.strip()
        else "角色设定请在 roles 里自行归纳。"
    )
    scene_rule = (
        f"已知场景/地点（所有 image_prompt 的环境都必须符合这里）：{scene_hint}"
        if scene_hint.strip()
        else "场景环境请按对话内容推断。"
    )
    return f"""请把下面的英语情景对话改写成短视频分镜脚本，只输出 JSON。

主题：{title or "情景对话"}
{role_rule}
{scene_rule}

要求：
1. 台词顺序不能变，不能增删；每 2 句合成一个场景，最后不足 2 句单独成场景。
2. 先归纳角色设定 roles：每个说话人一条，name 必须与对话里的称呼完全一致；
   gender 只能是 male 或 female；age 写成「30岁左右」这种；appearance 写固定形象
   （脸型、发型、肤色、身材、固定着装，2-3 件标志性单品，40-80 字，不要写动作）。
3. 每个场景写 image_prompt：人物、动作、表情、环境与必要道具；必须带上在场角色的
   固定形象要点，与 roles 里的 appearance 保持一致；场景要符合该话题的真实环境；
   不要出现任何文字、字幕或对话框；不要写「留白」。
4. characters 必须列出该场景画面里出现的全部角色，不能只写一部分；
   image_prompt 里不要提到 characters 之外的任何人。如果某个角色出现在画面里，
   就必须把它的固定形象完整写进 image_prompt。
5. 为每句英文写准确、口语化的中文翻译，顺序与台词一致。

JSON 结构：
{{"roles": [{{"name": "医生", "gender": "male", "age": "40岁左右", "appearance": "…"}}],
 "scenes": [{{"image_prompt": "…", "characters": ["医生", "病人"], "lines": [{{"zh": "…"}}]}}]}}

对话：
{script}"""


def _normalize_roles(raw_roles, lines) -> list[dict]:
    """角色的名字一律以台词里的称呼为准，模型返回的设定只提供性别、年龄和形象。

    这样「角色框写机场工作人员、台词里写工作人员」不会变成两个角色。
    """
    hints = {line["speaker"]: line["gender_hint"] for line in lines if line.get("gender_hint")}
    candidates = [
        item for item in (raw_roles or [])
        if isinstance(item, dict) and str(item.get("name", "")).strip()
    ]
    used: set[int] = set()
    roles = []

    for name in _speaker_order(lines):
        pick = next(
            (i for i, item in enumerate(candidates) if str(item["name"]).strip() == name),
            None,
        )
        if pick is None:  # 允许「机场工作人员」匹配「工作人员」
            pick = next(
                (
                    i for i, item in enumerate(candidates)
                    if i not in used and (
                        str(item["name"]).strip() in name or name in str(item["name"]).strip()
                    )
                ),
                None,
            )

        if pick is None:
            role = {
                "gender": hints.get(name, "female"),
                "age": "30岁左右",
                "appearance": f"符合「{name}」身份的固定着装，外貌自然，长相清晰可辨",
            }
        else:
            used.add(pick)
            item = candidates[pick]
            gender = "male" if str(item.get("gender", "")).lower() == "male" else "female"
            role = {
                "gender": hints.get(name, gender),
                "age": str(item.get("age", "")).strip(),
                "appearance": str(item.get("appearance", "")).strip(),
            }
            if not role["appearance"]:
                role["appearance"] = f"符合「{name}」身份的固定着装，外貌自然，长相清晰可辨"

        role["name"] = name
        role["narrator"] = is_narrator(name)
        roles.append(role)

    _mark_protagonist(roles, lines)
    return roles


def _mark_protagonist(roles: list[dict], lines: list[dict]) -> None:
    """台词最多的角色作为主角，固定使用项目自带形象。

    原文里明确写了「（男）」时尊重原文，只保留主角标记，形象另行生成。
    """
    order = [name for name in _speaker_order(lines) if not is_narrator(name)]
    if not order:
        return
    counts = {name: order.count(name) for name in order}
    main = max(order, key=lambda name: counts[name])  # 台词最多；同样多时取先出现的
    hints = {line["speaker"]: line["gender_hint"] for line in lines if line.get("gender_hint")}

    for role in roles:
        role["protagonist"] = role["name"] == main
        if role["protagonist"] and hints.get(role["name"]) != "male":
            role["gender"] = "female"
            role["appearance"] = PROTAGONIST_PROMPT


def _normalize_scenes(raw_scenes, lines, roles) -> list[dict]:
    known = {role["name"] for role in roles if not role.get("narrator")}
    scenes, idx = [], 0
    for item in raw_scenes or []:
        if idx >= len(lines) or not isinstance(item, dict):
            break
        prompt = str(item.get("image_prompt", "")).strip()
        if not prompt:
            break
        take = min(2, len(lines) - idx)
        chunk = lines[idx:idx + take]
        idx += take
        characters = [c for c in item.get("characters", []) if c in known]
        if not characters:
            characters = [line["speaker"] for line in chunk if line["speaker"] in known]
        zh_list = item.get("lines", [])
        items = []
        for offset, line in enumerate(chunk):
            zh = ""
            if offset < len(zh_list) and isinstance(zh_list[offset], dict):
                zh = str(zh_list[offset].get("zh", "")).strip()
            items.append({
                "speaker": line["speaker"],
                "text": line["text"],
                "zh": line.get("zh") or zh,
            })
        scenes.append({"image_prompt": prompt, "characters": characters, "lines": items})
    return scenes


def _valid(scenes: list[dict], total: int) -> bool:
    count = sum(len(scene["lines"]) for scene in scenes)
    return count == total and all(scene["image_prompt"] for scene in scenes)


def _speaker_order(lines) -> list[str]:
    names = []
    for line in lines:
        if line["speaker"] not in names:
            names.append(line["speaker"])
    return names


def _default_roles(lines) -> list[dict]:
    hints = {line["speaker"]: line["gender_hint"] for line in lines if line.get("gender_hint")}
    roles = []
    for i, name in enumerate(_speaker_order(lines)):
        roles.append({
            "name": name,
            "gender": hints.get(name, "female" if i % 2 == 0 else "male"),
            "age": "30岁左右",
            "appearance": f"符合「{name}」身份的固定着装，外貌自然，长相清晰可辨",
            "narrator": is_narrator(name),
        })
    _mark_protagonist(roles, lines)
    return roles


def _fallback_scenes(title, lines, scene_hint: str = ""):
    scenes = []
    for i in range(0, len(lines), 2):
        chunk = lines[i:i + 2]
        cast = [name for name in _speaker_order(chunk) if not is_narrator(name)]
        who = "和".join(cast) or "画面主体"
        prompt = (
            f"{scene_hint or '符合话题的真实环境'}。"
            f"{who}正在围绕「{title or '日常交流'}」对话，表情自然、动作符合语境；"
            "必须画出符合话题的真实环境和必要道具，横屏构图，人物左右分居、全身入镜。"
        )
        scenes.append({
            "image_prompt": prompt,
            "characters": cast,
            "lines": [
                {"speaker": line["speaker"], "text": line["text"], "zh": line.get("zh", "")}
                for line in chunk
            ],
        })
    return scenes


def _json_content(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("返回内容里没有 JSON")
    return text[start:end + 1]
