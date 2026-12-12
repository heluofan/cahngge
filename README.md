# Anime Voice Cover Studio

A self-hosted singing voice conversion web app. Upload a song, convert its vocal to a reference voice with Seed-VC, then mix the converted vocal with the original instrumental.

> This project does not bundle or download character/celebrity voice samples or identity-specific checkpoints. Add only reference recordings and voice models that you have permission to use. The default profile is an empty **若叶睦** profile until you upload a reference recording.

## Pipeline

1. **Reference profile (one-time):** upload 3–25 seconds of clean reference voice for a character you are authorized to use.
2. **Source upload:** upload a song. It may be a full mix or an already-isolated vocal.
3. **Separation:** Demucs separates vocals and accompaniment for full-mix input.
4. **Singing voice conversion:** Seed-VC's 44.1 kHz F0-conditioned singing model converts the vocal using the saved reference profile.
5. **Mixdown:** the converted vocal is mixed with the original accompaniment. Download WAV or MP3.

## Why Seed-VC

Seed-VC publishes a dedicated 44.1 kHz singing-voice-conversion model and exposes CLI inference with F0 conditioning, pitch shift, diffusion steps, and a reference recording. The project documents 30–50 diffusion steps as a useful quality range for singing conversion. Demucs provides the `--two-stems=vocals` workflow for separating a song into vocals and accompaniment.

- Seed-VC: https://github.com/Plachtaa/seed-vc (GPL-3.0; upstream repository archived)
- Seed-VC model: https://huggingface.co/Plachta/Seed-VC
- Demucs: https://github.com/facebookresearch/demucs (MIT)
- RVC alternative: https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI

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

The installer creates `.venv`, clones the upstream Seed-VC source into `third_party/seed-vc`, installs the GPU runtime and app dependencies, and downloads no character-specific voice data. The first conversion downloads the generic Seed-VC singing checkpoint and its required encoder/vocoder assets from their configured model repositories. This avoids committing multi-gigabyte weights into Git.

Optional: pre-download the generic singing checkpoint, RMVPE, CAMPPlus, Whisper-small and BigVGAN assets (several GB total) before the first job:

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

1. Open **角色音色管理**.
2. Select **若叶睦** and upload a clean 3–25 second reference recording.
3. Save the profile. The reference is stored locally under `data/profiles/wakaba-mutsumi/`.
4. Upload a source song and choose whether it is a full mix or isolated vocals.
5. Start conversion and download the result when the job completes.

A reference recording with one speaker, little background music, no clipping, and a natural vocal delivery works best. The reference is clipped to 25 seconds by the upstream inference pipeline.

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
- `CUDA_VISIBLE_DEVICES`: choose the GPU visible to this service (default: all visible GPUs; Seed-VC uses the first visible GPU)

## Notes

- The app is a local web orchestration layer; model inference runs on the server GPU, not in the browser.
- Full-mix mode uses Demucs first. Isolated-vocal mode skips separation and exports the converted vocal only.
- Seed-VC is zero-shot: the generic model is not a 若叶睦-specific model. Similarity depends on the quality and permitted use of the reference recording.
- Long songs are chunked by the upstream Seed-VC inference implementation. GPU memory and runtime depend on the audio length, diffusion steps, and source-separation model.
- Do not use this project to impersonate real people, mislead listeners about who performed a recording, or distribute copyrighted songs/recordings without the necessary rights.
- Uploads and outputs are stored on the host. Set up retention/cleanup and authentication before allowing multiple or public users.
