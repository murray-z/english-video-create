"""本地网页界面：上传对话文本 → 自动出图/配音/字幕 → 合成成片。

给不写代码的人用：双击启动脚本后，把对话文本贴进去，点一次生成即可。
"""

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# 关闭 Gradio 遥测：国内网络访问不到统计接口，会在启动时卡顿
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

# Windows 英文环境下控制台编码是 cp1252，直接打印中文会抛 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

import gradio as gr

from episode import CharacterStore, Episode
from media_generator import QwenMediaGenerator
from script_parser import build_scenes, extract_hints, parse_script
from video import compose


def _app_dir() -> Path:
    """打包成 exe 后配置和素材放在 exe 同级目录；源码运行时用项目目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _use_bundled_ffmpeg(base: Path) -> None:
    """安装包自带 ffmpeg，优先使用，免得同事自己装。"""
    bundled = base / "ffmpeg"
    exe = bundled / ("ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg")
    if exe.exists():
        os.environ["PATH"] = str(bundled) + os.pathsep + os.environ.get("PATH", "")


ROOT = _app_dir()
_use_bundled_ffmpeg(ROOT)
EPISODES_DIR = ROOT / "episodes"
PORTRAITS_DIR = ROOT / "assets" / "portraits"
CONFIG_PATH = ROOT / "config.json"
IMAGE_SIZE = "1920*1080"

EXAMPLE_SCRIPT = """情景模拟：结账与打包
顾客 You：Excuse me. The bill, please.
服务员 Waiter：Sure. How would you like to pay?
顾客 You：Can I pay by card?
服务员 Waiter：Of course. Here is the machine.
顾客 You：Thank you. Could I have a doggy bag?
服务员 Waiter：No problem. I'll bring you a box."""


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def next_episode_no() -> int:
    EPISODES_DIR.mkdir(parents=True, exist_ok=True)
    nums = [int(m.group(1)) for p in EPISODES_DIR.glob("ep*") if (m := re.match(r"ep(\d+)", p.name))]
    return max(nums, default=0) + 1


def script_digest(title: str, lines: list[dict], speed: float) -> str:
    """按「主题 + 台词 + 语速」算指纹，内容相同就落到同一集。"""
    payload = json.dumps(
        {
            "title": title,
            "speed": round(float(speed), 2),
            "lines": [
                [line["speaker"], re.sub(r"\s+", " ", line["text"]).strip()]
                for line in lines
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def find_reusable(digest: str) -> Path | None:
    """找出内容与本次一致的已有剧集；旧版本没存指纹的按分镜内容重算。"""
    for meta_path in sorted(EPISODES_DIR.glob("ep*/episode.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        stored = meta.get("script_hash")
        if not stored:
            saved = [line for scene in meta.get("scenes", []) for line in scene.get("lines", [])]
            stored = script_digest(meta.get("title", ""), saved, meta.get("tts_speed", 1.0))
        if stored == digest:
            return meta_path.parent
    return None


def load_script_file(path, roles_value, scene_value):
    """上传 .txt 后填入对话文本框，并顺手把角色/场景框补上。"""
    if not path:
        return gr.update(), gr.update(), gr.update()
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return f"读取失败：{exc}", gr.update(), gr.update()
    roles_new, scene_new = fill_hints(text, roles_value, scene_value)
    return text, roles_new, scene_new


def fill_hints(text, roles_value, scene_value):
    """从对话文本里自动提取「角色 / 场景」，只填空着的框，不覆盖手改内容。"""
    hints = extract_hints(text or "")
    roles_new = (roles_value or "").strip() or hints["roles"]
    scene_new = (scene_value or "").strip() or hints["scene"]
    return roles_new, scene_new


def extract_hints_clicked(text, roles_value, scene_value):
    """点按钮时强制用文本里的说明覆盖，并返回提示信息。"""
    if not (text or "").strip():
        return roles_value, scene_value, "请先粘贴对话文本"
    hints = extract_hints(text)
    roles_new = hints["roles"] or roles_value
    scene_new = hints["scene"] or scene_value
    parts = []
    if hints["roles"]:
        parts.append(f"角色：{hints['roles']}")
    if hints["scene"]:
        parts.append(f"场景：{hints['scene']}")
    if parts:
        return roles_new, scene_new, "已提取 " + "；".join(parts) + "，可以按需要修改"
    return roles_new, scene_new, "没找到可提取的内容，请直接在上方两个框里填写"


def generate(api_key, script_text, roles_hint, scene_hint, speed):
    if not (api_key or "").strip():
        yield "", None, "请先填写阿里云 API Key", ""
        return
    if not (script_text or "").strip():
        yield "", None, "请上传或粘贴对话文本", ""
        return
    if shutil.which("ffmpeg") is None:
        yield "", None, "未检测到 ffmpeg，请先安装后再运行（Mac: brew install ffmpeg）", ""
        return

    parsed_title, lines = parse_script(script_text)
    if not lines:
        yield "", None, "没有识别到台词，请按「角色：英文台词」的格式填写", ""
        return

    # 内容一样就复用已有剧集，否则新建下一集
    digest = script_digest(parsed_title, lines, speed)
    reuse_dir = find_reusable(digest)

    if reuse_dir:
        ep_dir = reuse_dir
        meta = json.loads((ep_dir / "episode.json").read_text(encoding="utf-8"))
        final_title = meta.get("title", parsed_title or "情景对话")
        log = (
            f"识别到 {len(lines)} 句台词，与 {ep_dir.name} 内容一致，"
            "复用已生成的分镜和素材。\n"
        )
        yield log, None, "复用已有素材，正在合成视频……", str(ep_dir)
    else:
        ep_no = next_episode_no()
        ep_dir = EPISODES_DIR / f"ep{ep_no:02d}"

        log = f"识别到 {len(lines)} 句台词，正在生成分镜……\n"
        yield log, None, "正在生成分镜，请稍候……", str(ep_dir)

        final_title = parsed_title or "情景对话"
        # 文本框可能没被前端事件填上，这里再用原文兜底一次
        auto = extract_hints(script_text)
        roles_hint = (roles_hint or "").strip() or auto["roles"]
        scene_hint = (scene_hint or "").strip() or auto["scene"]
        if roles_hint or scene_hint:
            log += f"角色设定：{roles_hint or '由模型推断'}；场景：{scene_hint or '由模型推断'}\n"

        # 之前生成过的角色，把原设定一起交给大模型，免得分镜里写出另一套形象
        characters = CharacterStore(PORTRAITS_DIR)
        saved_desc = characters.describe(list(dict.fromkeys(line["speaker"] for line in lines)))
        if saved_desc:
            prefix = f"{roles_hint}；沿用已保存形象：" if roles_hint.strip() else "沿用已保存形象："
            roles_hint = prefix + saved_desc

        roles, scenes, note = build_scenes(
            api_key=api_key.strip(),
            title=final_title,
            lines=lines,
            roles_hint=roles_hint,
            scene_hint=scene_hint,
        )
        log += note + "\n"

        reused = characters.apply(roles)
        if reused:
            log += f"复用已保存的角色形象：{'、'.join(reused)}\n"

        meta = {
            "title": final_title,
            "script_hash": digest,
            "tts_speed": round(float(speed), 2),
            "image_size": IMAGE_SIZE,
            "roles": roles,
            "scenes": [],
        }
        for idx, scene in enumerate(scenes, 1):
            scene_lines = []
            for line in scene["lines"]:
                item = {"speaker": line["speaker"], "text": line["text"], "gap": 0.8}
                zh = (line.get("zh") or "").strip()
                if zh:
                    item["subtitle"] = f'{line["text"]}\n{zh}'
                scene_lines.append(item)
            meta["scenes"].append({
                "id": f"s{idx}",
                "title": f"场景{idx}",
                "hold": 1.0,
                "image_prompt": scene["image_prompt"],
                "characters": scene.get("characters", []),
                "overlay": "",
                "lines": scene_lines,
            })

        ep_dir.mkdir(parents=True, exist_ok=True)
        (ep_dir / "episode.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # 记住 Key 和语速，下次打开不用重填
    cfg = load_config()
    cfg["api_key"] = api_key.strip()
    cfg["tts_speed"] = float(speed)
    save_config(cfg)

    q: queue.Queue = queue.Queue()
    state: dict = {}

    class _Writer:
        def write(self, text):
            if text:
                q.put(text)

        def flush(self):
            pass

    def worker():
        try:
            with redirect_stdout(_Writer()), redirect_stderr(_Writer()):
                print(f"开始生成：{final_title}（{len(meta['scenes'])} 个场景）\n")
                gen = QwenMediaGenerator(api_key=api_key.strip(), output_dir=str(ep_dir))
                Episode(
                    ep_dir, gen=gen, speed=float(speed), cache_dir=PORTRAITS_DIR
                ).build(resume=bool(reuse_dir))
                print("\n合成视频中……")
                out = compose(ep_dir)
            state["video"] = str(out)
        except Exception as exc:  # 把异常显示到页面，而不是让程序崩掉
            msg = f"{type(exc).__name__}: {exc}"
            if any(k in msg for k in ("TLS", "网络", "SSL", "Timeout", "Connection", "下载失败")):
                msg += (
                    "\n提示：这是本机到阿里云的网络连接被中断（代理、VPN 或公司网络拦截常见），"
                    "不是密钥或代码问题。已自动重试 3 次，仍然失败；网络恢复后再点一次生成即可，"
                    "已完成的图片和音频会直接复用。"
                )
            state["error"] = msg
        finally:
            q.put(None)

    threading.Thread(target=worker, daemon=True).start()

    while True:
        try:
            item = q.get(timeout=0.5)
        except queue.Empty:
            yield log[-8000:], None, "生成中，请勿关闭页面……", str(ep_dir)
            continue
        if item is None:
            break
        log += item
        yield log[-8000:], None, "生成中，请勿关闭页面……", str(ep_dir)

    if "error" in state:
        yield log[-8000:], None, f"生成失败：{state['error']}", str(ep_dir)
    elif shutil.which("ffprobe") is None:
        # Gradio 的视频预览要靠 ffprobe 读时长，缺了会报 WinError 2
        yield log[-8000:], None, f"成片已生成（缺少 ffprobe 无法预览）：{state['video']}", str(ep_dir)
    else:
        yield log[-8000:], state["video"], f"完成：{state['video']}", str(ep_dir)


def open_output(ep_dir):
    if not ep_dir:
        return "还没有生成过视频"
    path = Path(ep_dir)
    if not path.exists():
        return f"目录还不存在：{path}"
    if sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    elif sys.platform.startswith("win"):
        os.startfile(str(path))  # noqa: S606
    else:
        subprocess.run(["xdg-open", str(path)], check=False)
    return f"已打开：{path}"


def build_ui() -> gr.Blocks:
    cfg = load_config()
    default_speed = float(cfg.get("tts_speed") or 0.9)

    with gr.Blocks(title="英语短视频生成器") as demo:
        gr.Markdown(
            "# 英语短视频生成器\n"
            "填写 API Key、粘贴对话文本、调好语速，点「开始生成」，"
            "分镜、中文翻译、画面、配音、字幕、成片全自动完成。"
        )

        api_key = gr.Textbox(
            label="阿里云 API Key",
            type="password",
            value=cfg.get("api_key", ""),
            placeholder="sk-...",
            info="在阿里云百炼控制台创建，只保存在本机 config.json",
        )

        script_file = gr.File(label="上传对话文本（.txt）", file_types=[".txt", ".md"], type="filepath")
        script_text = gr.Textbox(
            label="对话文本（也可以直接粘贴到这里）",
            lines=14,
            placeholder=EXAMPLE_SCRIPT,
        )
        with gr.Row():
            roles_box = gr.Textbox(
                label="角色（自动提取，可修改）",
                lines=2,
                placeholder="例如：乘客、机场值机员",
                info="写清楚有哪几个人物，人物形象和音色会按这里生成",
            )
            scene_box = gr.Textbox(
                label="场景（自动提取，可修改）",
                lines=2,
                placeholder="例如：机场航站楼出发大厅、值机柜台",
                info="画面环境按这里绘制；留空则由模型按对话推断",
            )
        extract_btn = gr.Button("从对话中提取角色和场景", size="sm")
        extract_status = gr.Markdown()
        gr.Markdown(
            "格式要求：每句一行，`角色：英文台词`。角色名随你写（医生、老师、面试官都行），"
            "第一行可用 `情景模拟：主题` 指定主题。括号里的 `(中文：…)` 会直接用作字幕，"
            "`(谐音：…)` 会被忽略。角色形象、音色、画面描述和中文翻译都会自动生成。"
        )

        speed = gr.Slider(
            minimum=0.5, maximum=1.2, value=default_speed, step=0.05,
            label="英文语速",
            info="数值越小越慢，0.75 适合老年受众，建议 0.7–0.9",
        )

        generate_btn = gr.Button("开始生成", variant="primary", size="lg")

        log = gr.Textbox(label="生成日志", lines=10, max_lines=18, autoscroll=True)
        with gr.Row():
            video = gr.Video(label="成片预览")
            status = gr.Markdown()
        last_dir = gr.State("")
        open_btn = gr.Button("打开输出文件夹")

        script_file.change(
            load_script_file,
            inputs=[script_file, roles_box, scene_box],
            outputs=[script_text, roles_box, scene_box],
        )
        # 粘贴或输入时实时提取，input 比 change 更及时（change 要等失焦）
        script_text.input(
            fill_hints,
            inputs=[script_text, roles_box, scene_box],
            outputs=[roles_box, scene_box],
        )
        extract_btn.click(
            extract_hints_clicked,
            inputs=[script_text, roles_box, scene_box],
            outputs=[roles_box, scene_box, extract_status],
        )
        generate_btn.click(
            generate,
            inputs=[api_key, script_text, roles_box, scene_box, speed],
            outputs=[log, video, status, last_dir],
        )
        open_btn.click(open_output, inputs=last_dir, outputs=status)

    return demo


if __name__ == "__main__":
    # 打包后的冒烟测试入口：只构建界面，不启动服务
    if "--self-check" in sys.argv:
        build_ui()
        missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
        if missing:
            print("FAIL: missing " + ", ".join(missing))
            sys.exit(1)
        print("OK: UI built")
        sys.exit(0)

    build_ui().launch(
        inbrowser=True,
        server_name="127.0.0.1",
        server_port=7860,
        allowed_paths=[str(ROOT)],
    )
