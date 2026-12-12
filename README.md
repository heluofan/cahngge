# Anime Voice Cover Studio

A browser-based singing voice conversion workspace. The web control panel can be hosted on GitHub Pages, while a protected API on your RTX 5090 server performs Demucs separation, RVC/Seed-VC conversion, and mixdown. Enter the server URL and API token once, then upload songs and choose a server output folder from the browser.

> This project does not commit character-specific voice weights or reference recordings. The 若叶睦 profile becomes ready when the optional community RVC model is installed; otherwise, configure a permitted Seed-VC reference recording. The community RVC model has unclear authorization and must be reviewed before use.

## Pipeline

1. **Character profile:** install the dedicated 若叶睦 RVC model (preferred), or upload a 3–25 second clean reference recording once to use the Seed-VC fallback.
2. **Source upload:** upload a song. It may be a full mix or an already-isolated vocal.
3. **Separation:** Demucs separates vocals and accompaniment for full-mix input.
4. **Singing voice conversion:** when the dedicated 若叶睦 RVC v2 model and its runtime are installed, the app uses that model directly. Otherwise, it can use Seed-VC's 44.1 kHz F0-conditioned zero-shot singing model with a saved reference profile.
5. **Mixdown:** the converted vocal is mixed with the original accompaniment. Download WAV or MP3.

## Voice engines

### Preferred: 若叶睦 RVC v2 40k

A community model card exists specifically for Wakaba Mutsumi. It provides an RVC v2 40 kHz checkpoint and its matching FAISS index:

- Model card: https://huggingface.co/TogetsuDo/mutsumi-rvc
- Files: mutsumi.pth and added_IVF345_Flat_nprobe_1_mutsumi_v2.index
- Runtime: https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI

Important: this is an unofficial community-trained artifact. Its Hugging Face metadata says license=other, gives no standard license terms, and explicitly says it is not authorized or endorsed by the character, performer, franchise, work, or related group. The downloader therefore requires an explicit acknowledgement flag. Review the model card and independently confirm that your intended use is lawful before downloading. The model is not copied into this GitHub repository.

### Fallback: Seed-VC zero-shot SVC

Seed-VC publishes a dedicated 44.1 kHz singing-voice-conversion model. It supports F0 conditioning, pitch shift, diffusion steps, and a reference recording. The project documents 30–50 diffusion steps as a useful quality range for singing conversion.

- Seed-VC: https://github.com/Plachtaa/seed-vc (GPL-3.0; upstream repository archived)
- Seed-VC model: https://huggingface.co/Plachta/Seed-VC
- Demucs: https://github.com/facebookresearch/demucs (MIT)

## Requirements

- Ubuntu 22.04/24.04 recommended
- NVIDIA GPU; RTX 50-series setup uses CUDA 12.8 PyTorch wheels
- Python 3.10 for the main app; Python 3.12 for the optional RVC runtime
- FFmpeg
- Git
- Internet access for first-time source/model downloads
- Suggested: 12 GB+ VRAM for comfortable inference; long-song separation/conversion takes longer

## One-click deployment from the browser

The browser cannot open an SSH connection directly. Install the small deployment agent once on the target GPU host; after that, clone/update, dependency installation, model setup, GPU selection and API startup are triggered from the web UI.

1. SSH to the GPU host as the normal account that owns `/data/heluofan`.
2. Run the bootstrap command once:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/heluofan/cahngge/main/scripts/bootstrap_deployer.sh | bash
   ```

3. The bootstrap installs a standard-library Python agent as a user service (or a background process if the user systemd manager is unavailable). It listens on `127.0.0.1:8099`, is restricted to `/data/heluofan`, and prints a private deployment token. Do not publish port 8099 directly.
4. Configure an HTTPS reverse proxy. `deploy/Caddyfile.example` routes `/deploy/*` to the deployment agent on 8099 and all other paths to the app on 8088. Replace the example hostname with your actual GPU-server domain.
5. Open the GitHub Pages control panel, enter the HTTPS base URL and deployment token, then click **连接部署代理**. The page reads physical GPU IDs and VRAM usage from `nvidia-smi`.
6. Choose a project directory (default `/data/heluofan/cahngge`) and a GPU (default physical GPU 2), confirm the community model notice, and click **一键部署 / 更新翻唱服务**.
7. The agent clones or fast-forward-updates this fixed GitHub repository, installs the app and RVC environments, downloads and verifies the selected voice model, writes the API token and physical GPU selection, starts the service, and returns the API token to the browser. The UI then connects to the app automatically.

The deployment agent does not provide an arbitrary shell. It only deploys this repository, refuses to overwrite a non-empty unrelated directory or a dirty Git checkout, and will not stop an unrelated process occupying the app port. If the existing HTTPS ingress runs on another host, route it to the agent over a private network; only set `DEPLOY_AGENT_BIND=0.0.0.0` when the host firewall restricts access to trusted ingress nodes.

## Install the GPU server manually (Ubuntu + NVIDIA)

On the RTX 5090 server, clone the repository and install the inference environments:

```bash
git clone https://github.com/heluofan/cahngge.git
cd cahngge
bash scripts/install.sh
```

The installer creates `.venv`, clones the upstream Seed-VC source into `third_party/seed-vc`, and installs the main app, Demucs and generic inference dependencies. It does not download any character-specific voice data.

To use the dedicated 若叶睦 RVC model, install its isolated Python 3.12 / CUDA 12.8 runtime and then explicitly opt in to downloading the community checkpoint:

```bash
bash scripts/install_rvc.sh
source .venv/bin/activate
python scripts/download_mutsumi_rvc.py --accept-unofficial-model-terms
```

The model download is optional. The model card declares license=other and does not provide a standard license; review its terms and confirm that your intended use is lawful before running the command. If you do not use that model, upload a reference recording in the web UI and the app will use Seed-VC instead.

Optional: pre-download the generic Seed-VC singing checkpoint, RMVPE, CAMPPlus, Whisper-small and BigVGAN assets (several GB total) before the first fallback job:

```bash
source .venv/bin/activate
python scripts/download_models.py
```

Start the protected API (the launcher loads the private `.env` file):

```bash
bash scripts/start_server.sh
```

The installer creates a random `API_TOKEN` in the ignored `.env` file (mode 600) and does not print it. Keep `.env` private and never commit it. The one-click deployment agent returns the API token to the browser after the service passes its health check. For a manual-only deployment, read the token locally from `.env` and enter it in the browser.

### Expose the API through HTTPS

The browser control panel is hosted on GitHub Pages, so the GPU API must be reachable through HTTPS. Do not expose port 8088 directly to the public internet. Put Caddy, Nginx, or your existing Ingress in front of the API and proxy to `127.0.0.1:8088`.

A complete Caddy example is provided at `deploy/Caddyfile.example`. Replace `gpu.example.com` with a domain whose DNS points to your GPU server. Caddy will manage TLS certificates automatically and route the deployment agent at `/deploy/*` separately from the app API.

If the GPU worker runs behind Kubernetes Service/Ingress rather than a reverse proxy on the same host, set `BIND_HOST=0.0.0.0` in `.env`, keep the Service private to the cluster, and terminate HTTPS at your Ingress. Do not expose the worker port directly to the public internet.

If you use a different front-end origin, add that origin to `CORS_ORIGINS` in `.env`, then restart the API.

### Publish the browser control panel

1. Open the repository's **Settings → Pages**.
2. Set **Build and deployment → Source** to **GitHub Actions** and save.
3. Open **Actions → Deploy web control panel → Run workflow** for the first deployment. The repository integration cannot enable Pages automatically, so this one-time setting is required.
4. After the first successful deployment, frontend changes pushed to `main` deploy automatically.
5. Open `https://heluofan.github.io/cahngge/`.

The control panel is static; model inference and all uploaded audio processing remain on your 5090 server.

## First-time setup in the browser

1. Complete the one-time deployment-agent bootstrap above and configure HTTPS routing.
2. Open the GitHub Pages control panel, enter the HTTPS base URL and deployment-agent token, then click **连接部署代理**.
3. Choose the project folder and physical GPU. GPU 2 is selected by default; the actual device list and VRAM usage come from `nvidia-smi`.
4. Confirm the notice for the unofficial community model and click **一键部署 / 更新翻唱服务**. The browser shows installation logs and progress, then automatically connects to the app API.
5. For later use, simply upload a song and click **若叶睦翻唱**. Choose the server output folder in the same settings window if needed.

The folder browser is intentionally restricted to `WORKSPACE_ROOT` (default: `data/workspace`). It is not a general-purpose server file manager and cannot browse system directories or run shell commands.

If using the Seed-VC fallback, a reference recording with one speaker, little background music, no clipping, and a natural vocal delivery works best. The reference is clipped to 25 seconds by the upstream inference pipeline.

## API

- `GET /api/health` — authenticated runtime and GPU readiness
- `GET /api/storage/browse?path=outputs` — browse folders under the server workspace
- `POST /api/storage/mkdir` — create a folder inside the workspace
- `GET /api/profiles` — available local voice profiles
- `POST /api/profiles/wakaba-mutsumi` — upload/replace the reference audio
- `POST /api/convert` — create a conversion job
- `GET /api/jobs/{job_id}` — poll job status
- `GET /api/jobs/{job_id}/download` — download completed audio

## Configuration

Environment variables:

- `SEEDVC_DIR`: Seed-VC checkout path (default: `third_party/seed-vc`)
- `DATA_DIR`: local data directory (default: `data`)
- `WORKSPACE_ROOT`: server-side folder browser root (default: `data/workspace`)
- `API_TOKEN`: required bearer token for every `/api/*` endpoint; generated by `scripts/install.sh`
- `CORS_ORIGINS`: comma-separated allowed browser origins (default includes `https://heluofan.github.io`)
- `MAX_UPLOAD_MB`: maximum upload size (default: 250)
- `MAX_AUDIO_MINUTES`: maximum source duration (default: 15)
- `DEMUCS_MODEL`: source-separation model (default: `htdemucs`)
- `RVC_DIR`: RVC source checkout (default: `third_party/rvc`)
- `RVC_PYTHON`: isolated RVC Python executable (default: `.venv-rvc/bin/python`)
- `MUTSUMI_RVC_MODEL` / `MUTSUMI_RVC_INDEX`: override local character model paths
- `GPU_ID`: physical GPU index selected for this service (default: `2`; the app sees it as `cuda:0`)
- `CUDA_VISIBLE_DEVICES`: set automatically by `scripts/start_server.sh` from `GPU_ID`

## Notes

- The GitHub Pages control panel is only a browser UI; model inference runs on the remote server GPU, not in the browser.
- All API endpoints require the bearer token generated during installation. Keep the token private and use HTTPS.
- The deployment folder browser only exposes directories inside `/data/heluofan`; the output folder browser only exposes directories inside `WORKSPACE_ROOT`.
- The deployment agent listens on localhost by default and must be reached through an HTTPS reverse proxy; never expose port 8099 directly to the public internet.
- Full-mix mode uses Demucs first. Isolated-vocal mode skips separation and exports the converted vocal only.
- When installed, the 若叶睦 RVC v2 community model is selected automatically. Its source is unofficial and its license metadata is unclear; do not assume official authorization.
- Seed-VC is a fallback: the generic model is not a 若叶睦-specific model. Similarity depends on the quality and permitted use of the reference recording.
- Long songs are chunked by the upstream Seed-VC inference implementation. GPU memory and runtime depend on the audio length, diffusion steps, and source-separation model.
- Do not use this project to impersonate real people, mislead listeners about who performed a recording, or distribute copyrighted songs/recordings without the necessary rights.
- Uploads and outputs are stored on the host. Set up retention/cleanup and authentication before allowing multiple or public users.
