"""单集素材构建：读取 episode.json，自动产出角色定妆图 / 场景图 / 音频 / SRT / 分镜表。

角色形象与音色都来自 episode.json 的 roles，不再依赖任何预置系列配置。
"""

import hashlib
import json
import os
import re
import wave
from pathlib import Path

from media_generator import QwenMediaGenerator
from prompts import (
    DEFAULT_SIZE,
    PROTAGONIST_PROMPT,
    build_check_prompt,
    build_portrait_check_prompt,
    build_portrait_prompt,
    build_scene_prompt,
)
from subtitle import write_srt


class CharacterStore:
    """跨集复用角色形象：记住角色的固定外观和定妆图，同名角色不再重复生成。"""

    def __init__(self, portrait_dir: str | Path):
        self.dir = Path(portrait_dir)
        self.path = self.dir / "characters.json"

    @staticmethod
    def key(role: dict) -> str:
        return f"{role.get('name', '')}|{role.get('gender', 'female')}"

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def lookup(self, role: dict) -> dict | None:
        return self.load().get(self.key(role))

    def remember(self, role: dict, portrait: Path | None) -> None:
        """记录角色外观和音色。

        同名同性别已经有档案时不再覆盖：模型的形象描述每次都会有措辞差异，
        覆盖就等于每集给同一个角色换张脸。是否沿用旧档案交给 apply 判断。
        """
        entry = {
            "name": role.get("name", ""),
            "gender": role.get("gender", "female"),
            "age": role.get("age", ""),
            "appearance": role.get("appearance", ""),
            "voice": role.get("voice", ""),
            "portrait": portrait.name if portrait else "",
            "protagonist": bool(role.get("protagonist")),
        }
        data = self.load()
        key = self.key(role)
        old = data.get(key)
        if old and old.get("appearance") and old["appearance"] != entry["appearance"]:
            return
        if old == entry:
            return
        data[key] = entry
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def candidates(self, roles: list[dict]) -> list[tuple[dict, dict]]:
        """能套上已保存档案的角色，[(本次角色, 档案)]，交给模型判断是不是同一个人。"""
        data = self.load()
        by_name: dict[str, dict] = {}
        for item in data.values():
            by_name.setdefault(item.get("name", ""), item)
        pairs = []
        for role in roles:
            if role.get("narrator"):
                continue
            saved = data.get(self.key(role)) or by_name.get(role.get("name", ""))
            if saved and saved.get("appearance"):
                pairs.append((role, saved))
        return pairs

    def apply(self, roles: list[dict], allowed: set[str] | None = None) -> list[str]:
        """把已保存的角色档案套回本次角色表，返回复用的角色名。

        已经确认是同一个人（allowed 里有名字）才复用，避免不同剧本里的
        「前台」「顾客」互相串用形象；没有判断结果时只认名字和性别都一致的档案。
        """
        data = self.load()
        by_name: dict[str, dict] = {}
        for item in data.values():
            by_name.setdefault(item.get("name", ""), item)

        reused = []
        for role in roles:
            if role.get("narrator"):
                continue
            exact = data.get(self.key(role))
            saved = exact or by_name.get(role.get("name", ""))
            if not saved or not saved.get("appearance"):
                continue
            if allowed is None:
                if exact is None:  # 没有模型判断时只信完全一致的档案
                    continue
            elif role.get("name") not in allowed:
                continue
            role["age"] = saved.get("age") or role.get("age", "")
            role["appearance"] = saved["appearance"]
            saved_gender = saved.get("gender") or role.get("gender")
            if saved_gender != role.get("gender"):
                role["gender"] = saved_gender
                role["voice"] = saved.get("voice") or ""  # 性别变了，旧音色作废
            elif saved.get("voice"):
                role["voice"] = saved["voice"]
            role["protagonist"] = bool(saved.get("protagonist"))
            reused.append(role.get("name", ""))

        # 主角只能有一个；档案里标记过主角的角色优先
        learners = [role for role in roles if role.get("protagonist")]
        if learners:
            for role in roles:
                role["protagonist"] = role is learners[0]
        return reused


class Episode:
    def __init__(
        self,
        episode_dir: str | Path,
        gen: QwenMediaGenerator | None = None,
        speed: float | None = None,
        cache_dir: str | Path | None = None,
        verify: bool = True,
    ):
        self.dir = Path(episode_dir).resolve()
        self.meta = json.loads((self.dir / "episode.json").read_text(encoding="utf-8"))
        self.size = self.meta.get("image_size", DEFAULT_SIZE)
        self.speed = float(speed if speed is not None else self.meta.get("tts_speed", 1.0))
        # 出图后用视觉模型核对人数和人物，不合格重画一次
        self.verify = verify

        self.roles = self.meta.get("roles", [])
        self.role_map = {role["name"]: role for role in self.roles}
        self.role_index = {name: i for i, name in enumerate(self.role_map)}
        # 定妆图按内容哈希缓存，跨集重复出现的角色不用重新生成
        self.cache_dir = Path(cache_dir) if cache_dir else self.dir.parent.parent / "assets" / "portraits"
        self.characters = CharacterStore(self.cache_dir)

        self.images_dir = self.dir / "images"
        self.audio_dir = self.dir / "audio"
        self.gen = gen or QwenMediaGenerator(output_dir=str(self.dir))

    # ------------------------------------------------------------------

    def build(self, dry_run: bool = False, resume: bool = False) -> None:
        if dry_run:
            for role in self.roles:
                print(f"[dry-run] 角色: {role['name']}（{role.get('voice', '')}）")
            print(f"[dry-run] 输出分辨率: {self.size}\n")

        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)

        portraits = {}
        if not dry_run:
            # 项目自带的主角形象，保证所有视频里的学习者长得一样
            fixed_protagonist = self.cache_dir.parent / "protagonist.png"
            for role in self.roles:
                if role.get("narrator"):  # 画外音不生成形象
                    continue
                if (
                    role.get("appearance") == PROTAGONIST_PROMPT
                    and fixed_protagonist.exists()
                ):
                    self.characters.remember(role, fixed_protagonist)
                    portraits[role["name"]] = fixed_protagonist
                    print(f"[定妆] 主角 {role['name']} 使用项目固定形象")
                    continue
                portraits[role["name"]] = self._portrait(role)

        cursor = 0.0
        srt_entries = []
        rows = []
        clips = []

        for idx, scene in enumerate(self.meta["scenes"], 1):
            scene_id = scene["id"]
            prefix = f"{idx:02d}_{scene_id}"
            scene_start = cursor

            # 1. 场景图：用出场角色的定妆图做参考，保持长相和服装一致
            image_name = f"{prefix}.png"
            image_path = self.images_dir / image_name
            if not dry_run and not (resume and image_path.exists()):
                names = scene.get("characters") or [line["speaker"] for line in scene.get("lines", [])]
                # 画面描述里可能顺带提到没列进 characters 的角色，也要给形象，否则会被画错
                mentioned = {role["name"] for role in self.roles if role["name"] in scene["image_prompt"]}
                involved = [role for role in self.roles if role["name"] in set(names) | mentioned]
                # 参考图顺序 = 提示词里「参考图N」的顺序，人物和形象必须一一对应
                ref_names = [role["name"] for role in involved if portraits.get(role["name"])]
                references = [str(portraits[name]) for name in ref_names]
                self._scene_image(scene, involved, ref_names, references, image_path)
            print(f"[图片] {image_name}")

            # 2. 台词音频 + 字幕
            for line_idx, line in enumerate(scene.get("lines", []), 1):
                speaker = line["speaker"]
                role = self.role_map.get(speaker, {})
                voice = line.get("voice") or role.get("voice") or "Cherry"
                # 文件名只用 ASCII，避免 Windows 下 ffmpeg 处理中文路径出问题
                audio_name = f"{prefix}_{line_idx:02d}_r{self.role_index.get(speaker, 0)}.wav"

                if dry_run:
                    duration = self._estimate_duration(line["text"])
                    audio_path = None
                else:
                    audio_path = self.audio_dir / audio_name
                    if not (resume and audio_path.exists()):
                        audio_path = Path(self.gen.gen_tts(
                            text=line["text"], voice=voice,
                            filename=str(audio_path), speed=self.speed,
                        ))
                    duration = self._audio_duration(str(audio_path))

                srt_entries.append({
                    "start": cursor,
                    "end": cursor + duration,
                    "text": line.get("subtitle", line["text"]),
                })
                if not dry_run:
                    clips.append((cursor, str(audio_path)))
                print(f"[音频] {audio_name}  {duration:.1f}s")
                cursor += duration + line.get("gap", 0.0)

            # 3. 场景末尾停留（留给观众消化 / 跟读）
            cursor += scene.get("hold", 1.5)

            rows.append({
                "prefix": prefix,
                "image": image_name,
                "start": scene_start,
                "end": cursor,
                "title": scene.get("title", scene_id),
                "overlay": scene.get("overlay", ""),
                "characters": scene.get("characters", []),
            })

        if not dry_run:
            write_srt(srt_entries, self.dir / "subtitles.srt")
            if clips:
                self._merge_audio(clips, cursor, self.audio_dir / "full_narration.wav")
        self._write_storyboard(rows, cursor)

        print(f"\n总时长: {self._fmt(cursor)}")
        print(f"整轨音频: {self.audio_dir / 'full_narration.wav'}")
        print(f"字幕: {self.dir / 'subtitles.srt'}")
        print(f"分镜表: {self.dir / 'storyboard.md'}")

    # ------------------------------------------------------------------

    def _scene_image(
        self,
        scene: dict,
        involved: list[dict],
        ref_names: list[str],
        references: list[str],
        image_path: Path,
    ) -> None:
        """出一张场景图；用视觉模型核对人数和人物，不合格带着问题重画一次。"""
        prompt = build_scene_prompt(scene["image_prompt"], involved, ref_names)
        for attempt in (1, 2):
            self.gen.gen_image(
                prompt=prompt,
                image=references or None,  # 多角色时传多张定妆图
                size=self.size,
                prompt_extend=True,
                filename=str(image_path),
            )
            if not (self.verify and involved):
                return
            issues = self.gen.check_image(
                str(image_path), build_check_prompt(scene["image_prompt"], involved)
            )
            if not issues:
                return
            print(f"[校验] 画面不合格：{'；'.join(issues[:3])}")
            if attempt == 1:
                print("[校验] 带着问题重画一次")
                prompt = build_scene_prompt(scene["image_prompt"], involved, ref_names) + (
                    "\n上一版画面必须修正的问题：" + "；".join(issues)
                )

    # ------------------------------------------------------------------

    def _portrait(self, role: dict) -> Path | None:
        """生成（或复用缓存）角色定妆图，出图后做一次视觉校验。

        定妆图会作为全片所有画面的参考，画错一个人物会污染后面每一张图，
        所以这里和场景图一样带问题重画一次。失败时降级为无参考图，不中断流程。
        """
        key = hashlib.sha1(
            f"{role.get('gender', '')}|{role.get('age', '')}|{role.get('appearance', '')}".encode("utf-8")
        ).hexdigest()[:12]
        path = self.cache_dir / f"{key}.png"
        if path.exists():
            self.characters.remember(role, path)
            return path
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        prompt = build_portrait_prompt(role)
        checked = bool(role.get("protagonist"))  # 主角形象是人工确认过的模板，不用再查
        try:
            for attempt in (1, 2):
                self.gen.gen_image(
                    prompt=prompt,
                    size=self.size,
                    prompt_extend=True,
                    filename=str(path),
                )
                issues = [] if checked or not self.verify else self.gen.check_image(
                    str(path), build_portrait_check_prompt(role)
                )
                if not issues:
                    break
                print(f"[校验] 定妆图不合格（{role['name']}）：{'；'.join(issues[:3])}")
                if attempt == 1:
                    print("[校验] 带着问题重画一次")
                    prompt = build_portrait_prompt(role) + "\n上一版必须修正的问题：" + "；".join(issues)
            self.characters.remember(role, path)
            print(f"[定妆] {role['name']} → {path.name}")
            return path
        except Exception as exc:
            print(f"[警告] 定妆图生成失败（{role['name']}）：{type(exc).__name__}，改用纯文字描述")
            return None

    @staticmethod
    def _merge_audio(clips: list[tuple[float, str]], total: float, out_path: Path) -> None:
        """把各段音频按时间轴合并成一条含静音的完整音轨。

        剪映里只需拖这一条音频到 00:00，就与画面完全对齐。
        """
        with wave.open(clips[0][1], "rb") as w:
            rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()

        frame_bytes = width * channels
        buf = bytearray(int(total * rate) * frame_bytes)

        for start, path in clips:
            with wave.open(path, "rb") as w:
                data = w.readframes(w.getnframes())
            offset = int(start * rate) * frame_bytes
            buf[offset:offset + len(data)] = data

        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(bytes(buf))

    def _write_storyboard(self, rows: list[dict], total: float) -> None:
        roles = "、".join(
            f"{role['name']}（{'男' if role.get('gender') == 'male' else '女'}，{role.get('voice', '')}）"
            for role in self.roles
        )
        lines = [
            f"# {self.meta.get('title', self.dir.name)}",
            "",
            f"- 角色：{roles}",
            f"- 总时长：{self._fmt(total)}",
            f"- 图片规格：{self.size}，30fps",
            "",
            "| # | 时间 | 时长 | 图片 | 出场角色 | 叠加文字 |",
            "|---|---|---|---|---|---|",
        ]
        for r in rows:
            lines.append(
                f"| {r['prefix'].split('_')[0]} | {self._fmt(r['start'])} - {self._fmt(r['end'])} "
                f"| {r['end'] - r['start']:.1f}s | images/{r['image']} "
                f"| {'、'.join(r['characters'])} | {r['overlay']} |"
            )
        lines += [
            "",
            "## 剪辑说明",
            "1. 新建项目：1920×1080 / 30fps",
            "2. 按表格顺序拖入 images/，**每张图时长按上表的「时长」拉长**",
            "3. 拖入 audio/full_narration.wav 一条整轨音频到 00:00（已含停顿，原样对齐）",
            "4. 文本 → 导入字幕 → 选择 subtitles.srt（自动对齐时间码）",
            "5. 转场统一用「叠化」，时长 0.3s",
        ]
        (self.dir / "storyboard.md").write_text("\n".join(lines), encoding="utf-8")

    @staticmethod
    def _audio_duration(path: str) -> float:
        """按文件实际大小计算时长。

        Qwen TTS 返回的 WAV 头部尺寸字段是流式占位值，
        不能用 getnframes()，只能用真实字节数换算。
        """
        try:
            with wave.open(path, "rb") as w:
                frame_bytes = w.getsampwidth() * w.getnchannels() * w.getframerate()

            size = os.path.getsize(path)
            with open(path, "rb") as f:
                head = f.read(1024)
            idx = head.find(b"data")
            audio_bytes = size - (idx + 8) if idx >= 0 else size - 44
            return round(max(audio_bytes, 0) / frame_bytes, 2)
        except (wave.Error, EOFError, OSError):
            return 2.0

    @staticmethod
    def _estimate_duration(text: str) -> float:
        """dry-run 用：中文按字、英文按词粗略估算。"""
        cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
        words = len(re.findall(r"[A-Za-z']+", text))
        return round(cjk * 0.28 + words * 0.45, 2)

    @staticmethod
    def _fmt(seconds: float) -> str:
        m, s = divmod(int(round(seconds)), 60)
        return f"{m:02d}:{s:02d}"
