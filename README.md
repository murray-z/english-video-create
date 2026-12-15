# 英语短视频生成器

把一段情景对话文本，自动做成一集带插画、英文配音、中英字幕的横屏教学短视频（1920×1080）。

面向中老年英语学习场景：只需填 Key、贴对话、调语速，其余全自动。

## 功能

- **任意场景**：不限定餐厅、机场等题材，对话里出现什么角色就生成什么角色
- **自动分镜**：识别主题和角色，自动拆分场景、写画面描述、补中文翻译
- **原文上下文理解**：台词、角色、场景切分全部由大模型理解，不按固定格式套正则；
  台词还会和原文逐字核对，模型改写过就让它重抄一遍
- **形象一致**：定妆图生成后也做视觉校验（单人、正面、无文字），角色档案跨集复用前
  先让模型确认是不是同一个人，同一个角色不会每集换脸，同名不同人也不会串用
- **角色自动设定**：大模型为每个角色推断性别、年龄和固定着装，先生成定妆图，再用于所有场景，形象不跑偏
- **出图自检**：每张场景图生成后用视觉模型核对人数、人物和文字，不合格带着问题重画一次
- **英文配音**：Qwen TTS 多音色，按角色性别自动分配，语速可调
- **一次产出**：场景插画、分段音频、整轨音频、SRT 中英字幕、分镜表、成片 MP4
- **本地合成**：FFmpeg 完成缓推镜头、字幕烧录和音画对齐，不依赖第三方剪辑服务

## 快速开始

### Windows（推荐发给同事）

1. 打开仓库 **Actions → Build Windows Installer → Run workflow**（推送 `v*` 标签也会自动触发）
2. 构建完成后在 Artifacts 下载 `EnglishVideo-Windows`
3. 双击 `EnglishVideoSetup-x.x.x.exe` 安装，桌面会生成快捷方式
4. 首次运行若被 SmartScreen 拦截：点「更多信息」→「仍要运行」

安装包自带 FFmpeg，无需另装 Python 或任何环境。

### macOS / 源码运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

也可以直接双击 `一键启动.command`，首次运行会自动创建虚拟环境并安装依赖。
Windows 已装 Python 的话可双击 `一键启动.bat`。

源码运行需要本机已安装 FFmpeg（macOS：`brew install ffmpeg`）。

## 使用

页面只有三个输入：

| 输入 | 说明 |
|---|---|
| 阿里云 API Key | 在[百炼控制台](https://bailian.console.aliyun.com/)创建；只保存在本机 `config.json`，下次自动带出 |
| 对话文本 | 上传 `.txt` 或直接粘贴到输入框 |
| 角色 | 写清有哪些人物；文本里有 `角色：…` 行时会自动填入，可手动修改 |
| 场景 | 画面环境；文本里有 `场景：/地点：…` 行时会自动填入，留空则由模型推断 |
| 英文语速 | 0.5–1.2，默认 0.9；数值越小越慢 |

点「开始生成」，看日志跑完即可，右侧会显示成片预览。

### 素材复用

每次生成会按「主题 + 台词 + 语速」算一个指纹，存进 `episode.json` 的 `script_hash`：

- 同样的对话和语速再次生成，会复用原来那一集的图片和配音，只重新合成视频，不重复消耗额度
- 改了台词或语速，会自动新建下一集（`ep02`、`ep03`…）
- 缺图或缺音频的旧剧集，会按缺什么补什么

### 对话文本格式

```text
情景模拟：结账与打包
顾客：Excuse me. The bill, please.
服务员：Sure. How would you like to pay?
顾客：Can I pay by card?
服务员：Of course. Here is the machine.
```

- 每句一行，推荐写成 `角色：英文台词`，角色名随你写（医生、老师、面试官、房东都可以）
- 文本由大模型理解，不要求固定格式：冒号可省、`顾客 A` 这种带空格的编号也能正确区分
- 角色表、考核重点、学习目标、标题这类说明行会被自动跳过，不会变成角色
- 第一行的 `情景模拟：xxx` / `考核情景①：xxx` 会作为视频主题
- 括号里的 `(中文：…)` 会直接用作字幕；`(谐音：…)` 会被忽略，不进配音也不进字幕
- 没有写中文翻译时，由大模型自动补全
- 台词会再和原文逐字核对一次，模型改写过就让它重抄，避免教学内容和原文不一致

小技巧：角色名带上字母区分同一类人，例如 `乘客A`、`乘客B`，会分配不同音色。

## 输出结构

```
episodes/ep03/
├── episode.json      # 主题、角色设定、分镜与台词
├── images/           # 每个场景一张 1920×1080 插画
├── audio/            # 分段音频 + full_narration.wav 整轨音频
├── subtitles.srt     # 中英双语字幕，时间码已对齐
├── storyboard.md     # 分镜表
└── final.mp4         # 成片
```

角色形象保存在 `assets/portraits/characters.json`：同名同性别角色下次直接复用同一张定妆图，不重复生成。
想让某个角色重新出图，删掉 `characters.json` 里对应条目和它的图片即可。
集数自动递增，已完成的集不会被覆盖。

## 项目结构

| 文件 | 作用 |
|---|---|
| `app.py` | Gradio 本地网页界面，唯一入口 |
| `script_parser.py` | 调大模型解析原文（台词、角色、中文翻译）并生成分镜，代码只做结构校验 |
| `media_generator.py` | `QwenMediaGenerator`：生图、TTS、变速封装 |
| `episode.py` | `Episode`：生成定妆图、场景图、音频、字幕、整轨音轨、分镜表 |
| `video.py` | FFmpeg 合成成片（缓推、字幕烧录、音画对齐） |
| `subtitle.py` | SRT 字幕生成 |
| `prompts.py` | 画风、构图、角色与定妆图提示词 |
| `build.spec` | PyInstaller 打包配置 |
| `installer.iss` | Inno Setup 安装包脚本 |
| `.github/workflows/build-windows.yml` | Windows 安装包云端构建流水线 |
| `episodes/` | 成片工作目录（首次运行自动创建） |
| `assets/portraits/` | 角色定妆图缓存 |

## 自己构建 Windows 安装包

CI（推荐，无需 Windows 电脑）：推送 `v*` 标签或手动触发 `workflow_dispatch`，流水线会装依赖、打 exe、塞入 FFmpeg、启动自检，再用 Inno Setup 生成安装包。

本地 Windows 构建：

```powershell
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean build.spec
# 把 config.json、ffmpeg\ffmpeg.exe 放进 dist\EnglishVideo\
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer.iss
```

## 环境要求

- Python 3.10+
- FFmpeg（安装包已自带；源码运行需本机安装）
- 阿里云百炼 API Key，需开通 `qwen-image-2.1-turbo`、`qwen3-tts-flash`、`qwen3.8-flash`、`qwen3-vl-plus`
- 中文字体：macOS 用苹方，Windows 用微软雅黑，脚本会自动选择

## 常见问题

- **提示「AI 解析失败」**：大模型调用失败（Key、额度或网络）。出图和配音也要联网，没有离线模式，网络恢复后重试即可
- **日志提示「已让模型逐字重抄」**：模型初次输出的台词和原文有出入，已自动纠正；仍有出入时会提示核对字幕
- **端口 7860 被占用**：关掉占用该端口的程序后重启
- **生成的视频没有声音**：确认 FFmpeg 可用；安装包自带，源码运行需 `ffmpeg -version` 能跑通

## 安全说明

`config.json` 保存 API Key，已在 `.gitignore` 中排除，请勿提交到仓库。
仓库与安装包都不预置任何 Key，每位使用者填写自己的。
