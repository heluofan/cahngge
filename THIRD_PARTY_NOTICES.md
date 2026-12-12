# Third-party components

This project orchestrates, but does not vendor, the following projects:

- Seed-VC — https://github.com/Plachtaa/seed-vc — GPL-3.0. Its source is cloned by scripts/install.sh into third_party/seed-vc. The generic singing-voice checkpoint and supporting model assets are downloaded by the upstream inference code from Hugging Face on first use. Review the upstream license and model card before redistribution.
- Demucs — https://github.com/facebookresearch/demucs — MIT. Installed as a Python dependency and used for two-stem vocal separation.
- PyTorch / torchaudio / torchvision — https://pytorch.org/ — installed from the official CUDA wheel index.
- FFmpeg — https://ffmpeg.org/ — invoked as a system executable. FFmpeg build licensing depends on the build configuration.

No character-specific voice model, reference recording, anime audio, or copyrighted song is included in this repository.
