# Anime Voice Cover Studio

一个本机控制、远程 GPU 执行的动漫角色翻唱工作台。

**使用方式：**在自己的 Windows 电脑运行网页控制台，通过 SSH 连接 GPU 服务器；歌曲上传、Demucs 分离、RVC / Seed-VC 音色转换和混音全部在服务器执行。本项目不使用 GitHub Pages，不要求公网 HTTPS 反向代理，也不需要把 8088 / 8099 暴露到公网。

## 架构

```text
Windows 本机
  浏览器 http://127.0.0.1:8765
          │
  local_app.py（本机控制程序）
          │
          │ SSH 加密隧道
          │ ssh -p 11079 heluofan@112.27.96.69
          ▼
Linux GPU 服务器
  127.0.0.1:8099  受限部署代理
  127.0.0.1:8088  翻唱 API
          │
          ▼
  物理 GPU 2（默认，可在网页切换）
  Demucs hdemucs_mmi（RVC 默认，与 Pallas 生产链路一致）
  → Pallas-compatible RVC / Seed-VC → 人声输出或混音
```

- 本机控制台只监听 `127.0.0.1:8765`。
- SSH 连接由本机 Python 控制程序建立，浏览器本身不直接操作 SSH。
- 服务器部署代理只监听服务器本机 `127.0.0.1:8099`。
- 翻唱 API 只监听服务器本机 `127.0.0.1:8088`。
- 本机程序通过 SSH 本地端口转发访问上述服务；不需要 Caddy、Nginx、Ingress 或公网开放 8088 / 8099。
- SSH 密码只在本机进程内存中用于当前连接，不写入配置文件；部署密钥和 API 密钥只保存在当前浏览器会话中。

## 一、Windows 本机启动

### 环境要求

- Windows 10 / 11
- Python 3.10 或更新版本
- Git（可选；本机下载 ZIP 也可以）
- 可以访问 GPU 服务器的 SSH 网络

下载或克隆本仓库到本机，然后双击：

```text
scripts/run_local_windows.bat
```

启动脚本会自动创建 `.venv-local`、安装本机控制程序依赖，并打开：

```text
http://127.0.0.1:8765
```

本机只运行网页和 SSH 控制程序，不需要安装 CUDA、PyTorch、Demucs、RVC 或 Seed-VC。

macOS / Linux 本机可运行：

```bash
bash scripts/run_local_unix.sh
```

## 二、连接 GPU 服务器

网页已预填当前 SSH 连接信息：

| 项目 | 默认值 |
|---|---|
| 服务器 | `112.27.96.69` |
| SSH 端口 | `11079` |
| SSH 用户 | `heluofan` |
| 服务器部署根目录 | `/data/heluofan` |
| 默认推理 GPU | 物理 GPU `2` |

### 首次 SSH 主机指纹确认

本机控制程序使用严格的 SSH 主机密钥校验，不会自动接受未知服务器。

第一次连接前，在 Windows PowerShell 执行：

```powershell
ssh -p 11079 heluofan@112.27.96.69
```

核对并接受服务器指纹，成功登录后输入 `exit` 退出。之后回到本机网页点击 **SSH 连接并准备部署**。

### 身份验证

支持以下方式：

1. 本机 SSH Agent / 已配置的默认 SSH 私钥。
2. 填写 SSH 私钥文件路径。
3. 填写 SSH 密码（密码只用于本次登录，不会保存）。

如果连接报主机指纹错误，不要关闭校验或强行接受；先核实服务器指纹是否发生变化。

## 三、一键部署服务器翻唱服务

SSH 连接成功后，网页会自动：

1. 通过 SFTP 将本仓库中的受限部署代理和安装脚本上传到服务器用户目录。
2. 在服务器部署根目录内安装部署代理，并生成独立随机密钥。
3. 建立本机到服务器 `127.0.0.1:8099` 和 `127.0.0.1:8088` 的 SSH 隧道。
4. 读取服务器 `nvidia-smi`，展示物理 GPU 型号、显存占用和利用率。
5. 提供服务器文件夹浏览器，选择项目安装目录。
6. 默认选择物理 GPU 2；也可以手动切换 GPU。
7. 点击 **一键部署 / 更新翻唱服务**，由服务器执行 Git 克隆、环境安装、模型下载、服务启动和健康检查。

默认项目目录为：

```text
/data/heluofan/cahngge
```

部署过程在 GPU 服务器执行。服务器需要能够访问 GitHub、PyTorch 下载源和 Hugging Face（必要时可在服务器侧设置镜像）。首次安装会下载较大的依赖和模型，耗时取决于服务器网络和磁盘速度。

部署程序不会覆盖非空的无关目录，也不会停止占用目标服务端口的其他进程。部署目录必须位于你填写的部署根目录之内，并且 SSH 用户拥有写入权限。

## 四、翻唱使用

部署成功后，网页会自动连接服务器翻唱 API。之后日常使用只需要：

1. 上传歌曲音频，或直接上传抖音下载的 MP4 / MOV / MKV / WEBM 视频。
2. 视频由服务器 FFmpeg 自动提取音轨。
3. **完整歌曲/视频保持「我上传的已经是纯人声」关闭。** 只有你已经拿到 vocals.wav 这类纯人声文件时才勾选。
4. RVC 默认使用 Demucs `hdemucs_mmi` 提取人声，与 Pallas-Bot-AI 的实际翻唱分离流程保持一致；中间人声以 WAV 无损保存，再送入匹配的 Pallas RVC 推理入口。PyMSS BS-Roformer 保留为可选实验方案。
5. 默认「只输出转换后人声」开启，不会把伴奏混回去；想要完整翻唱再关闭该选项。
6. 任务页可分别试听/下载「分离后原始人声」和「RVC 转换后人声」，用来判断伪影出现在分离阶段还是转换阶段。
7. 在网页试听并下载 WAV / MP3。

视频支持 MP4、MOV、M4V、MKV、WEBM、AVI；仍受 250 MB 上传大小和 15 分钟媒体时长限制。没有音轨的视频会在提交时被拒绝。

角色参考音色和输出目录保存在 GPU 服务器上，不需要每次重复上传。可在服务器文件夹设置中选择输出目录。

## 五、音色引擎和模型说明

### 首选：若叶睦 RVC v2 40 kHz（Pallas 兼容推理）

项目可选安装社区提供的若叶睦 RVC 模型：

- 模型卡：https://huggingface.co/TogetsuDo/mutsumi-rvc
- 上游运行时：https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI
- 模型卡注明该模型为 Pallas-Bot-AI 准备。本项目核对了 Pallas-Bot-AI 的 RVC 子模块，固定到相同提交 `4338f12c3c28c80b3ac015e2d0df66c41592746d`。
- **HuBERT 必须使用 RVC 专用 ContentVec 500-class 权重**，固定下载自 `lj1995/VoiceConversionWebUI/hubert_base`；禁止替换为 `facebook/hubert-base-ls960`。启动推理前会校验 `HubertModelWithFinalProj`、768 维和 12 层配置，防止再次静默加载错误特征模型。
- 推理入口还会检查 v2 / 40 kHz / F0 元数据与 768 维匹配索引。
- 推理参数采用该模型配套封装的起始值：RMVPE、index rate 0.55、protect 0.40、RMS mix 0.25。

该模型是非官方社区训练产物。模型卡标注 `license=other`，没有提供标准许可条款，并声明未获角色、演员、作品或相关团体授权或认可。部署界面要求用户先阅读说明并确认使用条件。请自行核实模型、角色声音、歌曲和录音的授权及适用法律，不要将模型的可下载性视为商业使用许可。

### 备用：Seed-VC

如果不安装专属 RVC 模型，可以在网页上传获得合法授权的参考音频，使用 Seed-VC 进行零样本音色转换。Seed-VC 通用模型并非若叶睦专属模型，实际相似度取决于参考音频和输入歌曲。

- Seed-VC：https://github.com/Plachtaa/seed-vc
- Seed-VC 模型：https://huggingface.co/Plachta/Seed-VC
- Demucs：https://github.com/facebookresearch/demucs
- Demucs：RVC 默认使用官方 `hdemucs_mmi` 两轨分离；可通过 `RVC_DEMUCS_MODEL` 切换到其他已安装的 Demucs 模型。
- PyMSS / MSST：可选实验分离器。设置 `RVC_SEPARATOR=pymss` 后，才会使用 `model_bs_roformer_ep_368_sdr_12.9628.ckpt`，模型首次使用时下载到 `data/models/pymss`。它不是 Pallas-Bot-AI 当前生产翻唱流程的默认分离器。

本项目不在 Git 仓库中打包角色专属权重或参考录音。

## 六、服务器部署细节

远程部署由 `scripts/deployer_agent.py` 执行。它只允许部署固定仓库 `heluofan/cahngge`，并限制项目路径在 `DEPLOY_AGENT_ROOT` 之内，不提供任意远程 Shell 接口。

服务器环境由 `scripts/install.sh` 安装：

- Ubuntu 22.04 / 24.04
- Python 3.10–3.12
- NVIDIA 驱动与 CUDA 兼容环境
- PyTorch CUDA 12.8 wheels
- FFmpeg、Demucs 和 Seed-VC 依赖
- 独立 RVC Python 3.12 / CUDA 12.8 环境

服务器部署代理默认使用 systemd user service；不可用时回退到受限用户后台进程。翻唱 API 在服务器上通过 systemd user service 或后台进程保持运行。关闭本机网页或断开 SSH 隧道不会停止服务器上的翻唱任务或 API。

## 七、常见问题

### 1. SSH 提示主机指纹未知

先在 PowerShell 执行：

```powershell
ssh -p 11079 heluofan@112.27.96.69
```

核对指纹并接受后退出，再从本机网页连接。

### 2. SSH 身份验证失败

确认用户名、端口、密码或私钥路径正确；如果使用 SSH Agent，确认密钥已加载。可先在 PowerShell 中用同一条 SSH 命令验证。

### 3. 部署根目录不可写

确认 `/data/heluofan` 存在，并且 SSH 用户 `heluofan` 有写入权限。不要用 root 运行本机控制台，也不需要把部署代理开放到公网。

### 4. 本机 8765 端口被占用

关闭占用该端口的程序，或修改 `local_app.py` 中的 `LOCAL_PORT`，同时保持浏览器访问地址一致。

### 5. 服务器部署代理连接失败

确认 SSH 会话仍然在线、服务器允许 SSH TCP 转发，并检查服务器用户服务状态。重新点击 SSH 连接会重新准备部署代理并建立隧道。

### 6. 翻唱 API 无法连接

检查服务器 GPU、FFmpeg、安装日志和 `/data/heluofan/cahngge/data/logs/api.log`。本机断开 SSH 只会中断网页访问，不会终止服务器服务。

## 安全边界

- 不要将 SSH 密码、SSH 私钥、部署代理密钥、API_TOKEN 或 `.env` 上传到 GitHub。
- 不要把服务器的 8088 / 8099 端口映射到公网。
- 本机控制台仅绑定回环地址，不应改成 `0.0.0.0` 对局域网或公网开放。
- 只处理自己拥有或获得必要授权的歌曲、录音和音色模型；不要用于冒充真实人物或误导听众。


## RVC 音色调节（可爱 / 幼态）

### 批量音高导出

每次翻唱默认生成 −12 到 +12 半音的 25 个版本，原调为 0。分离人声只做一次，优先生成原调，再逐步向两侧扩展。面向单张 32 GiB RTX 5090，GPU 推理最多 2 路：每路按 12 GiB 预算，额外预留 6 GiB；可用显存达到 30 GiB 才启用双路，18–30 GiB 使用单路，低于 18 GiB 不启动新推理。每轮重新查询显存，必要时等待最多约 30 秒（不计查询耗时）；无法查询时停止而不是盲目启动。CUDA OOM 后等待当前轮结束，将后续推理降为单路并重试失败音高一次。上述预算是保守估计，不是显存硬上限；外部进程、长音频或模型峰值仍可能引发 OOM。每个完成版本可立即单独试听和下载，文件名带有 `pitch-1st`、`pitch+1st` 或 `pitch0st`；批次结束后可下载全部已完成版本的 ZIP。原调成功时优先用于主试听和 MV。默认不改变既有音色配置及混音规则。PyTorch 子进程默认启用 `expandable_segments` 以减少显存碎片。官方启动脚本固定一个 API worker，避免多进程各自启动 GPU 批次；不要同时启动多个服务实例抢占同一张 GPU。

### 局部纠错（仅 RVC + RMVPE，默认关闭）

- **高音突然破裂**：在转调前检查原始音高轨。仅在相邻高音稳定、短暂切到低声部（最长 750 ms）、分离后输入仍有独立高音谐波支持时跟回主线。疑似低八度则要求两侧稳定、低音奇次谐波弱且不超过 80 ms。不会自动整曲升降调或量化到音阶。
- **清辅音或换气带电音**：固定版本[提取与检索链路](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI/blob/4338f12c3c28c80b3ac015e2d0df66c41592746d/infer/vc/pipeline.py)会先给无声帧插值，导致 `protect` 失去清音标记，[NSF 激励](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI/blob/4338f12c3c28c80b3ac015e2d0df66c41592746d/infer/module/models.py)也会收到非零音高。只在连续至少 30 ms、原检测为清音、有能量且缺乏周期的片段恢复零音高，让现有保护参数生效。短缺帧、周期性元音和静音不据此处理。
- **长音分块咔哒声**：仅检查 RVC 实际拼接点，不扫描整曲瞬态。原生 40 kHz 下，切口两侧同为稳定高音、波形均呈周期性，且切口的单采样突跳超过两侧正常最大跳幅的 3 倍及最低幅度门槛时，只在切口两侧各不超过 0.5 ms 平滑该突跳。不会单独触发二次合成，不改音高、时长或分块位置。日志中的「拼接纠错」按实际输出时间计。
- 音高或清音纠错命中时才复用音高检测和同一套模型、检索参数及随机状态，多跑一次合成。二次合成仅在对应候选区及两侧各 10 ms 淡化区替换，接缝按相关性做最多 2.5 ms 的整采样点对齐。**同次推理**的 RVC 转换人声 WAV 在这些范围外保留原始 PCM。最终混音、响度补偿和 MP3 编码不在此保证内，分开跑两次也会有模型随机差异。
- 本机网页和服务器更新同版，重启翻唱 API、刷新网页即可，不需要换模型或安装新依赖。默认保持原始 RVC 推理链路；如需试听局部纠错，可手动打开开关（API：`artifact_guard=true`，命令行：`--artifact-guard`）。PM、FCPE、Seed-VC 不受影响。
- 候选是启发式判断，强和声、唱腔变化可能误判。源文件已削波、分离损伤、角色模型超出训练音域及其他来源的金属感并不能靠此保证消除。

### 音色预设

默认“原版”保留已有 RVC 音色参数；局部纠错独立开关，不随音色预设切换。轻微可爱预设使用共振峰 1.06、清亮度 +1 dB、温暖度 -0.5 dB；软萌预设使用 1.09、+0.5、-1；明显幼态预设使用 1.12、+0.5、-1.5。预设不重置音高。它们是试听起点，不是模型实测最优值。

共振峰使用现有 RVC 环境中的 Praat/Parselmouth Change gender，固定 pitch median=0、pitch range=1、duration=1，参考 [Praat 官方说明](https://praat.org/manual/Sound__Change_gender___.html)。EQ 使用现有 FFmpeg 的 treble/bass 滤波器。后处理可关闭，原版 RVC WAV 与调节后 WAV 分别保留。RVC Index、Protect、RMS 和 F0 也可独立调整。先用短清唱做试听。若缺少依赖，在服务器项目目录执行 `.venv-rvc/bin/python -m pip install 'praat-parselmouth>=0.4.5,<1' soundfile`；正常执行过 install_rvc.sh 的环境已经包含这些依赖。


## AI 视频 / 抖音发布（本机独立页面）

更新本机仓库后重新运行原来的本机启动脚本，点击首页「AI 视频 / 抖音」。不需要 SSH、GPU、服务器重新安装。视频模型在后端固定为 MiniMax-H3，走官方 V2 API；只接收两张图（人物、背景），固定生成4秒素材（H3最短），默认 16:9 横屏、768P，可选 2K 及其他画幅。成品由本机下载、预览并保存到用户目录 .cahngge/videos。保留任务 ID 可重新查询（官方查询窗口为 7 天）。

H3 Key 和文本 Key 可填入页面，或者在启动前设置环境变量 H3_API_KEY、VIDEO_TEXT_API_KEY。H3_API_BASE 默认 https://api.minimax.io；VIDEO_TEXT_BASE 默认 https://api.minimax.io/v1；VIDEO_TEXT_MODEL 默认 MiniMax-M3，可通过环境变量改成你已有的单个 OpenAI 兼容文本模型。关闭优化时原描述直接进入 H3，不请求文本模型。文本模型和 H3 API 的计费独立。

抖音需在开放平台申请「代替用户发布内容到抖音」能力（video.create.bind），完成 OAuth 授权取得 open_id 和 access_token。把两项填入页面（环境变量方式须同时设置 DOUYIN_OPEN_ID 与 DOUYIN_ACCESS_TOKEN），填写描述、话题、可见范围，预览成品后点击发布。程序直接调用官方 upload_video / create_video；默认仅自己可见，用户可选择公开。提交成功不代表通过审核。当前没有内置 OAuth 登录和刷新流程，token 过期需重新授权；Access Token 保存在本机系统凭据库，不保存登录 Cookie。如果创建请求结果不确定，锁定该任务以避免重复发布，请先到抖音核查。

文档：
- https://platform.minimax.io/docs/api-reference/video-generation-v2-create
- https://platform.minimax.io/docs/api-reference/video-generation-v2-query
- https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/openapi/video-management/douyin/create-video/upload-video
- https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/openapi/video-management/douyin/create-video/video-create

原翻唱页不再要求额外勾选两次素材授权；操作按钮附近保留明确的权利提示，点击保存或生成代表用户确认，后端校验未移除。首次部署社区权重的许可确认仍保留。请标注 AI 生成作品，并只使用拥有必要权利的素材。

### 循环翻唱 MV

从翻唱结果点击「用此翻唱制作循环 MV」即可通过本机 IndexedDB 一次性带入音频，也可在视频页手动上传。分别选人物图和背景图、位置（默认中左下角），生成一次 H3 4 秒静音素材。选择截取起点 0–2.5 秒，本机 FFmpeg 取 31 帧正放和 29 帧倒放（30 fps），形成 2 秒往返循环，去除端点重复帧。循环视频直接复制 H.264 流并与完整歌曲 AAC 合成，匹配歌曲时长，支持最长15分钟；整首 MV 才可发布抖音。角色位置由提示词引导而非精确像素合成，循环的动作自然度、嘴型与歌词对应不保证。可以调整起点重新合成，无需再次调用 H3。Windows 启动脚本会安装 imageio-ffmpeg 自带的 FFmpeg；也可设置 CAHNGGE_FFMPEG 指定已安装的二进制。

### 主页面视频生成

视频/MV 创作区已直接嵌入翻唱首页，不再跳转独立页面。两张参考图固定顺序：动漫人物、背景。提示词直接指定人物位置、大小、动作和背景，后端不会再插入预设位置。H3 地址、Key、文本地址、Key 和单个文本模型名在主页面填写；H3 请求遵循官方 V2 协议（网关须兼容该协议），文本请求遵循 OpenAI Chat Completions 协议。翻唱结果在同一页面自动带入，不需要 IndexedDB 或重新上传；也可选择自己的完整音频。

### 模型配置持久化

主页面填写视频与文本 API 地址、Key 和文本模型名称，修改后自动保存，也可点击「保存模型配置」。地址和模型名称写入用户目录 ~/.cahngge/video-settings.json；Key 由 Python keyring 保存在操作系统凭据库（Windows 凭据管理器、macOS Keychain 或 Linux Secret Service/KWallet），不进入 JSON、浏览器存储或 Git 仓库。重启后 Key 输入框显示已配置提示，留空即使用已保存的 Key。每个 Key 与对应规范化 API 地址绑定，切换地址不会把原 Key 发送给新服务。支持替换和清除当前地址的 Key。若系统没有可用凭据库，会明确报告保存失败，不降级成明文文件。抖音 Open ID 也写入本机配置，Access Token 由系统凭据库按 Open ID 单独保存。启动自动恢复账号，留空使用已保存 Token；切换账号不会复用其他账号的 Token。支持自动保存、手动保存、替换和清除当前账号 Token；OAuth Token 过期后仍需重新授权并填入新值，不自动刷新。

### 横屏演唱 MV 默认画幅

默认 16:9 横屏，提示词示例以完整背景、远景、小人物（约占画面高度25%）为主；可手动修改比例和提示词。H3 生成素材、自选区间循环及完整歌曲 MV 保留原始画幅（H.264 循环只进行必要的偶数像素对齐，不转竖屏、不拉伸、不额外补黑边）。上传抖音时直接提交原始画幅的完整 MP4；竖屏信息流中的呈现由抖音决定，不能保证平台自动裁剪或旋转。保留对兼容网关的 H3 字段限制，不发送 generate_audio。

### 16:9 无黑边模式

主页面默认 B 站式标准 16:9 横屏，人物大小与位置由提示词自行决定，不固定为参考截图的比例。H3 提示词明确要求内容铺满画面。合成时默认启用无黑边 16:9：FFmpeg 检测稳定对称近黑边并裁除，再居中裁切为准确 16:9，保留尽可能多的原生像素，不拉伸或补黑边；若选择其他比例，可关闭该选项保持源画幅。检测为保守启发式，无法保证识别所有模型生成的边框，暗场也可能误判；预览不满意时可关闭该选项或重新生成。已有任务可重新合成，无需再次调用 H3。

### 可视化构图预设（首帧模式）

主页面上传人物与背景后，浏览器自动合成 10 张真实预览（左下、中左下、正中下、中右下、右下 × 小/中），默认中左下小人物。背景采用 cover 等比裁切铺满画幅，人物裁去透明边；纯色边缘背景尝试本地去除，复杂背景请上传透明 PNG。点选预览后只向 MiniMax-H3 V2 提交该构图作为 first_frame，ratio=adaptive，遵守官方首帧模式与 reference_image 互斥的限制。生成前的构图是确定的，后续帧仍可能发生模型漂移。预览不调用模型，不产生 API 费用；后端只接受一张首帧。默认 16:9。提示词专注动作而非重新布置画面。

### 发布选段

MV 合成区支持试听音频和填写起止秒数，默认从 0 秒到歌曲末尾。服务器解码确认实际音频时长，按区间重新编码音频并循环画面，抖音发布使用本次合成的选段，不修改原音频；已发布或发布状态不明的任务仍不可覆盖。

### 完全透明的首帧请求

只将选中的人物＋背景合成图 C 作为唯一 first_frame，以及页面唯一提示词输入框的原文传给配置的 H3 接口。原始 A/B 与其他预设绝不上传。后端拒绝双图、旧模式和额外字段，不拼接、修剪、翻译或优化提示词。文本优化必须手动点击，结果回填唯一提示词框供检查；生成不会自动请求文本模型。免费检查请求使用同一个后端 payload 构造器，正式提交成功后展示本次实际请求的首帧、全文和参数，不包含 API Key。第三方网关的内部改写不受本机控制。保留音频选段、循环与临时目录清理。无绿幕、无视频抠像。

### 严格忧郁预设与自选循环区间

默认提示词和可重复应用的按钮使用英文严格忧郁预设：禁止开心或微笑、仅微小嘴部开合、4秒最多一次约0.25度的轻微身体摇摆，保持首尾一致。预设只写入可编辑的唯一提示词框，后端仍逐字发送。4秒素材可直接标记起止时间（0.01秒输入、30fps帧对齐），选择直接重复或正放＋倒放，独立免费预览后合成歌曲选段。预览与正式合成共用 make_loop，不会覆盖已经合成的 MV，不调用 H3。原素材不足所选帧数会明确报错。默认往返循环保留原行为，直接重复需要用户选择首尾相近的片段才能避免跳切。
