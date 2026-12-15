"""对话文本解析与分镜规划：全部交给大模型理解，代码只做结构校验。

原文不再按固定格式解析：谐音、说明行、合说、同一人多种叫法、行内中文、
「顾客 A」这种带空格的编号，都由模型判断。代码只负责：
1. 校验模型给的台词结构（有说话人、有英文）；
2. 把台词和原文做一次逐字核对，发现改写就让它重抄一遍；
3. 用「台词下标 / 角色下标」把分镜和台词绑起来，不做名字匹配。
"""

import json
import re

from media_generator import CHAT_URL, post_json
from prompts import PROTAGONIST_PROMPT

MODEL = "qwen3.8-flash"

# 音色池：按角色性别分配，纯女性/纯男性角色会自动错开
VOICE_POOL = {
    "female": ["Cherry", "Serena", "Maia"],
    "male": ["Ethan", "Aiden"],
}

# 只做结构校验：没有英文字母的行不可能是台词
_LATIN_RE = re.compile(r"[A-Za-z]")


def _resolve_key(api_key: str | None) -> str:
    if not api_key:
        from media_generator import API_KEY

        api_key = API_KEY
    if not api_key:
        raise ValueError("缺少 API Key")
    return api_key


def _chat(api_key: str, system: str, prompt: str, temperature: float = 0.2, timeout: int = 180) -> dict:
    """调大模型并解析 JSON，所有剧本相关的解析都走这里。"""
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    data = post_json(
        CHAT_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        payload=payload,
        timeout=timeout,
    )
    return json.loads(_json_content(data["choices"][0]["message"]["content"]))


# ----------------------------------------------------------------------
# 第一步：原文 → 台词表
# ----------------------------------------------------------------------


def _raw_view(text: str) -> str:
    """带行号的原文，模型通过行号回报每句台词来自哪一行。"""
    rows = (text or "").replace("\r\n", "\n").split("\n")
    return "\n".join(f"{i}| {row}" for i, row in enumerate(rows, 1))


def _parse_prompt(text: str, feedback: list[str] | None = None) -> str:
    fix = ""
    if feedback:
        fix = (
            "\n上一次的输出有这些问题，必须修正：\n- " + "\n- ".join(feedback) + "\n"
        )
    return f"""请把下面这段英语教学剧本整理成台词表，只输出 JSON。

要求：
1. 只保留真正的台词；角色表、考核重点、学习目标、场景说明、标题这类说明行一律丢掉。
2. 名字用原文的写法：「顾客 A」写成「顾客A」，「客人A You」写成「客人A」，
   You、Waiter、Receptionist 这类英文标注不要算进名字；同一角色的不同叫法统一成一个名字。
   称呼不是角色：sir、madam、dear、先生、女士、老板、亲爱的 这些是对话里的称呼，不要单列。
3. text 是原文英文，逐字照抄，不要改写、不要补全、不要纠正语法；
   去掉（谐音：…）、（中文：…）、（皱眉）这类提示和夹在句子里的中文。
4. speakers 是该句全部说话人；两个人一起说时都要列进去。
5. alias 是原标注里的英文（如 You、Waiter），没有就留空字符串。
6. zh 是这句英文的口语化中文翻译；原文已经给了中文就用原文的，没有就自己译。
7. 同一说话人跨行但属于同一次发言的合并成一条；不同说话人的台词不要合并、不要遗漏，
   顺序与原文完全一致。
8. 每条台词用 src 注明来自原文第几行（从 1 开始，跨行写成多个数字）；
   原文里不是台词的行（标题、角色表、考核重点、学习目标、空行）列进 skipped，
   两个列表合起来必须覆盖原文的每一行，不能有行既没归入台词也没列进 skipped。
9. title 是主题：去掉「情景模拟①：」这类前缀，也去掉「（2人）」「（3人）」这类人数标注；
   scene 是主要环境的一句话描述。
{fix}
JSON 结构：
{{"title": "房型与换房",
  "scene": "酒店大堂前台，浅色木质柜台",
  "skipped": [1],
  "lines": [{{"speakers": ["客人A"], "alias": "You", "src": [2], "text": "I'd like a twin room, please.", "zh": "我想要一间双床房。"}}]}}

原文（每行前面是行号）：
{_raw_view(text)}"""


def _parse_ai(api_key: str, text: str, feedback: list[str] | None = None) -> dict:
    parsed = _chat(
        api_key,
        "你是英语教学剧本的解析器，只输出 JSON。",
        _parse_prompt(text, feedback),
        temperature=0.1,
    )
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    return parsed


def _normalize_lines(parsed: dict) -> list[dict]:
    """把模型给的台词收敛成流程要的结构，空行和没有英文的行直接丢掉。"""
    lines: list[dict] = []
    for item in parsed.get("lines") or []:
        if not isinstance(item, dict):
            continue
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text or not _LATIN_RE.search(text):
            continue
        raw_speakers = item.get("speakers")
        if isinstance(raw_speakers, str):  # 模型偶尔把数组写成字符串
            raw_speakers = [raw_speakers]
        speakers = [
            re.sub(r"\s+", "", str(name).strip())
            for name in (raw_speakers or [item.get("speaker") or ""])
            if str(name).strip()
        ]
        speakers = list(dict.fromkeys(name for name in speakers if name))
        if not speakers:
            continue
        lines.append({
            "speaker": speakers[0],
            "speakers": speakers,
            "text": text,
            "zh": str(item.get("zh") or "").strip(),
            "alias": str(item.get("alias") or "").strip(),
            # 模型标注的原文行号，用来核对原文有没有漏行、台词有没有被截断
            "src": [n for n in (_as_int(v) for v in (item.get("src") or [])) if n is not None],
        })
    if not lines:
        raise ValueError("模型没有解析出台词")
    return lines


def _rewritten(lines: list[dict], text: str) -> list[str]:
    """找出和原文对不上的台词：模型改写、补全或纠正语法都算。"""
    def flat(value: str) -> str:
        value = re.sub(r"\s+", "", value or "")
        for fancy, plain in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("－", "-")):
            value = value.replace(fancy, plain)
        return value.lower()

    source = flat(text)
    return [line["text"] for line in lines if flat(line["text"]) not in source]


def _english_of(row: str) -> str:
    """取原文某一行里的英文部分：去掉「角色：」前缀和括号提示。"""
    match = re.match(r"^[^：:]*[：:]\s*(.+)$", row)
    chunk = match.group(1) if match else re.sub(r"^[^A-Za-z]*", "", row)
    return re.sub(r"[（(][^）)]*[）)]", " ", chunk)


def _line_problems(lines: list[dict], text: str, skipped: set[int], quiet: set[str] = frozenset()) -> list[str]:
    """核对原文每一行有没有被台词接住：漏句、截断、改写都能发现。

    模型在 src 里标了每句台词来自哪几行，所以能反查「原文这一行怎么没了」；
    模型没按行标注时只做截断检查，避免误报。quiet 里的台词已经按改写报过，
    这里只记行号归属，不再重复报同一句。
    """
    raw = (text or "").replace("\r\n", "\n").split("\n")

    def flat(value: str) -> str:
        return re.sub(r"[^a-z0-9]", "", value.lower())

    problems: list[str] = []
    claimed: set[int] = set()
    for line in lines:
        for n in line.get("src") or []:
            if not 1 <= n <= len(raw):
                continue
            claimed.add(n)
            chunk = flat(_english_of(raw[n - 1]))
            if line["text"] in quiet:
                continue
            if len(chunk) >= 4 and chunk not in flat(line["text"]):
                problems.append(f"第{n}行的台词被截断或改写：{raw[n - 1].strip()}")

    if any(not line.get("src") for line in lines):
        return problems  # 模型没有逐行标注，不做漏行判断
    for n, row in enumerate(raw, 1):
        if not row.strip() or n in claimed or n in skipped:
            continue
        if len(re.findall(r"[A-Za-z]", row)) >= 4:
            problems.append(f"第{n}行没有归入任何台词：{row.strip()}")
    return problems


def _parse_problems(parsed: dict, lines: list[dict], text: str) -> list[str]:
    """解析结果的全部问题：改写的台词 + 漏掉/截断的原文行。"""
    skipped = {n for n in (_as_int(v) for v in parsed.get("skipped") or []) if n is not None}
    rewritten = _rewritten(lines, text)
    problems = [f"这句和原文不一致，必须逐字照抄：{line}" for line in rewritten]
    return problems + _line_problems(lines, text, skipped, set(rewritten))


# ----------------------------------------------------------------------
# 第二步：台词 → 分镜（用下标绑定，不做名字匹配）
# ----------------------------------------------------------------------


def analyze_script(api_key, text: str, roles_hint: str = "", scene_hint: str = "") -> dict:
    """原文 → 台词表 → 分镜，全部由大模型理解。

    返回 {"title", "lines", "roles", "scenes", "note"}；失败时抛异常，
    由调用方提示用户检查网络和 Key（出图和配音本来也要联网，没有离线可用性）。
    """
    api_key = _resolve_key(api_key)
    if not (text or "").strip():
        raise ValueError("对话文本为空")

    parsed = _parse_ai(api_key, text)
    try:
        lines = _normalize_lines(parsed)
    except ValueError:
        parsed = _parse_ai(api_key, text, feedback=["没有给出任何台词，请把原文里每一句台词都列出来"])
        lines = _normalize_lines(parsed)

    note = ""
    problems = _parse_problems(parsed, lines, text)
    if problems:  # 漏句、截断、改写都带着具体行号让模型重做一次
        parsed = _parse_ai(api_key, text, feedback=problems[:8])
        lines = _normalize_lines(parsed)
        note = f"AI 解析：修正了 {len(problems)} 处台词问题（漏句 / 截断 / 改写）。"
        left = _parse_problems(parsed, lines, text)
        if left:
            note = f"AI 解析：仍有 {len(left)} 处台词与原文不一致，请核对字幕。"

    title = str(parsed.get("title") or "").strip() or "情景对话"
    scene = (scene_hint or "").strip() or str(parsed.get("scene") or "").strip()

    try:
        plan = _plan_ai(api_key, title, lines, roles_hint, scene)
        roles, scenes = _normalize_plan(plan, lines, title)
    except Exception as exc:  # 分镜是最后一道坎，返回坏 JSON 就重来一次
        print(f"[重试] 分镜生成失败（{type(exc).__name__}：{exc}），重新生成一次")
        plan = _plan_ai(
            api_key, title, lines, roles_hint, scene,
            feedback=f"上一次输出不可用（{type(exc).__name__}：{exc}），请严格按 JSON 结构输出",
        )
        roles, scenes = _normalize_plan(plan, lines, title)
    return {
        "note": note,
        "title": str(plan.get("title") or "").strip() or title,
        "lines": [
            {"speaker": line["speaker"], "text": line["text"]}
            for scene in scenes
            for line in scene["lines"]
        ],
        "roles": roles,
        "scenes": scenes,
    }


def _numbered(lines: list[dict]) -> str:
    """台词清单（带编号），模型通过编号引用台词，不用抄写原文。"""
    rows = []
    for i, line in enumerate(lines):
        speakers = "、".join(line.get("speakers") or [line["speaker"]])
        alias = f"（标注 {line['alias']}）" if line.get("alias") else ""
        rows.append(f"[{i}] {speakers}{alias}：{line['text']}")
    return "\n".join(rows)


def _plan_prompt(title: str, lines: list[dict], roles_hint: str = "", scene_hint: str = "") -> str:
    known = []
    if (roles_hint or "").strip():
        known.append(f"已知角色：{roles_hint}")
    if (scene_hint or "").strip():
        known.append(f"已知场景：{scene_hint}")
    known_text = "\n".join(known)
    return f"""请把下面这段英语情景对话排成短视频分镜，只输出 JSON。

台词已经解析好并编了号，编号和内容都不能改。你要决定的是：每个说话人是谁、
哪几句放在同一个画面、每个画面画什么。

主题：{title or "情景对话"}
{known_text}

要求：
1. roles 里每个说话人一条，按第一次出场的顺序排列。name 直接照抄台词里的称呼；
   gender 只能是 male 或 female；gender_explicit 表示原文是否明确写了性别；
   只有原文用 You、我 这类第一人称标注的说话人才是学习者（观众代入的角色），learner 写 true，
   且只能有一个；原文没有这种标注时所有角色的 learner 都写 false。
   只有画外音、不出现在画面里的人（旁白、解说）narrator 写 true。
   称呼（sir、madam、先生、女士）不是角色，不要列进 roles。
   age 写「25岁左右」这种；appearance 写固定形象（脸型、发型、肤色、身材、固定着装
   2-3 件标志性单品，40-80 字，不写动作）；学习者的 appearance 留空字符串。
   不同角色必须一眼能区分：年龄、体型、发型里至少两项不同。
2. 同一角色在台词里有两种叫法时，只写一个 role，把这些编号都归到它。
3. scenes 按语义切分画面：同一轮对话或同一个动作阶段放一场，换话题或换动作就换一场，
   不要机械地按句数切。
4. 每句台词必须且只能出现在一个场景里，编号顺序不能打乱。
   lines[].u 是台词编号，lines[].role 是这句话说话人在 roles 里的下标（从 0 开始）。
5. lines[].zh 是这句英文的口语化中文翻译，逐句都要写。
6. characters 是这个画面里出现的全部角色在 roles 里的下标，必须包含本场所有说话人；
   不说话但站在画面里的人也要列进去，不在画面里的人不要列。
7. image_prompt 只写这一帧画什么：在场人物各自的动作、表情、朝向，以及在画面里的
   绝对位置（左侧、右侧、中央、前景、柜台后面），再加上环境、家具、道具。
   不要写外貌和服装（外形由 appearance 和参考图决定），不要用「旁边那个人」这类
   相对指代，不要出现任何文字、字幕、对话框，也不要写「留白」。
8. 同一角色在全片保持同一侧：第一次出场站在哪一边，后面所有画面都站同一边；
   柜台、门口、桌子这类固定物体也保持在相同位置，只换动作和景别。

JSON 结构：
{{"title": "…",
  "roles": [{{"name": "客人A", "gender": "female", "gender_explicit": false,
             "learner": true, "narrator": false, "age": "25岁左右", "appearance": ""}}],
  "scenes": [{{"image_prompt": "…", "characters": [0, 2],
              "lines": [{{"u": 0, "role": 0, "zh": "…"}}]}}]}}

台词：
{_numbered(lines)}"""


def _plan_ai(api_key, title, lines, roles_hint: str = "", scene_hint: str = "", feedback: str = "") -> dict:
    prompt = _plan_prompt(title, lines, roles_hint, scene_hint)
    if feedback:
        prompt += f"\n\n注意：{feedback}。必须覆盖全部台词编号，且每句台词只能出现在一个场景里。"
    return _chat(
        api_key,
        "你是英语教学短视频的分镜师，只输出 JSON。",
        prompt,
        temperature=0.2,
    )


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_plan(parsed: dict, ref_lines: list[dict], title: str):
    """把模型的分镜收敛成流程可用的结构，并补齐模型漏掉的部分。

    台词的文字和说话人一律取解析结果，模型只提供「编号 → 角色 / 场景」，
    所以不会出现改写、漏句、角色对不上；漏标的台词按原文称呼自动补回去。
    """
    raw_roles = [item for item in (parsed.get("roles") or []) if isinstance(item, dict)]
    raw_scenes = [item for item in (parsed.get("scenes") or []) if isinstance(item, dict)]
    if not raw_scenes:
        raise ValueError("模型没有给出画面")

    who, scene_of, zh = {}, {}, {}
    for s, scene in enumerate(raw_scenes):
        for item in scene.get("lines") or []:
            if not isinstance(item, dict):
                continue
            u = _as_int(item.get("u"))
            if u is None or not 0 <= u < len(ref_lines):
                continue
            who.setdefault(u, _as_int(item.get("role")))
            scene_of.setdefault(u, s)
            text_zh = str(item.get("zh") or "").strip()
            if text_zh:
                zh.setdefault(u, text_zh)

    # 1. 角色：名字取台词里的称呼，避免模型改名后和后面的查表对不上
    roles: list[dict] = []
    idx_role: dict[int, dict] = {}
    by_name: dict[str, dict] = {}
    for r, item in enumerate(raw_roles):
        spoken = [u for u in range(len(ref_lines)) if who.get(u) == r]
        name = ref_lines[spoken[0]]["speaker"] if spoken else str(item.get("name") or "").strip()
        if not name or name in by_name:
            continue
        gender = str(item.get("gender") or "").lower()
        role = {
            "name": name,
            "gender": "male" if gender.startswith("m") else ("female" if gender else ""),
            "explicit": bool(item.get("gender_explicit")),
            "learner": bool(item.get("learner")),
            "narrator": bool(item.get("narrator")),
            "age": str(item.get("age") or "").strip() or "30岁左右",
            "appearance": re.sub(r"\s+", " ", str(item.get("appearance") or "")).strip(),
        }
        if not role["gender"]:
            role["gender"] = "female" if len(roles) % 2 == 0 else "male"
        idx_role[r] = role
        by_name[name] = role
        roles.append(role)

    # 2. 台词归属：模型给的下标优先，其次按说话人找，都没有就补一个角色
    owner: dict[int, dict] = {}
    for u, line in enumerate(ref_lines):
        role = idx_role.get(who.get(u))
        if role is None:
            role = by_name.get(line["speaker"])
        if role is None:
            name = line["speaker"]
            role = {
                "name": name,
                "gender": "female" if len(roles) % 2 == 0 else "male",
                "explicit": False,
                "learner": False,
                "narrator": False,
                "age": "30岁左右",
                "appearance": "",
            }
            by_name[name] = role
            roles.append(role)
        owner[u] = role

    # 没有人说台词、只是被分镜点名的角色，必须真的出现在画面描述里；
    # 否则就是「sir」这类称呼被误当成人物，会凭空多画一个人
    speaking_ids = {id(role) for role in owner.values()}
    for r, role in list(idx_role.items()):
        if id(role) in speaking_ids or role["narrator"]:
            continue
        mentioned = any(
            role["name"] in str(scene.get("image_prompt") or "")
            for scene in raw_scenes
            if r in {_as_int(v) for v in scene.get("characters") or []}
        )
        if not mentioned:
            roles = [item for item in roles if item is not role]
            idx_role.pop(r, None)
            by_name.pop(role["name"], None)

    # 3. 画面里点名的角色，即使不说话也要留下（否则出图时没有形象参考）
    cast_idx = {
        id(role)
        for scene in raw_scenes
        for value in scene.get("characters") or []
        if (role := idx_role.get(_as_int(value))) is not None
    }
    alive = {id(role) for role in owner.values()} | cast_idx
    roles = [role for role in roles if id(role) in alive]

    # 4. 场景切分：模型没归到任何画面的台词，挂到上一句所在的画面，保证一句不漏
    last = 0
    for u in range(len(ref_lines)):
        if u in scene_of:
            last = scene_of[u]
        else:
            scene_of[u] = last

    segments: list[tuple[int, list[int]]] = []
    for u in range(len(ref_lines)):
        s = scene_of[u]
        if not segments or segments[-1][0] != s:
            segments.append((s, []))
        segments[-1][1].append(u)

    scenes = []
    for s, indexes in segments:
        raw = raw_scenes[s] if 0 <= s < len(raw_scenes) else {}
        cast: list[str] = []
        for value in raw.get("characters") or []:
            role = idx_role.get(_as_int(value))
            if role and role["name"] not in cast:
                cast.append(role["name"])
        chunk = [ref_lines[u] for u in indexes]
        for u in indexes:
            name = owner[u]["name"]
            if name not in cast:
                cast.append(name)
        cast = [name for name in cast if not by_name.get(name, {}).get("narrator")]

        prompt = re.sub(r"\s+", " ", str(raw.get("image_prompt") or "")).strip()
        if not prompt:
            prompt = _default_prompt(title, cast)
        scenes.append({
            "image_prompt": prompt,
            "characters": cast,
            "lines": [
                {
                    "speaker": owner[u]["name"],
                    "text": ref_lines[u]["text"],
                    "zh": zh.get(u) or ref_lines[u].get("zh", ""),
                }
                for u in indexes
            ],
        })

    _finalize(roles, owner)
    return roles, scenes


def _finalize(roles: list[dict], owner: dict[int, dict]) -> None:
    """标记主角、给学习者套固定形象、分配音色。

    学习者（原文标注 You）固定用项目自带形象；没有学习者时台词最多的当主角。
    原文明确写了男性就不套女性主角形象。
    """
    learner = next((role for role in roles if role["learner"] and not role["narrator"]), None)
    if learner and learner["explicit"] and learner["gender"] == "male":
        learner = None
    for role in roles:
        role["learner"] = role is learner

    counts: dict[int, int] = {}
    for role in owner.values():
        counts[id(role)] = counts.get(id(role), 0) + 1
    speaking = [role for role in roles if id(role) in counts and not role["narrator"]]
    main = learner or (max(speaking, key=lambda role: counts[id(role)]) if speaking else None)
    explicit_male = {role["name"] for role in roles if role["explicit"] and role["gender"] == "male"}

    for role in roles:
        role["protagonist"] = role is main
        # 只有原文标注的学习者才套项目固定形象：没有学习者的剧本里，
        # 台词最多的人不能变成「26 岁女主」，否则前台、司机也会被画成同一张脸
        if role is learner and role["name"] not in explicit_male:
            role["gender"] = "female"
            role["age"] = "26岁左右"
            role["appearance"] = PROTAGONIST_PROMPT
        # 学习者的形象由系统提供，模型可能留空；空形象会让定妆图变成空白人物
        if not role["appearance"]:
            role["appearance"] = f"符合「{role['name']}」身份的固定着装，外貌自然，长相清晰可辨"
    assign_voices(roles)


def assign_voices(roles: list[dict], only_missing: bool = False) -> None:
    """按性别从音色池里分配，同一个片子里不出现两个相同音色。

    only_missing=True 时优先保留角色档案里存的音色（同一个角色跨集同一个声音），
    但如果和本片别的角色撞了，就换一个；学习者/主角的音色优先保留。
    """
    taken: set[str] = set()
    used = {"female": 0, "male": 0}
    order = sorted(roles, key=lambda role: (not role.get("learner"), not role.get("protagonist")))
    for role in order:
        gender = role.get("gender") if role.get("gender") in VOICE_POOL else "female"
        pool = VOICE_POOL[gender]
        voice = (role.get("voice") or "") if only_missing else ""
        if voice in taken:
            voice = ""  # 和本片其它角色撞音色，重新分配
        if not voice:
            free = [item for item in pool if item not in taken]
            voice = free[0] if free else pool[used[gender] % len(pool)]
        role["voice"] = voice
        taken.add(voice)
        used[gender] += 1


def match_saved_roles_ai(api_key, pairs: list[tuple[dict, dict]]) -> set[str] | None:
    """判断本次角色和已保存档案是不是同一个人，返回可以复用形象的角色名。

    只按名字匹配会把不同剧本里的「前台」「顾客」当成同一个人，
    所以让模型比一下身份和外形设定；判断不可用时返回 None，由调用方退回严格匹配。
    """
    if not pairs:
        return set()
    api_key = _resolve_key(api_key)
    rows = []
    for i, (role, saved) in enumerate(pairs, 1):
        rows.append(
            f"{i}. 本次：{role.get('name', '')}（{'男' if role.get('gender') == 'male' else '女'}，"
            f"{role.get('age', '')}，{role.get('appearance', '')}）\n"
            f"   档案：{saved.get('name', '')}（{'男' if saved.get('gender') == 'male' else '女'}，"
            f"{saved.get('age', '')}，{saved.get('appearance', '')}）"
        )
    body = "\n".join(rows)
    sample = pairs[0][0].get("name", "角色")
    try:
        parsed = _chat(
            api_key,
            "你是角色形象一致性审核员，只输出 JSON。",
            f"""下面是本次要画的角色，以及之前已经生成过的角色档案。
请判断每一组是不是同一个人（同一身份、同一套固定外形），只输出 JSON。

判断标准（拿不准时判 true，只有在明显冲突时才判 false）：
- 名字相同、身份或职业相同 → true。外形描述字句不同、性别或年龄的推断不同都不算冲突，
  不同批次生成的措辞和推断本来就会有差异，不要因此判 false。
- 明显不是同一个身份（一个是学生、一个是出租车司机；职业完全不同）→ false。
- 名字不同但明显是同一个身份（「值机员」和「机场值机员」）→ true。

{body}

输出结构：{{"reuse": {{"{sample}": true}}}}""",
            temperature=0.0,
            timeout=60,
        )
    except Exception:
        return None
    reuse = parsed.get("reuse")
    if not isinstance(reuse, dict):
        return None
    return {str(name).strip() for name, ok in reuse.items() if ok is True}


def _default_prompt(title: str, cast: list[str]) -> str:
    who = "和".join(cast) or "画面主体"
    return (
        f"{who}正在围绕「{title or '日常交流'}」对话，表情自然、动作符合语境；"
        "画面里有符合话题的真实环境和必要道具，人物左右分居、全身入镜。"
    )


# ----------------------------------------------------------------------
# 页面辅助：从原文提取角色和场景（用户点按钮时才调用）
# ----------------------------------------------------------------------


def hints_ai(api_key, text: str) -> dict:
    """只提取「有哪几个角色、在什么场景」，用于页面预填。"""
    api_key = _resolve_key(api_key)
    if not (text or "").strip():
        raise ValueError("对话文本为空")
    parsed = _chat(
        api_key,
        "你是英语教学剧本的解析器，只输出 JSON。",
        f"""下面是英语情景对话原文。请提取两样东西，只输出 JSON：

1. roles：所有说话人，按出场顺序用「、」连接，名字尽量简短（如「客人A、前台、客人B」）。
2. scene：对话发生的主要环境，一句话（如「酒店大堂前台，浅色木质柜台」）。

JSON 结构：{{"roles": "…", "scene": "…"}}

原文：
{text}""",
        temperature=0.0,
        timeout=60,
    )
    return {
        "roles": str(parsed.get("roles") or "").strip(),
        "scene": str(parsed.get("scene") or "").strip(),
    }


def _json_content(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("返回内容里没有 JSON")
    return text[start:end + 1]
