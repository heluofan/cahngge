# Anime Voice Cover Studio

A self-hosted singing voice conversion web app. Upload a song, convert its vocal to a reference voice with Seed-VC, then mix the converted vocal with the original instrumental.

> This project does not bundle or download character/celebrity voice samples or identity-specific checkpoints. Add only reference recordings and voice models that you have permission to use. The default profile is an empty **若叶睦** profile until you upload a reference recording.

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
- Python 3.10
- FFmpeg
- Git
- Internet access for first-time source/model downloads
- Suggested: 12 GB+ VRAM for comfortable inference; long-song separation/conversion takes longer

## Install (Ubuntu + NVIDIA)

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

Start the service:

```bash
source .venv/bin/activate
uvicorn backend.app:app --host 0.0.0.0 --port 8088
```

Open `http://SERVER_IP:8088`.

For a production deployment, put the service behind an authenticated HTTPS reverse proxy. Do not expose the development server directly to the public internet.

## First-time setup in the web UI

1. If the RVC runtime and both 若叶睦 model files are installed, the character profile is ready automatically; no reference upload is needed.
2. Otherwise, open **角色音色管理** and upload a clean 3–25 second reference recording for the Seed-VC fallback. Save it once.
3. Upload a source song and choose whether it is a full mix or isolated vocals.
4. Start conversion and download the result when the job completes.

A Seed-VC reference recording with one speaker, little background music, no clipping, and a natural vocal delivery works best. The reference is clipped to 25 seconds by the upstream inference pipeline.

## API

- `GET /api/health` — runtime and GPU readiness
- `GET /api/profiles` — available local voice profiles
- `POST /api/profiles/wakaba-mutsumi` — upload/replace the reference audio
- `POST /api/convert` — create a conversion job
- `GET /api/jobs/{job_id}` — poll job status
- `GET /api/jobs/{job_id}/download` — download completed audio

## Configuration

Environment variables:

- `SEEDVC_DIR`: Seed-VC checkout path (default: `third_party/seed-vc`)
- `DATA_DIR`: local data directory (default: `data`)
- `MAX_UPLOAD_MB`: maximum upload size (default: 250)
- `MAX_AUDIO_MINUTES`: maximum source duration (default: 15)
- `DEMUCS_MODEL`: source-separation model (default: `htdemucs`)
- `RVC_DIR`: RVC source checkout (default: `third_party/rvc`)
- `RVC_PYTHON`: isolated RVC Python executable (default: `.venv-rvc/bin/python`)
- `MUTSUMI_RVC_MODEL` / `MUTSUMI_RVC_INDEX`: override local character model paths
- `CUDA_VISIBLE_DEVICES`: choose the GPU visible to this service (default: all visible GPUs; Seed-VC uses the first visible GPU)

## Notes

- The app is a local web orchestration layer; model inference runs on the server GPU, not in the browser.
- Full-mix mode uses Demucs first. Isolated-vocal mode skips separation and exports the converted vocal only.
- When installed, the 若叶睦 RVC v2 community model is selected automatically. Its source is unofficial and its license metadata is unclear; do not assume official authorization.
- Seed-VC is a fallback: the generic model is not a 若叶睦-specific model. Similarity depends on the quality and permitted use of the reference recording.
- Long songs are chunked by the upstream Seed-VC inference implementation. GPU memory and runtime depend on the audio length, diffusion steps, and source-separation model.
- Do not use this project to impersonate real people, mislead listeners about who performed a recording, or distribute copyrighted songs/recordings without the necessary rights.
- Uploads and outputs are stored on the host. Set up retention/cleanup and authentication before allowing multiple or public users.
