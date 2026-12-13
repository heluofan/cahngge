"""Validated RVC and optional post-processing controls. Neutral defaults retain the original path."""
from dataclasses import asdict, dataclass
import math


@dataclass(frozen=True)
class VoiceStyle:
    formant_scale: float = 1.0
    brightness_db: float = 0.0
    warmth_db: float = 0.0
    index_rate: float = 0.55
    protect: float = 0.40
    rms_mix_rate: float = 0.25
    f0_method: str = "rmvpe"

    def __post_init__(self):
        for name, lo, hi in (
            ("formant_scale", 0.90, 1.20),
            ("brightness_db", -4.0, 4.0),
            ("warmth_db", -4.0, 4.0),
            ("index_rate", 0.0, 1.0),
            ("protect", 0.0, 0.5),
            ("rms_mix_rate", 0.0, 1.0),
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or not lo <= value <= hi:
                raise ValueError(f"{name} 必须在 {lo} 到 {hi} 之间。")
        if self.f0_method not in {"rmvpe", "pm", "fcpe"}:
            raise ValueError("F0 算法必须为 RMVPE、PM 或 FCPE。")

    @property
    def needs_postprocess(self):
        return self.formant_scale != 1.0 or self.brightness_db != 0.0 or self.warmth_db != 0.0

    def as_dict(self):
        return asdict(self)
